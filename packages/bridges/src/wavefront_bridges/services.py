"""Optional network inputs for an already running lighting engine."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._bindings import AudioState, DeviceManager, EngineConfig, EngineRuntime, drain
from ._host import resolve_runtime
from .ddp import DdpArtnetReceiver
from .identity import BridgeIdentity, check_identity
from .music_targets import SendspinTargets
from .sendspin import SendspinVisualizerBridge
from .wled import WledBridge

if TYPE_CHECKING:
    from aiohttp import web


@dataclass(frozen=True, kw_only=True)
class BridgeConfig:
    """Opt-in network inputs for an embedded host. All listeners start disabled."""

    identity: BridgeIdentity | None = None
    ddp_port: int = 0
    artnet_port: int = 0
    sendspin_enabled: bool = False
    sendspin_url: str = "ws://localhost:8927/sendspin"
    sendspin_name: str = "Christmas Tree Lights"
    sendspin_latency_ms: int = 0
    sendspin_data_dir: Path | None = None
    wled_enabled: bool = False
    wled_port: int = 0
    wled_fallback_port: int = 0
    wled_mdns: bool = False
    wled_audiosync_port: int = 0

    def __post_init__(self) -> None:
        check_identity(self.identity)
        for name in ("ddp_port", "artnet_port", "wled_port", "wled_fallback_port", "wled_audiosync_port"):
            port = getattr(self, name)
            if type(port) is not int:
                raise TypeError(f"{name} must be an integer")
            if not 0 <= port <= 65535:
                raise ValueError(f"{name} must be between 0 and 65535")
        for name in ("sendspin_enabled", "wled_enabled", "wled_mdns"):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"{name} must be a boolean")
        if type(self.sendspin_latency_ms) is not int:
            raise TypeError("sendspin_latency_ms must be an integer")
        if self.sendspin_data_dir is not None and not isinstance(self.sendspin_data_dir, Path):
            raise TypeError("sendspin_data_dir must be a Path or None")
        for name in ("sendspin_name", "sendspin_url"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"{name} must be a string")

    @classmethod
    def from_engine_config(cls, config: EngineConfig) -> BridgeConfig:
        """Preserve the flat CLI and add-on options, including the host's HTTP port."""
        return cls(
            ddp_port=config.ddp_port, artnet_port=config.artnet_port,
            sendspin_enabled=config.sendspin_enabled, sendspin_url=config.sendspin_url,
            sendspin_name=config.sendspin_name, sendspin_latency_ms=config.sendspin_latency_ms,
            sendspin_data_dir=config.data_dir,
            wled_enabled=config.wled_enabled, wled_port=config.wled_port,
            wled_fallback_port=config.api_port, wled_mdns=config.wled_mdns,
            wled_audiosync_port=config.wled_audiosync_port,
        )


class BridgeServices:
    """Construct the configured bridges once, without starting any listeners."""

    def __init__(self, manager: EngineRuntime | DeviceManager, config: BridgeConfig | EngineConfig,
                 *, publish_targets: bool = False) -> None:
        if isinstance(config, EngineConfig):
            config = BridgeConfig.from_engine_config(config)
        elif not isinstance(config, BridgeConfig):
            raise TypeError("Use BridgeConfig from the same installation as BridgeServices")
        # Existing low-level hosts pass a standalone manager. Runtime hosts
        # also reserve their input channels alongside embedded producers.
        self._runtime = resolve_runtime(manager, "BridgeServices")
        self.ddp = DdpArtnetReceiver(
            manager, ddp_port=config.ddp_port, artnet_port=config.artnet_port, identity=config.identity,
        )
        self.sendspin = SendspinVisualizerBridge(
            manager=manager,
            identity=config.identity,
            url=config.sendspin_url,
            client_name=config.sendspin_name,
            data_dir=config.sendspin_data_dir if config.sendspin_data_dir is not None else manager.data_dir,
            enabled=config.sendspin_enabled,
            latency_ms=config.sendspin_latency_ms,
        )
        self.wled = WledBridge(
            manager=manager,
            identity=config.identity,
            enabled=config.wled_enabled,
            http_port=config.wled_port,
            fallback_port=config.wled_fallback_port,
            mdns_enabled=config.wled_mdns,
            audiosync_port=config.wled_audiosync_port,
            ddp_port=config.ddp_port,
        )
        self.targets = (SendspinTargets(self._runtime, self.sendspin, config.identity)
                        if publish_targets and self._runtime is not None else None)
        self._used = False

    def attach_routes(self, app: web.Application) -> None:
        """Mount enabled WLED controls on a host that owns its own root page."""
        if self.wled.enabled:
            self.wled.attach_routes(app, include_root=False)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Start after device initialization and unwind before the runtime closes."""
        if self._used:
            raise RuntimeError("Bridge services can only be started once")
        if self._runtime is not None:
            self._runtime.require_running()
        self._used = True
        cleanup = AsyncExitStack()
        try:
            # A start can fail after acquiring resources. Register each stop first.
            if self._runtime is not None and (self.ddp.ddp_port > 0 or self.ddp.artnet_port > 0):
                self.ddp.pixel_input = await cleanup.enter_async_context(self._runtime.pixel_input())
            cleanup.push_async_callback(asyncio.to_thread, self.ddp.stop)
            self.ddp.start()
            if self._runtime is not None and self.sendspin.enabled and self.sendspin.url:
                self.sendspin.audio_input = await cleanup.enter_async_context(self._runtime.audio_input("sendspin"))
            cleanup.push_async_callback(self.sendspin.stop)
            self.sendspin.start()
            if self.targets:
                cleanup.push_async_callback(self.targets.stop)
                await self.targets.start()
            if self._runtime is not None and self.wled.enabled and self.wled.audiosync_port > 0:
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
