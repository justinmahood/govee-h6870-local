"""Supervise one local animation without coupling its clock to a device driver."""

from __future__ import annotations

from dataclasses import dataclass, field
import threading
from typing import Callable, Literal

from .pacing import FramePacer


StreamEvent = Literal["running", "ended", "failed"]


@dataclass
class FrameStats:
    """Sender completion times. No driver references or per-frame events."""
    frames: int = 0
    delivery_errors: int = 0
    first_frame_ms: int | None = None
    max_gap_ms: int | None = None
    last: float | None = None

    def snapshot(self) -> dict:
        return dict(frames=self.frames, first_frame_ms=self.first_frame_ms, max_gap_ms=self.max_gap_ms,
                    delivery_errors=self.delivery_errors)

    def delivered(self, now: float, origin: float) -> None:
        if self.last is None:
            self.first_frame_ms = round((now - origin) * 1000)
        else:
            self.max_gap_ms = max(self.max_gap_ms or 0, round((now - self.last) * 1000))
        self.last = now
        self.frames += 1


@dataclass
class StreamStatus:
    errors: int = 0
    last_error: str | None = None
    failed_members: tuple[str, ...] = ()
    outputs: dict[str, FrameStats] = field(default_factory=dict)

    def delivery(self) -> dict[str, dict]:
        return {key: stats.snapshot() for key, stats in self.outputs.items()}


class FrameDeliveryError(OSError):
    def __init__(self, members: tuple[str, ...]) -> None:
        self.members = members
        super().__init__(f"Frame delivery failed for {', '.join(members)}")


class StreamRunner:
    """Run a paced step until cancelled, exhausted or permanently failed."""

    def __init__(
        self, pacer: FramePacer, state_lock: threading.RLock, publish: Callable[[StreamEvent], None]
    ) -> None:
        self.pacer = pacer
        self.status = StreamStatus()
        self._lock = state_lock
        self._publish = publish

    def _update(self, event: StreamEvent, *, error: str | None = None, members: tuple[str, ...] = ()) -> None:
        # A command can hold the state lock while stopping and joining this
        # worker. Never block that command or publish into its replacement.
        while not self.pacer.stopped:
            if not self._lock.acquire(timeout=0.02):
                continue
            try:
                if self.pacer.stopped:
                    return
                if error:
                    self.status.errors += 1
                    self.status.last_error = error
                self.status.failed_members = members
                self._publish(event)
                return
            finally:
                self._lock.release()

    def finish(self, error: str | None) -> None:
        """Publish group completion after all independent writers have drained."""
        # Per-writer delivery failures have already been counted by report_members.
        self._update("failed" if error else "ended",
                     error=error if error != self.status.last_error else None,
                     members=self.status.failed_members)

    def report_members(self, failed: tuple[str, ...], *, error: str | None = None) -> None:
        """Count each failed attempt and publish the current set on recovery."""
        if error or self.status.failed_members != failed:
            new_failures = set(failed).difference(self.status.failed_members)
            reason = error or (f"FrameDeliveryError: {FrameDeliveryError(failed)}" if new_failures else None)
            self._update("running", error=reason, members=failed)

    def run(self, step: Callable[[float], float | None], *,
            retry_delays: tuple[float, ...] = (0.05, 0.10)) -> None:
        """Retry consecutive I/O failures on fresh frames until the delay budget runs out."""
        deadline = 0.0
        failures = 0
        while (elapsed := self.pacer.wait_for_frame(not_before=deadline)) is not None:
            try:
                next_time = step(elapsed)
            except Exception as exc:
                failures += 1
                terminal = not isinstance(exc, OSError) or failures > len(retry_delays)
                members = exc.members if isinstance(exc, FrameDeliveryError) else ()
                self._update("failed" if terminal else "running", error=f"{type(exc).__name__}: {exc}", members=members)
                if terminal:
                    return
                # Retry I/O on a fresh frame, retaining interruptible waits.
                deadline = self.pacer.now() + retry_delays[failures - 1]
                continue
            if next_time is None:
                self._update("ended")
                return
            failures = 0
            deadline = next_time
