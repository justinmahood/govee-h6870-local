"""Lifecycle of a lighting engine, independent of HTTP and input bridges."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from typing import Self

from .._async import drain
from .config import EngineConfig
from .device_manager import DeviceManager
from .maintenance import maintain_devices


class EngineRuntime:
    """Own one inventory and its background work for a single async lifetime."""

    def __init__(self, config: EngineConfig) -> None:
        self.manager = DeviceManager(config.to_dict(), config.data_dir)
        self._lifecycle = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False
        self._resources = AsyncExitStack()
        self._resources.callback(self.manager.detach_loop)
        self._resources.push_async_callback(asyncio.to_thread, self.manager.close_all)

    @property
    def running(self) -> bool:
        return self._loop is not None and not self._closed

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
            except BaseException:
                self._closed = True
                await drain(self._resources.aclose())
                raise
            self._loop = loop

    async def stop(self) -> None:
        """Drain maintenance before closing groups and drivers. Safe to repeat."""
        async with self._lifecycle:
            if self._closed:
                return
            if self._loop is not None and self._loop is not asyncio.get_running_loop():
                raise RuntimeError("Stop the engine on the loop that started it")
            self._closed = True
            self._loop = None
            await drain(self._resources.aclose())

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.stop()
