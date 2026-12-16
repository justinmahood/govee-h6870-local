"""Live audio and RGB inputs. Protocols and sample timing belong to the caller."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import re
import threading
import time
from typing import TYPE_CHECKING, Any

from .._async import drain
from ..rendering import Frame, RGB
from ..rendering.audio_features import AudioState, SPECTRUM_BINS

if TYPE_CHECKING:
    from .device_manager import DeviceManager, ManagedDevice

AudioSource = str


@dataclass(frozen=True, slots=True)
class AudioProvider:
    id: str
    label: str
    automatic: bool = False


class AudioProviders:
    """Runtime-local provider metadata. Only built-in bridges also drive Live Sync."""

    def __init__(self) -> None:
        self._items: dict[str, AudioProvider] = {}
        self.register("sendspin", "Sendspin", automatic=True)
        self.register("wled_audiosync", "WLED AudioSync", automatic=True)

    def register(self, key: str, label: str, *, automatic: bool = False) -> None:
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", key):
            raise ValueError("Expected a stable audio provider ID")
        if not isinstance(label, str) or not label.strip() or len(label) > 100:
            raise ValueError("Expected an audio provider label")
        if key in self._items:
            raise ValueError("Audio provider already registered")
        self._items[key] = AudioProvider(key, label.strip(), automatic)

    def resolve(self, key: str) -> AudioProvider:
        if not isinstance(key, str) or key not in self._items:
            raise ValueError("Unknown audio provider")
        return self._items[key]

    def binding(self, inputs: dict | None) -> str | None:
        if inputs is None or inputs == {}:
            return None
        if not isinstance(inputs, dict) or inputs.keys() != {"audio"}:
            raise ValueError("Expected an audio input binding")
        return self.resolve(inputs["audio"]).id

    def describe(self, opened: dict) -> list[dict]:
        return [{"id": p.id, "label": p.label, "signal": "audio", "available": p.id in opened}
                for p in self._items.values()]


def _rgb(color: Any) -> RGB:
    if not isinstance(color, (list, tuple)) or len(color) != 3 or any(
        type(c) is not int or not 0 <= c <= 255 for c in color
    ):
        raise ValueError("Expected three RGB channels between 0 and 255")
    return color[0], color[1], color[2]


def _sample(audio: AudioState) -> AudioState:
    if not isinstance(audio, AudioState):
        raise ValueError("Expected an AudioState")
    if not isinstance(audio.spectrum, (list, tuple)) or len(audio.spectrum) != SPECTRUM_BINS:
        raise ValueError(f"Expected {SPECTRUM_BINS} spectrum bins")
    if not isinstance(audio.album_colors, (tuple, list)):
        raise ValueError("Expected a sequence of album colors")
    if not isinstance(audio.playing, bool) or not isinstance(audio.title, str) or not isinstance(audio.artist, str):
        raise ValueError("Expected boolean playing and text title and artist")
    sample = AudioState(
        loudness=audio.loudness, bass=audio.bass, mids=audio.mids, highs=audio.highs,
        peak_flash=audio.peak_flash, downbeat_flash=audio.downbeat_flash,
        spectrum=list(audio.spectrum), album_colors=[_rgb(c) for c in audio.album_colors],
        playing=audio.playing, title=audio.title, artist=audio.artist,
    )
    levels = (sample.loudness, sample.bass, sample.mids, sample.highs,
              sample.peak_flash, sample.downbeat_flash, *sample.spectrum)
    if any(type(v) not in (int, float) or not 0 <= v <= 1 for v in levels):
        raise ValueError("Expected normalized audio levels between 0 and 1")
    return sample


class AudioInput:
    """One producer on a music channel. Open with EngineRuntime.audio_input()."""

    def __init__(self, manager: DeviceManager, source: AudioProvider | str, check: Callable[[], None] | None = None) -> None:
        provider = source if isinstance(source, AudioProvider) else AudioProviders().resolve(source)
        self._manager = manager
        self._source = provider.id
        self._automatic = provider.automatic
        self._check = check
        self._lock = asyncio.Lock()
        self._closed = False
        self._active = False

    def _require_open(self) -> None:
        if self._check is not None:
            self._check()
        if self._closed:
            raise RuntimeError("Audio input has closed")

    async def push(self, audio: AudioState) -> None:
        """Route one detached sample through display and device arbitration."""
        self._require_open()
        sample = _sample(audio)
        async with self._lock:
            self._require_open()
            self._active = True
            route = self._manager.push_music_audio if self._automatic else self._manager.route_audio
            if route:
                await drain(asyncio.to_thread(route, sample, self._source, time.monotonic()))

    async def release(self) -> None:
        """End the current stream. This producer can start another with push()."""
        self._require_open()
        async with self._lock:
            self._require_open()
            await self._release()

    async def _release(self) -> None:
        if self._active:
            self._active = False
            release = self._manager.release_source if self._automatic else self._manager.pause_audio
            if release:
                await drain(asyncio.to_thread(release, self._source))

    def _begin_close(self) -> None:
        # Reject ready tasks before drain() schedules the cleanup coroutine.
        self._closed = True

    async def _close(self) -> None:
        self._begin_close()
        async with self._lock:
            await self._release()


@dataclass(frozen=True, slots=True)
class PixelTarget:
    """Stable registration within one pixel input, independent of its index."""

    _input: PixelInput = field(repr=False)
    _device: ManagedDevice = field(repr=False)

    def __repr__(self) -> str:
        return f"PixelTarget(id={self.id!r}, pixel_count={self.pixel_count})"

    @property
    def id(self) -> str:
        return self._device.id

    @property
    def pixel_count(self) -> int:
        return self._device.capabilities.pixel_count


class PixelInput:
    """A single producer using the DDP priority and lease. Open with EngineRuntime.pixel_input()."""

    def __init__(self, manager: DeviceManager, check: Callable[[], None] | None = None) -> None:
        self._manager = manager
        self._check = check
        self._closed = False
        self._active = False
        # An async producer and the UDP receiver can use the same API. Only
        # workers acquire the thread lock, including when draining on exit.
        self._lock = threading.Lock()
        self._operations = asyncio.Lock()

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("Pixel input has closed")

    def targets(self) -> tuple[PixelTarget, ...]:
        """Read the current inventory in order, on the engine loop or a receiver thread."""
        self._require_open()
        return tuple(PixelTarget(self, d) for d in self._manager.ordered_devices())

    def _copy(self, target: PixelTarget, frame: Frame) -> list[RGB]:
        self._require_open()
        if not isinstance(target, PixelTarget) or target._input is not self:
            raise ValueError("Expected a target from this pixel input")
        if not isinstance(frame, Sequence) or len(frame) != target.pixel_count:
            raise ValueError(f"Expected {target.pixel_count} logical pixels")
        return [_rgb(color) for color in frame]

    def _write(self, target: PixelTarget, frame: Frame) -> None:
        # Removal holds the strand lock through deregistration and close.
        # Keep the identity check and delivery together under that same lock.
        with self._lock, target._device._state_lock:
            self._require_open()
            if target._device._closed or self._manager.devices.get(target.id) is not target._device:
                raise KeyError(target.id)
            self._active = True
            target._device.push_external_ddp_frame(frame)

    async def push(self, target: PixelTarget, frame: Frame) -> None:
        """Submit one complete logical RGB frame without blocking the engine loop."""
        if self._check:
            self._check()
        pixels = self._copy(target, frame)
        async with self._operations:
            self._require_open()
            await drain(asyncio.to_thread(self._write, target, pixels))

    @staticmethod
    def _require_worker(method: str) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        raise RuntimeError(f"Use await {method}() on the event loop")

    def push_from_thread(self, target: PixelTarget, frame: Frame) -> None:
        """Synchronous delivery for receiver threads. Use push() on the event loop."""
        self._require_worker("push")
        self._write(target, self._copy(target, frame))

    async def release(self) -> None:
        """Release DDP leases while keeping the channel reserved."""
        if self._check:
            self._check()
        async with self._operations:
            self._require_open()
            await drain(asyncio.to_thread(self.release_from_thread))

    def release_from_thread(self) -> None:
        """Drain receiver writes and release leases. Safe to repeat during shutdown."""
        self._require_worker("release")
        with self._lock:
            if self._active:
                self._active = False
                self._manager.release_source("ddp")

    def _begin_close(self) -> None:
        self._closed = True

    async def _close(self) -> None:
        self._begin_close()
        async with self._operations:
            await drain(asyncio.to_thread(self.release_from_thread))
