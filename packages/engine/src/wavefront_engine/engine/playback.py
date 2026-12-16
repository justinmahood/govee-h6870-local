"""One animation clock per selection, with independently paced physical outputs."""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import dataclass, replace
from time import monotonic_ns
import threading
import time

from ..devices import StreamUnavailableError
from ..rendering import Frame
from ..rendering.audio import AudioState, SpatialMusicRenderer
from ..rendering.spatial import EffectRenderer
from .animations import Animation, EffectStyle
from .arbiter import FrameSource
from .device_manager import ManagedDevice
from .displays import bind_outputs
from .pacing import FramePacer
from .placement import LayoutConflictError
from .sources import PlaybackSettings, PlaybackSource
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
    failed: bool = False
    replacing: bool = False


class _Session:
    def __init__(self, spaces: SpaceStore, source: FrameSource, plan: PlaybackPlan, outputs: list[_Output],
                 render: Animation | SpatialMusicRenderer,
                 origin_id: str | None, style: dict | None, target_id: str | None) -> None:
        self.device_ids = frozenset(o.device.id for o in outputs)
        self._manager = spaces.displays.manager
        self._outputs = outputs
        self._timeline = _Timeline(render, max(o.device.max_fps for o in outputs))
        self._lock = threading.RLock()
        self._edits = threading.Lock()
        self.done = threading.Event()
        self.finished_at = 0
        self._paused = threading.Event()
        self._last_audio = 0.0
        self._launched_at = 0.0
        self._remaining = 0
        self._state = "starting"
        self._error: str | None = None
        self._plan = plan
        self._origin_id = origin_id
        settings = (PlaybackSettings(render.effect, render.name, render.style, render.speed_mps)
                    if isinstance(render, Animation) else self._music_settings(render, origin_id, style))
        self.playback = PlaybackSource(target_id, self.device_ids,
                                       all(len(pairs) == count for _, count, pairs in plan.routes), settings)
        self.source = replace(source, playback=self.playback)

    def _music_settings(self, render: SpatialMusicRenderer, origin_id: str | None,
                        style: dict | None) -> PlaybackSettings:
        self._origin_id = origin_id
        if render.effect == SpatialMusicRenderer.PULSE and origin_id is None:
            self._origin_id = self._plan.spans[0][0]
        return PlaybackSettings(render.effect, f"Sendspin · {render.effect}", EffectStyle.parse(style), render.speed_mps)

    def set_animation(self, effect: str, speed_mps: float | None, style: dict | None) -> dict:
        with self._edits:
            return self._set_animation(effect, speed_mps, style)

    def _set_animation(self, effect: str, speed_mps: float | None, style: dict | None) -> dict:
        if self.source.coordinated:
            raise ValueError("Change music effects on their Sendspin destination")
        render = self._plan.renderer(effect, speed_mps=speed_mps, style=style)
        with self._lock:
            if self._state not in ("starting", "playing"):
                raise LayoutConflictError("Playback changed. Refresh before editing.")
            self._timeline.set_animation(render)
            self.playback.settings = PlaybackSettings(effect, render.name, render.style, render.speed_mps)
            self._publish(self._state)
            return self.status()

    def edit_controls(self, controls: dict) -> None:
        """Merge a live light command with this session's current, pinned animation."""
        # Serialize with full replacements without blocking frame delivery,
        # status reads or stop requests during renderer construction.
        with self._edits:
            current = self.playback.settings
            effect = controls.get("effect", current.effect)
            if "stream_preset" in controls:
                preset = controls["stream_preset"]
                effect = next((key for key, saved in self._plan.presets if saved == preset), None)
                if effect is None:
                    raise LayoutConflictError("Designer preset changed. Stop playback before selecting it.")
            style = current.style.as_dict()
            if "speed" in controls:
                if effect == WAVE:
                    raise ValueError("Use the Wave speed in meters per second in Wavefront")
                style["speed"] = controls["speed"]
            if "palette" in controls:
                style.update(palette=controls["palette"], custom_colors=[])
            if "custom_colors" in controls:
                style.update(palette="Default", custom_colors=controls["custom_colors"])
            self._set_animation(effect, current.speed_mps if effect == current.effect else None, style)

    def set_music_effect(self, effect: str, speed_mps: float | None, origin_id: str | None,
                         style: dict | None = None) -> None:
        # Compile outside the writer locks against the original, pinned geometry.
        render = self._plan.music_renderer(effect, speed_mps=speed_mps, origin_id=origin_id, style=style)
        with self._lock:
            self._timeline.set_music_renderer(render)
            self.playback.settings = self._music_settings(render, origin_id, style)

    def reset_track(self) -> bool:
        with self._lock:
            if self._state not in ("starting", "playing"):
                return False
            self._timeline.reset(keep_stream=True)
            return True

    def status(self) -> dict:
        with self._lock:
            settings = self.playback.settings
            return {"state": self._state, "session_id": self.source.session_id,
                    "target_id": self.playback.target_id, "device_ids": [o.device.id for o in self._outputs],
                    "display_ids": [key for key, _ in self._plan.spans], "effect": settings.effect,
                    "audio_source": self.source.kind if self.source.coordinated else None,
                    "origin_id": self._origin_id,
                    "speed_mps": settings.speed_mps, "style": settings.style.as_dict(), "error": self._error,
                    "frames": {o.device.id: o.frames for o in self._outputs},
                    "first_frame_ms": {o.device.id: o.first_frame_ms for o in self._outputs},
                    "delivery_errors": {o.device.id: o.delivery_errors for o in self._outputs}}

    def _publish(self, state: str) -> None:
        self._state = state
        if self.source.target_id is None:
            self._manager.broadcast("space_playback_update", self.status())
            # Waiting and retired sessions have no frame to trigger a light
            # event. Defer publication so no device lock nests inside ours.
            for output in self._outputs:
                output.device._control_changed.set()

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
            reserved = set(self.device_ids)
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

    def request_pause(self) -> threading.Event:
        with self._lock:
            self._pause()
            return self._paused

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

    def request_stop(self, replacing: frozenset[ManagedDevice] = frozenset()) -> threading.Event:
        with self._lock:
            if self._state != "stopping":
                for output in self._outputs:
                    output.replacing = output.device in replacing
            self._cancel()
        return self.done

    def _finish(self) -> None:
        self._paused.set()
        if self._state == "pausing":
            self._timeline.reset()
            self._publish("waiting")
            return
        self._manager.control.retire(self)
        self._publish("failed" if self._error else "stopped")
        self.finished_at = monotonic_ns()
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
                    sample, self.source, self.playback.settings.label, output.revision,
                    first=not output.active, pacer=pacer,
                )
            except OSError as exc:
                with self._lock:
                    output.delivery_errors += 1
                    if not output.failed:
                        output.failed = True
                        device._control_changed.set()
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
                if output.failed:
                    output.failed = False
                    device._control_changed.set()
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
                    # The replacement command will clear this lease on success
                    # or release it in its own cleanup if the write fails.
                    if not output.replacing:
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
    """Reserve complete physical writers from admission through final restoration."""

    def __init__(self, spaces: SpaceStore, *, target_id: str | None = None) -> None:
        self._spaces = spaces
        self._target_id = target_id
        self._lock = threading.Lock()
        self._sessions: dict[str, _Session] = {}
        # Keep terminal diagnostics for polling clients, never old plans or devices.
        self._recent: deque[dict] = deque(maxlen=8)

    def active(self) -> bool:
        with self._lock:
            return any(not s.done.is_set() for s in self._sessions.values())

    def _retire_finished(self) -> None:
        ended = (s for s in self._sessions.values() if s.done.is_set())
        for session in sorted(ended, key=lambda s: s.finished_at):
            self._recent.appendleft(session.status())
            del self._sessions[session.source.session_id]

    def status(self) -> dict:
        with self._lock:
            # Read each state before checking done. A writer may finish during
            # the snapshot, but a terminal row must never appear as active.
            rows = {key: s.status() for key, s in self._sessions.items()}
            self._retire_finished()
            active = [rows[key] for key in self._sessions]
            if not active and not self._recent:
                return {"state": "idle"}
            # Keep the single-session view for existing clients and published
            # Sendspin targets. Each target already has its own player.
            latest = active[-1] if active else deepcopy(self._recent[0])
            if self._target_id is not None:
                return latest
            return {**latest, "sessions": active, "recent": deepcopy(list(self._recent))}

    def _check_available(self, devices: set[str]) -> None:
        for session in self._sessions.values():
            if not session.done.is_set() and not session.device_ids.isdisjoint(devices):
                raise LayoutConflictError("Another playback session is using some of these lights")

    def start(self, key: str, selection: DisplaySelection | str | dict, revision: str, effect: str,
              speed_mps: float | None, blackout_unselected: bool, audio_source: str | None,
              origin_id: str | None, style: dict | None = None) -> dict:
        if not isinstance(revision, str) or not revision:
            raise ValueError("Provide the catalog revision")
        if type(blackout_unselected) is not bool:
            raise ValueError("Expected a boolean for blackout_unselected")
        # Pin the original handles before compilation. Removal closes the old
        # handle, even if a different controller is given the same ID.
        devices = {d.id: d for d in self._spaces.displays.manager.ordered_devices()}
        stamps = {d: d._control_revision for d in devices.values()}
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
        # Even a partial selection writes a full device frame (black elsewhere).
        # Distinct Hue fixtures have independent writers on one shared Bridge.
        required = {device_id for device_id, _, _ in plan.routes}
        with self._lock:
            self._check_available(required)
        bound = bind_outputs(plan.routes, devices, blackout_unselected=blackout_unselected)
        outputs = []
        for device, (_, count, pairs) in zip(bound, plan.routes, strict=True):
            stamp = stamps[device]
            with device._state_lock:
                if source.coordinated and source.priority_for(device._arbiter.policy) is None:
                    raise LayoutConflictError(f"Enable Sendspin in Live Sync for {device.name} first")
                if stamp != device._control_revision or not device.can_accept_source(source):
                    raise LayoutConflictError(f"{device.name} is busy, unavailable or manually turned off")
                slots: list[int | None] = [None] * count
                for sample, slot in pairs:
                    slots[slot] = sample
                outputs.append(_Output(device, stamp, FramePacer(device.stream_fps), slots))
        target = selection.id if isinstance(selection, DisplaySelection) else (
            "space:" + selection if isinstance(selection, str) else None
        )
        session = _Session(self._spaces, source, plan, outputs, render, origin_id, style, target)
        # Admission is atomic even if two plans passed preflight together.
        # No device locks, driver calls or worker joins under the registry lock.
        with self._lock:
            self._retire_finished()
            self._check_available(required)
            # Named external destinations have their own admission path.
            control = self._spaces.displays.manager.control
            if self._target_id is None:
                control.register(session, [o.device for o in outputs], target, "playback")
            self._sessions[key] = session
            try:
                return session.start()
            except BaseException:
                control.retire(session)
                del self._sessions[key]
                raise

    def _listeners(self, source: str) -> list[_Session]:
        with self._lock:
            return [s for s in self._sessions.values()
                    if s.source.coordinated and s.source.kind == source and not s.done.is_set()]

    def route_audio(self, audio: AudioState, source: str, now: float) -> set[str]:
        reserved: set[str] = set()
        for session in self._listeners(source):
            reserved.update(session.feed(audio, now))
        return reserved

    def reset_track(self, source: str) -> bool:
        reset = False
        for session in self._listeners(source):
            reset |= session.reset_track()
        return reset

    def _lookup(self, key: str) -> _Session:
        if not isinstance(key, str) or not key:
            raise ValueError("Provide a playback session ID")
        with self._lock:
            session = self._sessions.get(key)
            if not session or session.done.is_set():
                raise LayoutConflictError("Playback changed. Refresh before continuing.")
            return session

    def set_animation(self, key: str, effect: str, speed_mps: float | None, style: dict | None) -> dict:
        return self._lookup(key).set_animation(effect, speed_mps, style)

    def edit_controls(self, key: str, controls: dict) -> None:
        self._lookup(key).edit_controls(controls)

    def set_music_effect(self, source: str, effect: str, speed_mps: float | None, origin_id: str | None,
                         style: dict | None = None) -> None:
        for session in self._listeners(source):
            session.set_music_effect(effect, speed_mps, origin_id, style)

    def pause_audio(self, source: str) -> None:
        paused = [s.request_pause() for s in self._listeners(source)]
        for event in paused:
            event.wait()

    def stop(self, key: str) -> dict:
        session = self._lookup(key)
        session.request_stop().wait()
        status = session.status()
        with self._lock:
            self._retire_finished()
        return status

    def close(self, *, only: str | None = None) -> None:
        with self._lock:
            sessions = [s for key, s in self._sessions.items() if only is None or key == only]
        # Signal every worker first so a slow restore cannot delay other stops.
        stopped = [s.request_stop() for s in sessions]
        for event in stopped:
            event.wait()
        with self._lock:
            self._retire_finished()
