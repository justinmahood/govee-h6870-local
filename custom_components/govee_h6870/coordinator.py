"""WebSocket local-push client & REST command coordinator for the Govee H6870 Engine Add-on."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)


class GoveeH6870Client:
    """Maintains a persistent WebSocket to the H6870 Add-on and notifies HA entities on push."""

    def __init__(self, hass: HomeAssistant, base_url: str) -> None:
        self.hass = hass
        self.base_url = base_url.rstrip("/")
        self.session: aiohttp.ClientSession = async_get_clientsession(hass)

        self.connected: bool = False
        self.version: str = ""
        self.devices: dict[str, dict[str, Any]] = {}
        self.palettes: list[str] = []
        self.all_scenes: list[str] = []
        self.sendspin: dict[str, Any] = {}
        self.wled: dict[str, Any] = {}

        self._listeners: set[Callable[[], None]] = set()
        self._new_device_listeners: set[Callable[[dict[str, Any]], None]] = set()
        self._ws_task: asyncio.Task[None] | None = None
        self._stopping = False

    def add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.add(cb)
        return lambda: self._listeners.discard(cb)

    def add_new_device_listener(self, cb: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        self._new_device_listeners.add(cb)
        return lambda: self._new_device_listeners.discard(cb)

    def _notify_all(self) -> None:
        for cb in list(self._listeners):
            cb()

    async def async_fetch_initial(self) -> dict[str, Any]:
        """Fetch /api/info and /api/scenes on setup to populate initial devices before WS connects."""
        async with self.session.get(f"{self.base_url}/api/info", timeout=aiohttp.ClientTimeout(total=10)) as resp:
            resp.raise_for_status()
            info = await resp.json()

        self.version = str(info.get("version", ""))
        self.palettes = list(info.get("palettes", []))
        self.sendspin = dict(info.get("sendspin") or {})
        self.wled = dict(info.get("wled") or {})
        for dev in info.get("devices", []):
            self.devices[dev["id"]] = dev

        async with self.session.get(f"{self.base_url}/api/scenes", timeout=aiohttp.ClientTimeout(total=10)) as resp:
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
                    self.connected = True
                    backoff = 2.0
                    self._notify_all()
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

    def _handle_ws_message(self, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")
        if mtype == "snapshot":
            self.version = str(msg.get("version", self.version))
            if msg.get("palettes"):
                self.palettes = list(msg["palettes"])
            if msg.get("all_scenes"):
                self.all_scenes = list(msg["all_scenes"])
            if msg.get("sendspin"):
                self.sendspin = dict(msg["sendspin"])
            if msg.get("wled"):
                self.wled = dict(msg["wled"])
            for dev in msg.get("devices", []):
                is_new = dev["id"] not in self.devices
                self.devices[dev["id"]] = dev
                if is_new:
                    for cb in list(self._new_device_listeners):
                        cb(dev)
            self._notify_all()
        elif mtype == "sendspin_status" and "sendspin" in msg:
            self.sendspin = dict(msg["sendspin"])
            self._notify_all()
        elif mtype == "wled_status" and "wled" in msg:
            self.wled = dict(msg["wled"])
            self._notify_all()
        elif mtype == "device_update" and "device" in msg:
            dev = msg["device"]
            is_new = dev["id"] not in self.devices
            self.devices[dev["id"]] = dev
            if is_new:
                for cb in list(self._new_device_listeners):
                    cb(dev)
            self._notify_all()

    async def async_send_command(self, device_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}/api/devices/{device_id}/command"
        async with self.session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            resp.raise_for_status()
            data = await resp.json()
        dev = data.get("device")
        if dev:
            self.devices[dev["id"]] = dev
            self._notify_all()
        return data

    async def async_discover(self) -> list[dict[str, Any]]:
        url = f"{self.base_url}/api/discover"
        async with self.session.post(url, json={}, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            resp.raise_for_status()
            data = await resp.json()
        return data.get("devices", [])

    async def async_set_sendspin_latency(self, latency_ms: int) -> dict[str, Any]:
        url = f"{self.base_url}/api/sendspin"
        async with self.session.post(
            url, json={"latency_ms": int(latency_ms)}, timeout=aiohttp.ClientTimeout(total=10)
        ) as resp:
            resp.raise_for_status()
            data = await resp.json()
        if "sendspin" in data:
            self.sendspin = dict(data["sendspin"])
            self._notify_all()
        return data
