"""Catalog fields shared by HTTP and WebSocket snapshots."""

from typing import Any

from .. import __version__ as VERSION
from ..engine import EngineRuntime
from ..protocol import PALETTES


async def catalog_fields(runtime: EngineRuntime, *, all_scenes: bool) -> dict[str, Any]:
    """HTTP reports favorites and a count. WebSocket clients receive every label."""
    scenes = await runtime.scene_catalog()
    presets = await runtime.preset_catalog()
    fields: dict[str, Any] = {
        "version": VERSION,
        "palettes": list(PALETTES),
        "custom_presets": presets["presets"],
        "stream_effects": presets["stream_effects"],
        "music_visualizers": presets["music_visualizers"],
    }
    if all_scenes:
        fields["all_scenes"] = [scene["label"] for scene in scenes["scenes"]]
    else:
        fields["favorite_scenes"] = scenes["favorite_scenes"]
        fields["scene_count"] = len(scenes["scenes"])
    return fields
