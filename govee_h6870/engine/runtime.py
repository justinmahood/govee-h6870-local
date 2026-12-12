"""Lifecycle of a lighting engine, independent of HTTP and input bridges."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AsyncExitStack
from copy import deepcopy
from types import MappingProxyType
from typing import Any, Self, TypeVar

from ..rendering import RGB
from .config import EngineConfig
from .device_manager import DeviceManager, H6870Device
from .groups import VALID_ARRANGEMENTS, StrandGroup
from .maintenance import maintain_devices

_T = TypeVar("_T")


async def _drain(operation: Awaitable[_T]) -> _T:
    """Finish outstanding work before propagating cancellation to the owner.

    Cancelling a to_thread awaitable cannot stop a worker that is already
    opening or using a device. Shutdown must never race that worker.
    """
    task = asyncio.ensure_future(operation)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


class RuntimeTarget:
    """A handle to one device or group for the lifetime of its registration."""

    def __init__(self, engine: EngineRuntime, target: H6870Device | StrandGroup) -> None:
        self._engine = engine
        self._target = target

    @property
    def id(self) -> str:
        return self._target.id

    def _current(self) -> H6870Device | StrandGroup:
        manager = self._engine.manager
        targets = manager.groups if isinstance(self._target, StrandGroup) else manager.devices
        if targets.get(self.id) is not self._target:
            raise KeyError(self.id)
        return self._target

    async def command(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Apply the same validated command as the HTTP API and return a detached snapshot."""
        if not isinstance(values, Mapping):
            raise ValueError("A light command must be a JSON object")
        payload = deepcopy(dict(values))
        return await self._engine._call(lambda: deepcopy(self._current().apply_command(payload)))

    async def snapshot(self) -> dict[str, Any]:
        """Read current engine state without polling the hardware."""
        return await self._engine._call(lambda: deepcopy(self._current().to_dict()))

    async def virtual_frame(self) -> tuple[RGB, ...]:
        """Read displayed pixels from a virtual device in display order."""
        def read() -> tuple[RGB, ...]:
            target = self._current()
            if isinstance(target, StrandGroup):
                raise ValueError("Read frames from individual virtual devices")
            return target.virtual_frame()

        return await self._engine._call(read)


class EngineRuntime:
    """Own one inventory and its background work for a single async lifetime."""

    def __init__(self, config: EngineConfig) -> None:
        self.manager = DeviceManager(config.to_dict(), config.data_dir)
        self._lifecycle = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False
        self._pending: set[asyncio.Task[Any]] = set()
        self._resources = AsyncExitStack()
        self._resources.callback(self.manager.detach_loop)
        self._resources.push_async_callback(asyncio.to_thread, self.manager.close_all)

    @property
    def running(self) -> bool:
        return self._loop is not None and not self._closed

    def _require_running(self) -> None:
        if not self.running:
            raise RuntimeError("The engine is not running")
        if self._loop is not asyncio.get_running_loop():
            raise RuntimeError("Use the engine on the loop that started it")

    @property
    def devices(self) -> Mapping[str, RuntimeTarget]:
        """A read-only snapshot of registered devices in inventory order."""
        self._require_running()
        return MappingProxyType({dev.id: RuntimeTarget(self, dev) for dev in self.manager.ordered_devices()})

    @property
    def groups(self) -> Mapping[str, RuntimeTarget]:
        """A read-only snapshot of saved and newly created groups."""
        self._require_running()
        return MappingProxyType({group.id: RuntimeTarget(self, group) for group in self.manager.ordered_groups()})

    async def create_group(
        self, *, name: str, member_ids: list[str], arrangement: str = "stacked",
        offsets: dict[str, list[float]] | None = None,
    ) -> RuntimeTarget:
        """Persist a group and return its command handle."""
        if not isinstance(member_ids, list) or not all(isinstance(item, str) for item in member_ids):
            raise ValueError("Expected a list of device IDs")
        if arrangement not in VALID_ARRANGEMENTS:
            raise ValueError(f"Invalid arrangement {arrangement!r}. Expected one of {VALID_ARRANGEMENTS}")
        members = list(member_ids)
        positions = deepcopy(offsets)

        def create() -> RuntimeTarget:
            # Reject typos instead of silently persisting a partial group.
            for member in members:
                if member not in self.manager.devices:
                    raise KeyError(member)
            group = self.manager.create_group(
                name=name, member_ids=members, arrangement=arrangement, offsets=positions,
            )
            return RuntimeTarget(self, self.manager.groups[group["id"]])

        return await self._call(create)

    async def _call(self, operation: Callable[[], _T]) -> _T:
        self._require_running()
        # Track actual I/O, not the caller, which may be cancelled or outlive us.
        task = asyncio.create_task(asyncio.to_thread(operation))
        self._pending.add(task)
        try:
            return await _drain(task)
        finally:
            self._pending.discard(task)

    async def _wait_for_calls(self) -> None:
        # Each caller receives its own error. Shutdown waits for all of them.
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)

    async def start(self) -> None:
        """Load the inventory and start maintenance once on the caller's loop."""
        async with self._lifecycle:
            if self._closed or self.running:
                raise RuntimeError("An engine runtime can only be started once")
            loop = asyncio.get_running_loop()
            self.manager.attach_loop(loop)
            try:
                await _drain(asyncio.to_thread(self.manager.initialize_devices))
                await self._resources.enter_async_context(maintain_devices(self.manager))
                self._resources.push_async_callback(self._wait_for_calls)
            except BaseException:
                self._closed = True
                await _drain(self._resources.aclose())
                raise
            self._loop = loop

    async def stop(self) -> None:
        """Drain accepted calls and maintenance before closing drivers. Safe to repeat."""
        async with self._lifecycle:
            if self._closed:
                return
            if self._loop is not None and self._loop is not asyncio.get_running_loop():
                raise RuntimeError("Stop the engine on the loop that started it")
            self._closed = True
            self._loop = None
            await _drain(self._resources.aclose())

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.stop()
