"""Retire the old whole-area driver before opening a paired server inventory."""

from __future__ import annotations

import json
import logging
from uuid import uuid4

from ..engine import EngineConfig
from ..engine.config import atomic_write_json
from ..engine.display_storage import saved_display_id


def retire_area_devices(config: EngineConfig) -> None:
    """Archive affected records and drop only explicit old driver references.

    No Bridge I/O. Commit dependents before devices so an interrupted pass
    can safely resume while the retiring IDs are still available.
    """
    directory = config.data_dir

    def read(name: str, default):
        try:
            return json.loads((directory / name).read_bytes())
        except FileNotFoundError:
            return default

    saved = read("devices.json", [])
    if not isinstance(saved, list) or not all(isinstance(row, dict) for row in saved):
        raise ValueError("Invalid Wavefront device inventory")
    removed = {row["device_id"] for row in (*saved, *config.devices) if row.get("driver") == "hue_area"}
    if not removed:
        return
    obsolete = {"device:" + key for key in removed}
    catalog = read("displays.json", {"version": 2, "displays": [], "assemblies": []})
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

    spaces = read("spaces.json", {"version": 1, "spaces": []})
    if spaces.get("version") != 1 or not isinstance(spaces.get("spaces"), list):
        raise ValueError("Cannot upgrade this version of spaces.json")
    kept = []
    for space in spaces["spaces"]:
        ids = [key for key in space["display_ids"] if key not in obsolete]
        if ids == space["display_ids"]:
            kept.append(space)
        elif len(ids) >= 2:
            placements = {k: v for k, v in (space.get("placements") or {}).items() if k in ids}
            kept.append({**space, "display_ids": ids, "placements": placements})

    changes = [
        ("spaces.json", spaces, {**spaces, "spaces": kept}),
        ("displays.json", catalog, {**catalog, "assemblies": remaining}),
        ("devices.json", saved, [d for d in saved if d.get("driver") != "hue_area"]),
    ]
    originals = {name: old for name, old, new in changes if old != new}
    if originals:
        backup = directory / "hue-area-backup.json"
        if backup.exists():
            backup = directory / f"hue-area-backup-{uuid4().hex}.json"
        atomic_write_json(backup, originals, overwrite=False)
        for name, _, new in changes:
            if name in originals:
                atomic_write_json(directory / name, new)
        logging.getLogger(__name__).info("Retired %d Hue area devices. Originals saved to %s", len(removed), backup.name)
    config.devices = [d for d in config.devices if d.get("driver") != "hue_area"]
