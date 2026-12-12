"""Compatibility imports for presets. Use govee_h6870.rendering.composer."""

from ..rendering import PALETTES, RGB, Point3D
from ..rendering.audio_features import AudioState, SPECTRUM_BINS
from ..rendering.composer import (
    BLEND_MODES,
    CATEGORIES,
    COLOR_SOURCES,
    GENERATOR_SCHEMA,
    MODULATOR_CURVES,
    MODULATOR_SOURCES,
    MODULATOR_TARGETS,
    STARTER_TEMPLATES,
    ComposedEffectRenderer,
    EffectPreset,
    LayerSpec,
    ModulatorSpec,
    SyntheticAudioGenerator,
    designer_schema_dict,
    slugify_preset_id,
)
from ..rendering.spatial import clamp8, density_scale, lerp_palette, scale_rgb

__all__ = [
    "BLEND_MODES", "CATEGORIES", "COLOR_SOURCES", "GENERATOR_SCHEMA", "MODULATOR_CURVES", "MODULATOR_SOURCES",
    "MODULATOR_TARGETS", "STARTER_TEMPLATES", "ComposedEffectRenderer", "EffectPreset", "LayerSpec", "ModulatorSpec",
    "SyntheticAudioGenerator", "designer_schema_dict", "slugify_preset_id", "AudioState", "SPECTRUM_BINS",
    "PALETTES", "Point3D", "RGB", "clamp8", "density_scale", "lerp_palette", "scale_rgb",
]
