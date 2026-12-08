"""Govee H6870 local control library, 3D/audio engine, and bridges."""

from .protocol.lan import GoveeDevice, GoveeLanClient, RGB, discover, map_250_to_243
from .scenes.catalog import PALETTES, SceneCatalog, build_scene_frames

__version__ = "0.3.0"

__all__ = [
    "GoveeDevice",
    "GoveeLanClient",
    "PALETTES",
    "RGB",
    "SceneCatalog",
    "__version__",
    "build_scene_frames",
    "discover",
    "map_250_to_243",
]
