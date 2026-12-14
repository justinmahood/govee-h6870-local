"""Govee H6870 local control library, 3D/audio engine, and bridges."""

from typing import TYPE_CHECKING


def _add_checkout_package(module: str, project: str) -> None:
    """Support direct CLI and python -S use from a source checkout."""
    from pathlib import Path

    # Check the installed tree first, before following strict editable symlinks.
    here = Path(__file__).absolute()
    if (here.parent / module / "__init__.py").is_file():
        return
    src = here.resolve().parents[1] / "packages" / project / "src"
    if (src / module / "__init__.py").is_file() and str(src) not in __path__:
        __path__.append(str(src))


_add_checkout_package("rendering", "rendering")
_add_checkout_package("protocol", "govee-h6870-control")
del _add_checkout_package

if TYPE_CHECKING:
    from .protocol import (
        GoveeDevice,
        GoveeLanClient,
        LED_COUNT,
        PALETTES,
        RAZER_COUNT,
        RGB,
        SceneCatalog,
        build_scene_frames,
        discover,
        map_250_to_243,
    )
    from .effects import export_xlights_xml, generate_cone_spiral, triangulate_captures
    from .rendering import Point3D
    from .rendering.audio import DEFAULT_VISUALIZER, MUSIC_VISUALIZERS, MusicEffectEngine
    from .rendering.audio_features import AudioState, SPECTRUM_BINS
    from .rendering.composer import (
        ComposedEffectRenderer,
        EffectPreset,
        LayerSpec,
        ModulatorSpec,
        SyntheticAudioGenerator,
    )
    from .rendering.spatial import STREAM_EFFECTS
    from .engine.config import EngineConfig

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
    "SPECTRUM_BINS",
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


def __getattr__(name: str):
    """Load only the subsystem that owns the requested compatibility export."""
    if name == "EngineConfig":
        from .engine.config import EngineConfig as value
    elif name in {
        "GoveeDevice", "GoveeLanClient", "LED_COUNT", "PALETTES", "RAZER_COUNT", "RGB",
        "SceneCatalog", "build_scene_frames", "discover", "map_250_to_243",
    }:
        from . import protocol

        value = getattr(protocol, name)
    elif name == "STREAM_EFFECTS":
        from .rendering.spatial import STREAM_EFFECTS as value
    elif name == "Point3D":
        from .rendering import Point3D as value
    elif name in {"AudioState", "SPECTRUM_BINS"}:
        from .rendering import audio_features

        value = getattr(audio_features, name)
    elif name in {"DEFAULT_VISUALIZER", "MUSIC_VISUALIZERS", "MusicEffectEngine"}:
        from .rendering import audio

        value = getattr(audio, name)
    elif name in {"ComposedEffectRenderer", "EffectPreset", "LayerSpec", "ModulatorSpec", "SyntheticAudioGenerator"}:
        from .rendering import composer

        value = getattr(composer, name)
    elif name in {"export_xlights_xml", "generate_cone_spiral", "triangulate_captures"}:
        from . import effects

        value = getattr(effects, name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
