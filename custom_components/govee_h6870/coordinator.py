"""WebSocket local-push client & REST command coordinator for the Govee H6870 Engine Add-on."""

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

_LOGGER = logging.getLogger(__name__)


def supports_onboard_scenes(target: dict[str, Any]) -> bool:
    """Engines predating capabilities only managed H6870 strands."""
    if "capabilities" not in target:
        return True
    return bool((target["capabilities"] or {}).get("onboard_scenes"))


class GoveeH6870Client:
    """Maintains a persistent WebSocket to the H6870 Add-on and notifies HA entities on push."""

    def __init__(self, hass: HomeAssistant, base_url: str, entry_id: str | None = None) -> None:
        self.hass = hass
        self.base_url = base_url.rstrip("/")
        self.entry_id = entry_id
        self.session: aiohttp.ClientSession = async_get_clientsession(hass)

        self.connected: bool = False
        self.version: str = ""
        self.drivers: dict[str, dict[str, Any]] | None = None
        self.devices: dict[str, dict[str, Any]] = {}
        self.groups: dict[str, dict[str, Any]] = {}
        self.palettes: list[str] = []
        self.all_scenes: list[str] = []
        self.stream_effects: list[str] = []
        self.music_visualizers: list[str] = []
        self.custom_presets: list[dict[str, Any]] = []
        self.sendspin: dict[str, Any] = {}
        self.wled: dict[str, Any] = {}

        self._listeners: set[Callable[[], None]] = set()
        self._new_device_listeners: set[Callable[[dict[str, Any]], None]] = set()
        self._new_group_listeners: set[Callable[[dict[str, Any]], None]] = set()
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

    def add_new_device_listener(self, cb: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        self._new_device_listeners.add(cb)
        return lambda: self._new_device_listeners.discard(cb)

    def add_new_group_listener(self, cb: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        self._new_group_listeners.add(cb)
        return lambda: self._new_group_listeners.discard(cb)

    def _notify_all(self) -> None:
        for cb in list(self._listeners):
            cb()

    def _upsert_device(self, dev: dict[str, Any]) -> None:
        dev_id = dev["id"]
        is_new = dev_id not in self.devices
        self.devices[dev_id] = dev
        if is_new:
            for cb in list(self._new_device_listeners):
                cb(dev)

    def _upsert_group(self, grp: dict[str, Any]) -> None:
        grp_id = grp["id"]
        is_new = grp_id not in self.groups
        self.groups[grp_id] = grp
        if is_new:
            for cb in list(self._new_group_listeners):
                cb(grp)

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
                    raise HomeAssistantError(f"Govee H6870 Engine rejected command: {detail}")
                return await resp.json()
        except HomeAssistantError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise HomeAssistantError(
                f"Could not communicate with Govee H6870 Engine at {self.base_url}: {exc}"
            ) from exc

    async def async_fetch_initial(self) -> dict[str, Any]:
        """Fetch /api/info and /api/scenes on setup to populate initial devices before WS connects."""
        async with self.session.get(
            f"{self.base_url}/api/info",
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
        for dev in info.get("devices", []):
            self.devices[dev["id"]] = dev
        for grp in info.get("groups", []):
            self.groups[grp["id"]] = grp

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
        ws_url = self.base_url.replace("http://", "ws://").replace("https://", "wss://") + "/ws"
        backoff = 2.0
        while not self._stopping:
            try:
                async with self.session.ws_connect(ws_url, heartbeat=30.0) as ws:
                    _LOGGER.info("Connected to Govee H6870 Engine WS at %s", ws_url)
                    backoff = 2.0
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            self._handle_ws_message(msg.json())
                        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
            except asyncio.CancelledError:
                return
            except Exception as exc:
                _LOGGER.debug("H6870 WS disconnected (%s); retrying in %.0fs", exc, backoff)
            self.connected = False
            self._notify_all()
            if self._stopping:
                return
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 1.5)

    def _sync_device_list(self, devices: list[dict[str, Any]]) -> None:
        prev_ids = set(self.devices)
        rebuilt: dict[str, dict[str, Any]] = {}
        new_devs: list[dict[str, Any]] = []
        for dev in devices:
            if isinstance(dev, dict) and "id" in dev:
                dev_id = dev["id"]
                rebuilt[dev_id] = dev
                if dev_id not in prev_ids:
                    new_devs.append(dev)
        self.devices = rebuilt
        for dev in new_devs:
            for cb in list(self._new_device_listeners):
                cb(dev)

    def _sync_group_list(self, groups: list[dict[str, Any]]) -> None:
        prev_ids = set(self.groups)
        rebuilt: dict[str, dict[str, Any]] = {}
        new_grps: list[dict[str, Any]] = []
        for grp in groups:
            if isinstance(grp, dict) and "id" in grp:
                gid = grp["id"]
                rebuilt[gid] = grp
                if gid not in prev_ids:
                    new_grps.append(grp)
        self.groups = rebuilt
        for grp in new_grps:
            for cb in list(self._new_group_listeners):
                cb(grp)

    def _handle_ws_message(self, msg: dict[str, Any]) -> None:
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
            self._sync_device_list(list(msg.get("devices") or []))
            if "groups" in msg:
                self._sync_group_list(list(msg.get("groups") or []))
            self._notify_all()
        elif mtype == "devices_update" and "devices" in msg:
            self._sync_device_list(list(msg.get("devices") or []))
            self._notify_all()
        elif mtype == "groups_update" and "groups" in msg:
            self._sync_group_list(list(msg.get("groups") or []))
            self._notify_all()
        elif mtype == "group_update" and "group" in msg:
            self._upsert_group(msg["group"])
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
            for dev in (*self.devices.values(), *self.groups.values()):
                if self.stream_effects:
                    old_streams = set(dev.get("stream_effects") or [])
                    favorites = [e for e in (dev.get("effects") or []) if e not in old_streams]
                    dev["stream_effects"] = list(self.stream_effects)
                    dev["effects"] = [*self.stream_effects, *favorites]
                if self.music_visualizers:
                    dev["music_visualizers"] = list(self.music_visualizers)
            self._notify_all()
        elif mtype == "device_update" and "device" in msg:
            self._upsert_device(msg["device"])
            self._notify_all()

    async def async_send_command(self, device_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = await self._async_post_json(f"/api/devices/{device_id}/command", payload)
        dev = data.get("device")
        if dev:
            self._upsert_device(dev)
            self._notify_all()
        return data

    async def async_send_group_command(self, group_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = await self._async_post_json(f"/api/groups/{group_id}/command", payload)
        grp = data.get("group")
        if grp:
            self._upsert_group(grp)
            self._notify_all()
        return data

    async def async_discover(self) -> list[dict[str, Any]]:
        data = await self._async_post_json("/api/discover", {}, timeout_s=15.0)
        found = list(data.get("devices", []))
        for dev in found:
            if isinstance(dev, dict) and "id" in dev:
                self._upsert_device(dev)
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
        target_id: str,
        *,
        is_group: bool = False,
        mood: str = "cheerful",
        ttl_s: float = 25.0,
        disarm: bool = False,
        token: str | None = None,
    ) -> dict[str, Any]:
        path = f"/api/groups/{target_id}/speech/arm" if is_group else f"/api/devices/{target_id}/speech/arm"
        if disarm:
            payload: dict[str, Any] = {"disarm": True}
            if token is not None:
                payload["token"] = token
        else:
            payload = {"mood": mood, "ttl_s": float(ttl_s)}
        data = await self._async_post_json(path, payload)
        if is_group and data.get("group"):
            self._upsert_group(data["group"])
            self._notify_all()
        elif not is_group and data.get("device"):
            self._upsert_device(data["device"])
            self._notify_all()
        return data
