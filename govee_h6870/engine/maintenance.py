"""Background device maintenance shared by the server and embedded engines."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
import logging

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
    if lease_interval <= 0 or status_interval <= 0 or readback_delay < 0:
        raise ValueError("Maintenance needs positive intervals and a nonnegative readback delay")
    if manager.request_readback is not None:
        raise RuntimeError("Device readback already has an owner")
    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()
    wake = asyncio.Event()
    pending: dict[H6870Device, None] = {}

    def enqueue(device: H6870Device) -> None:
        if not stopped.is_set():
            pending[device] = None
            wake.set()

    def request_readback(device: H6870Device) -> None:
        if not stopped.is_set():
            loop.call_soon_threadsafe(enqueue, device)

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
            await wake.wait()
            if not await delay(readback_delay):
                return
            batch = list(pending)
            pending.clear()
            wake.clear()
            await visit(batch, lambda device: device.poll_status_once(after_command=True))

    manager.request_readback = request_readback
    tasks = (
        asyncio.create_task(periodic(lease_interval, lambda dev: dev.expire_source()), name="strand-leases"),
        asyncio.create_task(periodic(status_interval, lambda dev: dev.poll_status_once()), name="strand-status"),
        asyncio.create_task(read_after_commands(), name="strand-command-readback"),
    )
    try:
        yield
    finally:
        manager.request_readback = None
        stopped.set()
        wake.set()
        # Cancelling to_thread would leave work running against a closing driver.
        await asyncio.gather(*tasks)
