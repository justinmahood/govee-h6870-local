"""Monotonic pacing for a single locally rendered stream."""

from __future__ import annotations

import math
import threading
import time
from typing import Callable


def _validate_fps(fps: int) -> None:
    if isinstance(fps, bool) or not math.isfinite(fps) or fps <= 0:
        raise ValueError("Frame rate must be finite and positive")


class FramePacer:
    """One worker consumes ticks. Other threads can change its rate or stop it."""

    def __init__(self, fps: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        _validate_fps(fps)
        self._clock = clock
        self._changed = threading.Condition()
        self._stopped = False
        self._fps = fps
        self._started: float | None = None
        self._last_start = 0.0
        self._last_deadline = 0.0
        self._last_fps = fps

    def now(self) -> float:
        """Return a timestamp in the same timebase as wait_for_frame."""
        return self._clock()

    @property
    def fps(self) -> int:
        with self._changed:
            return self._fps

    @fps.setter
    def fps(self, value: int) -> None:
        _validate_fps(value)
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
            fps = self._last_fps
            deadline = now
            if self._started is not None:
                # Preserve cadence through small wakeup delays. If rendering ran
                # past the next deadline, start immediately with a fresh interval.
                deadline = max(now, self._last_deadline + 1.0 / fps)

            while not self._stopped:
                if fps != self._fps:
                    fps = self._fps
                    if self._started is not None:
                        deadline = max(now, self._last_start + 1.0 / fps)
                deadline = max(deadline, not_before)
                if now >= deadline:
                    if self._started is None:
                        self._started = deadline = now
                    elif now - deadline >= 1.0 / fps:
                        # A long suspension must not trigger a catch-up burst.
                        deadline = now
                    self._last_start = now
                    self._last_deadline = deadline
                    self._last_fps = fps
                    return now - self._started
                self._changed.wait(deadline - now)
                now = self._clock()
            return None
