"""One shared animation clock, with independently paced physical outputs."""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time

from ..devices import StreamUnavailableError
from ..rendering import Frame
from ..rendering.audio import AudioState, SpatialMusicRenderer
from ..rendering.spatial import EffectRenderer
from .animations import Animation, EffectStyle
from .arbiter import FrameSource
from .device_manager import ManagedDevice
from .pacing import FramePacer
from .placement import LayoutConflictError
from .spaces import WAVE, DisplaySelection, PlaybackPlan, SpaceStore
from .streaming import StreamEvent, StreamRunner

_AUDIO_TIMEOUT = 2.5
# 1.35 s total backoff leaves headroom within a 2.5 s output lease. Each
# attempt must still pass the normal ownership and input freshness checks.
_MUSIC_RETRY_DELAYS = (0.05, 0.10, 0.20, 0.40, 0.60)


class _Timeline:
    """Sample once per tick on demand. A late driver always gets the latest frame."""

    def __init__(self, render: EffectRenderer | SpatialMusicRenderer, fps: int) -> None:
        self._render = render
        self._fps = fps
        self._lock = threading.Lock()
        self._origin = time.monotonic()
        self._tick = -1
        self._frame: Frame = ()
        self._audio: AudioState | None = None

    def push(self, audio: AudioState, now: float) -> None:
        with self._lock:
            assert isinstance(self._render, SpatialMusicRenderer)
            # AudioInput already detached the packet. Retain only the newest
            # features and timestamp beat edges before any driver handshake.
            self._render.observe(audio, now)
            self._audio = audio

    def reset(self, *, keep_stream: bool = False) -> None:
        with self._lock:
            assert isinstance(self._render, SpatialMusicRenderer)
            self._render.reset()
            # Writers still sample during a short gap. Keep the palette but
            # discard beat edges, spectrum and pulses from the previous song.
            if keep_stream and self._audio is not None:
                self._audio = AudioState(album_colors=self._audio.album_colors)
            else:
                self._audio = None
            self._tick = -1

    def set_animation(self, render: Animation) -> None:
        with self._lock:
            if isinstance(self._render, Animation) and self._render.effect == render.effect != WAVE:
                self._render.style = render.style
            else:
                self._render = render
                self._origin = time.monotonic()
            self._tick = -1

    def set_music_renderer(self, render: SpatialMusicRenderer) -> None:
        with self._lock:
            self._render = render
            self._tick = -1

    def sample(self) -> Frame:
        with self._lock:
            now = time.monotonic()
            tick = int((now - self._origin) * self._fps)
            if tick != self._tick:
                if isinstance(self._render, SpatialMusicRenderer):
                    assert self._audio is not None
                    self._frame = self._render.render(self._audio, now)
                else:
                    self._frame = self._render(tick / self._fps)
                self._tick = tick
            return self._frame


@dataclass
class _Output:
    device: ManagedDevice
    revision: int
    pacer: FramePacer
    slots: list[int | None]
    frames: int = 0
    active: bool = False
    first_frame_ms: int | None = None
    delivery_errors: int = 0


class _Session:
    def __init__(self, spaces: SpaceStore, source: FrameSource, plan: PlaybackPlan, outputs: list[_Output],
                 effect: str, speed_mps: float | None, render: EffectRenderer | SpatialMusicRenderer,
                 origin_id: str | None, style: dict | None) -> None:
        self._manager = spaces.displays.manager
        self.source = source
        self._outputs = outputs
        self._timeline = _Timeline(render, max(o.device.max_fps for o in outputs))
        self._lock = threading.RLock()
        self.done = threading.Event()
        self._paused = threading.Event()
        self._last_audio = 0.0
        self._launched_at = 0.0
        self._remaining = 0
        self._state = "starting"
        self._error: str | None = None
        self._plan = plan
        self._effect = effect
        self._speed = (speed_mps or 1.0) if effect == WAVE else None
        self._style = EffectStyle.parse(style)
        self._label = render.name if isinstance(render, Animation) else effect
        self._origin_id = origin_id
        if isinstance(render, SpatialMusicRenderer):
            self._describe_music(render, origin_id)

    def _describe_music(self, render: SpatialMusicRenderer, origin_id: str | None) -> None:
        self._effect = render.effect
        self._speed = render.speed_mps
        self._label = f"Sendspin · {render.effect}"
        self._origin_id = origin_id
        if render.effect == SpatialMusicRenderer.PULSE and origin_id is None:
            self._origin_id = self._plan.spans[0][0]

    def set_animation(self, effect: str, speed_mps: float | None, style: dict | None) -> dict:
        if self.source.coordinated:
            raise ValueError("Change music effects on their Sendspin destination")
        render = self._plan.renderer(effect, speed_mps=speed_mps, style=style)
        with self._lock:
            if self._state not in ("starting", "playing"):
                raise LayoutConflictError("Playback changed. Refresh before editing.")
            self._timeline.set_animation(render)
            self._effect, self._label = effect, render.name
            self._speed, self._style = render.speed_mps, render.style
            self._publish(self._state)
            return self.status()

    def set_music_effect(self, effect: str, speed_mps: float | None, origin_id: str | None,
                         style: dict | None = None) -> None:
        # Compile outside the writer locks against the original, pinned geometry.
        render = self._plan.music_renderer(effect, speed_mps=speed_mps, origin_id=origin_id, style=style)
        with self._lock:
            self._timeline.set_music_renderer(render)
            self._style = EffectStyle.parse(style)
            self._describe_music(render, origin_id)

    def reset_track(self) -> bool:
        with self._lock:
            if self._state not in ("starting", "playing"):
                return False
            self._timeline.reset(keep_stream=True)
            return True

    def status(self) -> dict:
        with self._lock:
            return {"state": self._state, "session_id": self.source.session_id,
                    "display_ids": [key for key, _ in self._plan.spans], "effect": self._effect,
                    "audio_source": self.source.kind if self.source.coordinated else None,
                    "origin_id": self._origin_id,
                    "speed_mps": self._speed, "style": self._style.as_dict(), "error": self._error,
                    "frames": {o.device.id: o.frames for o in self._outputs},
                    "first_frame_ms": {o.device.id: o.first_frame_ms for o in self._outputs},
                    "delivery_errors": {o.device.id: o.delivery_errors for o in self._outputs}}

    def _publish(self, state: str) -> None:
        self._state = state
        if self.source.target_id is None:
            self._manager.broadcast("space_playback_update", self.status())

    def start(self) -> dict:
        with self._lock:
            if self.source.coordinated:
                self._publish("waiting")
                self._paused.set()
                return self.status()
            return self._launch()

    def feed(self, audio: AudioState, now: float) -> set[str]:
        with self._lock:
            if self._state in ("stopped", "stopping", "failed"):
                return set()
            reserved = {o.device.id for o in self._outputs}
            if not audio.playing:
                self._pause()
            elif self._state != "pausing":
                if self._state == "waiting":
                    # Fail the whole selection before waking its peers. The
                    # writer checks again under each device's lock on delivery.
                    for output in self._outputs:
                        device = output.device
                        if (device._closed or output.revision != device._control_revision
                                or device.sync_source not in ("sendspin", "sendspin_targets")):
                            self._cancel(f"Control changed on {device.name}")
                            return reserved
                self._last_audio = now
                self._timeline.push(audio, now)
                if self._state == "waiting":
                    self._launch()
            return reserved

    def _launch(self) -> dict:
        with self._lock:
            self._paused.clear()
            self._launched_at = time.monotonic()
            self._remaining = len(self._outputs)
            for output in self._outputs:
                if output.pacer.stopped:
                    output.pacer = FramePacer(output.device.stream_fps)
                output.active = False
                output.first_frame_ms = None
            self._publish("starting")
            for i, output in enumerate(self._outputs):
                try:
                    threading.Thread(target=self._run, args=(output,), daemon=True,
                                     name=f"playback-{output.device.id}").start()
                except RuntimeError:
                    self._remaining = i
                    self._cancel("Could not start playback workers")
                    if not i:
                        self._finish()
                    break
            return self.status()

    def _pause(self) -> None:
        if self._state in ("starting", "playing"):
            self._publish("pausing")
            for output in self._outputs:
                output.pacer.stop()

    def pause(self) -> None:
        with self._lock:
            self._pause()
        self._paused.wait()

    def _cancel(self, error: str | None = None) -> None:
        with self._lock:
            if self.done.is_set():
                return
            self._error = self._error or error
            if self._state == "waiting":
                self._finish()
                return
            if self._state != "stopping":
                for output in self._outputs:
                    output.pacer.stop()
                self._publish("stopping")

    def stop(self) -> dict:
        self._cancel()
        self.done.wait()
        return self.status()

    def _finish(self) -> None:
        self._paused.set()
        if self._state == "pausing":
            self._timeline.reset()
            self._publish("waiting")
            return
        self._publish("failed" if self._error else "stopped")
        self.done.set()

    def _run(self, output: _Output) -> None:
        device, pacer = output.device, output.pacer
        key = self.source.session_id

        def report(event: StreamEvent) -> None:
            if event == "failed":
                self._cancel(f"Playback failed on {device.name}")

        def inactive() -> bool:
            if self.source.coordinated:
                with self._lock:
                    if time.monotonic() - self._last_audio > _AUDIO_TIMEOUT:
                        self._pause()
            return pacer.stopped

        def sample() -> Frame | None:
            if inactive():
                return None
            colors = self._timeline.sample()
            return [colors[i] if i is not None else (0, 0, 0) for i in output.slots]

        def step(_elapsed: float) -> float | None:
            if inactive():
                return None
            # Never hold the timeline or session lock across device I/O.
            try:
                delivered = device.push_playback_frame(
                    sample, self.source, self._label, output.revision, first=not output.active, pacer=pacer,
                )
            except OSError as exc:
                with self._lock:
                    output.delivery_errors += 1
                # A first failure may be a busy bridge. An explicit refusal
                # to reopen a lost stream also ends the session immediately.
                if output.active and not isinstance(exc, StreamUnavailableError):
                    raise
                if not pacer.stopped:
                    action = "resume" if output.active else "start"
                    self._cancel(f"Could not {action} playback on {device.name}")
                return None
            if delivered is None:
                if not pacer.stopped:
                    self._cancel(f"Control changed on {device.name}")
                return None
            output.revision, deadline = delivered
            pacer.fps = device.stream_fps
            with self._lock:
                output.frames += 1
                if not output.active:
                    output.first_frame_ms = round((time.monotonic() - self._launched_at) * 1000)
                    output.active = True
                if self._state == "starting" and all(o.active for o in self._outputs):
                    self._publish("playing")
            return deadline

        try:
            runner = StreamRunner(pacer, self._lock, report)
            if self.source.coordinated:
                runner.run(step, retry_delays=_MUSIC_RETRY_DELAYS)
            else:
                runner.run(step)
        finally:
            try:
                with device._state_lock:
                    changed = device._closed or (output.revision != device._control_revision and device._owner != key)
                    device.release_realtime_source(key)
                    output.revision = device._control_revision
                if changed and self._state == "pausing":
                    self._cancel(f"Control changed on {device.name}")
            except Exception:
                self._cancel(f"Could not restore {device.name}")
            with self._lock:
                self._remaining -= 1
                if not self._remaining:
                    self._finish()


class SpacePlayback:
    """Own the current session independently of any one client or browser tab."""

    def __init__(self, spaces: SpaceStore, *, target_id: str | None = None) -> None:
        self._spaces = spaces
        self._target_id = target_id
        self._lock = threading.Lock()
        self._session: _Session | None = None

    def active(self) -> bool:
        with self._lock:
            return bool(self._session and not self._session.done.is_set())

    def status(self) -> dict:
        with self._lock:
            return self._session.status() if self._session else {"state": "idle"}

    def _check_idle(self) -> None:
        if self._session and not self._session.done.is_set():
            raise LayoutConflictError("Stop the current playback first")

    def start(self, key: str, selection: DisplaySelection | str | dict, revision: str, effect: str,
              speed_mps: float | None, blackout_unselected: bool, audio_source: str | None,
              origin_id: str | None, style: dict | None = None) -> dict:
        if not isinstance(revision, str) or not revision:
            raise ValueError("Provide the catalog revision")
        if type(blackout_unselected) is not bool:
            raise ValueError("Expected a boolean for blackout_unselected")
        with self._lock:
            self._check_idle()
        # Pin the original handles before compilation. Removal closes the old
        # handle, even if a different controller is given the same ID.
        devices = {d.id: (d, d._control_revision) for d in self._spaces.displays.manager.ordered_devices()}
        plan = self._spaces.compile(selection, revision)
        if audio_source is None:
            if origin_id is not None:
                raise ValueError("A pulse origin requires a music effect")
            render = plan.renderer(effect, speed_mps=speed_mps, style=style)
            source = FrameSource("space", key, override="stream")
        elif audio_source == "sendspin":
            render = plan.music_renderer(effect, speed_mps=speed_mps, origin_id=origin_id, style=style)
            source = FrameSource(audio_source, key, coordinated=True, target_id=self._target_id)
        else:
            raise ValueError("Choose Sendspin for spatial music playback")
        outputs = []
        for device_id, count, pairs in plan.routes:
            if len(pairs) != count and not blackout_unselected:
                raise ValueError("Include every output or explicitly allow unselected lights to go dark")
            if device_id not in devices:
                raise LayoutConflictError("Outputs changed. Reload before playing.")
            device, stamp = devices[device_id]
            with device._state_lock:
                if source.coordinated and source.priority_for(device._arbiter.policy) is None:
                    raise LayoutConflictError(f"Enable Sendspin in Live Sync for {device.name} first")
                if stamp != device._control_revision or not device.can_accept_source(source):
                    raise LayoutConflictError(f"{device.name} is busy, unavailable or manually turned off")
                slots: list[int | None] = [None] * count
                for sample, slot in pairs:
                    slots[slot] = sample
                outputs.append(_Output(device, stamp, FramePacer(device.stream_fps), slots))
        with self._lock:
            self._check_idle()
            self._session = _Session(self._spaces, source, plan, outputs, effect, speed_mps, render, origin_id, style)
            return self._session.start()

    def _listener(self, source: str) -> _Session | None:
        with self._lock:
            session = self._session
            return session if session and session.source.coordinated and session.source.kind == source else None

    def route_audio(self, audio: AudioState, source: str, now: float) -> set[str]:
        session = self._listener(source)
        return session.feed(audio, now) if session else set()

    def reset_track(self, source: str) -> bool:
        session = self._listener(source)
        return session.reset_track() if session else False

    def set_animation(self, key: str, effect: str, speed_mps: float | None, style: dict | None) -> dict:
        with self._lock:
            session = self._session
            if not session or key != session.source.session_id:
                raise LayoutConflictError("Playback changed. Refresh before editing.")
        return session.set_animation(effect, speed_mps, style)

    def set_music_effect(self, source: str, effect: str, speed_mps: float | None, origin_id: str | None,
                         style: dict | None = None) -> None:
        session = self._listener(source)
        if session:
            session.set_music_effect(effect, speed_mps, origin_id, style)

    def pause_audio(self, source: str) -> None:
        session = self._listener(source)
        if session:
            session.pause()

    def stop(self, key: str) -> dict:
        if not isinstance(key, str) or not key:
            raise ValueError("Provide a playback session ID")
        with self._lock:
            session = self._session
            if not session or key != session.source.session_id:
                raise LayoutConflictError("Playback changed. Refresh before stopping.")
        return session.stop()

    def close(self, *, only: str | None = None) -> None:
        with self._lock:
            session = self._session
        if session and (only is None or session.source.session_id == only):
            session.stop()
