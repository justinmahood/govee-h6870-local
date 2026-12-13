"""Lifecycle of a lighting engine, independent of HTTP and input bridges."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from types import MappingProxyType
from typing import Any, Self, TypedDict, TypeVar

from .._async import drain
from ..rendering import RGB
from .config import EngineConfig
from .device_manager import DeviceManager, H6870Device
from .driver_registry import DriverRegistry
from .groups import VALID_ARRANGEMENTS, StrandGroup
from .maintenance import maintain_devices

_T = TypeVar("_T")


class EngineSnapshot(TypedDict):
    """Detached target state in the current inventory order."""

    devices: list[dict[str, Any]]
    groups: list[dict[str, Any]]


class EngineNotRunningError(RuntimeError):
    """The runtime has not started or has stopped accepting calls."""


class RuntimeTarget:
    """A handle to one device or group for the lifetime of its registration."""

    def __init__(self, engine: EngineRuntime, target: H6870Device | StrandGroup) -> None:
        self._engine = engine
        self._target = target

    @property
    def id(self) -> str:
        return self._target.id

    @property
    def is_virtual(self) -> bool:
        """Driver kind is fixed at registration, even when a write is pending."""
        return isinstance(self._target, H6870Device) and self._target.driver_type == "virtual"

    async def _run(self, action: Callable[[H6870Device | StrandGroup], _T]) -> _T:
        def run_locked() -> _T:
            target = self._target
            manager = self._engine.manager
            # Close takes this same lock. Never take the inventory lock here:
            # removal holds it while waiting to close the target.
            with target._state_lock:
                targets = manager.groups if isinstance(target, StrandGroup) else manager.devices
                if target._closed or targets.get(self.id) is not target:
                    raise KeyError(self.id)
                return action(target)

        return await self._engine._call(run_locked)

    async def command(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Apply the same validated command as the HTTP API and return a detached snapshot."""
        self._engine._require_running()
        if not isinstance(values, Mapping):
            raise ValueError("A light command must be a JSON object")
        try:
            payload = deepcopy(dict(values))
        except RecursionError as exc:
            raise ValueError("Light command is nested too deeply") from exc
        return await self._run(lambda target: deepcopy(target.apply_command(payload)))

    async def snapshot(self) -> dict[str, Any]:
        """Read current engine state without polling the hardware."""
        return await self._run(lambda target: deepcopy(target.to_dict()))

    async def virtual_frame(self) -> tuple[RGB, ...]:
        """Read displayed pixels from a virtual device in display order."""
        def read(target: H6870Device | StrandGroup) -> tuple[RGB, ...]:
            if isinstance(target, StrandGroup):
                raise ValueError("Read frames from individual virtual devices")
            return target.virtual_frame()

        return await self._run(read)


class EngineRuntime:
    """Own one inventory and its background work for a single async lifetime."""

    def __init__(self, config: EngineConfig, *, drivers: DriverRegistry | None = None) -> None:
        self.manager = DeviceManager(deepcopy(config.to_dict()), config.data_dir, drivers=drivers)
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
            raise EngineNotRunningError("The engine is not running")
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

    def _snapshot(self, *, devices: bool = True, groups: bool = True) -> EngineSnapshot:
        def state(target: H6870Device | StrandGroup) -> dict[str, Any]:
            with target._state_lock:
                return deepcopy(target.to_dict())

        # Keep membership stable across both lists. Take just one target
        # lock at a time so a group can dispatch commands to its members.
        with self.manager._state_lock:
            return {
                "devices": [state(d) for d in self.manager.ordered_devices()] if devices else [],
                "groups": [state(g) for g in self.manager.ordered_groups()] if groups else [],
            }

    async def snapshot(self) -> EngineSnapshot:
        """Read both inventories without polling hardware or blocking the loop."""
        return await self._call(self._snapshot)

    async def list_devices(self) -> list[dict[str, Any]]:
        """Read detached device state without waiting on group commands."""
        return (await self._call(lambda: self._snapshot(groups=False)))["devices"]

    async def list_groups(self) -> list[dict[str, Any]]:
        """Read detached group state without copying individual devices."""
        return (await self._call(lambda: self._snapshot(devices=False)))["groups"]

    @asynccontextmanager
    async def events(self) -> AsyncIterator[AsyncIterator[dict[str, Any]]]:
        """Subscribe to an initial inventory snapshot followed by state changes.

        Each reader has a private bounded buffer. If it falls behind, its next
        update is a fresh snapshot. Leaving the context releases the reader.
        """
        self._require_running()
        # Subscribe before collecting so changes during startup are queued.
        with self.manager._event_buffer() as buffer:
            async def changes(event: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
                while self.running and not buffer.closed:
                    self._require_running()
                    yield event
                    update = await buffer.receive()
                    if not self.running or buffer.closed:
                        return
                    event = update if update is not None else {"type": "snapshot", **await self.snapshot()}

            initial = await self.snapshot()
            self._require_running()
            yield changes({"type": "snapshot", **initial})

    async def add_device(self, entry: Mapping[str, Any]) -> RuntimeTarget:
        """Persist a device and return a handle bound to this exact registration."""
        self._require_running()
        if not isinstance(entry, Mapping):
            raise ValueError("Expected a device object")
        try:
            row = deepcopy(dict(entry))
        except RecursionError as exc:
            raise ValueError("Device configuration is nested too deeply") from exc

        def add() -> RuntimeTarget:
            with self.manager._state_lock:
                return RuntimeTarget(self, self.manager.add_device(row))

        return await self._call(add)

    async def create_group(
        self, *, name: str, member_ids: list[str], arrangement: str = "stacked",
        offsets: dict[str, list[float]] | None = None,
    ) -> RuntimeTarget:
        """Persist a group and return its command handle."""
        self._require_running()
        if not isinstance(member_ids, list) or not all(isinstance(item, str) for item in member_ids):
            raise ValueError("Expected a list of device IDs")
        if arrangement not in VALID_ARRANGEMENTS:
            raise ValueError(f"Invalid arrangement {arrangement!r}. Expected one of {VALID_ARRANGEMENTS}")
        members = list(member_ids)
        positions = deepcopy(offsets)

        def create() -> RuntimeTarget:
            # Keep validation and handle binding in the same registration
            # transaction as the manager's persisted write.
            with self.manager._state_lock:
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
            return await drain(task)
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
                await drain(asyncio.to_thread(self.manager.initialize_devices))
                await self._resources.enter_async_context(maintain_devices(self.manager))
                self._resources.push_async_callback(self._wait_for_calls)
            except BaseException:
                self._closed = True
                await drain(self._resources.aclose())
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
            self.manager._close_streams()
            await drain(self._resources.aclose())

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.stop()
