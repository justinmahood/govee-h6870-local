"""Dependencies for bridges installed alongside the standalone engine."""

from importlib.metadata import PackageNotFoundError, version

from wavefront_engine import (
    RGB, SPECTRUM_BINS, AudioInput, AudioState, ControlSnapshot, DeviceCapabilities, DeviceControl,
    DeviceManager, EngineConfig, EngineNotRunningError, EngineRuntime, LayoutConflictError, ManagedDevice, PixelInput,
    PixelTarget, atomic_write_json, atomic_write_text, drain,
)
from wavefront_rendering import PALETTES
from wavefront_rendering.audio import MUSIC_VISUALIZERS
from wavefront_rendering.geometry import pixel_spans
from wavefront_rendering.spatial import STREAM_EFFECTS

try:
    VERSION = version("wavefront-bridges")
except PackageNotFoundError:
    VERSION = "0+unknown"  # Frozen hosts can omit distribution metadata.

__all__ = [
    "MUSIC_VISUALIZERS", "PALETTES", "RGB", "SPECTRUM_BINS", "STREAM_EFFECTS", "VERSION",
    "AudioInput", "AudioState", "ControlSnapshot", "DeviceCapabilities", "DeviceControl", "DeviceManager",
    "EngineConfig", "EngineNotRunningError", "EngineRuntime", "LayoutConflictError", "ManagedDevice", "PixelInput", "PixelTarget",
    "atomic_write_json", "atomic_write_text", "drain", "pixel_spans",
]
