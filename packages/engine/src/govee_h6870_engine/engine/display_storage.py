"""One inventory of configured displays. Isolate the version 2 file format here."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
from threading import Lock
from uuid import uuid4

from .config import atomic_write_json
from .display_definition import validate_assembly_fields
from .registration import slugify_id

_LOGGER = logging.getLogger(__name__)
_MAX_COORDINATE = 10_000


def saved_display_id(local_id: str) -> str:
    """The public identifier is independent of the source of the geometry."""
    return "display:" + local_id


def fixed_definition(raw: dict) -> dict:
    if not isinstance(raw, dict) or raw.keys() != {"id", "name", "kind", "points", "outputs"}:
        raise ValueError("Expected a name, kind, points and outputs")
    key, name, kind = raw["id"], raw["name"], raw["kind"]
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("Invalid display ID")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("Use a display name of 1 to 80 characters")
    if kind not in ("point", "strip", "cloud"):
        raise ValueError("Choose a point, strip or cloud")
    outputs, points = raw["outputs"], raw["points"]
    if not isinstance(outputs, list) or not outputs or not isinstance(points, list) or len(outputs) != len(points):
        raise ValueError("Provide a position for each selected output")
    if kind == "point" and len(points) != 1:
        raise ValueError("A point display needs exactly one output")
    if any(not isinstance(k, str) or not re.fullmatch("[0-9a-f]{64}", k) for k in outputs):
        raise ValueError("Invalid output ID")
    if len(set(outputs)) != len(outputs):
        raise ValueError("Each output can only be selected once")
    # Scans and multi-strand arrangements can exceed the normalized driver bounds.
    for xyz in points:
        if not isinstance(xyz, (list, tuple)) or len(xyz) != 3 or any(
            type(v) not in (int, float) or not -_MAX_COORDINATE <= v <= _MAX_COORDINATE for v in xyz
        ):
            raise ValueError(f"Expected three finite coordinates between -{_MAX_COORDINATE} and {_MAX_COORDINATE} per position")
    coordinates = [list(map(float, xyz)) for xyz in points]
    return {"id": key, "name": name.strip(), "kind": kind, "outputs": outputs, "points": coordinates}


def validate_unique(rows: list[dict]) -> None:
    owned: dict[str, str] = {}
    ids: set[str] = set()
    for row in rows:
        if row["id"] in ids:
            raise ValueError("Duplicate display ID")
        ids.add(row["id"])
        for key in row["outputs"]:
            if key in owned:
                raise ValueError(f"Output assigned to both {owned[key]} and {row['name']}")
            owned[key] = row["name"]


def _validate_assemblies(assemblies: object) -> list[dict]:
    if not isinstance(assemblies, list):
        raise ValueError("Expected a list of assemblies")
    seen: set[str] = set()
    for row in assemblies:
        key = row.get("id") if isinstance(row, dict) else None
        if not isinstance(key, str) or not key or slugify_id(key) != key or key in seen:
            raise ValueError("Invalid or duplicate assembly ID")
        seen.add(key)
        ids = row.get("device_ids")
        validate_assembly_fields(dict(name=row.get("name"), member_ids=ids,
                                      arrangement=row.get("arrangement"), offsets=row.get("offsets")))
        if len(row["name"].strip()) > 80:
            raise ValueError("Use a display name of 1 to 80 characters")
        if len(set(ids)) != len(ids) or not isinstance(row.get("state"), dict):
            raise ValueError("Invalid assembly members or settings")
    return assemblies


@dataclass(frozen=True, slots=True)
class DisplayRecords:
    rows: list[dict]

    def __post_init__(self) -> None:
        if len({row["id"] for row in self.rows}) != len(self.rows):
            raise ValueError("Duplicate display ID")

    def allocate_id(self, suggested: str | None = None) -> str:
        """Allocate from one namespace, including displays with missing hardware."""
        if suggested is not None and (
            not isinstance(suggested, str) or not suggested.isascii() or not suggested.isprintable()
            or len(suggested) > 80 or not slugify_id(suggested)
        ):
            raise ValueError("Expected a printable ASCII display ID of at most 80 characters")
        used = {row["id"] for row in self.rows}
        if suggested is None:
            # Recreating a name must not recover an old space, pairing or camera map.
            key = uuid4().hex
            while key in used:
                key = uuid4().hex
            return key
        stem = slugify_id(suggested)
        key = stem
        index = 2
        while key in used:
            suffix = f"_{index}"
            key = stem[:80 - len(suffix)].rstrip("_") + suffix
            index += 1
        return key


class DisplayFile:
    """Read and atomically replace the display catalog.

    Writers hold lock through the read, file replacement and publication of
    any new registrations. Readers always see a complete file. No code holding
    this lock waits on a device, display, or catalog lock.
    """

    def __init__(self, directory: Path) -> None:
        self.path = directory / "displays.json"
        self.lock = Lock()

    def read(self) -> DisplayRecords:
        try:
            data = json.loads(self.path.read_bytes())
            if (not isinstance(data, dict) or type(data.get("version")) is not int
                    or data["version"] != 2 or not isinstance(data.get("displays"), list)):
                raise ValueError("Unknown display catalog format")
            fixed = [fixed_definition(row) for row in data["displays"]]
            validate_unique(fixed)
            settings = data.get("settings", {})
            if not isinstance(settings, dict) or any(not isinstance(v, dict) for v in settings.values()):
                raise ValueError("Expected display settings by ID")
            rows = _validate_assemblies(data.get("assemblies"))
            rows.extend({**row, "state": settings.get(row["id"], {})} for row in fixed)
            return DisplayRecords(rows)
        except FileNotFoundError:
            return DisplayRecords([])
        except (ValueError, RecursionError) as exc:
            _LOGGER.warning("Cannot read %s: %s", self.path.name, exc)
            raise OSError(f"Cannot read {self.path.name}") from exc

    def write(self, rows: list[dict]) -> None:
        """Use the deployed v2 envelope, including optional preferences by map ID."""
        self.read()  # Never replace a corrupt or unknown file.
        DisplayRecords(rows)
        assemblies, fixed, settings = [], [], {}
        for row in rows:
            if "outputs" in row:
                geometry = dict(row)
                state = geometry.pop("state", None)
                if not isinstance(state, dict):
                    raise ValueError("Expected display settings")
                settings[row["id"]] = state
                fixed.append(fixed_definition(geometry))
            else:
                assemblies.append(row)
        validate_unique(fixed)
        atomic_write_json(self.path, {
            "version": 2, "displays": fixed, "assemblies": _validate_assemblies(assemblies),
            **({"settings": settings} if settings else {}),
        })
