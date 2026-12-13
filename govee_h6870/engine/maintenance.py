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

# Delay after each unsatisfactory reply. Leave the shared reply port free
# between attempts so other strands can confirm their own commands.
_READBACK_RETRY_DELAYS = (0.35, 0.75)


@asynccontextmanager
async def maintain_devices(
    manager: DeviceManager,
    *,
    lease_interval: float = 0.25,
    status_interval: float = 15.0,
    readback_delay: float = 0.2,
    running: Callable[[], bool] = lambda: True,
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
    pending: dict[H6870Device, tuple[float, int, int]] = {}

    def enqueue(device: H6870Device, generation: int) -> None:
        if not stopped.is_set() and generation == device._readback_generation:
            pending[device] = (loop.time() + readback_delay, 0, generation)
            wake.set()

    def request_readback(device: H6870Device) -> None:
        if not stopped.is_set():
            # The writer still holds the strand lock here. The loop may
            # receive this callback after another command has superseded it.
            generation = device._readback_generation
            post_to_loop(loop, lambda: enqueue(device, generation))

    async def delay(seconds: float) -> bool:
        """Return true when the interval elapsed, false when shutdown interrupted it."""
        try:
            await asyncio.wait_for(stopped.wait(), seconds)
        except TimeoutError:
            return not stopped.is_set()
        return False

    async def visit(device: H6870Device, action: Callable[[H6870Device], bool | None]) -> bool | None:
        if stopped.is_set() or manager.devices.get(device.id) is not device:
            return None
        try:
            return await asyncio.to_thread(action, device)
        except Exception:
            _LOGGER.exception("Device maintenance failed for %s", device.id)
            return None

    async def periodic(seconds: float, action: Callable[[H6870Device], bool | None]) -> None:
        while await delay(seconds):
            for device in manager.ordered_devices():
                if stopped.is_set():
                    return
                await visit(device, action)

    async def expire_group_speech() -> None:
        # Groups can be armed even if Sendspin never delivers a frame.
        while await delay(lease_interval):
            for group in manager.ordered_groups():
                if stopped.is_set():
                    return
                if manager.groups.get(group.id) is not group:
                    continue
                try:
                    if group.needs_speech_maintenance():
                        await asyncio.to_thread(group.prepare_speech)
                except Exception:
                    _LOGGER.exception("Speech expiry failed for group %s", group.id)

    def check_command(device: H6870Device, generation: int, last: bool) -> bool | None:
        settled = device.poll_status_once(after_command=True, final_attempt=last, expected_generation=generation)
        if last and settled is False:
            device._recover_command(
                generation, lambda: not stopped.is_set() and running() and manager.devices.get(device.id) is device,
            )
        return settled

    async def read_after_commands() -> None:
        while not stopped.is_set():
            wake.clear()
            if not pending:
                await wake.wait()
                continue
            device = min(pending, key=pending.__getitem__)
            deadline, attempt, generation = pending[device]
            remaining = deadline - loop.time()
            if remaining > 0:
                # A fresh command can be due before an existing retry.
                try:
                    await asyncio.wait_for(wake.wait(), remaining)
                except TimeoutError:
                    pass
                continue
            del pending[device]
            last = attempt == len(_READBACK_RETRY_DELAYS)
            settled = await visit(device, lambda dev: check_command(dev, generation, last))
            # A write during I/O owns a fresh deadline and retry budget.
            if settled is False and device not in pending and not last:
                pending[device] = (loop.time() + _READBACK_RETRY_DELAYS[attempt], attempt + 1, generation)

    manager.request_readback = request_readback
    tasks = (
        asyncio.create_task(periodic(lease_interval, lambda dev: dev.expire_source()), name="strand-leases"),
        asyncio.create_task(periodic(status_interval, lambda dev: dev.poll_status_once()), name="strand-status"),
        asyncio.create_task(expire_group_speech(), name="group-speech"),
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
