"""Live audio producers. Network protocols and sample timing belong to the caller."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import time
from typing import TYPE_CHECKING, Any, Literal

from .._async import drain
from ..rendering import RGB
from ..rendering.audio_features import AudioState, SPECTRUM_BINS

if TYPE_CHECKING:
    from .device_manager import DeviceManager

AudioSource = Literal["sendspin", "wled_audiosync"]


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

    def __init__(self, manager: DeviceManager, source: AudioSource, check: Callable[[], None] | None = None) -> None:
        if source not in ("sendspin", "wled_audiosync"):
            raise ValueError("Expected sendspin or wled_audiosync")
        self._manager = manager
        self._source = source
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
        """Route one detached sample through group and device arbitration."""
        self._require_open()
        sample = _sample(audio)
        async with self._lock:
            self._require_open()
            self._active = True
            await drain(asyncio.to_thread(self._manager.push_music_audio, sample, self._source, time.monotonic()))

    async def release(self) -> None:
        """End the current stream. This producer can start another with push()."""
        self._require_open()
        async with self._lock:
            self._require_open()
            await self._release()

    async def _release(self) -> None:
        if self._active:
            self._active = False
            await drain(asyncio.to_thread(self._manager.release_source, self._source))

    def _begin_close(self) -> None:
        # Reject ready tasks before drain() schedules the cleanup coroutine.
        self._closed = True

    async def _close(self) -> None:
        self._begin_close()
        async with self._lock:
            await self._release()
