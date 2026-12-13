"""Headless lighting runtime, driver registration, configuration and arbitration."""

from .arbiter import SYNC_POLICIES, FrameArbiter, FrameSource, SourceLease
from .camera_map import CalibrationConflictError
from .config import EngineConfig, atomic_write_json, atomic_write_text, parse_cli_args
from .designer import DesignerFrame, DesignerSession
from .device_manager import DeviceManager, H6870Device
from .driver_registry import DriverDiscovery, DriverFactory, DriverRegistry, DriverValidator
from .groups import GroupCommandError
from .inputs import AudioInput, AudioSource, PixelInput, PixelTarget
from .live_calibration import LiveCalibrationSession
from .presets import PresetCatalog, PresetChange, PresetStore
from .registration import DriverConfig, validate_device_entry
from .runtime import (
    ControlSnapshot, DeviceControl, EngineNotRunningError, EngineRuntime, EngineSnapshot,
    RuntimeTarget, SceneCatalogSnapshot,
)
from .speech import SpeechActivation

__all__ = [
    "AudioInput",
    "AudioSource",
    "CalibrationConflictError",
    "ControlSnapshot",
    "DesignerFrame",
    "DesignerSession",
    "DeviceControl",
    "DeviceManager",
    "DriverConfig",
    "DriverDiscovery",
    "DriverFactory",
    "DriverRegistry",
    "DriverValidator",
    "EngineConfig",
    "EngineNotRunningError",
    "EngineRuntime",
    "EngineSnapshot",
    "FrameArbiter",
    "FrameSource",
    "GroupCommandError",
    "H6870Device",
    "LiveCalibrationSession",
    "PixelInput",
    "PixelTarget",
    "PresetCatalog",
    "PresetChange",
    "PresetStore",
    "RuntimeTarget",
    "SceneCatalogSnapshot",
    "SYNC_POLICIES",
    "SourceLease",
    "SpeechActivation",
    "atomic_write_json",
    "atomic_write_text",
    "parse_cli_args",
    "validate_device_entry",
]
