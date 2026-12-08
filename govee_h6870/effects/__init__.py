"""Real-time 2D/3D spatial shaders and audio-reactive visualizers."""

from .audio import (
    DEFAULT_VISUALIZER,
    MUSIC_VISUALIZERS,
    SPECTRUM_BINS,
    AudioState,
    MusicEffectEngine,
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
    "DEFAULT_VISUALIZER",
    "LED_COUNT",
    "MUSIC_VISUALIZERS",
    "MusicEffectEngine",
    "Point3D",
    "RAZER_COUNT",
    "SPECTRUM_BINS",
    "STREAM_EFFECTS",
    "clamp8",
    "export_xlights_xml",
    "generate_cone_spiral",
    "lerp_palette",
    "scale_rgb",
    "triangulate_captures",
]
