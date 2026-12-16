"""Deterministic lock contention for runtime and HTTP lifecycle tests."""

from contextlib import contextmanager
import threading
from unittest.mock import patch


@contextmanager
def pause_before_first_lock(owner):
    """Pause one worker immediately before taking the real registration or target lock."""
    lock = owner._state_lock
    waiting, resume = threading.Event(), threading.Event()

    def pause():
        if not waiting.is_set():
            waiting.set()
            if not resume.wait(3):
                raise TimeoutError("test did not release worker")

    def acquire(*args, **kwargs):
        pause()
        return lock.acquire(*args, **kwargs)

    def enter():
        pause()
        return lock.__enter__()

    with patch.object(owner, "_state_lock") as gate:
        gate.acquire.side_effect = acquire
        gate.release.side_effect = lock.release
        gate.__enter__.side_effect = enter
        gate.__exit__.side_effect = lock.__exit__
        try:
            yield waiting
        finally:
            resume.set()
