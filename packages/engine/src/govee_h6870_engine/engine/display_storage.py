"""One atomic catalog for fixed point layouts and live display assemblies."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
from threading import Lock

from .config import atomic_write_bytes, atomic_write_json
from .display_assembly import validate_assembly_fields
from .registration import slugify_id

_LOGGER = logging.getLogger(__name__)
_MAX_COORDINATE = 10_000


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
        if len(set(ids)) != len(ids) or not isinstance(row.get("state"), dict):
            raise ValueError("Invalid assembly members or settings")
    return assemblies


@dataclass(frozen=True, slots=True)
class DisplayRecords:
    fixed: list[dict]
    assemblies: list[dict]
    legacy: bool = False
    original: bytes | None = None


class DisplayFile:
    """Only consult groups.json before the version 2 catalog is committed.

    Writers hold lock through the read, file replacement and publication of
    any new registrations. Readers always see a complete file. No code holding
    this lock waits on a device, display, or catalog lock.
    """

    def __init__(self, directory: Path) -> None:
        self.path = directory / "displays.json"
        self.legacy_path = directory / "groups.json"
        self.lock = Lock()

    def read(self) -> DisplayRecords:
        source = self.path.name
        try:
            try:
                original = self.path.read_bytes()
                data = json.loads(original)
            except FileNotFoundError:
                original = None
                data = {"version": 1, "displays": []}
            if (not isinstance(data, dict) or type(data.get("version")) is not int
                    or data["version"] not in (1, 2) or not isinstance(data.get("displays"), list)):
                raise ValueError("Unknown display catalog format")
            fixed = [fixed_definition(row) for row in data["displays"]]
            validate_unique(fixed)
            if data["version"] == 1:
                try:
                    source = self.legacy_path.name
                    legacy = json.loads(self.legacy_path.read_bytes())
                except FileNotFoundError:
                    return DisplayRecords(fixed, [], original=original)
                if not isinstance(legacy, list):
                    raise ValueError("Expected a legacy inventory")
                # DeviceManager normalizes old rows, names and preferences
                # before the first write, using the original startup rules.
                return DisplayRecords(fixed, legacy, legacy=True, original=original)
            assemblies = _validate_assemblies(data.get("assemblies"))
            return DisplayRecords(fixed, assemblies)
        except (ValueError, RecursionError) as exc:
            _LOGGER.warning("Cannot read display catalog %s: %s", source, exc)
            raise OSError(f"Cannot read {source}") from exc

    def write(self, *, fixed: list[dict] | None = None, assemblies: list[dict] | None = None) -> None:
        current = self.read()
        if current.legacy and assemblies is None:
            raise OSError("Restart to finish upgrading legacy displays")
        if fixed is None:
            next_fixed = current.fixed
        else:
            if not isinstance(fixed, list):
                raise ValueError("Expected a list of displays")
            next_fixed = [fixed_definition(row) for row in fixed]
            validate_unique(next_fixed)
        next_assemblies = current.assemblies if assemblies is None else _validate_assemblies(assemblies)
        if current.original is not None:
            # A failed catalog replacement can retry using the same backup.
            backup = self.path.with_name("displays.v1.json")
            try:
                atomic_write_bytes(backup, current.original, overwrite=False)
            except FileExistsError:
                if backup.read_bytes() != current.original:
                    raise OSError("A different displays.v1.json backup already exists")
        atomic_write_json(self.path, {
            "version": 2, "displays": next_fixed, "assemblies": next_assemblies,
        })
