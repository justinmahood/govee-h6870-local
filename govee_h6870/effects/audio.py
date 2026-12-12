"""Compatibility imports for audio visualizers. Use govee_h6870.rendering.audio."""

from ..rendering import PALETTES, RGB, Point3D
from ..rendering.audio import (
    DEFAULT_VISUALIZER,
    MUSIC_VISUALIZERS,
    SPECTRUM_BINS,
    SPEECH_MOODS,
    AudioState,
    MusicEffectEngine,
)
from ..rendering.spatial import clamp8, compute_face_frame, density_scale, lerp_palette, render_3d_face, scale_rgb

__all__ = [
    "AudioState", "DEFAULT_VISUALIZER", "MUSIC_VISUALIZERS", "MusicEffectEngine", "SPECTRUM_BINS", "SPEECH_MOODS",
    "PALETTES", "Point3D", "RGB", "clamp8", "compute_face_frame", "density_scale", "lerp_palette",
    "render_3d_face", "scale_rgb",
]
