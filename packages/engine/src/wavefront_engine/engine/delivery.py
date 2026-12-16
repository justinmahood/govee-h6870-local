"""Shared animation clock and independent output writers for all Wavefront playback."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import logging
import threading
import time
from typing import TYPE_CHECKING

from ..devices import StreamUnavailableError
from ..rendering import Frame
from ..rendering.audio import AudioState
from ..rendering.spatial import EffectRenderer
from .animations import Animation, WAVE
from .arbiter import FrameSource
from .control import OneWaySession
from .pacing import FramePacer
from .programs import Program
from .streaming import FrameDeliveryError, FrameStats, StreamEvent, StreamRunner

if TYPE_CHECKING:
    from .device_manager import ManagedDevice
    from .display_runtime import ManagedDisplay


_LOGGER = logging.getLogger(__name__)
AUDIO_TIMEOUT = 2.5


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
        self._live = False

    @property
    def deadline(self) -> float | None:
        duration = self._program.duration
        return None if duration is None else self._origin + duration

    def push(self, audio: AudioState, now: float) -> None:
        with self._lock:
            if self._program.observe:
                self._program.observe(audio, now - self._origin)
            self._audio = audio

    def push_live(self, program: Program | None, audio: AudioState) -> None:
        """Publish settings with the sample. Writers already on a tick share its frame."""
        with self._lock:
            self._live = True
            if program is not None:
                self._program = program
            # A short edge may be followed by another packet before the next
            # output tick. Keep it once without retaining a queue of old frames.
            last = self._audio
            if last and (last.peak_flash > audio.peak_flash or last.downbeat_flash > audio.downbeat_flash):
                audio = replace(audio, peak_flash=max(audio.peak_flash, last.peak_flash),
                                downbeat_flash=max(audio.downbeat_flash, last.downbeat_flash))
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
                # The automatic renderer keeps envelopes across admissions and
                # uses the monotonic timebase of the incoming bridge.
                self._frame = self._program.sample(now if self._live else elapsed, self._audio)
                if self._live and self._audio and (self._audio.peak_flash or self._audio.downbeat_flash):
                    self._audio = replace(self._audio, peak_flash=0., downbeat_flash=0.)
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

    def sampler(self, output: Output) -> Callable[[], Frame]:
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

        return sample

    def drive(self, output: Output, runner: StreamRunner, deliver: Callable[[Callable[[], Frame]], float | None],
              retries: tuple[float, ...] = (0.05, 0.10)) -> None:
        sample = self.sampler(output)
        runner.run(lambda _: deliver(sample), retry_delays=retries)


class LiveSession(FrameSession):
    """A Live Sync binding keeps its first accepted leases until release or a gap.

    The first frame settles arbitration synchronously so an unclaimed member
    can still fall back to individual playback. Later samples only update the
    timeline. Each writer checks its exact admission under the device lock.
    """

    def __init__(self, program: Program, outputs: list[Output], request: FrameSource, label: str,
                 audio: AudioState, *, on_idle: Callable[[LiveSession], None] | None = None) -> None:
        super().__init__(program, outputs, clock=time.monotonic)
        self.request = request
        self.label = label
        self._on_idle = on_idle
        self.control = (None if request.override else
                        OneWaySession(request, tuple(o.device for o in outputs), label))
        self._retired = False
        self._started = time.monotonic()
        self._timeline.push_live(program, audio)
        self._until = self._started + AUDIO_TIMEOUT
        # Render outside device locks. A mapper or speech request arriving
        # during the first render must still be able to veto admission.
        self._timeline.sample()

    def stop(self) -> None:
        # The caller releases or replaces these leases under the device locks.
        self._retired = True
        for output in self._outputs:
            output.pacer.stop()

    def owns(self, device: ManagedDevice) -> bool:
        return not self._retired and any(
            o.device is device and device._live_output is o and not o.pacer.stopped for o in self._outputs
        )

    def feed(self, program: Program | None, audio: AudioState, request: FrameSource, label: str,
             devices: list[ManagedDevice]) -> bool:
        if self._retired or request != self.request or label != self.label or len(devices) != len(self._outputs):
            return False
        with self._lock:
            if time.monotonic() >= self._until:
                return False
            if not all(o.device is d and d._live_output is o and not o.pacer.stopped
                       for o, d in zip(self._outputs, devices)):
                return False
            self._until = time.monotonic() + AUDIO_TIMEOUT
            self._timeline.push_live(program, audio)
            return True

    def admit(self, index: int, device: ManagedDevice) -> bool:
        output = self._outputs[index]
        if not device.admit_music(output, self.sampler(output), self.request, self.label, self.control):
            return False
        output.stats.delivered(time.monotonic(), self._started)
        try:
            self.start_writer(output)
        except RuntimeError:
            device.finish_music(output, self.request)
            raise
        return True

    def _run(self, output: Output) -> None:
        device = output.device
        pacer = output.pacer

        def step(sample: Callable[[], Frame]) -> float | None:
            with self._lock:
                if time.monotonic() >= self._until:
                    pacer.stop()
                    return None
            # The first delivery was made during admission.
            deadline = device.next_frame_time(self.request.session_id)
            if deadline > pacer.now():
                return deadline
            sample()
            try:
                deadline = device.continue_music(output, sample, self.request, self.label)
            except OSError:
                output.stats.delivery_errors += 1
                raise
            if deadline is not None:
                output.stats.delivered(time.monotonic(), self._started)
            return deadline

        runner = StreamRunner(pacer, self._lock, lambda _: None)
        try:
            self.drive(output, runner, step)
        finally:
            # A terminal error or an input gap can retire a single output.
            # Never release a successor reusing the same source name.
            if not self._retired:
                try:
                    device.finish_music(output, self.request, runner.status.last_error)
                except OSError as exc:
                    _LOGGER.warning("Music restore failed for %s: %s", device.id, exc)
                finally:
                    if self._on_idle:
                        self._on_idle(self)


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
