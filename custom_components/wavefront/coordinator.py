"""WebSocket client and REST command coordinator for Wavefront Engine."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from typing import Any
from urllib.parse import quote

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN
from .displays import device_display_id, inventory, valid_display

_LOGGER = logging.getLogger(__name__)


def supports_onboard_scenes(target: dict[str, Any]) -> bool:
    """Engines predating capabilities only managed H6870 strands."""
    if "capabilities" not in target:
        return True
    return bool((target["capabilities"] or {}).get("onboard_scenes"))


class WavefrontClient:
    """Maintains a persistent WebSocket to Wavefront Engine and notifies HA entities on push."""

    def __init__(self, hass: HomeAssistant, base_url: str, entry_id: str | None = None) -> None:
        self.hass = hass
        self.base_url = base_url.rstrip("/")
        self.entry_id = entry_id
        self.hub_device_id: str | None = None
        self.session: aiohttp.ClientSession = async_get_clientsession(hass)

        self.connected: bool = False
        self.version: str = ""
        self.drivers: dict[str, dict[str, Any]] | None = None
        self.displays: dict[str, dict[str, Any]] = {}
        self.primary_ids: set[str] | None = None
        self.spaces: dict[str, dict[str, Any]] = {}
        self._space_revision: str | None = None
        self.palettes: list[str] = []
        self.all_scenes: list[str] = []
        self.stream_effects: list[str] = []
        self.music_visualizers: list[str] = []
        self.custom_presets: list[dict[str, Any]] = []
        self.sendspin: dict[str, Any] = {}
        self.wled: dict[str, Any] = {}

        self._listeners: set[Callable[[], None]] = set()
        self._new_display_listeners: set[Callable[[dict[str, Any]], None]] = set()
        self._target_listeners: set[Callable[[], None]] = set()
        self._ws_task: asyncio.Task[None] | None = None
        self._stopping = False

    @property
    def supports_discovery(self) -> bool:
        # Servers predating the catalog always support LAN discovery.
        return self.drivers is None or any(d.get("discoverable") for d in self.drivers.values())

    def _update_drivers(self, snapshot: dict[str, Any]) -> None:
        drivers = snapshot.get("drivers")
        self.drivers = None if drivers is None else {d["name"]: d for d in drivers}

    @property
    def hub_identifier(self) -> tuple[str, str] | None:
        if not self.entry_id:
            return None
        return (DOMAIN, f"engine_{self.entry_id}")

    def add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.add(cb)
        return lambda: self._listeners.discard(cb)

    def add_new_display_listener(self, cb: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        self._new_display_listeners.add(cb)
        return lambda: self._new_display_listeners.discard(cb)

    def add_target_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._target_listeners.add(cb)
        return lambda: self._target_listeners.discard(cb)

    def _update_targets(self, targets: Any) -> None:
        if not isinstance(targets, dict):
            return
        primary, spaces, revision = targets.get("primary"), targets.get("spaces"), targets.get("revision")
        if (not isinstance(primary, list) or not all(isinstance(key, str) for key in primary)
                or not isinstance(spaces, list) or not isinstance(revision, str) or not revision):
            return
        self.primary_ids = set(primary)
        self._space_revision = revision
        self.spaces = {
            row["id"]: row for row in spaces
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].startswith("space:")
            and isinstance(row.get("name"), str) and isinstance(row.get("member_ids"), list)
            and row["member_ids"] and all(isinstance(key, str) for key in row["member_ids"])
        }
        for cb in list(self._target_listeners):
            cb()

    def _notify_all(self) -> None:
        for cb in list(self._listeners):
            cb()

    def _update_displays(
        self, rows: list[dict[str, Any]], *, replace: str | None = None, targets: dict[str, Any] | None = None,
    ) -> None:
        """Publish the complete change before notifying platforms of new displays."""
        incoming = {row["id"]: row for row in rows}
        added = [row for key, row in incoming.items() if key not in self.displays]
        if replace == "all":
            self.displays = incoming
        else:
            if replace is not None:
                self.displays = {k: d for k, d in self.displays.items() if d["kind"] != replace}
            self.displays.update(incoming)
        self._update_targets(targets)
        for display in added:
            for cb in list(self._new_display_listeners):
                cb(display)

    def _sync_inventory(self, snapshot: dict[str, Any]) -> None:
        rows = snapshot.get("live_displays")
        if not isinstance(rows, list):
            raise HomeAssistantError("Update Wavefront Engine to a version with live display support")
        self._update_displays(inventory(snapshot), replace="all", targets=snapshot.get("light_targets"))

    async def _async_post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        """POST JSON to the engine and surface engine errors cleanly as HomeAssistantError."""
        url = f"{self.base_url}{path}"
        try:
            async with self.session.post(
                url,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=timeout_s),
            ) as resp:
                if resp.status >= 400:
                    detail = f"HTTP {resp.status}"
                    try:
                        err_body = await resp.json()
                        if isinstance(err_body, dict) and err_body.get("error"):
                            detail = str(err_body["error"])
                    except Exception:
                        txt = (await resp.text()).strip()
                        if txt:
                            detail = txt[:200]
                    raise HomeAssistantError(f"Wavefront Engine rejected command: {detail}")
                return await resp.json()
        except HomeAssistantError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise HomeAssistantError(
                f"Could not communicate with Wavefront Engine at {self.base_url}: {exc}"
            ) from exc

    async def async_read_info(self) -> dict[str, Any]:
        """Read a full snapshot without replacing newer WebSocket state."""
        async with self.session.get(
            f"{self.base_url}/api/info",
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            resp.raise_for_status()
            return await resp.json()

    async def async_fetch_initial(self) -> dict[str, Any]:
        """Fetch /api/info and /api/scenes on setup to populate initial displays before WS connects."""
        info = await self.async_read_info()
        self.version = str(info.get("version", ""))
        self._update_drivers(info)
        self.palettes = list(info.get("palettes", []))
        self.stream_effects = list(info.get("stream_effects", []))
        self.music_visualizers = list(info.get("music_visualizers", []))
        self.custom_presets = list(info.get("custom_presets", []))
        self.sendspin = dict(info.get("sendspin") or {})
        self.wled = dict(info.get("wled") or {})
        self._sync_inventory(info)

        async with self.session.get(
            f"{self.base_url}/api/scenes",
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status == 200:
                sc = await resp.json()
                self.all_scenes = [s["label"] for s in sc.get("scenes", [])]

        self.connected = True
        return info

    def start_ws(self) -> None:
        if self._ws_task is None or self._ws_task.done():
            self._stopping = False
            self._ws_task = self.hass.async_create_background_task(
                self._ws_loop(), name=f"{DOMAIN}_ws_{self.base_url}"
            )

    async def async_stop(self) -> None:
        self._stopping = True
        if self._ws_task:
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
            self._ws_task = None

    async def _ws_loop(self) -> None:
        ws_url = self.base_url.replace("http://", "ws://").replace("https://", "wss://") + "/ws"
        backoff = 2.0
        while not self._stopping:
            try:
                async with self.session.ws_connect(ws_url, heartbeat=30.0) as ws:
                    _LOGGER.info("Connected to Wavefront Engine WS at %s", ws_url)
                    backoff = 2.0
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            self._handle_ws_message(msg.json())
                        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
            except asyncio.CancelledError:
                return
            except Exception as exc:
                _LOGGER.debug("Wavefront WebSocket disconnected (%s), retrying in %.0fs", exc, backoff)
            self.connected = False
            self._notify_all()
            if self._stopping:
                return
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 1.5)

    def _handle_ws_message(self, msg: dict[str, Any]) -> None:
        if not isinstance(msg, dict):
            return
        mtype = msg.get("type")
        if mtype == "snapshot":
            if not isinstance(msg.get("live_displays"), list):
                return
            self.connected = True
            self.version = str(msg.get("version", self.version))
            self._update_drivers(msg)
            if msg.get("palettes"):
                self.palettes = list(msg["palettes"])
            if "all_scenes" in msg:
                self.all_scenes = list(msg.get("all_scenes") or [])
            if msg.get("stream_effects"):
                self.stream_effects = list(msg["stream_effects"])
            if msg.get("music_visualizers"):
                self.music_visualizers = list(msg["music_visualizers"])
            if "custom_presets" in msg:
                self.custom_presets = list(msg.get("custom_presets") or [])
            if msg.get("sendspin"):
                self.sendspin = dict(msg["sendspin"])
            if msg.get("wled"):
                self.wled = dict(msg["wled"])
            self._sync_inventory(msg)
            self._notify_all()
        elif mtype == "live_displays_update":
            if isinstance(msg.get("live_displays"), list) and msg.get("scope") in ("device", "assembly"):
                self._update_displays(inventory(msg, scope=msg["scope"]), replace=msg["scope"],
                                      targets=msg.get("light_targets"))
                self._notify_all()
        elif mtype in ("displays_update", "spaces_update"):
            self._update_targets(msg.get("light_targets"))
            self._notify_all()
        elif mtype == "live_display_update":
            display = msg.get("display")
            if valid_display(display):
                self._update_displays([display], targets=msg.get("light_targets"))
                self._notify_all()
        elif mtype == "sendspin_status" and "sendspin" in msg:
            self.sendspin = dict(msg["sendspin"])
            self._notify_all()
        elif mtype == "wled_status" and "wled" in msg:
            self.wled = dict(msg["wled"])
            self._notify_all()
        elif mtype == "presets_update":
            if "stream_effects" in msg:
                self.stream_effects = list(msg["stream_effects"] or [])
            if "music_visualizers" in msg:
                self.music_visualizers = list(msg["music_visualizers"] or [])
            if "presets" in msg:
                self.custom_presets = list(msg["presets"] or [])
            if self.stream_effects or self.music_visualizers:
                updated_displays: dict[str, dict[str, Any]] = {}
                for key, dev in self.displays.items():
                    updated = dict(dev)
                    if self.stream_effects:
                        old_streams = set(dev.get("stream_effects") or [])
                        favorites = [e for e in (dev.get("effects") or []) if e not in old_streams]
                        updated["stream_effects"] = list(self.stream_effects)
                        updated["effects"] = [*self.stream_effects, *favorites]
                    if self.music_visualizers:
                        updated["music_visualizers"] = list(self.music_visualizers)
                    updated_displays[key] = updated
                self.displays = updated_displays
            self._notify_all()

    async def _async_control(
        self, display_id: str, operation: str, payload: dict[str, Any],
    ) -> dict[str, Any]:
        original = self.displays.get(display_id)
        if original is None:
            raise HomeAssistantError(f"Unknown Wavefront display {display_id}")
        path = f"/api/displays/{quote(display_id, safe='')}/live/{operation}"
        data = await self._async_post_json(path, payload)
        # A newer push, removal or re-registration wins over a late HTTP response.
        row = data.get("display")
        if row is not None and self.displays.get(display_id) is original:
            if not valid_display(row) or row["id"] != display_id:
                raise HomeAssistantError(f"Unexpected Wavefront display response for {display_id}")
            self._update_displays([row])
            self._notify_all()
        return data

    async def async_take_control(self, key: str) -> dict[str, Any]:
        """Take only the named destination observed by this HA client."""
        if key in self.spaces:
            members = self.spaces[key]["member_ids"]
            observed = [self.displays.get(device_display_id(k), {}).get("control") or {} for k in members]
            sessions = {c.get("control_session_id") for c in observed}
            if len(sessions) != 1 or None in sessions or any(c.get("owner_target_id") != key for c in observed):
                raise HomeAssistantError(f"No external session on the whole of {key}")
            # Member snapshots deliberately carry no permission for their parent.
            info = await self.async_read_info()
            control = next((v for v in info.get("external_controls", ())
                            if v.get("control_session_id") in sessions and set(v["device_ids"]) == set(members)), {})
        else:
            control = self.displays.get(key, {}).get("control") or {}
        if (control.get("owner_target_id") != key or "take_control" not in control.get("actions", ())
                or not control.get("guard") or not control.get("control_session_id")):
            raise HomeAssistantError(f"Select the active destination {control.get('owner_target_id') or key}")
        result = await self._async_post_json("/api/control/take", {
            "target_id": key, "control_session_id": control["control_session_id"], "if_control": control["guard"],
        })
        if (result.get("local") != "reclaimed" or result.get("target_id") != key
                or result.get("control_session_id") != control["control_session_id"]):
            raise HomeAssistantError(result.get("error") or f"Could not verify control of {key}")
        if result.get("departure") == "unconfirmed":
            _LOGGER.warning("You have control of %s. Could not confirm departure from Music Assistant", key)
        return result

    async def async_stop_effects(self, targets: list[dict[str, str]]) -> None:
        data = await self._async_post_json("/api/control/stop", {"targets": targets})
        results = data.get("results")
        if not isinstance(results, list) or len(results) != len(targets):
            raise HomeAssistantError("Incomplete Stop response from Wavefront")
        failed = [r["target_id"] for r in results if r["status"] == "failed"]
        if failed:
            raise HomeAssistantError("Could not restore " + ", ".join(failed))

    async def async_send_display_command(self, display_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        control = self.displays.get(display_id, {}).get("control") or {}
        if (payload.get("stop_effect") and "if_control" not in payload
                and control.get("mode") == "idle" and not payload.keys() & {"rgb", "kelvin"}):
            # This button was pressed on an idle row. Do not let it stop a
            # playback started elsewhere since that snapshot.
            payload = dict(payload)
            del payload["stop_effect"]
            if payload.get("on") is True:
                del payload["on"]
            if not payload:
                return {}
        if (control.get("guard") and control.get("owner_target_id") == display_id
                and payload.keys() & {"effect", "stop_effect", "speed", "palette", "custom_colors"}
                and "if_control" not in payload):
            payload = {**payload, "if_control": control["guard"]}
        return await self._async_control(display_id, "command", payload)

    async def async_send_space_command(self, key: str, payload: dict[str, Any]) -> None:
        if key not in self.spaces or not self._space_revision:
            raise HomeAssistantError("The Wavefront space is no longer available")
        path = f"/api/spaces/{quote(key.removeprefix('space:'), safe='')}/command"
        await self._async_post_json(path, {**payload, "revision": self._space_revision})

    async def async_discover(self) -> list[dict[str, Any]]:
        data = await self._async_post_json("/api/discover", {}, timeout_s=15.0)
        found = list(data.get("devices", []))
        self._update_displays([
            {**row, "local_id": row["id"], "id": device_display_id(row["id"]), "kind": "device"}
            for row in found
        ])
        self._notify_all()
        return found

    async def async_set_sendspin_latency(self, latency_ms: int) -> dict[str, Any]:
        data = await self._async_post_json("/api/sendspin", {"latency_ms": int(latency_ms)})
        if "sendspin" in data:
            self.sendspin = dict(data["sendspin"])
            self._notify_all()
        return data

    async def async_reconnect_sendspin(self) -> dict[str, Any]:
        data = await self._async_post_json("/api/sendspin", {"reconnect": True})
        if "sendspin" in data:
            self.sendspin = dict(data["sendspin"])
            self._notify_all()
        return data

    async def async_arm_speech(
        self,
        display_id: str,
        *,
        mood: str = "cheerful",
        ttl_s: float = 25.0,
        disarm: bool = False,
        token: str | None = None,
    ) -> dict[str, Any]:
        if disarm:
            payload: dict[str, Any] = {"disarm": True}
            if token is not None:
                payload["token"] = token
        else:
            payload = {"mood": mood, "ttl_s": float(ttl_s)}
        return await self._async_control(display_id, "speech/arm", payload)
