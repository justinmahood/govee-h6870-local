"""Headless lighting runtime, driver registration, configuration and arbitration."""

from .._async import drain
from ..devices import CalibrationLayout, DeviceCapabilities, DeviceDriver, DisplayLayout, StreamUnavailableError
from ..rendering import Frame, FrameOutput, RGB, check_frame_size
from ..rendering.audio_features import AudioState, SPECTRUM_BINS
from .arbiter import SYNC_POLICIES, FrameArbiter, FrameSource, SourceLease
from .camera_map import CalibrationConflictError
from .config import EngineConfig, atomic_write_json, atomic_write_text, parse_cli_args
from .designer import DesignerFrame, DesignerSession
from .device_manager import DeviceManager, H6870Device, ManagedDevice
from .displays import DisplayPlan
from .driver_registry import DriverDiscovery, DriverFactory, DriverInfo, DriverOption, DriverRegistry, DriverValidator
from .display_runtime import DisplayCommandError
from .inputs import AudioInput, AudioSource, PixelInput, PixelTarget
from .live_calibration import LiveCalibrationSession
from .placement import LayoutConflictError
from .presets import PresetCatalog, PresetChange, PresetStore
from .recovery import RecoveryEdit, RecoveryPlan, RecoveryPolicy
from .registration import DriverConfig, validate_device_entry
from .runtime import (
    ControlSnapshot, DeviceControl, EngineNotRunningError, EngineRuntime, EngineSnapshot,
    RuntimeTarget, SceneCatalogSnapshot,
)
from .runtime_config import RuntimeConfig
from .spaces import PlaybackPlan, SpacePlan
from .speech import SpeechActivation

GroupCommandError = DisplayCommandError  # Public compatibility alias.

__all__ = [
    "AudioInput",
    "AudioSource",
    "AudioState",
    "CalibrationConflictError",
    "CalibrationLayout",
    "ControlSnapshot",
    "DesignerFrame",
    "DesignerSession",
    "DeviceCapabilities",
    "DeviceControl",
    "DeviceDriver",
    "DeviceManager",
    "DisplayLayout",
    "DisplayPlan",
    "DriverConfig",
    "DriverDiscovery",
    "DriverFactory",
    "DriverInfo",
    "DriverOption",
    "DriverRegistry",
    "DriverValidator",
    "EngineConfig",
    "EngineNotRunningError",
    "EngineRuntime",
    "EngineSnapshot",
    "Frame",
    "FrameArbiter",
    "FrameOutput",
    "FrameSource",
    "DisplayCommandError",
    "GroupCommandError",
    "H6870Device",
    "LiveCalibrationSession",
    "LayoutConflictError",
    "ManagedDevice",
    "PixelInput",
    "PixelTarget",
    "PlaybackPlan",
    "PresetCatalog",
    "PresetChange",
    "PresetStore",
    "RGB",
    "RecoveryEdit",
    "RecoveryPlan",
    "RecoveryPolicy",
    "RuntimeConfig",
    "RuntimeTarget",
    "SPECTRUM_BINS",
    "SceneCatalogSnapshot",
    "SYNC_POLICIES",
    "SourceLease",
    "SpacePlan",
    "StreamUnavailableError",
    "SpeechActivation",
    "atomic_write_json",
    "atomic_write_text",
    "check_frame_size",
    "drain",
    "parse_cli_args",
    "validate_device_entry",
]
