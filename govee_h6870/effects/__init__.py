"""Real-time 2D/3D spatial shaders and audio-reactive visualizers."""

from .._workspace import extend_package as _extend_package

_extend_package(__path__, __name__, __file__)
del _extend_package

from .audio import (
    DEFAULT_VISUALIZER,
    MUSIC_VISUALIZERS,
    SPECTRUM_BINS,
    AudioState,
    MusicEffectEngine,
)
from .composer import (
    BLEND_MODES,
    GENERATOR_SCHEMA,
    STARTER_TEMPLATES,
    ComposedEffectRenderer,
    EffectPreset,
    LayerSpec,
    ModulatorSpec,
    SyntheticAudioGenerator,
    designer_schema_dict,
)
from .spatial import (
    LED_COUNT,
    RAZER_COUNT,
    STREAM_EFFECTS,
    Point3D,
    clamp8,
    export_xlights_xml,
    generate_cone_spiral,
    lerp_palette,
    scale_rgb,
    triangulate_captures,
)

__all__ = [
    "AudioState",
    "BLEND_MODES",
    "ComposedEffectRenderer",
    "DEFAULT_VISUALIZER",
    "EffectPreset",
    "GENERATOR_SCHEMA",
    "LED_COUNT",
    "LayerSpec",
    "MUSIC_VISUALIZERS",
    "ModulatorSpec",
    "MusicEffectEngine",
    "Point3D",
    "RAZER_COUNT",
    "SPECTRUM_BINS",
    "STARTER_TEMPLATES",
    "STREAM_EFFECTS",
    "SyntheticAudioGenerator",
    "clamp8",
    "designer_schema_dict",
    "export_xlights_xml",
    "generate_cone_spiral",
    "lerp_palette",
    "scale_rgb",
    "triangulate_captures",
]
