"""Multi-strand state engine, typed config, priority arbiter, HTTP/WS API, and Web UI."""

from .arbiter import SYNC_POLICIES, FrameArbiter, FrameSource, SourceLease
from .config import EngineConfig, atomic_write_json, atomic_write_text, parse_cli_args
from .device_manager import DeviceManager, H6870Device
from .presets import PresetStore
from .runtime import EngineRuntime

__all__ = [
    "DeviceManager",
    "EngineConfig",
    "EngineRuntime",
    "FrameArbiter",
    "FrameSource",
    "H6870Device",
    "PresetStore",
    "SYNC_POLICIES",
    "SourceLease",
    "atomic_write_json",
    "atomic_write_text",
    "parse_cli_args",
]
