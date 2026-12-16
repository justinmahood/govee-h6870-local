"""Route independently timed music sources to logical displays or saved spaces."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import time
from typing import Any
from uuid import uuid4

from .._async import drain, post_to_loop
from ..rendering.audio_features import AudioState
from .animations import EffectStyle
from .arbiter import FrameSource
from .inputs import _sample
from .placement import LayoutConflictError
from .playback import SpacePlayback
from .spaces import DisplaySelection, SpaceStore


class MusicTargets:
    """Serialize changes to shared output ownership, never ordinary audio ticks."""

    def __init__(self, spaces: SpaceStore) -> None:
        self.spaces = spaces
        self.inputs: dict[str, TargetAudioInput] = {}
        self.lock = asyncio.Lock()
        self._departures: set[asyncio.Task] = set()
        self._taking: dict[tuple[str, str, str], asyncio.Task] = {}

    async def take_control(self, target: str, session: str, guard: str) -> dict:
        key = target, session, guard
        if task := self._taking.get(key):
            return await asyncio.shield(task)
        task = self._taking[key] = asyncio.create_task(self._reclaim(target, session, guard))
        try:
            return await drain(task)
        finally:
            self._taking.pop(key, None)

    async def _reclaim(self, target: str, session: str, guard: str) -> dict:
        async with self.lock:
            channel = self.inputs.get(target)
            control = channel.status().get("control", {}) if channel else {}
            if (not channel or control.get("owner_target_id") != target
                    or control.get("control_session_id") != session or control.get("guard") != guard):
                raise LayoutConflictError("Music destination changed. Refresh before taking control.")
            await asyncio.to_thread(channel.binding)
            if channel.status().get("control", {}).get("guard") != guard:
                raise LayoutConflictError("Music destination ended during reclaim")
            channel.reclaimed = True
            leave, channel.leave = channel.leave, None
            result = {"operation_id": uuid4().hex, "target_id": target, "control_session_id": session,
                      "local": "reclaiming", "departure": "pending" if leave else "not_applicable"}
            channel.last_take = result
            channel.draining = asyncio.create_task(channel.stop())
        # Never hold the admission lock for driver restoration or network I/O.
        await channel.draining
        result["local"] = "reclaimed"
        status = channel.player.status()
        if status.get("error"):
            result.update(local="degraded", error=status["error"])
        self._unblock(channel)
        if leave:
            await self._depart(leave, result)
        return dict(result)

    @staticmethod
    async def _depart(leave: Callable[[], Awaitable[bool]], result: dict) -> None:
        confirmed = False
        try:
            async with asyncio.timeout(2):
                confirmed = await leave()
        except Exception:
            # Remote failure cannot roll back local control or justify retry.
            pass
        result["departure"] = "confirmed" if confirmed else "unconfirmed"

    def off(self, channel: TargetAudioInput, session: str) -> None:
        if channel.session_id != session or channel.reclaimed or not channel.leave:
            return
        leave, channel.leave = channel.leave, None
        channel.reclaimed = True
        result = channel.last_take = {
            "operation_id": uuid4().hex, "target_id": channel.key, "control_session_id": session,
            "local": "off", "departure": "pending",
        }

        async def depart():
            await asyncio.to_thread(channel.player.close, only=session)
            self._unblock(channel)
            await self._depart(leave, result)

        task = asyncio.create_task(depart())
        self._departures.add(task)
        task.add_done_callback(self._departures.discard)

    def _unblock(self, channel: TargetAudioInput) -> None:
        for peer in self.inputs.values():
            if peer.outputs & channel.outputs:
                peer.blocked = False

    async def claim(self, channel: TargetAudioInput) -> None:
        async with self.lock:
            if channel.closed or channel.failure or channel.claimed or channel.reclaimed:
                return
            peers = [p for p in self.inputs.values() if p.active() and p.outputs & channel.outputs]
            # A whole space interrupts its individual displays. Equal priority
            # follows the first listener until release. Never split a selection.
            if peers and (not channel.space or any(p.space for p in peers)):
                channel.blocked = True
                return
            channel.blocked = False
            try:
                if peers:
                    await asyncio.to_thread(channel.preflight, {p.session_id for p in peers})
                for peer in peers:
                    peer.blocked = True
                    await peer.stop()
                await asyncio.to_thread(channel.start)
                channel.claimed = True
            except (ValueError, OSError, KeyError) as exc:
                channel.failure = str(exc) if not isinstance(exc, OSError) else "Could not read music layout"
                for peer in peers:
                    peer.blocked = False

    async def release(self, channel: TargetAudioInput, session: str | None = None) -> None:
        async with self.lock:
            if session is not None and channel.session_id != session:
                return
            if channel.draining:
                await channel.draining
                channel.draining = None
            await channel.stop()
            channel.blocked = channel.reclaimed = False
            channel.leave = None
            channel.failure = None
            self._unblock(channel)

    async def close(self) -> None:
        for channel in list(self.inputs.values()):
            await channel.close()
        await asyncio.gather(*self._departures, *self._taking.values())


class TargetAudioInput:
    """One stream with its own renderer and a fresh binding on each acquisition."""

    def __init__(self, router: MusicTargets, row: dict, effect: str, speed_mps: float | None,
                 origin_id: str | None, style: dict, check: Callable[[], None] | None = None) -> None:
        self.router = router
        self.loop = asyncio.get_running_loop()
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
        self.session_id: str | None = None
        self.claimed = self.blocked = self.closed = False
        self.failure: str | None = None
        self.reclaimed = False
        self.draining: asyncio.Task | None = None
        self.leave: Callable[[], Awaitable[bool]] | None = None
        self.last_take: dict | None = None

    def _require_open(self) -> None:
        if self._check is not None:
            self._check()
        if self.closed:
            raise RuntimeError("Audio input has closed")

    def active(self) -> bool:
        return self.claimed and self.player.active()

    @property
    def departure_pending(self) -> bool:
        return self.reclaimed and self.last_take is not None and self.last_take["departure"] == "pending"

    def binding(self) -> tuple[str | DisplaySelection, str]:
        catalog = self.router.spaces.music_catalog()
        current = next((r for r in catalog["targets"] if r["id"] == self.key), None)
        if not current or current["signature"] != self.signature:
            raise LayoutConflictError("Display or space changed")
        selection = self.key.removeprefix("space:") if self.space else DisplaySelection(self.key)
        return selection, catalog["revision" if self.space else "display_revision"]

    def preflight(self, displaced: set[str]) -> None:
        """Check the entire proposed space before revoking any member's permission."""
        spaces = self.router.spaces
        plan = spaces.compile(*self.binding())
        plan.bind(self.effect, speed_mps=self.speed, origin_id=self.origin, style=self.style)
        source = FrameSource("sendspin", "preflight", controller="destination", target_id=self.key)
        for key, _, _ in plan.routes:
            device = spaces.displays.manager.devices[key]
            with device._state_lock:
                if source.priority_for(device._arbiter.policy) is None:
                    raise LayoutConflictError(f"Enable Sendspin in Live Sync for {device.name} first")
                if (not device._eligible(source) or device._control.pending(device)
                        or (device._owner not in displaced and not device.can_accept_source(source))):
                    raise LayoutConflictError(f"{device.name} is unavailable")

    def start(self) -> None:
        selection, revision = self.binding()
        source = FrameSource("sendspin", "target:" + uuid4().hex, controller="destination", target_id=self.key)
        self.session_id = source.session_id
        self.player.start(source, selection, revision, self.effect, self.speed, False,
                          self.origin, self.style, provider="sendspin",
                          on_off=lambda: post_to_loop(self.loop, lambda: self.router.off(self, source.session_id)))

    def status(self) -> dict[str, Any]:
        if self.reclaimed:
            return {"state": "reclaimed", "take_control": dict(self.last_take)}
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

    async def begin(self, *, leave: Callable[[], Awaitable[bool]] | None = None) -> str | None:
        """Admit one active interval. A sample cannot acquire or renew this identity."""
        self._require_open()
        if self.reclaimed or self.failure or self.blocked:
            return None
        if not self.claimed:
            self.leave = leave
            await drain(self.router.claim(self))
        return self.session_id if self.active() and not self.reclaimed else None

    def feed(self, session: str, audio: AudioState) -> None:
        self._require_open()
        if not self.claimed or self.reclaimed or session != self.session_id:
            return
        self.player.route_audio(_sample(audio), "sendspin", time.monotonic())

    async def push(self, audio: AudioState) -> None:
        """Convenience adapter for producers whose first sample is their start event."""
        self._require_open()
        sample = _sample(audio)
        if not sample.playing:
            await self.release()
        elif not self.reclaimed and (self.claimed or await self.begin()):
            self.feed(self.session_id, sample)

    async def stop(self) -> None:
        if self.claimed:
            self.claimed = False
            await asyncio.to_thread(self.player.close)

    async def release(self, session: str | None = None) -> None:
        self._require_open()
        await drain(self.router.release(self, session))

    async def close(self) -> None:
        self.closed = True
        try:
            await drain(self.router.release(self))
        finally:
            if self.router.inputs.get(self.key) is self:
                self.router.inputs.pop(self.key, None)
