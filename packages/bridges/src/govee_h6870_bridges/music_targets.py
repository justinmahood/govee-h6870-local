"""Maintain one Sendspin visualizer per exposed logical destination."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from hashlib import sha256
import json
import logging
from typing import Any

from ._bindings import EngineNotRunningError, EngineRuntime, atomic_write_json, drain
from .identity import BridgeIdentity
from .sendspin import SendspinVisualizerBridge

_LOGGER = logging.getLogger(__name__)


@dataclass
class _Listener:
    binding: tuple[str, str]
    bridge: SendspinVisualizerBridge
    channel: Any
    lifetime: AsyncExitStack


def _settings(row: dict, values: dict, effects: list[str]) -> dict:
    if not isinstance(values, dict) or values.keys() - {"enabled", "effect", "speed_mps", "origin_id", "style"}:
        raise ValueError("Unknown Music Assistant setting")
    enabled = values.get("enabled", row["default_enabled"])
    effect = values.get("effect", "Bass Pulse")
    if type(enabled) is not bool or effect not in effects:
        raise ValueError("Choose a music effect and a boolean enabled setting")
    speed = values.get("speed_mps")
    origin = values.get("origin_id")
    if speed is not None and (type(speed) not in (int, float) or not 0 < speed <= 100):
        raise ValueError("Pulse speed must be positive and at most 100 m/s")
    if origin is not None and origin not in row["display_ids"]:
        raise ValueError("Choose a pulse origin in this destination")
    if effect != "Bass Pulse" and (speed is not None or origin is not None):
        raise ValueError("Only Bass Pulse has a speed and origin")
    style = EngineRuntime.normalize_effect_style(values.get("style"))
    return dict(enabled=enabled, effect=effect, speed_mps=speed, origin_id=origin, style=style)


class SendspinTargets:
    """Pairing records stay separate from preferences, names and the original engine client."""

    def __init__(self, runtime: EngineRuntime, primary: SendspinVisualizerBridge,
                 identity: BridgeIdentity | None) -> None:
        self._runtime = runtime
        self._primary = primary
        self._identity = identity
        self._root = primary.data_dir / "sendspin_targets"
        self._file = self._root / "settings.json"
        self._lock = asyncio.Lock()
        self._listeners: dict[str, _Listener] = {}
        self._watcher: asyncio.Task | None = None
        self._closed = False
        self._imported = False

    def _read(self) -> dict:
        try:
            values = json.loads(self._file.read_bytes())
        except FileNotFoundError:
            return {}
        except (ValueError, RecursionError) as exc:
            raise OSError("Unreadable Sendspin settings") from exc
        if not isinstance(values, dict) or not all(isinstance(v, dict) for v in values.values()):
            raise OSError("Invalid Sendspin settings")
        return values

    def _import_destinations(self, rows: dict, assembly_ids: Iterable[str] = ()) -> dict:
        """Move each old pairing directory once, before opening any listeners."""
        prefs = self._read()

        def canonical(key: str) -> str:
            return "assembly:" + key.removeprefix("group:") if key.startswith("group:") else key

        imported = {}
        for key, values in prefs.items():
            if isinstance(values.get("origin_id"), str):
                values = {**values, "origin_id": canonical(values["origin_id"])}
            if canonical(key) in imported:
                raise OSError("Conflicting Sendspin display settings")
            imported[canonical(key)] = values

        candidates = {
            key for key in (*rows, *imported, *assembly_ids)
            if isinstance(key, str) and key.startswith("assembly:")
        }
        for key in sorted(candidates):
            old = "group:" + key.removeprefix("assembly:")
            source = self._root / sha256(old.encode()).hexdigest()
            target = self._root / sha256(key.encode()).hexdigest()
            if source.is_dir() and not target.exists():
                source.rename(target)

        if imported != prefs:
            atomic_write_json(self._file, imported)
        return imported

    @property
    def enabled(self) -> bool:
        return bool(self._primary.enabled and self._primary.url)

    async def start(self) -> None:
        if self.enabled:
            self._watcher = asyncio.create_task(self._watch(), name="sendspin-targets")

    async def _watch(self) -> None:
        while True:
            try:
                await self.catalog()
            except EngineNotRunningError:
                return
            except (ValueError, OSError, KeyError, RuntimeError):
                _LOGGER.exception("Cannot refresh Sendspin destinations")
            await asyncio.sleep(3)

    async def stop(self) -> None:
        self._closed = True
        if self._watcher:
            self._watcher.cancel()
            with suppress(asyncio.CancelledError):
                await self._watcher
        async with self._lock:
            async with AsyncExitStack() as cleanup:
                for listener in self._listeners.values():
                    cleanup.push_async_callback(listener.lifetime.aclose)
                self._listeners.clear()

    async def _open(self, row: dict, binding: tuple[str, str]) -> _Listener:
        key = row["id"]
        # Never use user-supplied names or device IDs as path components.
        folder = self._root / sha256(key.encode()).hexdigest()
        bridge = SendspinVisualizerBridge(
            self._runtime, self._primary.url, row["client_name"], folder,
            latency_ms=self._primary.latency_ms, identity=self._identity, target_id=key,
        )
        async with AsyncExitStack() as stack:
            channel = await stack.enter_async_context(self._runtime.target_audio_input(
                key, effect=row["effect"], origin_id=row["origin_id"], speed_mps=row["speed_mps"], style=row["style"]))
            if channel.signature != row["signature"]:
                raise ValueError("Destination changed during startup")
            bridge.audio_input = channel
            stack.push_async_callback(bridge.stop)
            bridge.start()
            return _Listener(binding, bridge, channel, stack.pop_all())

    async def catalog(self, change: dict | None = None) -> dict:
        async with self._lock:
            if self._closed:
                raise EngineNotRunningError("Sendspin destinations closed")
            return await drain(self._refresh(change))

    async def _refresh(self, change: dict | None) -> dict:
        data = await self._runtime.music_catalog()
        rows = {r["id"]: r for r in data["targets"]}
        if self._imported:
            prefs = await asyncio.to_thread(self._read)
        else:
            loaded_assemblies = [key for key in self._runtime.live_displays if key.startswith("assembly:")]
            prefs = await asyncio.to_thread(self._import_destinations, rows, loaded_assemblies)
            self._imported = True
        fingerprint = sha256(json.dumps([data["revision"], prefs], sort_keys=True).encode()).hexdigest()
        if change is not None:
            if change.get("revision") != fingerprint:
                raise ValueError("Destinations changed. Reload before saving.")
            key = change.get("id")
            if not isinstance(key, str) or key not in rows:
                raise KeyError("Unknown destination")
            values = {k: v for k, v in change.items() if k not in ("id", "revision")}
            # Clients predating the style editor still update visibility and pulse settings.
            if "style" not in values and key in prefs and isinstance(prefs[key], dict):
                saved_style = prefs[key].get("style")
                if saved_style is not None:
                    try:
                        values["style"] = self._runtime.normalize_effect_style(saved_style)
                    except ValueError:
                        pass
            prefs[key] = _settings(rows[key], values, data["effects"])
            await asyncio.to_thread(atomic_write_json, self._file, prefs)
            fingerprint = sha256(json.dumps([data["revision"], prefs], sort_keys=True).encode()).hexdigest()
        data.update(enabled=self.enabled, revision=fingerprint, legacy_name=self._primary.client_name)
        bindings = {}
        for key, row in rows.items():
            try:
                row.update(_settings(row, prefs.get(key, {}), data["effects"]))
            except ValueError as exc:
                row.update(_settings(row, {"enabled": False}, data["effects"]))
                row["settings_error"] = str(exc)
            # Sendspin names are bounded by UTF-8 byte length, identities are independent.
            row["client_name"] = row["name"].encode()[:64].decode(errors="ignore").strip()
            if self.enabled and row["enabled"] and not row["issue"]:
                bindings[key] = (row["signature"], row["client_name"])
        for key, listener in list(self._listeners.items()):
            if bindings.get(key) != listener.binding:
                del self._listeners[key]
                await listener.lifetime.aclose()
        for key, binding in bindings.items():
            row = rows[key]
            if key not in self._listeners:
                try:
                    self._listeners[key] = await self._open(row, binding)
                except EngineNotRunningError:
                    raise
                except (ValueError, KeyError, OSError, RuntimeError):
                    row["issue"] = "Could not open this destination"
                    continue
            listener = self._listeners[key]
            # A reconnect can detach the display from its speaker group.
            channel = listener.channel
            if (channel.effect, channel.speed, channel.origin, channel.style) != (
                row["effect"], row["speed_mps"], row["origin_id"], row["style"]
            ):
                await channel.set_effect(row["effect"], speed_mps=row["speed_mps"],
                                         origin_id=row["origin_id"], style=row["style"])
            bridge = listener.bridge
            bridge.set_latency_ms(self._primary.latency_ms)
            if (channel.failure and channel.failure.startswith("Enable Sendspin")
                    and all(d["sync_source"] in ("sendspin", "sendspin_targets") for d in row["devices"])):
                channel.failure = None
            row.update(connected=bridge.connected, paired=bridge.paired,
                       pairing_available=bool(bridge.pairing_token and not bridge.paired),
                       streaming=bridge.streaming, title=bridge.audio.title if bridge.streaming else "",
                       playback=channel.status())
        return data

    async def pairing(self, key: str) -> dict:
        async with self._lock:
            if not isinstance(key, str) or key not in self._listeners:
                raise KeyError("Destination is not exposed")
            bridge = self._listeners[key].bridge
            if bridge.paired or not bridge.pairing_token:
                raise ValueError("Pairing token unavailable")
            return {"pairing_token": bridge.pairing_token}
