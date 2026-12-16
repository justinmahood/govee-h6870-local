"""Bounded fan-out for manual commands on registered physical outputs."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
import logging
import threading
import time
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from .device_manager import DeviceManager, ManagedDevice

_LOGGER = logging.getLogger(__name__)
COMMAND_TIMEOUT = 3.0


class DisplayCommandError(OSError):
    """At least one member did not complete a manual display command."""

    def __init__(self, members: dict[str, list[str]], operation_id: str | None = None) -> None:
        self.members = members
        self.operation_id = operation_id
        problems = []
        for key, message in (("failed", "Failed on "), ("skipped", "Skipped "), ("pending", "Still writing to ")):
            if members.get(key):
                problems.append(message + ", ".join(members[key]))
        super().__init__(". ".join(problems) or "No members available")

    def details(self) -> dict[str, Any]:
        return {"members": self.members, **({"operation_id": self.operation_id} if self.operation_id else {})}


def dispatch(manager: DeviceManager, devices: list[ManagedDevice], write: Callable[[ManagedDevice], bool],
             *, deadline: float | None = None) -> dict[str, list[str]]:
    """Fence running writes before returning control to the caller. Never replay peers."""
    if deadline is None:
        deadline = time.monotonic() + COMMAND_TIMEOUT
    ids = [d.id for d in devices]
    results: dict[str, str] = {}

    def outcomes() -> dict[str, list[str]]:
        keys = ["succeeded", "failed", "skipped"]
        if "pending" in results.values():
            keys.append("pending")
        return {k: [mid for mid in ids if results.get(mid, "skipped") == k] for k in keys}

    def result(device: ManagedDevice, future: Future[bool]) -> str:
        try:
            return "succeeded" if future.result() else "skipped"
        except Exception as exc:
            _LOGGER.warning("Command failed on %s: %s", device.id, exc)
            return "failed"

    if not devices:
        return outcomes()
    # A hung transport cannot consume a worker needed for an unrelated group
    # or for cleanup. Never join an overdue worker on leaving this function.
    pool = ThreadPoolExecutor(max_workers=min(8, len(devices)), thread_name_prefix="light-command")
    try:
        jobs = {d: pool.submit(write, d) for d in devices}
        wait(jobs.values(), timeout=max(0, deadline - time.monotonic()))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    pending = {}
    for device, job in jobs.items():
        if job.cancelled():
            results[device.id] = "skipped"
        elif job.done():
            results[device.id] = result(device, job)
        else:
            pending[device] = job
            results[device.id] = "pending"

    if not pending:
        return outcomes()

    operation_id = uuid4().hex
    initial = outcomes()
    lock = threading.Lock()
    manager.control.fence(set(pending))

    def settled(device: ManagedDevice, job: Future[bool]) -> None:
        status = result(device, job)
        manager.control.unfence(device)
        with lock:
            results[device.id] = status
            if "pending" in results.values():
                return
            final = outcomes()
        manager.broadcast("command_completed", {"operation_id": operation_id, "members": final})

    for device, job in pending.items():
        job.add_done_callback(lambda completed, d=device: settled(d, completed))
    raise DisplayCommandError(initial, operation_id)
