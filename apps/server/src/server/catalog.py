"""Catalog fields shared by HTTP and WebSocket snapshots."""

from dataclasses import asdict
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
        "drivers": driver_catalog(runtime),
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


def live_display(state: dict[str, Any]) -> dict[str, Any]:
    """Project one captured state without resolving a possibly replaced target."""
    local_id = state["id"]
    assembly = "display_id" in state
    row = dict(state)
    row["id"] = row.pop("display_id") if assembly else "device:" + local_id
    row["local_id"] = local_id
    row["kind"] = "assembly" if assembly else "device"
    return row


def live_inventory(snapshot: dict[str, Any]) -> dict[str, Any]:
    """The live inventory is independent of fixed layouts and space playback."""
    result = dict(snapshot)
    devices, assemblies = result.pop("devices"), result.pop("groups")
    result["live_displays"] = [live_display(d) for d in (*devices, *assemblies)]
    return result


def live_event(event: dict[str, Any]) -> dict[str, Any]:
    """Keep membership changes separate from layout revision notifications."""
    kind = event["type"]
    if kind == "snapshot":
        return live_inventory(event)
    if kind in ("group_update", "device_update"):
        row = event["device" if kind == "device_update" else "group"]
        return {"type": "live_display_update", "display": live_display(row)}
    if kind in ("groups_update", "devices_update"):
        devices = kind == "devices_update"
        rows = event["devices" if devices else "groups"]
        return {"type": "live_displays_update", "scope": "device" if devices else "assembly",
                "live_displays": [live_display(row) for row in rows]}
    return event
