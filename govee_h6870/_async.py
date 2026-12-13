"""Async lifecycle helpers shared by the engine and input bridges."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

_T = TypeVar("_T")


async def drain(operation: Awaitable[_T]) -> _T:
    """Finish work before propagating even repeated cancellation to the owner.

    In particular, cancelling a to_thread awaitable cannot stop a worker
    already using a driver. Its result or error must be collected first.
    """
    task = asyncio.ensure_future(operation)
    cancelled = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            if cancelled is None:
                cancelled = exc
    result = task.result()
    if cancelled is not None:
        raise cancelled
    return result


def post_to_loop(loop: asyncio.AbstractEventLoop, callback: Callable[[], None]) -> None:
    """A worker can hold the loop reference past the end of its lifetime."""
    try:
        loop.call_soon_threadsafe(callback)
    except RuntimeError:
        if not loop.is_closed():
            raise
