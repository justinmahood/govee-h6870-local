"""One shared animation clock, with independently paced physical outputs."""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time

from ..rendering import Frame
from ..rendering.spatial import EffectRenderer
from .arbiter import FrameSource
from .device_manager import ManagedDevice
from .pacing import FramePacer
from .placement import LayoutConflictError
from .spaces import WAVE, SpacePlan, SpaceStore
from .streaming import StreamEvent, StreamRunner


class _Timeline:
    """Sample once per tick on demand. A late driver always gets the latest frame."""

    def __init__(self, render: EffectRenderer, fps: int) -> None:
        self._render = render
        self._fps = fps
        self._lock = threading.Lock()
        self._origin = time.monotonic()
        self._tick = -1
        self._frame: Frame = ()

    def sample(self) -> Frame:
        with self._lock:
            tick = int((time.monotonic() - self._origin) * self._fps)
            if tick != self._tick:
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


class _Session:
    def __init__(self, spaces: SpaceStore, source: FrameSource, plan: SpacePlan, outputs: list[_Output],
                 effect: str, speed_mps: float | None, render: EffectRenderer) -> None:
        self._manager = spaces.displays.manager
        self.source = source
        self._outputs = outputs
        self._timeline = _Timeline(render, max(o.device.max_fps for o in outputs))
        self._lock = threading.RLock()
        self.done = threading.Event()
        self._remaining = len(outputs)
        self._state = "starting"
        self._error: str | None = None
        self._display_ids = [key for key, _ in plan.spans]
        self._effect = effect
        self._speed = (speed_mps or 1.0) if effect == WAVE else None
        self._label = f"Wave · {self._speed:g} m/s" if self._speed else effect

    def status(self) -> dict:
        with self._lock:
            return {"state": self._state, "session_id": self.source.session_id,
                    "display_ids": list(self._display_ids), "effect": self._effect,
                    "speed_mps": self._speed, "error": self._error,
                    "frames": {o.device.id: o.frames for o in self._outputs}}

    def _publish(self, state: str) -> None:
        self._state = state
        self._manager.broadcast("space_playback_update", self.status())

    def start(self) -> dict:
        with self._lock:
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

    def _cancel(self, error: str | None = None) -> None:
        with self._lock:
            if self.done.is_set():
                return
            self._error = self._error or error
            if self._state != "stopping":
                for output in self._outputs:
                    output.pacer.stop()
                self._publish("stopping")

    def stop(self) -> dict:
        self._cancel()
        self.done.wait()
        return self.status()

    def _finish(self) -> None:
        self._publish("failed" if self._error else "stopped")
        self.done.set()

    def _run(self, output: _Output) -> None:
        device, pacer = output.device, output.pacer
        key = self.source.session_id

        def report(event: StreamEvent) -> None:
            if event == "failed":
                self._cancel(f"Playback failed on {device.name}")

        def sample() -> Frame | None:
            if pacer.stopped:
                return None
            colors = self._timeline.sample()
            return [colors[i] if i is not None else (0, 0, 0) for i in output.slots]

        def step(_elapsed: float) -> float | None:
            # Never hold the timeline or session lock across device I/O.
            try:
                delivered = device.push_playback_frame(
                    sample, self.source, self._label, output.revision, first=not output.frames, pacer=pacer,
                )
            except OSError:
                # Only retry established streams. A first failure may be a busy bridge.
                if output.frames:
                    raise
                if not pacer.stopped:
                    self._cancel(f"Could not start playback on {device.name}")
                return None
            if delivered is None:
                if not pacer.stopped:
                    self._cancel(f"Control changed on {device.name}")
                return None
            output.revision, deadline = delivered
            pacer.fps = device.stream_fps
            with self._lock:
                output.frames += 1
                if output.frames == 1 and self._state == "starting" and all(o.frames for o in self._outputs):
                    self._publish("playing")
            return deadline

        try:
            StreamRunner(pacer, self._lock, report).run(step)
        finally:
            try:
                device.release_realtime_source(key)
            except Exception:
                self._cancel(f"Could not restore {device.name}")
            with self._lock:
                self._remaining -= 1
                if not self._remaining:
                    self._finish()


class SpacePlayback:
    """Own the current session independently of any one client or browser tab."""

    def __init__(self, spaces: SpaceStore) -> None:
        self._spaces = spaces
        self._lock = threading.Lock()
        self._session: _Session | None = None

    def status(self) -> dict:
        with self._lock:
            return self._session.status() if self._session else {"state": "idle"}

    def _check_idle(self) -> None:
        if self._session and not self._session.done.is_set():
            raise LayoutConflictError("Stop the current playback first")

    def start(self, key: str, selection: str | dict, revision: str, effect: str,
              speed_mps: float | None, blackout_unselected: bool) -> dict:
        if not isinstance(revision, str) or not revision:
            raise ValueError("Provide the space catalog revision")
        if type(blackout_unselected) is not bool:
            raise ValueError("Expected a boolean for blackout_unselected")
        with self._lock:
            self._check_idle()
        # Pin the original handles before compilation. Removal closes the old
        # handle, even if a different controller is given the same ID.
        devices = {d.id: (d, d._control_revision) for d in self._spaces.displays.manager.ordered_devices()}
        plan = self._spaces.compile(selection, revision)
        render = plan.renderer(effect, speed_mps=speed_mps)
        source = FrameSource("space", key, override="stream")
        outputs = []
        for device_id, count, pairs in plan.routes:
            if len(pairs) != count and not blackout_unselected:
                raise ValueError("Include every output or explicitly allow unselected lights to go dark")
            if device_id not in devices:
                raise LayoutConflictError("Outputs changed. Reload before playing.")
            device, stamp = devices[device_id]
            with device._state_lock:
                if stamp != device._control_revision or not device.can_accept_source(source):
                    raise LayoutConflictError(f"{device.name} is busy, unavailable or manually turned off")
                slots: list[int | None] = [None] * count
                for sample, slot in pairs:
                    slots[slot] = sample
                outputs.append(_Output(device, stamp, FramePacer(device.stream_fps), slots))
        with self._lock:
            self._check_idle()
            self._session = _Session(self._spaces, source, plan, outputs, effect, speed_mps, render)
            return self._session.start()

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
