"""Background device maintenance shared by the server and embedded engines."""

from __future__ import annotations

from _thread import LockType
import asyncio
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from contextvars import copy_context
import logging
import math

from .._async import drain, post_to_loop
from .device_manager import DeviceManager, ManagedDevice

_LOGGER = logging.getLogger(__name__)

# Release the read lock between attempts so peers can confirm their own commands.
_READBACK_RETRY_DELAYS = (0.35, 0.75)
# Slow transports must leave the host's default executor available for commands and lease expiry.
_READBACK_WORKERS = 4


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
    pending: dict[ManagedDevice, tuple[float, int, int]] = {}
    reads = ThreadPoolExecutor(max_workers=_READBACK_WORKERS, thread_name_prefix="strand-readback")

    def enqueue(device: ManagedDevice, generation: int) -> None:
        if not stopped.is_set() and generation == device._readback_generation:
            pending[device] = (loop.time() + readback_delay, 0, generation)
            wake.set()

    def request_readback(device: ManagedDevice) -> None:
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

    async def visit(
        device: ManagedDevice, action: Callable[[ManagedDevice], bool | None], *,
        executor: ThreadPoolExecutor | None = None,
    ) -> bool | None:
        def run_if_current() -> bool | None:
            # A read may have waited for a worker through removal or shutdown.
            if stopped.is_set() or manager.devices.get(device.id) is not device:
                return None
            return action(device)

        try:
            return await loop.run_in_executor(executor, copy_context().run, run_if_current)
        except Exception:
            _LOGGER.exception("Device maintenance failed for %s", device.id)
            return None

    async def expire_leases() -> None:
        while await delay(lease_interval):
            for device in manager.ordered_devices():
                if stopped.is_set():
                    return
                await visit(device, lambda dev: dev.expire_source())

    async def poll_in_order(devices: list[ManagedDevice]) -> None:
        for device in devices:
            if stopped.is_set():
                return
            # Let a command's own probes observe its transition first.
            if device.capabilities.follow_external_state and (device in pending or device._readback_lock in busy):
                continue
            await visit(device, lambda dev: dev.poll_status_once(), executor=reads)

    async def poll_status(*, follow: bool) -> None:
        # Externally controlled lights get an immediate background read. An
        # offline bridge must not delay startup or another transport's timer.
        interval = min(status_interval, 2.0) if follow else status_interval
        immediate = follow
        while immediate or await delay(interval):
            immediate = False
            # Keep inventory order on each shared transport without allocating
            # a worker thread for every device waiting for the same lock.
            groups: dict[LockType, list[ManagedDevice]] = {}
            for device in manager.ordered_devices():
                if device._readback.enabled and device.capabilities.follow_external_state == follow:
                    groups.setdefault(device._readback_lock, []).append(device)
            async with asyncio.TaskGroup() as workers:
                for devices in groups.values():
                    workers.create_task(poll_in_order(devices))

    async def maintain_displays() -> None:
        # Displays can be armed even if Sendspin never delivers a frame.
        while await delay(lease_interval):
            for device in manager.ordered_devices():
                if device._control_changed.is_set():
                    await visit(device, lambda dev: dev.publish_control_changes())
            for display in manager.ordered_displays():
                if stopped.is_set():
                    return
                if manager.displays.get(display.display_id) is not display:
                    continue
                try:
                    if display.needs_member_refresh():
                        await asyncio.to_thread(display.publish_member_changes)
                    if display.needs_speech_maintenance():
                        await asyncio.to_thread(display.prepare_speech)
                except Exception:
                    _LOGGER.exception("Maintenance failed for display %s", display.id)

    def check_command(device: ManagedDevice, generation: int, last: bool) -> bool | None:
        settled = device.poll_status_once(after_command=True, final_attempt=last, expected_generation=generation)
        if last and settled is False:
            device._recover_command(
                generation, lambda: not stopped.is_set() and running() and manager.devices.get(device.id) is device,
            )
        return settled

    busy: set[LockType] = set()

    async def probe(device: ManagedDevice, lock: LockType, attempt: int, generation: int) -> None:
        try:
            last = attempt == len(_READBACK_RETRY_DELAYS)
            settled = await visit(device, lambda dev: check_command(dev, generation, last), executor=reads)
            # A write during I/O owns a fresh deadline and retry budget.
            if (settled is False and not last and not stopped.is_set() and device not in pending
                    and generation == device._readback_generation):
                pending[device] = (loop.time() + _READBACK_RETRY_DELAYS[attempt], attempt + 1, generation)
        finally:
            busy.remove(lock)
            wake.set()

    async def read_after_commands() -> None:
        async with asyncio.TaskGroup() as workers:
            while not stopped.is_set():
                wake.clear()
                # At most one outstanding command probe per read lock. A busy
                # transport must not hide earlier deadlines on another one.
                ready = (dev for dev in pending if dev._readback_lock not in busy)
                device = min(ready, key=pending.__getitem__, default=None)
                if device is None:
                    await wake.wait()
                    continue
                deadline, attempt, generation = pending[device]
                remaining = deadline - loop.time()
                if remaining > 0:
                    try:
                        await asyncio.wait_for(wake.wait(), remaining)
                    except TimeoutError:
                        pass
                    continue
                del pending[device]
                lock = device._readback_lock
                busy.add(lock)
                workers.create_task(probe(device, lock, attempt, generation))

    manager.request_readback = request_readback
    tasks = (
        asyncio.create_task(expire_leases(), name="strand-leases"),
        asyncio.create_task(poll_status(follow=False), name="strand-status"),
        asyncio.create_task(poll_status(follow=True), name="external-status"),
        asyncio.create_task(maintain_displays(), name="display-maintenance"),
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
            reads.shutdown()
            if manager.request_readback is request_readback:
                manager.request_readback = None
