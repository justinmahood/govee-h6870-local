"""Shared animation clock and independent output writers for all Wavefront playback."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import threading
import time
from typing import TYPE_CHECKING

from ..devices import StreamUnavailableError
from ..rendering import Frame
from ..rendering.audio import AudioState, SpatialMusicRenderer
from ..rendering.spatial import EffectRenderer
from .animations import Animation, WAVE
from .pacing import FramePacer
from .streaming import FrameDeliveryError, StreamEvent, StreamRunner

if TYPE_CHECKING:
    from .device_manager import ManagedDevice


class Timeline:
    """Sample once per tick on demand. A late driver always gets the latest frame."""

    def __init__(self, render: EffectRenderer | SpatialMusicRenderer, fps: int, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._render = render
        self._fps = fps
        self._clock = clock
        self._lock = threading.Lock()
        self._origin = self._clock()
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
                self._origin = self._clock()
            self._tick = -1

    def set_music_renderer(self, render: SpatialMusicRenderer) -> None:
        with self._lock:
            self._render = render
            self._tick = -1

    def sample(self) -> Frame:
        with self._lock:
            now = self._clock()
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
class Output:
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


class FrameSession:
    """Each output pulls its own slots from the same sampled tick. No frame queue."""

    def __init__(self, render: EffectRenderer | SpatialMusicRenderer, outputs: list[Output], *,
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
                 send: Callable[[Output, Callable[[], Frame]], float | None], *, grouped: bool = False) -> None:
        self._grouped = grouped
        super().__init__(render, outputs, clock=monitor.pacer.now)
        self._monitor = monitor
        self._send = send
        self._error: str | None = None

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
            if self._grouped:
                self._monitor.finish(self._error)

    def _run(self, output: Output) -> None:
        def report(event: StreamEvent) -> None:
            if event == "failed":
                self._error = runner.status.last_error

        if not self._grouped:
            self.drive(output, self._monitor, lambda sample: self._send(output, sample))
            return

        def step(sample: Callable[[], Frame]) -> float | None:
            if self._error is not None:
                return None
            previous_frames = output.frames
            try:
                deadline = self._send(output, sample)
            except OSError as exc:
                with self._lock:
                    output.failed = True
                    output.delivery_errors += 1
                    failed = self._failed()
                    self._monitor.report_members(failed)
                    if not output.active or isinstance(exc, StreamUnavailableError):
                        self._error = f"Cannot deliver to {output.device.id}: {exc}"
                        return None
                # Retry only the failed writer. An exhausted writer ends the
                # entire run, just like a coordinated playback failure.
                raise FrameDeliveryError(failed) from exc
            if output.failed and output.frames > previous_frames:
                with self._lock:
                    output.failed = False
                    self._monitor.report_members(self._failed())
            return deadline

        runner = StreamRunner(output.pacer, self._lock, report)
        self.drive(output, runner, step, retries=(.15, .15))

    def _failed(self) -> tuple[str, ...]:
        return tuple(o.device.id for o in self._outputs if o.failed)
