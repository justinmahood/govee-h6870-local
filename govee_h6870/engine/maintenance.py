"""Background device maintenance shared by the server and embedded engines."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
import logging
import math

from .._async import drain, post_to_loop
from .device_manager import DeviceManager, H6870Device

_LOGGER = logging.getLogger(__name__)


@asynccontextmanager
async def maintain_devices(
    manager: DeviceManager,
    *,
    lease_interval: float = 0.25,
    status_interval: float = 15.0,
    readback_delay: float = 0.2,
) -> AsyncIterator[None]:
    """Run independent timers and coalesce readbacks requested from worker threads."""
    for value in (lease_interval, status_interval, readback_delay):
        if isinstance(value, bool) or not math.isfinite(value):
            raise ValueError("Maintenance intervals must be finite numbers")
    if lease_interval <= 0 or status_interval <= 0 or readback_delay < 0:
        raise ValueError("Maintenance needs positive intervals and a nonnegative readback delay")
    if manager.request_readback is not None:
        raise RuntimeError("Device readback already has an owner")
    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()
    wake = asyncio.Event()
    pending: dict[H6870Device, float] = {}

    def enqueue(device: H6870Device) -> None:
        if not stopped.is_set():
            pending[device] = loop.time() + readback_delay
            wake.set()

    def request_readback(device: H6870Device) -> None:
        if not stopped.is_set():
            post_to_loop(loop, lambda: enqueue(device))

    async def delay(seconds: float) -> bool:
        """Return true when the interval elapsed, false when shutdown interrupted it."""
        try:
            await asyncio.wait_for(stopped.wait(), seconds)
        except TimeoutError:
            return not stopped.is_set()
        return False

    async def visit(devices: list[H6870Device], action: Callable[[H6870Device], None]) -> None:
        for device in devices:
            if stopped.is_set():
                return
            if manager.devices.get(device.id) is not device:
                continue
            try:
                await asyncio.to_thread(action, device)
            except Exception:
                _LOGGER.exception("Device maintenance failed for %s", device.id)

    async def periodic(seconds: float, action: Callable[[H6870Device], None]) -> None:
        while await delay(seconds):
            await visit(manager.ordered_devices(), action)

    async def read_after_commands() -> None:
        while not stopped.is_set():
            if not pending:
                wake.clear()
                await wake.wait()
                continue
            # Only this loop edits pending. Later writes can push a deadline
            # back, but cannot introduce an earlier one than the current min.
            device = min(pending, key=pending.__getitem__)
            remaining = pending[device] - loop.time()
            if remaining > 0:
                await delay(remaining)
                continue
            del pending[device]
            await visit([device], lambda dev: dev.poll_status_once(after_command=True))

    manager.request_readback = request_readback
    tasks = (
        asyncio.create_task(periodic(lease_interval, lambda dev: dev.expire_source()), name="strand-leases"),
        asyncio.create_task(periodic(status_interval, lambda dev: dev.poll_status_once()), name="strand-status"),
        asyncio.create_task(read_after_commands(), name="strand-command-readback"),
    )
    try:
        yield
    finally:
        stopped.set()
        wake.set()
        try:
            # Keep ownership until every worker has finished, even if another
            # fails or the task requesting shutdown is cancelled.
            await drain(asyncio.gather(*tasks, return_exceptions=True))
            for task in tasks:
                task.result()
        finally:
            if manager.request_readback is request_readback:
                manager.request_readback = None
