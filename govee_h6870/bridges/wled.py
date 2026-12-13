"""Virtual WLED controller shim (HTTP JSON API, mDNS `_wled._tcp`, and AudioSync V2 UDP).

Makes the Govee H6870 Local Engine discoverable and controllable as a multi-strand WLED controller by:
  - Music Assistant 2.11+ WLED Audio Sync / DDP Light Sync provider
  - LedFx, xLights, Hyperion, WLED mobile app, and Home Assistant's WLED integration

Pair with `DdpArtnetReceiver` (UDP 4048) for MA-rendered pixel streaming, and/or receive
WLED AudioReactive V2 UDP packets (UDP 11988) to drive our 12 3D tree visualizers.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from functools import reduce
import json
import logging
from operator import or_
from pathlib import Path
import re
import secrets
import socket
import struct
import threading
import time
from typing import TYPE_CHECKING, Any

from .._async import drain
from ..devices import DeviceCapabilities
from ..engine.config import atomic_write_json
from ..engine.inputs import AudioInput
from ..engine.runtime import ControlSnapshot, DeviceControl, EngineNotRunningError, EngineRuntime
from ..protocol import LED_COUNT, PALETTES, primary_lan_ip
from ..rendering.audio_features import AudioState
from ..rendering.geometry import pixel_spans
from ..rendering.spatial import STREAM_EFFECTS

if TYPE_CHECKING:
    from aiohttp import web

    from ..engine.device_manager import DeviceManager, H6870Device

_LOGGER = logging.getLogger(__name__)

WLED_AUDIOSYNC_MCAST = "239.0.0.1"
WLED_AUDIOSYNC_PORT = 11988
WLED_AUDIOSYNC_V2_FMT = "<6s2BffBB16BHff"  # 44 bytes packed


def parse_wled_audiosync_v2(data: bytes) -> dict[str, Any] | None:
    """Parse a 44-byte WLED AudioReactive V2 (`00002`) UDP packet."""
    if len(data) < 34 or not data.startswith(b"00002"):
        return None
    if len(data) >= 44:
        unpacked = struct.unpack(WLED_AUDIOSYNC_V2_FMT, data[:44])
        sample_raw = float(unpacked[3])
        sample_smth = float(unpacked[4])
        sample_peak = int(unpacked[5])
        fft_bins = [int(v) for v in unpacked[7:23]]
    else:
        # Minimal 34-byte header variant
        sample_raw, sample_smth, sample_peak, _res = struct.unpack("<ffBB", data[8:18])
        fft_bins = [int(v) for v in data[18:34]]

    return {
        "sample_raw": sample_raw,
        "sample_smth": sample_smth,
        "sample_peak": sample_peak,
        "fft": [min(1.0, max(0.0, b / 255.0)) for b in fft_bins],
    }


_IDENTITY_LOCK = threading.Lock()


def _load_mac(path: Path) -> str:
    """Load or create one virtual address for this engine data directory."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        mac = saved.get("mac") if isinstance(saved, dict) else None
        if (isinstance(mac, str) and re.fullmatch(r"[0-9a-fA-F]{12}", mac)
                and mac != "000000000000" and int(mac[:2], 16) % 2 == 0):
            return mac.lower()
        raise ValueError("Expected a nonzero 12-digit unicast MAC")
    except FileNotFoundError:
        pass
    except ValueError as exc:
        _LOGGER.warning("Replacing invalid WLED identity in %s: %s", path, exc)

    mac = "02" + secrets.token_hex(5)  # Locally administered, unicast
    atomic_write_json(path, {"mac": mac})
    return mac


class _AudioSyncProtocol(asyncio.DatagramProtocol):
    def __init__(self, on_packet: Callable[[dict[str, Any]], None]) -> None:
        self._on_packet = on_packet

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        parsed = parse_wled_audiosync_v2(data)
        if parsed is not None:
            self._on_packet(parsed)


@dataclass(frozen=True, slots=True)
class _View:
    devices: Sequence[DeviceControl | H6870Device]
    effects: list[str]

    @classmethod
    def from_snapshot(cls, snapshot: ControlSnapshot) -> _View:
        effects = ["Solid", *snapshot.stream_effects]
        if all(d.capabilities.onboard_scenes for d in snapshot.devices):
            effects.extend(snapshot.favorite_scenes)
        return cls(snapshot.devices, effects)


class WledBridge:
    """Exposes H6870 strands via WLED HTTP JSON API, mDNS `_wled._tcp`, and AudioSync V2."""

    def __init__(
        self,
        manager: DeviceManager | EngineRuntime,
        enabled: bool = True,
        http_port: int = 80,
        fallback_port: int = 8099,
        mdns_enabled: bool = True,
        audiosync_port: int = WLED_AUDIOSYNC_PORT,
        ddp_port: int = 4048,
    ) -> None:
        self._runtime = manager if isinstance(manager, EngineRuntime) else None
        if isinstance(manager, EngineRuntime):
            manager = manager.manager
        self.manager = manager
        directory = getattr(manager, "data_dir", None)
        self._identity_path = directory / "wled_identity.json" if isinstance(directory, Path) else None
        self._mac: str | None = None
        self.audio_input = AudioInput(manager, "wled_audiosync")
        self.enabled = enabled
        self.http_port = int(http_port)
        self.fallback_port = int(fallback_port)
        self.mdns_enabled = mdns_enabled
        self.audiosync_port = int(audiosync_port)
        self.ddp_port = int(ddp_port)

        self._started_at = time.monotonic()
        self._runner: web.AppRunner | None = None
        self._bound_port: int = 0
        self._azc: Any = None
        self._svc_info: Any = None
        self._mdns_active: bool = False

        # AudioSync V2 UDP receiver state
        self._udp_transport: asyncio.DatagramTransport | None = None
        self._audiosync_active: bool = False
        self._audiosync_last_rx: float = 0.0
        self._audio = AudioState()
        self._render_task: asyncio.Task[None] | None = None
        self._stop = False

    @property
    def active_port(self) -> int:
        return self._bound_port or self.fallback_port

    @property
    def live_audio(self) -> AudioState | None:
        return self._audio if self._audiosync_active else None

    def status_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "http_port": self.active_port,
            "dedicated_port_bound": self._bound_port > 0,
            "mdns_active": self._mdns_active,
            "ddp_port": self.ddp_port,
            "audiosync_port": self.audiosync_port if self._udp_transport else 0,
            "audiosync_streaming": self._audiosync_active,
        }

    # ---------- WLED JSON Model Builders ----------

    def _controller_mac(self) -> str:
        # Load before binding listeners. Standalone synchronous builders can
        # also be called without start(), including from multiple workers.
        if self._mac is not None:
            return self._mac
        with _IDENTITY_LOCK:
            if self._mac is not None:
                return self._mac
            if self.enabled and self._identity_path is not None:
                try:
                    self._mac = _load_mac(self._identity_path)
                except OSError as exc:
                    _LOGGER.warning("Could not persist WLED identity, using a temporary MAC: %s", exc)
            if self._mac is None:
                self._mac = "02" + secrets.token_hex(5)
            return self._mac

    def _legacy_view(self) -> _View:
        """Synchronous compatibility path for standalone manager hosts."""
        devices = self.manager.ordered_devices()
        return _View(devices, self.build_effects(devices))

    async def _view(self) -> _View:
        if self._runtime is None:
            return await asyncio.to_thread(self._legacy_view)
        return _View.from_snapshot(await self._runtime.control_snapshot())

    def build_effects(self, devices: list[H6870Device] | None = None) -> list[str]:
        devs = self.manager.ordered_devices() if devices is None else devices
        favorites = self.manager.catalog.favorite_labels() if all(d.capabilities.onboard_scenes for d in devs) else []
        return [
            "Solid",
            *STREAM_EFFECTS.keys(),
            *self.manager.preset_store.stream_names(),
            *favorites,
        ]

    def build_palettes(self) -> list[str]:
        return list(PALETTES.keys())

    def build_info(self) -> dict[str, Any]:
        return self._info(self._legacy_view())

    def _info(self, view: _View) -> dict[str, Any]:
        devs, effects = view.devices, view.effects
        # WLED light capability bits are RGB (1), white channel (2) and CCT (4).
        seglc = [5 if d.capabilities.kelvin_range else 1 for d in devs] or [5]
        primary = devs[0] if devs else None
        caps = DeviceCapabilities.combined([d.capabilities for d in devs])
        live = any(d.mode == "ddp" and d.ddp_fps > 0 for d in devs)
        fps = int(round(primary.ddp_fps if (primary and primary.ddp_fps > 0) else (primary.stream_fps if primary else 30)))
        name = primary.name if primary else "Govee H6870 Tree"
        mac = self._controller_mac()
        local_ip = primary_lan_ip() or "127.0.0.1"
        return {
            "ver": "0.14.4",
            "vid": 2406180,
            "leds": {
                "count": caps.pixel_count if caps else LED_COUNT,
                "pwr": 0,
                "fps": fps,
                "maxpwr": 0,
                "maxseg": max(1, len(devs)),
                "rgbw": False,
                "wv": False,
                "cct": caps is None or caps.kelvin_range is not None,
                "lc": reduce(or_, seglc),
                "seglc": seglc,
            },
            "str": False,
            "name": name,
            "udpport": 21324,
            "live": live,
            "liveseg": 0 if live else -1,
            "lm": "DDP" if live else "",
            "lip": "",
            "ws": 0,
            "fxcount": len(effects),
            "palcount": len(self.build_palettes()),
            "cpalcount": 0,
            "maps": [{"id": 0}],
            "wifi": {"bssid": "", "rssi": -42, "signal": 100, "channel": 1},
            "fs": {"u": 12, "t": 1000, "pmt": 0},
            "ndc": 0,
            "arch": "esp32",
            "core": "v3.3.6",
            "lwip": 0,
            "freeheap": 180000,
            "uptime": int(time.monotonic() - self._started_at),
            "opt": 79,
            "brand": "WLED",
            "product": "Govee H6870 Local Engine",
            "mac": mac,
            "ip": local_ip,
        }

    def build_state(self) -> dict[str, Any]:
        return self._state(self._legacy_view())

    def _state(self, view: _View) -> dict[str, Any]:
        devs, effects = view.devices, view.effects
        palettes = self.build_palettes()

        segs: list[dict[str, Any]] = []
        if not devs:
            segs.append(
                {
                    "id": 0,
                    "start": 0,
                    "stop": LED_COUNT,
                    "len": LED_COUNT,
                    "grp": 1,
                    "spc": 0,
                    "of": 0,
                    "on": False,
                    "frz": False,
                    "bri": 255,
                    "cct": 127,
                    "col": [[255, 180, 100], [0, 0, 0], [0, 0, 0]],
                    "fx": 0,
                    "sx": 128,
                    "ix": 128,
                    "pal": 0,
                    "c1": 128,
                    "c2": 128,
                    "c3": 16,
                    "sel": True,
                    "rev": False,
                    "mi": False,
                    "o1": False,
                    "o2": False,
                    "o3": False,
                    "si": 0,
                    "m12": 0,
                    "n": "Christmas Tree",
                }
            )
        else:
            spans = pixel_spans(tuple(d.capabilities.pixel_count for d in devs))
            for idx, d in enumerate(devs):
                fx_idx = effects.index(d.effect) if d.effect in effects else 0
                pal_idx = palettes.index(d.palette) if d.palette in palettes else 0
                bounds = d.capabilities.kelvin_range
                if bounds:
                    lo, hi = bounds
                    cct_val = max(0, min(255, round((d.kelvin - lo) * 255 / max(1, hi - lo))))
                segs.append(
                    {
                        "id": idx,
                        "start": spans[idx].start,
                        "stop": spans[idx].stop,
                        "len": d.capabilities.pixel_count,
                        "grp": 1,
                        "spc": 0,
                        "of": 0,
                        "on": bool(d.on),
                        "frz": False,
                        "bri": max(1, min(255, round(d.brightness * 255 / 100))),
                        **({"cct": cct_val} if bounds else {}),
                        "col": [list(d.rgb), [0, 0, 0], [0, 0, 0]],
                        "fx": fx_idx,
                        "sx": max(0, min(255, round(d.speed * 255 / 100))),
                        "ix": 128,
                        "pal": pal_idx,
                        "c1": 128,
                        "c2": 128,
                        "c3": 16,
                        "sel": idx == 0,
                        "rev": bool(d.reverse),
                        "mi": False,
                        "o1": False,
                        "o2": False,
                        "o3": False,
                        "si": 0,
                        "m12": 0,
                        "n": d.name,
                    }
                )

        any_on = any(d.on for d in devs) if devs else False
        lit = [d for d in devs if d.on]
        bri_src = lit if lit else devs
        avg_pct = sum(d.brightness for d in bri_src) / len(bri_src) if bri_src else 100.0
        bri = max(1, min(255, round(avg_pct * 255 / 100)))
        lor = 0 if (not devs or any(d.ddp_enabled for d in devs)) else 2
        return {
            "on": any_on,
            "bri": bri,
            "transition": 0,
            "ps": -1,
            "pl": -1,
            "nl": {"on": False, "dur": 60, "mode": 1, "tbri": 0, "rem": -1},
            "udpn": {"send": False, "recv": True, "sgrp": 1, "rgrp": 1},
            "lor": lor,
            "mainseg": 0,
            "seg": segs,
        }

    def build_cfg(self) -> dict[str, Any]:
        return self._cfg(self._legacy_view())

    def _cfg(self, view: _View) -> dict[str, Any]:
        devs = view.devices
        primary = devs[0] if devs else None
        caps = DeviceCapabilities.combined([d.capabilities for d in devs])
        return {
            "rev": [1, 0],
            "vid": 2406180,
            "id": {
                "mdns": "govee-h6870",
                "name": primary.name if primary else "Govee H6870 Tree",
                "inv": "Light",
            },
            "hw": {
                "led": {
                    "total": caps.pixel_count if caps else LED_COUNT,
                    "maxpwr": 0,
                    "cct": caps is None or caps.kelvin_range is not None,
                    "fps": primary.stream_fps if primary else 30,
                }
            },
            "if": {
                "live": {
                    "en": True,
                    "mso": False,
                    "port": self.ddp_port,
                    "mc": False,
                    "dmx": {"uni": 0, "seqskip": False, "e131prio": 0, "addr": 1, "mode": 4},
                    "timeout": 25,
                    "maxbri": False,
                    "no-gc": False,
                    "offset": 0,
                }
            },
            "um": {
                "AudioReactive": {
                    "enabled": True,
                    "sync": {
                        "port": self.audiosync_port,
                        "mode": 2,
                    },
                }
            },
        }

    def build_si(self) -> dict[str, Any]:
        return self._si(self._legacy_view())

    def _si(self, view: _View) -> dict[str, Any]:
        return {"state": self._state(view), "info": self._info(view)}

    def build_full(self) -> dict[str, Any]:
        return self._full(self._legacy_view())

    def _full(self, view: _View) -> dict[str, Any]:
        return {**self._si(view), "effects": view.effects, "palettes": self.build_palettes()}

    # ---------- WLED State Mutation ----------

    def _commands(self, body: dict[str, Any], view: _View) -> list[tuple[int, dict[str, Any]]]:
        """Translate the whole payload before sending any commands to its captured segments."""
        if not isinstance(body, dict):
            raise ValueError("Expected a WLED state object")
        devs, effects = view.devices, view.effects
        if not devs:
            return []
        palettes = self.build_palettes()

        # Global fields applied across all managed strands
        global_cmd: dict[str, Any] = {}
        if "on" in body:
            global_cmd["on"] = bool(body["on"])
        if "bri" in body:
            global_cmd["brightness"] = max(1, min(100, round(int(body["bri"]) * 100 / 255)))
        if "lor" in body:
            # The legacy flag toggles the WLED policy without disabling Sendspin.
            global_cmd["ddp_enabled"] = int(body["lor"]) == 0

        segs = body.get("seg")
        if isinstance(segs, dict):
            segs = [segs]

        touched: set[int] = set()
        pending: list[tuple[int, dict[str, Any]]] = []
        if isinstance(segs, list):
            for s in segs:
                if not isinstance(s, dict):
                    continue
                seg_id = int(s.get("id", 0))
                if not (0 <= seg_id < len(devs)):
                    continue
                target = devs[seg_id]
                touched.add(seg_id)
                cmd = dict(global_cmd)
                if "on" in s:
                    cmd["on"] = bool(s["on"])
                if "bri" in s:
                    cmd["brightness"] = max(1, min(100, round(int(s["bri"]) * 100 / 255)))
                if "sx" in s:
                    cmd["speed"] = max(0, min(100, round(int(s["sx"]) * 100 / 255)))
                if "pal" in s:
                    pi = int(s["pal"])
                    if 0 <= pi < len(palettes):
                        cmd["palette"] = palettes[pi]
                if "fx" in s:
                    fi = int(s["fx"])
                    if fi == 0:
                        cmd["stop_effect"] = True
                    elif 0 < fi < len(effects):
                        cmd["effect"] = effects[fi]
                if "col" in s and isinstance(s["col"], list) and s["col"]:
                    c0 = s["col"][0]
                    if isinstance(c0, list) and len(c0) >= 3 and "effect" not in cmd:
                        cmd["rgb"] = [int(c0[0]) & 0xFF, int(c0[1]) & 0xFF, int(c0[2]) & 0xFF]
                elif "cct" in s and "effect" not in cmd and "rgb" not in cmd:
                    bounds = target.capabilities.kelvin_range
                    if bounds is None:
                        raise ValueError(f"Segment {seg_id} does not support white temperature")
                    lo, hi = bounds
                    cct = max(0, min(255, int(s["cct"])))
                    cmd["kelvin"] = lo + round(cct * (hi - lo) / 255)
                if cmd:
                    pending.append((seg_id, cmd))
        if global_cmd:
            pending.extend((i, dict(global_cmd)) for i in range(len(devs)) if i not in touched)
        return pending

    def apply_wled_state(self, body: dict[str, Any]) -> dict[str, Any]:
        """Synchronous compatibility entry point for standalone manager hosts."""
        devices = self.manager.ordered_devices()
        view = _View(devices, self.build_effects(devices))
        for index, command in self._commands(body, view):
            devices[index].apply_command(command)
        if devices and body.get("v"):
            return self.build_state()
        return {"success": True}

    async def _apply(self, body: dict[str, Any]) -> dict[str, Any]:
        if self._runtime is None:
            return await drain(asyncio.to_thread(self.apply_wled_state, body))

        snapshot = await self._runtime.control_snapshot()
        pending = self._commands(body, _View.from_snapshot(snapshot))
        for index, command in pending:
            # Never resolve the index or device ID against a newer inventory.
            await snapshot.devices[index].target.command(command)
        if snapshot.devices and body.get("v"):
            return self._state(await self._view())
        return {"success": True}

    # ---------- HTTP Route Registration ----------

    def attach_routes(self, app: web.Application, include_root: bool = False) -> None:
        from aiohttp import web

        def read(build: Callable[[_View], Any], *, lookup_ip: bool = False):
            async def handle(_req: web.Request) -> web.Response:
                try:
                    view = await self._view()
                except EngineNotRunningError as exc:
                    return web.json_response({"error": str(exc)}, status=503)
                # Only info responses perform a blocking LAN address lookup.
                result = await asyncio.to_thread(build, view) if lookup_ip else build(view)
                return web.json_response(result)

            return handle

        async def handle_json_post(req: web.Request) -> web.Response:
            try:
                res = await self._apply(await req.json())
            except EngineNotRunningError as exc:
                return web.json_response({"error": str(exc)}, status=503)
            except KeyError:
                return web.json_response({"error": "WLED segment is no longer registered"}, status=404)
            except OSError as exc:
                return web.json_response({"error": str(exc)}, status=502)
            except (ValueError, TypeError, OverflowError) as exc:
                return web.json_response({"error": str(exc)}, status=400)
            return web.json_response(res)

        handle_full = read(self._full, lookup_ip=True)
        handle_si = read(self._si, lookup_ip=True)
        handle_eff = read(lambda view: view.effects)

        async def handle_pal(_req: web.Request) -> web.Response:
            return web.json_response(self.build_palettes())

        async def handle_presets(_req: web.Request) -> web.Response:
            return web.json_response({"0": {}})

        routes: list[web.RouteDef] = [
            web.get("/json", handle_full),
            web.post("/json", handle_json_post),
            web.get("/json/info", read(self._info, lookup_ip=True)),
            web.get("/json/state", read(self._state)),
            web.post("/json/state", handle_json_post),
            web.get("/json/si", handle_si),
            web.get("/json/eff", handle_eff),
            web.get("/json/effects", handle_eff),
            web.get("/json/pal", handle_pal),
            web.get("/json/palettes", handle_pal),
            web.get("/json/fxdata", read(lambda view: [""] * len(view.effects))),
            web.get("/json/cfg", read(self._cfg)),
            web.get("/presets.json", handle_presets),
        ]
        if include_root:
            routes.append(web.get("/", handle_si))
        app.add_routes(routes)

    # ---------- WLED AudioSync V2 UDP Receiver ----------

    def _on_audiosync_packet(self, pkt: dict[str, Any]) -> None:
        now = time.monotonic()
        was_active = self._audiosync_active
        self._audiosync_last_rx = now
        self._audiosync_active = True
        fft = pkt["fft"]
        loud = min(1.0, max(0.0, pkt["sample_smth"] / 255.0))
        self._audio.loudness = loud
        self._audio.spectrum = fft
        self._audio.bass = sum(fft[0:4]) / 4.0
        self._audio.mids = sum(fft[4:10]) / 6.0
        self._audio.highs = sum(fft[10:16]) / 6.0
        peak = 1.0 if pkt["sample_peak"] > 0 else 0.0
        self._audio.peak_flash = max(peak, self._audio.peak_flash * 0.78)
        self._audio.downbeat_flash = max(1.0 if pkt["sample_peak"] >= 2 else 0.0, self._audio.downbeat_flash * 0.80)
        self._audio.playing = True
        if not was_active:
            self.manager.broadcast("wled_status", {"wled": self.status_dict()})

    async def _audiosync_render_loop(self) -> None:
        period = 1.0 / 35.0
        while not self._stop:
            t0 = time.monotonic()
            if self._audiosync_active:
                if (t0 - self._audiosync_last_rx) > 2.5:
                    self._audiosync_active = False
                    self._audio.playing = False
                    self.manager.broadcast("wled_status", {"wled": self.status_dict()})
                    try:
                        await self.audio_input.release()
                    except EngineNotRunningError:
                        return
                    except OSError as exc:
                        _LOGGER.warning("Could not restore lights after WLED AudioSync: %s", exc)
                else:
                    try:
                        await self.audio_input.push(self._audio)
                    except EngineNotRunningError:
                        return
            sleep_s = period - (time.monotonic() - t0)
            await asyncio.sleep(max(0.005, sleep_s))

    # ---------- Lifecycle ----------

    async def start(self) -> None:
        if not self.enabled:
            return
        await drain(asyncio.to_thread(self._controller_mac))
        self._stop = False

        # 1. Optional dedicated HTTP port (default 80) for strict WLED clients
        if self.http_port > 0 and self.http_port != self.fallback_port:
            try:
                from aiohttp import web

                wled_app = web.Application()
                self.attach_routes(wled_app, include_root=True)
                self._runner = runner = web.AppRunner(wled_app)
                await runner.setup()
                site = web.TCPSite(runner, "0.0.0.0", self.http_port)
                await site.start()
                self._bound_port = self.http_port
                _LOGGER.info("WLED virtual controller HTTP API listening on http://0.0.0.0:%d/json", self.http_port)
            except ImportError:
                _LOGGER.warning("Install the server extra for dedicated WLED HTTP support")
            except OSError as exc:
                if self._runner is not None:
                    await self._runner.cleanup()
                    self._runner = None
                _LOGGER.warning(
                    "Could not bind dedicated WLED port %d (%s); WLED /json API still served on port %d",
                    self.http_port,
                    exc,
                    self.fallback_port,
                )

        # 2. Optional WLED AudioSync V2 UDP listener (multicast 239.0.0.1:11988 + unicast)
        if self.audiosync_port > 0:
            sock = None
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except (AttributeError, OSError):
                    pass
                sock.bind(("0.0.0.0", self.audiosync_port))
                try:
                    mreq = struct.pack("4s4s", socket.inet_aton(WLED_AUDIOSYNC_MCAST), socket.inet_aton("0.0.0.0"))
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
                except OSError:
                    pass
                loop = asyncio.get_running_loop()
                transport, _ = await loop.create_datagram_endpoint(
                    lambda: _AudioSyncProtocol(self._on_audiosync_packet),
                    sock=sock,
                )
                self._udp_transport = transport
                sock = None  # The transport now owns the socket.
                self._render_task = asyncio.create_task(self._audiosync_render_loop(), name="wled-audiosync-render")
                _LOGGER.info("WLED AudioSync V2 listening on udp://0.0.0.0:%d (multicast %s)", self.audiosync_port, WLED_AUDIOSYNC_MCAST)
            except OSError as exc:
                _LOGGER.warning("Could not bind WLED AudioSync UDP port %d: %s", self.audiosync_port, exc)
            finally:
                if sock is not None:
                    sock.close()

        # 3. Optional mDNS `_wled._tcp.local.` advertisement
        if self.mdns_enabled:
            await self._start_mdns()

    async def _start_mdns(self) -> None:
        try:
            from zeroconf import ServiceInfo
            from zeroconf.asyncio import AsyncZeroconf
        except ImportError:
            _LOGGER.debug("zeroconf not installed; skipping _wled._tcp mDNS advertisement")
            return
        try:
            local_ip = await asyncio.to_thread(primary_lan_ip)
            if not local_ip:
                return
            devices = (await self._view()).devices
            primary = devices[0] if devices else None
            mac = self._controller_mac()
            name = primary.name if primary else "Govee H6870 Tree"
            svc_name = f"wled-{mac[-6:]}._wled._tcp.local."
            info = ServiceInfo(
                type_="_wled._tcp.local.",
                name=svc_name,
                addresses=[socket.inet_aton(local_ip)],
                port=self.active_port,
                properties={"mac": mac, "name": name},
                server=f"govee-h6870-{mac[-6:]}.local.",
            )
            azc = AsyncZeroconf()
            try:
                await azc.async_register_service(info)
            except BaseException:
                with suppress(Exception):
                    await drain(azc.async_close())
                raise
            self._azc, self._svc_info = azc, info
            self._mdns_active = True
            _LOGGER.info("Advertised WLED mDNS service %s at %s:%d", svc_name, local_ip, self.active_port)
        except Exception as exc:
            _LOGGER.warning("WLED mDNS advertisement failed: %s", exc)

    async def stop(self) -> None:
        self._stop = True
        await drain(self._shutdown())

    async def _shutdown(self) -> None:
        if self._udp_transport:
            self._udp_transport.close()
            self._udp_transport = None
        self._audiosync_active = False
        try:
            if self._render_task:
                try:
                    await self._render_task
                finally:
                    self._render_task = None
                    with suppress(EngineNotRunningError):
                        await self.audio_input.release()
        finally:
            if self._azc:
                if self._svc_info:
                    with suppress(Exception):
                        await self._azc.async_unregister_service(self._svc_info)
                with suppress(Exception):
                    await self._azc.async_close()
            self._azc = None
            self._svc_info = None
            self._mdns_active = False
            if self._runner:
                with suppress(Exception):
                    await self._runner.cleanup()
                self._runner = None
            self._bound_port = 0
