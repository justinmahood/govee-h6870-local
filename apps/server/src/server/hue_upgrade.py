"""Retire the old whole-area driver only during a paired server's JSON import."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

from ..engine import EngineConfig
from ..engine.display_storage import saved_display_id
from ..engine.inventory import Inventory
from ..engine.inventory_json import read_json_inventory


def paired_importer(config: EngineConfig) -> Callable[[Path], Inventory]:
    """Filter retired seeds on every startup. Leave archived files and the Bridge alone."""
    areas = [d for d in config.devices if isinstance(d, dict) and d.get("driver") == "hue_area"]
    if any(not isinstance(d.get("device_id"), str) or not d["device_id"] for d in areas):
        raise ValueError("Missing retired Hue device ID in configuration")
    retired = {d["device_id"] for d in areas}
    config.devices = [d for d in config.devices if not (isinstance(d, dict) and d.get("driver") == "hue_area")]

    return partial(read_json_inventory, prepare=partial(_retire_area_devices, retired))


def _retire_area_devices(retired: set[str], saved: list[dict], catalog: dict, spaces: dict) -> None:
    if not all(isinstance(row, dict) for row in saved):
        raise ValueError("Invalid Wavefront device inventory")
    areas = [row for row in saved if row.get("driver") == "hue_area"]
    if any(not isinstance(row.get("device_id"), str) or not row["device_id"] for row in areas):
        raise ValueError("Missing retired Hue device ID in devices.json")
    removed = retired | {row["device_id"] for row in areas}
    if not removed:
        return
    obsolete = {"device:" + key for key in removed}
    if (not isinstance(catalog, dict) or type(catalog.get("version")) is not int
            or catalog["version"] != 2 or not isinstance(catalog.get("displays"), list)
            or not isinstance(catalog.get("assemblies"), list)
            or not all(isinstance(a, dict) and isinstance(a.get("id"), str) and isinstance(a.get("device_ids"), list)
                       for a in catalog["assemblies"])):
        raise ValueError("Cannot upgrade this version of displays.json")
    remaining = []
    for assembly in catalog["assemblies"]:
        members = [key for key in assembly["device_ids"] if key not in removed]
        if members == assembly["device_ids"]:
            remaining.append(assembly)
        elif members:
            offsets = {k: v for k, v in (assembly.get("offsets") or {}).items() if k in members}
            remaining.append({**assembly, "device_ids": members, "offsets": offsets})
        else:
            obsolete.add(saved_display_id(assembly["id"]))

    if (not isinstance(spaces, dict) or type(spaces.get("version")) is not int or spaces["version"] != 1
            or not isinstance(spaces.get("spaces"), list)
            or not all(isinstance(row, dict) and isinstance(row.get("display_ids"), list) for row in spaces["spaces"])):
        raise ValueError("Cannot upgrade this version of spaces.json")
    kept = []
    for space in spaces["spaces"]:
        ids = [key for key in space["display_ids"] if key not in obsolete]
        if ids == space["display_ids"]:
            kept.append(space)
        elif len(ids) >= 2:
            placements = {k: v for k, v in (space.get("placements") or {}).items() if k in ids}
            kept.append({**space, "display_ids": ids, "placements": placements})

    spaces["spaces"] = kept
    catalog["assemblies"] = remaining
    saved[:] = [d for d in saved if d.get("driver") != "hue_area"]
