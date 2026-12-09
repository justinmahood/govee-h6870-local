"""Govee H6870 local control library, 3D/audio engine, and bridges."""

from .effects.audio import AudioState, DEFAULT_VISUALIZER, MUSIC_VISUALIZERS, MusicEffectEngine
from .effects.composer import (
    ComposedEffectRenderer,
    EffectPreset,
    LayerSpec,
    ModulatorSpec,
    SyntheticAudioGenerator,
)
from .effects.spatial import (
    LED_COUNT,
    RAZER_COUNT,
    STREAM_EFFECTS,
    Point3D,
    export_xlights_xml,
    generate_cone_spiral,
    triangulate_captures,
)
from .engine.config import EngineConfig
from .protocol.lan import GoveeDevice, GoveeLanClient, RGB, discover, map_250_to_243
from .scenes.catalog import PALETTES, SceneCatalog, build_scene_frames

__version__ = "0.3.1"

__all__ = [
    "AudioState",
    "ComposedEffectRenderer",
    "DEFAULT_VISUALIZER",
    "EffectPreset",
    "EngineConfig",
    "GoveeDevice",
    "GoveeLanClient",
    "LED_COUNT",
    "LayerSpec",
    "MUSIC_VISUALIZERS",
    "ModulatorSpec",
    "MusicEffectEngine",
    "PALETTES",
    "Point3D",
    "RAZER_COUNT",
    "RGB",
    "STREAM_EFFECTS",
    "SceneCatalog",
    "SyntheticAudioGenerator",
    "__version__",
    "build_scene_frames",
    "discover",
    "export_xlights_xml",
    "generate_cone_spiral",
    "map_250_to_243",
    "triangulate_captures",
]
