"""Retire the old whole-area driver before opening a paired server inventory."""

from __future__ import annotations

import json
import logging
from uuid import uuid4

from ..engine import EngineConfig
from ..engine.config import atomic_write_json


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
    # The original groups.json can be an old rollback copy. Once the engine
    # has migrated it, only edit the live rows of the consolidated catalog.
    try:
        catalog = read("displays.json", None)
    except (ValueError, RecursionError):
        # Preserve the previous behavior for unreadable fixed point layouts.
        catalog = None
    version = catalog.get("version") if isinstance(catalog, dict) else None
    if type(version) is int and (
        version not in (1, 2) or (version == 2 and not isinstance(catalog.get("assemblies"), list))
    ):
        raise ValueError("Cannot upgrade this version of displays.json")
    migrated = type(version) is int and version == 2
    membership = "device_ids" if migrated else "member_ids"
    assemblies = catalog["assemblies"] if migrated else read("groups.json", [])
    remaining = []
    for assembly in assemblies:
        members = [key for key in assembly[membership] if key not in removed]
        if members == assembly[membership]:
            remaining.append(assembly)
        elif members:
            offsets = {k: v for k, v in (assembly.get("offsets") or {}).items() if k in members}
            remaining.append({**assembly, membership: members, "offsets": offsets})
        else:
            obsolete.update(("group:" + assembly["id"], "assembly:" + assembly["id"]))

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
        (("displays.json", catalog, {**catalog, "assemblies": remaining}) if migrated else
         ("groups.json", assemblies, remaining)),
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
