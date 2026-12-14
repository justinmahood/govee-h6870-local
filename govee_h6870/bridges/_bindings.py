"""Dependencies for bridges shipped inside the application."""

from .. import __version__ as VERSION
from ..engine import (
    RGB, SPECTRUM_BINS, AudioInput, AudioState, ControlSnapshot, DeviceCapabilities, DeviceControl,
    DeviceManager, EngineConfig, EngineNotRunningError, EngineRuntime, ManagedDevice, PixelInput,
    PixelTarget, atomic_write_json, atomic_write_text, drain,
)
from ..protocol import primary_lan_ip
from ..rendering import PALETTES
from ..rendering.audio import MUSIC_VISUALIZERS
from ..rendering.geometry import pixel_spans
from ..rendering.spatial import STREAM_EFFECTS

__all__ = [
    "MUSIC_VISUALIZERS", "PALETTES", "RGB", "SPECTRUM_BINS", "STREAM_EFFECTS", "VERSION",
    "AudioInput", "AudioState", "ControlSnapshot", "DeviceCapabilities", "DeviceControl", "DeviceManager",
    "EngineConfig", "EngineNotRunningError", "EngineRuntime", "ManagedDevice", "PixelInput", "PixelTarget",
    "atomic_write_json", "atomic_write_text", "drain", "pixel_spans", "primary_lan_ip",
]
