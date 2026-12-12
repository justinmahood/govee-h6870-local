"""Monotonic pacing for a single locally rendered stream."""

from __future__ import annotations

import math
import threading
import time
from typing import Callable


class FramePacer:
    """One worker consumes ticks. Other threads can change its rate or stop it."""

    def __init__(self, fps: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        if fps <= 0:
            raise ValueError("Frame rate must be positive")
        self._clock = clock
        self._changed = threading.Condition()
        self._stopped = False
        self._fps = fps
        self._started: float | None = None
        self._last_start = 0.0
        self._last_deadline = 0.0
        self._last_fps = fps

    @property
    def fps(self) -> int:
        with self._changed:
            return self._fps

    @fps.setter
    def fps(self, value: int) -> None:
        if value <= 0:
            raise ValueError("Frame rate must be positive")
        with self._changed:
            if self._fps != value:
                self._fps = value
                self._changed.notify_all()

    @property
    def stopped(self) -> bool:
        with self._changed:
            return self._stopped

    def stop(self) -> None:
        with self._changed:
            self._stopped = True
            self._changed.notify_all()

    def wait_for_frame(self, *, not_before: float = 0.0) -> float | None:
        """Return animation seconds since the first tick, or None on cancellation.

        An output can supply its earliest next write time on the same monotonic
        clock. The caller renders and writes outside the condition lock.
        """
        with self._changed:
            now = self._clock()
            fps = self._fps
            deadline = now
            if self._started is not None:
                # Advance from the scheduled time to avoid accumulating timer jitter.
                fps = self._last_fps
                interval = 1.0 / fps
                deadline = self._last_deadline + interval
                if deadline < now:
                    # Skip slots lost to slow rendering or I/O instead of replaying them.
                    deadline += math.ceil((now - deadline) / interval) * interval

            while not self._stopped:
                if self._started is not None and fps != self._fps:
                    # Only the most recent frame matters when the rate changes.
                    fps = self._fps
                    deadline = max(now, self._last_start + 1.0 / fps)
                deadline = max(deadline, not_before)
                if now >= deadline:
                    if self._started is None:
                        self._started = now
                    self._last_start = now
                    # After a long suspension the old phase could put the next
                    # tick almost on top of this one. Start a fresh interval.
                    self._last_deadline = now if now - deadline >= 1.0 / fps else deadline
                    self._last_fps = self._fps
                    return now - self._started
                self._changed.wait(deadline - now)
                now = self._clock()
            return None
