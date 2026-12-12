"""Supervise one local animation without coupling its clock to a device driver."""

from __future__ import annotations

from dataclasses import dataclass
import threading
from typing import Callable, Literal

from .pacing import FramePacer


StreamEvent = Literal["running", "ended", "failed"]


@dataclass
class StreamStatus:
    errors: int = 0
    last_error: str | None = None
    failed_members: tuple[str, ...] = ()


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

    def report_members(self, failed: tuple[str, ...]) -> None:
        """Publish partial failures and recoveries only when the set changes."""
        if self.status.failed_members != failed:
            new_failures = set(failed).difference(self.status.failed_members)
            reason = f"FrameDeliveryError: {FrameDeliveryError(failed)}" if new_failures else None
            self._update("running", error=reason, members=failed)

    def run(self, step: Callable[[float], float | None]) -> None:
        """A step returns the next output deadline, or None to finish normally."""
        deadline = 0.0
        failures = 0
        while (elapsed := self.pacer.wait_for_frame(not_before=deadline)) is not None:
            try:
                next_time = step(elapsed)
            except Exception as exc:
                failures += 1
                terminal = not isinstance(exc, OSError) or failures >= 3
                members = exc.members if isinstance(exc, FrameDeliveryError) else ()
                self._update("failed" if terminal else "running", error=f"{type(exc).__name__}: {exc}", members=members)
                if terminal:
                    return
                # Retry I/O on a fresh frame, retaining interruptible waits.
                deadline = self.pacer.now() + 0.05 * failures
                continue
            if next_time is None:
                self._update("ended")
                return
            failures = 0
            deadline = next_time
