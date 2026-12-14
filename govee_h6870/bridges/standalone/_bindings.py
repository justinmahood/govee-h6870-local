"""Dependencies for bridges installed alongside the standalone engine."""

from importlib.metadata import PackageNotFoundError, version

from govee_h6870_engine import (
    RGB, SPECTRUM_BINS, AudioInput, AudioState, ControlSnapshot, DeviceCapabilities, DeviceControl,
    DeviceManager, EngineConfig, EngineNotRunningError, EngineRuntime, H6870Device, PixelInput,
    PixelTarget, atomic_write_json, atomic_write_text, drain,
)
from govee_h6870_control import LED_COUNT, PALETTES, primary_lan_ip
from govee_h6870_rendering.audio import MUSIC_VISUALIZERS
from govee_h6870_rendering.geometry import pixel_spans
from govee_h6870_rendering.spatial import STREAM_EFFECTS

try:
    VERSION = version("govee-h6870-bridges")
except PackageNotFoundError:
    VERSION = "0+unknown"  # Frozen hosts can omit distribution metadata.

__all__ = [
    "LED_COUNT", "MUSIC_VISUALIZERS", "PALETTES", "RGB", "SPECTRUM_BINS", "STREAM_EFFECTS", "VERSION",
    "AudioInput", "AudioState", "ControlSnapshot", "DeviceCapabilities", "DeviceControl", "DeviceManager",
    "EngineConfig", "EngineNotRunningError", "EngineRuntime", "H6870Device", "PixelInput", "PixelTarget",
    "atomic_write_json", "atomic_write_text", "drain", "pixel_spans", "primary_lan_ip",
]
