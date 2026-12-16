"""Shared animation clock and independent output writers for all Wavefront playback."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import threading
import time
from typing import TYPE_CHECKING

from ..devices import StreamUnavailableError
from ..rendering import Frame
from ..rendering.audio import AudioState
from ..rendering.spatial import EffectRenderer
from .animations import Animation, WAVE
from .pacing import FramePacer
from .programs import Program
from .streaming import FrameDeliveryError, FrameStats, StreamEvent, StreamRunner

if TYPE_CHECKING:
    from .device_manager import ManagedDevice
    from .display_runtime import ManagedDisplay


class Timeline:
    """Sample once per tick on demand. A late driver always gets the latest frame."""

    def __init__(self, render: EffectRenderer | Program, fps: int, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._program = render if isinstance(render, Program) else Program(lambda t, _: render(t))
        self._fps = fps
        self._clock = clock
        self._lock = threading.Lock()
        self._origin = self._clock()
        self._tick = -1
        self._frame: Frame = ()
        self._audio: AudioState | None = None

    @property
    def deadline(self) -> float | None:
        duration = self._program.duration
        return None if duration is None else self._origin + duration

    def push(self, audio: AudioState, now: float) -> None:
        with self._lock:
            if self._program.observe:
                self._program.observe(audio, now - self._origin)
            self._audio = audio

    def reset(self, *, keep_stream: bool = False, neutral: bool = False, next_tick: bool = False) -> None:
        with self._lock:
            if self._program.reset:
                self._program.reset()
            if keep_stream and self._audio is not None:
                self._audio = AudioState(album_colors=self._audio.album_colors)
            else:
                self._audio = AudioState() if neutral else None
            if not next_tick:
                self._tick = -1

    def set_animation(self, render: Animation) -> Program:
        with self._lock:
            previous = self._program.animation
            if previous and previous.effect == render.effect != WAVE:
                previous.style = render.style
            else:
                self._program = Program.effect(render)
                self._origin = self._clock()
            self._tick = -1
            return self._program

    def set_program(self, program: Program) -> None:
        with self._lock:
            self._program = program
            self._tick = -1

    def sample(self) -> Frame:
        with self._lock:
            now = self._clock()
            tick = int((now - self._origin) * self._fps)
            if tick != self._tick:
                # Timestamped edges can arrive inside this tick. Rounding back
                # before an already observed beat would suppress the first pulse.
                elapsed = now - self._origin if self._program.observe else tick / self._fps
                self._frame = self._program.sample(elapsed, self._audio)
                self._tick = tick
            return self._frame


@dataclass
class Output:
    device: ManagedDevice
    revision: int
    pacer: FramePacer
    slots: list[int | None]
    stats: FrameStats = field(default_factory=FrameStats)
    active: bool = False
    sent: bool = False
    failed: bool = False
    replacing: bool = False


class FrameSession:
    """Each output pulls its own slots from the same sampled tick. No frame queue."""

    def __init__(self, render: EffectRenderer | Program, outputs: list[Output], *,
                 clock: Callable[[], float]) -> None:
        self._outputs = outputs
        self._lock = threading.RLock()
        self._timeline = Timeline(render, max(o.device.max_fps for o in outputs), clock=clock)

    def start_writer(self, output: Output) -> threading.Thread:
        writer = threading.Thread(target=self._run, args=(output,), daemon=True,
                                  name=f"playback-{output.device.id}")
        writer.start()
        return writer

    def _run(self, output: Output) -> None:
        raise NotImplementedError

    def drive(self, output: Output, runner: StreamRunner, deliver: Callable[[Callable[[], Frame]], float | None],
              retries: tuple[float, ...] = (0.05, 0.10)) -> None:
        # Hand off a sampler, never a queued frame. A reconnecting transport
        # can defer sampling until after its handshake.
        previous: Frame | None = None
        slots: Frame = ()

        def sample() -> Frame:
            nonlocal previous, slots
            colors = self._timeline.sample()
            if colors is not previous:
                slots = [colors[i] if i is not None else (0, 0, 0) for i in output.slots]
                previous = colors
            return slots

        runner.run(lambda _: deliver(sample), retry_delays=retries)


class DirectSession(FrameSession):
    """Local command lifetime, sharing the playback clock and per-output scheduling.

    The first writer owns completion. A command can signal every writer through
    one pacer, then join the entire group without joining under a session lock.
    """

    def __init__(self, render: EffectRenderer, outputs: list[Output], monitor: StreamRunner,
                 send: Callable[[Output, Callable[[], Frame]], float | None]) -> None:
        super().__init__(render, outputs, clock=monitor.pacer.now)
        self._monitor = monitor
        self._monitor.status.outputs = {o.device.id: o.stats for o in outputs}
        self._launched_at = monitor.pacer.now()
        self._send = send
        self._error: str | None = None

    def start(self, owner: ManagedDisplay | ManagedDevice, target_id: str) -> None:
        """Register the complete binding before any writer can reach hardware."""
        writer = threading.Thread(target=self.run, name=f"stream-{target_id}", daemon=True)
        owner._control.register(owner, [out.device for out in self._outputs], target_id, "stream")
        owner._stream_thread = writer
        owner._stream_status = self._monitor.status
        try:
            writer.start()
        except RuntimeError:
            owner._stream_thread = None
            owner._control.retire(owner)
            raise

    def run(self) -> None:
        writers = []
        try:
            for output in self._outputs[1:]:
                writers.append(self.start_writer(output))
            self._run(self._outputs[0])
        except Exception as exc:
            self._error = f"{type(exc).__name__}: {exc}"
        finally:
            for writer in writers:
                writer.join()
            self._monitor.finish(self._error)

    def _run(self, output: Output) -> None:
        def report(event: StreamEvent) -> None:
            if event == "failed":
                self._error = (self._monitor.status.last_error if output.failed
                               else runner.status.last_error)

        def step(sample: Callable[[], Frame]) -> float | None:
            if self._error is not None:
                return None
            output.sent = False
            try:
                deadline = self._send(output, sample)
            except OSError as exc:
                with self._lock:
                    output.failed = True
                    output.stats.delivery_errors += 1
                    failed = self._failed()
                    self._monitor.report_members(failed, error=f"Frame delivery failed on {output.device.id}")
                    if not output.active or isinstance(exc, StreamUnavailableError):
                        self._error = self._monitor.status.last_error
                        return None
                # Retry only the failed writer. An exhausted writer ends the
                # entire run, just like a coordinated playback failure.
                raise FrameDeliveryError(failed) from exc
            if output.sent:
                output.active = True
                output.stats.delivered(output.pacer.now(), self._launched_at)
            if output.failed and output.sent:
                with self._lock:
                    output.failed = False
                    self._monitor.report_members(self._failed())
            return deadline

        runner = StreamRunner(output.pacer, self._lock, report)
        self.drive(output, runner, step)

    def _failed(self) -> tuple[str, ...]:
        return tuple(o.device.id for o in self._outputs if o.failed)
