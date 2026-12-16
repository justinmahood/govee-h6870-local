"""WebSocket client and REST command coordinator for Wavefront Engine."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN
from .displays import control_endpoint, device_display_id, display_event, inventory, legacy_display

_LOGGER = logging.getLogger(__name__)


def supports_onboard_scenes(target: dict[str, Any]) -> bool:
    """Engines predating capabilities only managed H6870 strands."""
    if "capabilities" not in target:
        return True
    return bool((target["capabilities"] or {}).get("onboard_scenes"))


class GoveeH6870Client:
    """Maintains a persistent WebSocket to Wavefront Engine and notifies HA entities on push."""

    def __init__(self, hass: HomeAssistant, base_url: str, entry_id: str | None = None) -> None:
        self.hass = hass
        self.base_url = base_url.rstrip("/")
        self.entry_id = entry_id
        self.session: aiohttp.ClientSession = async_get_clientsession(hass)

        self.connected: bool = False
        self.version: str = ""
        self.drivers: dict[str, dict[str, Any]] | None = None
        self.displays: dict[str, dict[str, Any]] = {}
        self._live_api = False
        self.palettes: list[str] = []
        self.all_scenes: list[str] = []
        self.stream_effects: list[str] = []
        self.music_visualizers: list[str] = []
        self.custom_presets: list[dict[str, Any]] = []
        self.sendspin: dict[str, Any] = {}
        self.wled: dict[str, Any] = {}

        self._listeners: set[Callable[[], None]] = set()
        self._new_display_listeners: set[Callable[[dict[str, Any]], None]] = set()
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

    # Compatibility views for the entity platforms until they use full IDs.
    def _local_rows(self, kind: str) -> dict[str, dict[str, Any]]:
        return {d["local_id"]: {**d, "id": d["local_id"]} for d in self.displays.values() if d["kind"] == kind}

    @property
    def devices(self) -> dict[str, dict[str, Any]]:
        return self._local_rows("device")

    @property
    def groups(self) -> dict[str, dict[str, Any]]:
        return self._local_rows("assembly")

    def add_new_device_listener(self, cb: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        return self.add_new_display_listener(lambda d: cb({**d, "id": d["local_id"]}) if d["kind"] == "device" else None)

    def add_new_group_listener(self, cb: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        return self.add_new_display_listener(lambda d: cb({**d, "id": d["local_id"]}) if d["kind"] == "assembly" else None)

    def _notify_all(self) -> None:
        for cb in list(self._listeners):
            cb()

    def _update_displays(self, rows: list[dict[str, Any]], *, replace: str | None = None) -> None:
        """Publish the complete change before notifying platforms of new displays."""
        incoming = {row["id"]: row for row in rows}
        added = [row for key, row in incoming.items() if key not in self.displays]
        if replace == "all":
            self.displays = incoming
        else:
            if replace is not None:
                self.displays = {k: d for k, d in self.displays.items() if d["kind"] != replace}
            self.displays.update(incoming)
        for display in added:
            for cb in list(self._new_display_listeners):
                cb(display)

    def _sync_inventory(self, snapshot: dict[str, Any]) -> None:
        self._live_api = "live_displays" in snapshot
        self._update_displays(inventory(snapshot), replace="all")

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

    async def async_fetch_initial(self) -> dict[str, Any]:
        """Fetch /api/info and /api/scenes on setup to populate initial displays before WS connects."""
        async with self.session.get(
            f"{self.base_url}/api/info?inventory=displays",
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            resp.raise_for_status()
            info = await resp.json()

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
                self._ws_loop(), name=f"govee_h6870_ws_{self.base_url}"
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
        ws_url = self.base_url.replace("http://", "ws://").replace("https://", "wss://") + "/ws?inventory=displays"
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
        msg = display_event(msg)
        mtype = msg.get("type")
        if mtype == "snapshot":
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
                self._update_displays(inventory(msg), replace=msg["scope"])
                self._notify_all()
        elif mtype == "live_display_update":
            display = msg.get("display")
            if isinstance(display, dict) and "id" in display:
                self._update_displays([display])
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
        path, field = control_endpoint(original, operation, live_api=self._live_api)
        data = await self._async_post_json(path, payload)
        # A newer push, removal or re-registration wins over a late HTTP response.
        row = data.get(field)
        if row and self.displays.get(display_id) is original:
            if field != "display":
                row = legacy_display(row, original["kind"])
            if row["id"] != display_id:
                raise HomeAssistantError(f"Unexpected Wavefront display response for {display_id}")
            self._update_displays([row])
            self._notify_all()
        return data

    async def async_send_display_command(self, display_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._async_control(display_id, "command", payload)

    async def async_send_command(self, device_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.async_send_display_command(device_display_id(device_id), payload)

    async def async_send_group_command(self, group_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.async_send_display_command("group:" + group_id, payload)

    async def async_discover(self) -> list[dict[str, Any]]:
        data = await self._async_post_json("/api/discover", {}, timeout_s=15.0)
        found = list(data.get("devices", []))
        self._update_displays(inventory({"devices": found}))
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
