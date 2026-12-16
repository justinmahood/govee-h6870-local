"""One animation clock per selection, with independently paced physical outputs."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from time import monotonic_ns
from uuid import uuid4
import math
import threading
import time

from ..devices import StreamUnavailableError
from ..rendering import Frame
from ..rendering.audio import AudioState
from .arbiter import FrameSource
from .delivery import AUDIO_TIMEOUT, FrameSession, Output
from .device_manager import ManagedDevice
from .displays import bind_outputs
from .pacing import FramePacer
from .placement import LayoutConflictError
from .programs import BoundEffect, TimedProgram
from .sources import PlaybackSource
from .spaces import WAVE, DisplaySelection, PlaybackPlan, SpaceStore
from .streaming import StreamEvent, StreamRunner

# 1.35 s total backoff leaves headroom within a 2.5 s output lease. Each
# attempt must still pass the normal ownership and input freshness checks.
_MUSIC_RETRY_DELAYS = (0.05, 0.10, 0.20, 0.40, 0.60)


@dataclass(frozen=True, eq=False, slots=True)
class _Subscription:
    # A fresh identity even for A -> B -> A. An old callback cannot feed A again.
    provider: str
    since: float = -math.inf


class _Session(FrameSession):
    def __init__(self, spaces: SpaceStore, source: FrameSource, plan: PlaybackPlan, outputs: list[Output],
                 bound: BoundEffect, provider: str | None, target_id: str | None) -> None:
        self.device_ids = frozenset(o.device.id for o in outputs)
        self._manager = spaces.displays.manager
        super().__init__(bound.program, outputs, clock=time.monotonic)
        self._timer: threading.Timer | None = None
        self._bound = bound
        self.subscription = _Subscription(provider) if provider else None
        self._edits = threading.Lock()
        self.done = threading.Event()
        self.finished_at = 0
        self._paused = threading.Event()
        self._last_audio: float | None = None
        self._launched_at = 0.0
        self._remaining = 0
        self._state = "starting"
        self._error: str | None = None
        self._plan = plan
        self.playback = PlaybackSource(target_id, self.device_ids,
                                       all(len(pairs) == count for _, count, pairs in plan.routes), bound.settings)
        self.source = replace(source, playback=self.playback)
        self.control_guard = uuid4().hex
        self.on_off: Callable[[], None] | None = None

    @property
    def editable(self) -> bool:
        return self._bound.program.animation is not None

    @property
    def required(self) -> bool:
        return self.source.controller == "destination" or self._bound.program.audio == "required"

    def update_inputs(self, provider: str | None, guard: str) -> dict:
        devices = [o.device for o in self._outputs]
        with self._manager.control.transition(devices) as runs, self._edits, self._lock:
            if (guard != self.source.session_id or self.source.controller != "direct"
                    or self._state not in ("starting", "playing", "waiting")
                    or len(runs) != 1 or runs[0].worker is not self or not runs[0].foreground()):
                raise LayoutConflictError("Playback changed. Refresh before editing inputs.")
            self._bound.validate_audio(provider)
            current = self.subscription.provider if self.subscription else None
            if current != provider:
                now = time.monotonic()
                self.subscription = _Subscription(provider, now) if provider else None
                # Clear old beat edges and features while keeping the clock and
                # renderer. Allow a full input timeout for the new producer.
                self._last_audio = now
                self._timeline.reset(neutral=self.required, next_tick=True)
                self._publish(self._state)
            return self.status()

    def set_animation(self, effect: str, speed_mps: float | None, style: dict | None) -> dict:
        with self._edits:
            return self._set_animation(effect, speed_mps, style)

    def _set_animation(self, effect: str, speed_mps: float | None, style: dict | None) -> dict:
        if self.source.controller != "direct":
            raise ValueError("Change music effects on their Sendspin destination")
        if not self.editable:
            raise ValueError("This playback does not accept animation edits")
        if any(self._manager.control.external(o.device) for o in self._outputs):
            raise LayoutConflictError("Take control before editing suspended playback")
        bound = self._plan.bind(effect, speed_mps=speed_mps, style=style)
        bound.validate_audio(self.subscription.provider if self.subscription else None)
        render = bound.program.animation
        if render is None:
            raise ValueError("Choose an animation")
        with self._lock:
            if self._state not in ("starting", "playing"):
                raise LayoutConflictError("Playback changed. Refresh before editing.")
            self._bound = replace(bound, program=self._timeline.set_animation(render))
            self.playback.settings = bound.settings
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
        bound = self._plan.bind(effect, speed_mps=speed_mps, origin_id=origin_id, style=style)
        if self.source.controller != "destination" and bound.program.audio != "required":
            raise ValueError("Choose a supported spatial music effect")
        with self._lock:
            self._timeline.set_program(bound.program)
            self._bound = bound
            self.playback.settings = replace(bound.settings, label=f"Sendspin · {effect}")

    def reset_track(self) -> bool:
        with self._lock:
            if self._state not in ("starting", "playing"):
                return False
            self._timeline.reset(keep_stream=True)
            return True

    def control_view(self, exact: bool) -> dict:
        # Called from device snapshots. Do not acquire a worker lock here.
        allowed = exact and self._state in ("starting", "playing")
        return {"mode": "external", "controller": self.source.kind, "execution": "wavefront",
                "owner_target_id": self.source.target_id, "control_session_id": self.source.session_id,
                "device_ids": [o.device.id for o in self._outputs],
                "effect": self.playback.settings.effect, "phase": self._state,
                "guard": self.control_guard if allowed else None,
                "actions": ["take_control"] if allowed else []}

    def status(self) -> dict:
        with self._lock:
            settings = self.playback.settings
            state = self._state
            extra = {}
            if self.source.controller == "destination":
                if state in ("starting", "playing"):
                    extra["control"] = self.control_view(True)
            elif state in ("starting", "playing"):
                held = [o.device.id for o in self._outputs if self._manager.control.external(o.device)]
                if held:
                    extra["suspended_device_ids"] = held
                    if len(held) == len(self._outputs):
                        state = "suspended"
            return {**extra, "state": state, "session_id": self.source.session_id,
                    "target_id": self.playback.target_id, "device_ids": [o.device.id for o in self._outputs],
                    "display_ids": [key for key, _ in self._plan.spans], "effect": settings.effect,
                    "audio_source": self.source.kind if self.source.controller != "direct" else None,
                    "inputs": {"audio": self.subscription.provider} if self.subscription else {},
                    "input_guard": (self.source.session_id if self.source.controller == "direct"
                                    and self._bound.program.audio != "none"
                                    and self._state in ("starting", "playing", "waiting") else None),
                    "audio_requirement": self._bound.program.audio,
                    "origin_id": self._bound.origin_id,
                    "speed_mps": settings.speed_mps, "style": settings.style.as_dict(), "error": self._error,
                    "frames": {o.device.id: o.stats.frames for o in self._outputs},
                    "first_frame_ms": {o.device.id: o.stats.first_frame_ms for o in self._outputs},
                    "max_gap_ms": {o.device.id: o.stats.max_gap_ms for o in self._outputs},
                    "delivery_errors": {o.device.id: o.stats.delivery_errors for o in self._outputs}}

    def _publish(self, state: str) -> None:
        self._state = state
        if self.source.target_id is None:
            self._manager.broadcast("space_playback_update", self.status())
            # Waiting and retired sessions have no frame to trigger a light
            # event. Defer publication so no device lock nests inside ours.
            for output in self._outputs:
                output.device._control_changed.set()

    def _expire(self) -> None:
        # The callback belongs to this admission. A late callback can never
        # stop a replacement on the same selection.
        with self._lock:
            if not self.done.is_set() and self._state != "stopping":
                self._cancel()

    def start(self) -> dict:
        with self._lock:
            deadline = self._timeline.deadline
            if deadline is not None:
                self._timer = threading.Timer(max(0, deadline - time.monotonic()), self._expire)
                self._timer.daemon = True
                self._timer.start()
            if self.required:
                self._publish("waiting")
                self._paused.set()
                return self.status()
            return self._launch()

    def feed(self, subscription: _Subscription, audio: AudioState, now: float) -> set[str]:
        with self._lock:
            if self.subscription is not subscription or now < subscription.since:
                return set()
            if self._state in ("stopped", "stopping", "failed"):
                return set()
            reserved = set(self.device_ids)
            if not audio.playing:
                self._pause()
            elif self._state != "pausing":
                if self._state == "waiting":
                    if self.source.controller != "destination" and any(
                            self._manager.control.external(o.device) for o in self._outputs):
                        return reserved
                    # Fail the whole selection before waking its peers. The
                    # writer checks again under each device's lock on delivery.
                    for output in self._outputs:
                        device = output.device
                        if (device._closed or output.revision != device._control_revision
                                or self.source.priority_for(device._arbiter.policy) is None):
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
                output.stats.first_frame_ms = None
                output.stats.last = None
            self._publish("starting")
            for i, output in enumerate(self._outputs):
                try:
                    self.start_writer(output)
                except RuntimeError:
                    self._remaining = i
                    self._cancel("Could not start playback workers")
                    if not i:
                        self._finish()
                    break
            return self.status()

    def _pause(self) -> None:
        if self.source.controller == "destination":
            self._cancel()
            return
        if not self.required:
            self._timeline.reset(next_tick=True)
            self._last_audio = None
            return
        if self._state in ("starting", "playing"):
            self._publish("pausing")
            for output in self._outputs:
                output.pacer.stop()

    def request_pause(self, subscription: _Subscription) -> threading.Event | None:
        with self._lock:
            if subscription is not self.subscription or self.done.is_set():
                return None
            self._pause()
            return self._paused if self.required else None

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

    def request_off(self, selected: frozenset[ManagedDevice]) -> threading.Event:
        with self._lock:
            if not self.done.is_set() and self._state != "stopping":
                self._error = "A member was turned off"
                self.request_stop(selected)
                if self.on_off:
                    self.on_off()
            return self.done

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
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._manager.control.retire(self)
        self._publish("failed" if self._error else "stopped")
        self.finished_at = monotonic_ns()
        self.done.set()

    def _run(self, output: Output) -> None:
        device, pacer = output.device, output.pacer
        key = self.source.session_id

        def report(event: StreamEvent) -> None:
            if event == "failed":
                self._cancel(f"Playback failed on {device.name}")

        def inactive() -> bool:
            deadline = self._timeline.deadline
            if deadline is not None and time.monotonic() >= deadline:
                self._expire()
            if self.subscription:
                with self._lock:
                    if self._last_audio is not None and time.monotonic() - self._last_audio > AUDIO_TIMEOUT:
                        self._pause()
            return pacer.stopped

        def step(sample: Callable[[], Frame]) -> float | None:
            if inactive():
                return None
            # Never hold the timeline or session lock across device I/O.
            try:
                delivered = device.push_playback_frame(
                    lambda: None if inactive() else sample(), self.source, self.playback.settings.label,
                    output.revision,
                    first=not output.active, pacer=pacer,
                )
            except OSError as exc:
                with self._lock:
                    output.stats.delivery_errors += 1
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
            if deadline is None:
                # Keep the original clock and expiry, without rendering or
                # counting a delivery while another controller has this output.
                return pacer.now() + .05
            pacer.fps = device.stream_fps
            with self._lock:
                if output.failed:
                    output.failed = False
                    device._control_changed.set()
                output.stats.delivered(time.monotonic(), self._launched_at)
                output.active = True
                if self._state == "starting" and all(o.active for o in self._outputs):
                    self._publish("playing")
            return deadline

        try:
            retries = _MUSIC_RETRY_DELAYS if self.required else (0.05, 0.10)
            self.drive(output, StreamRunner(pacer, self._lock, report), step, retries)
        finally:
            try:
                with device._state_lock:
                    borrowed = self.source.controller != "destination" and self._manager.control.external(device)
                    changed = device._closed or (not borrowed and output.revision != device._control_revision
                                                 and device._owner != key)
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

    def start(self, source: FrameSource, selection: DisplaySelection | str | dict, revision: str,
              effect: str | TimedProgram, speed_mps: float | None, blackout_unselected: bool,
              origin_id: str | None, style: dict | None = None, *, provider: str | None = None,
              on_off: Callable[[], None] | None = None) -> dict:
        key = source.session_id
        if not isinstance(revision, str) or not revision:
            raise ValueError("Provide the catalog revision")
        if type(blackout_unselected) is not bool:
            raise ValueError("Expected a boolean for blackout_unselected")
        # Pin the original handles before compilation. Removal closes the old
        # handle, even if a different controller is given the same ID.
        devices = {d.id: d for d in self._spaces.displays.manager.ordered_devices()}
        stamps = {d: d._control_revision for d in devices.values()}
        plan = self._spaces.compile(selection, revision)
        bound = plan.bind(effect, speed_mps=speed_mps, origin_id=origin_id, style=style)
        if source.controller != "direct":
            if source.controller == "live_sync" and bound.program.audio != "required":
                raise ValueError("Choose a spatial music effect for Live Sync")
            bound = replace(bound, settings=replace(bound.settings, label=f"Sendspin · {effect}"))
        if source.controller != "destination" or bound.program.audio != "none":
            bound.validate_audio(provider)
        # Even a partial selection writes a full device frame (black elsewhere).
        # Distinct Hue fixtures have independent writers on one shared Bridge.
        required = {device_id for device_id, _, _ in plan.routes}
        with self._lock:
            self._check_available(required)
        devices_in_order = bind_outputs(plan.routes, devices, blackout_unselected=blackout_unselected)
        outputs = []
        for device, (_, count, pairs) in zip(devices_in_order, plan.routes, strict=True):
            stamp = stamps[device]
            with device._state_lock:
                if source.controller != "direct" and source.priority_for(device._arbiter.policy) is None:
                    raise LayoutConflictError(f"Enable Sendspin in Live Sync for {device.name} first")
                if stamp != device._control_revision or not device.can_accept_source(source):
                    raise LayoutConflictError(f"{device.name} is busy, unavailable or manually turned off")
                slots: list[int | None] = [None] * count
                for sample, slot in pairs:
                    slots[slot] = sample
                outputs.append(Output(device, stamp, FramePacer(device.stream_fps), slots))
        target = selection.id if isinstance(selection, DisplaySelection) else (
            "space:" + selection if isinstance(selection, str) else None
        )
        session = _Session(self._spaces, source, plan, outputs, bound, provider, target)
        session.on_off = on_off
        # Admission is atomic even if two plans passed preflight together.
        # No device locks, driver calls or worker joins under the registry lock.
        with self._lock:
            self._retire_finished()
            self._check_available(required)
            # Named external destinations have their own admission path.
            control = self._spaces.displays.manager.control
            if self._target_id is None:
                control.register(session, [o.device for o in outputs], target, "playback")
            else:
                control.admit_external(session, devices_in_order)
            self._sessions[key] = session
            try:
                return session.start()
            except BaseException:
                control.retire(session)
                del self._sessions[key]
                raise

    def _listeners(self, source: str) -> list[tuple[_Session, _Subscription]]:
        with self._lock:
            return [(s, sub) for s in self._sessions.values() if not s.done.is_set()
                    and (sub := s.subscription) and sub.provider == source]

    def route_audio(self, audio: AudioState, source: str, now: float) -> set[str]:
        reserved: set[str] = set()
        for session, sub in self._listeners(source):
            reserved.update(session.feed(sub, audio, now))
        return reserved

    def update_inputs(self, key: str, provider: str | None, guard: str) -> dict:
        return self._lookup(key).update_inputs(provider, guard)

    def reset_track(self, source: str) -> bool:
        reset = False
        for session, _ in self._listeners(source):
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
        for session, _ in self._listeners(source):
            session.set_music_effect(effect, speed_mps, origin_id, style)

    def pause_audio(self, source: str) -> None:
        paused = [s.request_pause(sub) for s, sub in self._listeners(source)]
        for event in paused:
            if event is not None:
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
