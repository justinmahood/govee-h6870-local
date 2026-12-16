"""Route independently timed music sources to logical displays or saved spaces."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import time
from typing import Any
from uuid import uuid4

from .._async import drain
from ..rendering.audio_features import AudioState
from .animations import EffectStyle
from .arbiter import FrameSource
from .inputs import _sample
from .playback import SpacePlayback
from .spaces import DisplaySelection, SpaceStore


class MusicTargets:
    """Serialize changes to shared output ownership, never ordinary audio ticks."""

    def __init__(self, spaces: SpaceStore) -> None:
        self.spaces = spaces
        self.inputs: dict[str, TargetAudioInput] = {}
        self.lock = asyncio.Lock()

    async def claim(self, channel: TargetAudioInput) -> None:
        async with self.lock:
            if channel.closed or channel.failure or channel.claimed:
                return
            peers = [p for p in self.inputs.values() if p.active() and p.outputs & channel.outputs]
            # A whole space interrupts its individual displays. Equal priority
            # follows the first listener until release. Never split a selection.
            if peers and (not channel.space or any(p.space for p in peers)):
                channel.blocked = True
                return
            channel.blocked = False
            for peer in peers:
                peer.blocked = True
                await peer.stop()
            try:
                await asyncio.to_thread(channel.start)
                channel.claimed = True
            except (ValueError, OSError, KeyError) as exc:
                channel.failure = str(exc) if not isinstance(exc, OSError) else "Could not read music layout"
                for peer in peers:
                    peer.blocked = False

    async def release(self, channel: TargetAudioInput) -> None:
        async with self.lock:
            await channel.stop()
            channel.blocked = False
            channel.failure = None
            # A suspended source only restarts on its own next live sample.
            for peer in self.inputs.values():
                if peer.outputs & channel.outputs:
                    peer.blocked = False

    async def close(self) -> None:
        for channel in list(self.inputs.values()):
            await channel.close()


class TargetAudioInput:
    """One stream with its own renderer and a fresh binding on each acquisition."""

    def __init__(self, router: MusicTargets, row: dict, effect: str, speed_mps: float | None,
                 origin_id: str | None, style: dict, check: Callable[[], None] | None = None) -> None:
        self.router = router
        self.key = row["id"]
        self.space = row["kind"] == "space"
        self.signature = row["signature"]
        self.outputs = {d["id"] for d in row["devices"]}
        self.effect = effect
        self.speed = speed_mps
        self.origin = origin_id
        self.style = style
        self._check = check
        self.player = SpacePlayback(router.spaces, target_id=self.key)
        self.claimed = self.blocked = self.closed = False
        self.failure: str | None = None

    def _require_open(self) -> None:
        if self._check is not None:
            self._check()
        if self.closed:
            raise RuntimeError("Audio input has closed")

    def active(self) -> bool:
        return self.claimed and self.player.active()

    def start(self) -> None:
        catalog = self.router.spaces.music_catalog()
        current = next((r for r in catalog["targets"] if r["id"] == self.key), None)
        if not current or current["signature"] != self.signature:
            raise ValueError("Display or space changed")
        selection = self.key.removeprefix("space:") if self.space else DisplaySelection(self.key)
        revision = catalog["revision" if self.space else "display_revision"]
        source = FrameSource("sendspin", "target:" + uuid4().hex, controller="destination", target_id=self.key)
        self.player.start(source, selection, revision, self.effect, self.speed, False,
                          self.origin, self.style, provider="sendspin")

    def status(self) -> dict[str, Any]:
        if self.failure:
            return {"state": "failed", "error": self.failure}
        if self.blocked:
            return {"state": "blocked"}
        return self.player.status() if self.claimed else {"state": "idle"}

    def reset_track(self) -> bool:
        """Clear audio history and report whether the writers can stay open."""
        return self.claimed and self.player.reset_track("sendspin")

    async def set_effect(self, effect: str, *, speed_mps: float | None, origin_id: str | None,
                         style: dict | None = None) -> None:
        """Apply a validated preference without reacquiring any physical output."""
        self._require_open()
        settings = self.style if style is None else EffectStyle.parse(style).as_dict()
        async with self.router.lock:
            self._require_open()
            if self.claimed:
                await asyncio.to_thread(self.player.set_music_effect, "sendspin", effect, speed_mps, origin_id, settings)
            self.style = settings
            self.effect, self.speed, self.origin = effect, speed_mps, origin_id

    async def push(self, audio: AudioState) -> None:
        self._require_open()
        sample = _sample(audio)
        if not sample.playing:
            await self.release()
            return
        if self.failure or self.blocked:
            return
        if not self.claimed:
            await drain(self.router.claim(self))
        if self.claimed and not self.closed:
            # feed() only posts a sample and wakes writers. No hardware I/O.
            self.player.route_audio(sample, "sendspin", time.monotonic())

    async def stop(self) -> None:
        if self.claimed:
            self.claimed = False
            await asyncio.to_thread(self.player.close)

    async def release(self) -> None:
        self._require_open()
        await drain(self.router.release(self))

    async def close(self) -> None:
        self.closed = True
        try:
            await drain(self.router.release(self))
        finally:
            if self.router.inputs.get(self.key) is self:
                self.router.inputs.pop(self.key, None)
