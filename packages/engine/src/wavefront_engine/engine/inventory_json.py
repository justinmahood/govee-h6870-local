"""Read the pre-SQLite engine catalogs without modifying any source files."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path

from .display_storage import DisplayRecords
from .inventory import Inventory
from .spaces import space_records


def _read(path: Path, default):
    try:
        # Some old manual brightness/temperature preferences contained NaN
        # or Infinity. Restore the normal default for those unset preferences.
        if path.name == "displays.json":
            return json.loads(path.read_bytes(), parse_constant=lambda _: None)
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return default
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Cannot load {path}: {exc}") from exc


def read_json_inventory(directory: Path, *,
                        prepare: Callable[[list[dict], dict, dict], None] | None = None) -> Inventory:
    devices = _read(directory / "devices.json", [])
    if not isinstance(devices, list):
        raise ValueError(f"Expected a list in {directory / 'devices.json'}")
    catalog = _read(directory / "displays.json", {"version": 2, "assemblies": [], "displays": []})
    data = _read(directory / "spaces.json", {"version": 1, "spaces": []})
    if prepare is not None:
        try:
            prepare(devices, catalog, data)
        except (AttributeError, KeyError, TypeError) as exc:
            raise ValueError("Cannot prepare the JSON inventory. Check device and display references.") from exc
    try:
        displays = DisplayRecords.from_json(catalog).rows
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Cannot import displays.json: {exc}") from exc
    try:
        if (not isinstance(data, dict) or data.keys() != {"version", "spaces"}
                or type(data["version"]) is not int or data["version"] != 1):
            raise ValueError("Unknown space catalog format")
        spaces = space_records(data["spaces"])
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Cannot import spaces.json: {exc}") from exc
    return Inventory(devices, displays, spaces)
