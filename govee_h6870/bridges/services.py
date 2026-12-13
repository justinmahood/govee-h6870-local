"""Optional network inputs for an already running lighting engine."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import TYPE_CHECKING, Any

from .._async import drain
from ..engine import EngineRuntime
from ..rendering.audio_features import AudioState
from .ddp import DdpArtnetReceiver
from .sendspin import SendspinVisualizerBridge
from .wled import WledBridge

if TYPE_CHECKING:
    from ..engine import DeviceManager, EngineConfig


class BridgeServices:
    """Construct the configured bridges once, without starting any listeners."""

    def __init__(self, manager: EngineRuntime | DeviceManager, config: EngineConfig) -> None:
        # Existing low-level hosts pass a standalone manager. Runtime hosts
        # also reserve their input channels alongside embedded producers.
        self._runtime = manager if isinstance(manager, EngineRuntime) else None
        if isinstance(manager, EngineRuntime):
            manager = manager.manager
        self.ddp = DdpArtnetReceiver(
            manager, ddp_port=config.ddp_port, artnet_port=config.artnet_port,
        )
        self.sendspin = SendspinVisualizerBridge(
            manager=self._runtime or manager,
            url=config.sendspin_url,
            client_name=config.sendspin_name,
            data_dir=config.data_dir,
            enabled=config.sendspin_enabled,
            latency_ms=config.sendspin_latency_ms,
        )
        self.wled = WledBridge(
            manager=self._runtime or manager,
            enabled=config.wled_enabled,
            http_port=config.wled_port,
            fallback_port=config.api_port,
            mdns_enabled=config.wled_mdns,
            audiosync_port=config.wled_audiosync_port,
            ddp_port=config.ddp_port,
        )
        self._used = False

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Start after device initialization and unwind before the runtime closes."""
        if self._used:
            raise RuntimeError("Bridge services can only be started once")
        if self._runtime is not None:
            self._runtime._require_running()
        self._used = True
        cleanup = AsyncExitStack()
        try:
            # A start can fail after acquiring resources. Register each stop first.
            if self._runtime and (self.ddp.ddp_port > 0 or self.ddp.artnet_port > 0):
                self.ddp.pixel_input = await cleanup.enter_async_context(self._runtime.pixel_input())
            cleanup.push_async_callback(asyncio.to_thread, self.ddp.stop)
            self.ddp.start()
            if self._runtime and self.sendspin.enabled and self.sendspin.url:
                self.sendspin.audio_input = await cleanup.enter_async_context(self._runtime.audio_input("sendspin"))
            cleanup.push_async_callback(self.sendspin.stop)
            self.sendspin.start()
            if self._runtime and self.wled.enabled and self.wled.audiosync_port > 0:
                self.wled.audio_input = await cleanup.enter_async_context(self._runtime.audio_input("wled_audiosync"))
            cleanup.push_async_callback(self.wled.stop)
            await self.wled.start()
            yield
        finally:
            # The engine must outlive every input worker, even on cancellation.
            await drain(cleanup.aclose())

    def status(self) -> dict[str, dict[str, Any]]:
        """Read current public status for HTTP and WebSocket snapshots."""
        return {"sendspin": self.sendspin.status_dict(), "wled": self.wled.status_dict()}

    def live_audio(self) -> tuple[str, AudioState]:
        """Select the Designer's live input in priority order."""
        if self.sendspin.streaming:
            return "sendspin", self.sendspin.audio
        sample = self.wled.live_audio
        if sample is not None:
            return "wled", sample
        return "idle", AudioState()
