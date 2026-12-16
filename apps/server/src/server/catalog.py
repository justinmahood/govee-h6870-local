"""Catalog fields shared by HTTP and WebSocket snapshots."""

from dataclasses import asdict
import os
from typing import Any

from .. import __version__ as VERSION
from ..engine import DriverOption, EngineRuntime
from ..protocol import PALETTES


def driver_catalog(runtime: EngineRuntime) -> list[dict[str, Any]]:
    """Describe public registration inputs without inspecting configured devices."""
    entries = []
    for driver in runtime.drivers:
        if driver.name == "h6870":
            field = DriverOption("ip", "LAN IPv4 address")
        elif driver.name == "virtual":
            field = DriverOption("pixel_count", "Pixels", "integer", minimum=1, maximum=4096)
        else:
            field = DriverOption("device_id", "Device ID")
        entries.append({**asdict(driver), "fields": [asdict(field)]})
    return entries


async def catalog_fields(runtime: EngineRuntime, *, all_scenes: bool) -> dict[str, Any]:
    """HTTP reports favorites and a count. WebSocket clients receive every label."""
    scenes = await runtime.scene_catalog()
    presets = await runtime.preset_catalog()
    fields: dict[str, Any] = {
        "version": VERSION,
        "source_revision": os.environ.get("WAVEFRONT_REVISION"),
        "drivers": driver_catalog(runtime),
        "light_targets": await runtime.light_targets(),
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
