"""Bounded delivery of engine state changes from worker threads to one reader."""

from __future__ import annotations

import asyncio
from collections import deque
from copy import deepcopy
from threading import Lock
from typing import Any

from .._async import post_to_loop


def live_display(state: dict[str, Any]) -> dict[str, Any]:
    """Project one captured state without resolving a possibly replaced target."""
    local_id = state["id"]
    assembly = "display_id" in state
    row = dict(state)
    row["id"] = row.pop("display_id") if assembly else "device:" + local_id
    row["local_id"] = local_id
    row["kind"] = "assembly" if assembly else "device"
    return row


class EventBuffer:
    """Keep at most one wakeup and 64 pending changes for a subscriber."""

    _LIMIT = 64

    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._ready = asyncio.Event()
        self._lock = Lock()
        self._pending: deque[dict[str, Any]] = deque()
        self._resync = False
        self._waiting = False
        self.closed = False

    def post(self, event: dict[str, Any]) -> None:
        """Called from any producer thread. Never wait on the consumer."""
        with self._lock:
            if self.closed or self._resync:
                return
            if len(self._pending) == self._LIMIT:
                # A partial backlog could leave the reader permanently stale.
                # Drop it and request a snapshot on the next read.
                self._pending.clear()
                self._resync = True
                return
            self._pending.append(deepcopy(event))
            if self._waiting:
                self._waiting = False
                post_to_loop(self._loop, self._ready.set)

    async def receive(self) -> dict[str, Any] | None:
        """Return None when the reader needs a snapshot or the buffer closed."""
        if asyncio.get_running_loop() is not self._loop:
            raise RuntimeError("Read events on the loop that started the engine")
        while True:
            with self._lock:
                if self.closed or self._resync:
                    self._resync = False
                    return None
                if self._pending:
                    return self._pending.popleft()
                self._ready.clear()
                self._waiting = True
            await self._ready.wait()

    def close(self) -> None:
        """Called on the owner loop. Release any reader waiting for a change."""
        with self._lock:
            self.closed = True
            self._pending.clear()
        self._ready.set()
