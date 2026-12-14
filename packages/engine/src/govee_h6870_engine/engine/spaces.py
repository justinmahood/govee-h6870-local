"""Optional named selections of automatic and user-defined displays."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import re
from typing import Any
from uuid import uuid4

from ..rendering.geometry import SpaceTransform
from ..rendering.spatial import traveling_wave
from .config import atomic_write_json
from .displays import (
    PREVIEW_EFFECTS, PREVIEW_FPS, DisplayPlan, DisplayStore, catalog_digest, compile_plan, preview_clip,
    resolve_displays,
)
from .placement import LayoutConflictError

WAVE = "Wave · 1 m/s"


@dataclass(frozen=True, slots=True)
class SpacePlan(DisplayPlan):
    """Shared meter coordinates with the exact same route order as the source displays."""

    transforms: tuple[SpaceTransform, ...]

    def layout(self) -> dict:
        return {"revision": self.revision, "points": self.points,
                "members": [{"id": key, "start": span.start, "count": span.stop - span.start,
                             **asdict(transform)}
                            for (key, span), transform in zip(self.spans, self.transforms, strict=True)]}

    def preview(self, effect: str) -> bytes:
        if effect == WAVE:
            return preview_clip(traveling_wave(self.points))
        return DisplayPlan.preview(self, effect)


def _transform(value: dict) -> SpaceTransform:
    if (not isinstance(value, dict) or "position" not in value
            or value.keys() - {"position", "rotation", "scale"}):
        raise ValueError("A placement requires a position and optional rotation and scale")
    return SpaceTransform(**value)


def _selection(raw: dict) -> dict:
    ids = raw.get("display_ids")
    if (not isinstance(ids, list) or len(ids) < 2 or not all(isinstance(k, str) and k for k in ids)
            or len(ids) != len(set(ids))):
        raise ValueError("Choose at least two different displays without duplicates")
    placements = raw.get("placements", {})
    if not isinstance(placements, dict) or placements.keys() - set(ids):
        raise ValueError("Only selected displays can have placements")
    return {"display_ids": ids, "placements": {k: asdict(_transform(v)) for k, v in placements.items()}}


def _compile(catalog: dict, row: dict, revision: str) -> SpacePlan:
    try:
        plan = compile_plan(catalog, row["display_ids"])
    except KeyError as exc:
        raise ValueError("A display is unavailable. Replace or remove it.") from exc
    placements = row["placements"]
    points, transforms = [], []
    for i, (key, span) in enumerate(plan.spans):
        if key in placements:
            transform = _transform(placements[key])
        else:
            # An illustrative row works immediately. Nothing is measured or written.
            x = (i - (len(plan.spans) - 1) / 2) * 2.5
            transform = SpaceTransform((x, 0, 1 if span.stop - span.start == 1 else 0))
        transforms.append(transform)
        points.extend(transform.place(plan.points[span]))
    return SpacePlan(revision, tuple(points), plan.spans, plan.routes, tuple(transforms))


def _definition(raw: dict) -> dict:
    if not isinstance(raw, dict) or raw.keys() - {"placements"} != {"id", "name", "display_ids"}:
        raise ValueError("Expected a space name and display_ids")
    key, name = raw["id"], raw["name"]
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("Invalid space ID")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("Use a space name of 1 to 80 characters")
    return {"id": key, "name": name.strip(), **_selection(raw)}


def _status(catalog: dict, row: dict) -> dict:
    # Missing members stay in the file. Never silently drop them or match by name.
    try:
        resolve_displays(catalog, row["display_ids"])
    except KeyError:
        return {**row, "issue": "A display is unavailable. Replace or remove it."}
    except ValueError as exc:
        return {**row, "issue": str(exc)}
    return {**row, "issue": None}


def _choices(catalog: dict) -> list[dict]:
    """Only automatic and named displays can overlap. Group layouts are templates."""
    devices = catalog["devices"]
    parents = {key: d["id"] for d in devices for key in d["outputs"]}
    choices = devices + catalog["displays"]
    conflicts: dict[str, set[str]] = {d["id"]: set() for d in choices}
    for d in catalog["displays"]:
        for key in d["outputs"]:
            if key in parents:
                conflicts[d["id"]].add(parents[key])
                conflicts[parents[key]].add(d["id"])
    return [{"id": d["id"], "name": d["name"], "kind": d["kind"], "count": len(d["points"]),
             "automatic": "device_id" in d, "missing": len(d.get("missing", [])),
             "conflicts": sorted(conflicts[d["id"]])} for d in choices]


class SpaceStore:
    """The display store serializes both catalogs. Space writes never rewrite a display."""

    def __init__(self, displays: DisplayStore) -> None:
        self.displays = displays
        self.path = displays.manager.data_dir / "spaces.json"
        self._generation = uuid4().hex

    def _read(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_bytes())
            if (not isinstance(data, dict) or data.keys() != {"version", "spaces"}
                    or type(data["version"]) is not int or data["version"] != 1 or not isinstance(data["spaces"], list)):
                raise ValueError("Invalid space catalog")
            rows = [_definition(row) for row in data["spaces"]]
            if len({row["id"] for row in rows}) != len(rows):
                raise ValueError("Duplicate space ID")
            return rows
        except FileNotFoundError:
            return []
        except (ValueError, RecursionError) as exc:
            raise OSError("Cannot read spaces.json") from exc

    def _revision(self, catalog: dict, rows: list[dict]) -> str:
        return catalog_digest([self._generation, catalog["revision"], rows])

    def _catalog(self, catalog: dict, rows: list[dict]) -> dict:
        return {"revision": self._revision(catalog, rows), "display_revision": catalog["revision"],
                "preview_effects": [WAVE, *PREVIEW_EFFECTS], "preview_fps": PREVIEW_FPS,
                "displays": _choices(catalog), "spaces": [_status(catalog, row) for row in rows]}

    def catalog(self) -> dict:
        with self.displays.snapshot() as catalog:
            return self._catalog(catalog, self._read())

    def _check(self, catalog: dict, rows: list[dict], revision: str) -> None:
        if not isinstance(revision, str) or not revision:
            raise ValueError("Provide the space catalog revision")
        if revision != self._revision(catalog, rows):
            raise LayoutConflictError("Spaces or displays changed. Reload before continuing.")

    def compile(self, selection: str | dict, revision: str | None) -> SpacePlan:
        with self.displays.snapshot() as catalog:
            rows = self._read()
            if revision is not None:
                self._check(catalog, rows, revision)
            current = self._revision(catalog, rows)
            if isinstance(selection, str):
                row = next((r for r in rows if r["id"] == selection), None)
                if row is None:
                    raise KeyError(selection)
            else:
                if not isinstance(selection, dict) or selection.keys() - {"display_ids", "placements"}:
                    raise ValueError("Expected display_ids and optional placements")
                row = _selection(selection)
        return _compile(catalog, row, current)

    def edit(self, revision: str, space_id: str | None, values: dict[str, Any] | None) -> dict:
        with self.displays.snapshot() as catalog:
            rows = self._read()
            self._check(catalog, rows, revision)
            if space_id is None:
                if values is None:
                    raise ValueError("Expected a new space")
                index, space_id = len(rows), uuid4().hex
            else:
                index = next((i for i, row in enumerate(rows) if row["id"] == space_id), -1)
                if index < 0:
                    raise KeyError(space_id)
            if values is None:
                del rows[index]
            else:
                if "id" in values:
                    raise ValueError("The engine assigns space IDs")
                # A membership-only edit preserves placements for retained IDs.
                if index < len(rows) and "placements" not in values:
                    ids = _selection(values)["display_ids"]
                    values = {**values, "placements": {k: v for k, v in rows[index]["placements"].items() if k in ids}}
                row = _definition({**values, "id": space_id})
                _compile(catalog, row, revision)
                rows[index:index + 1] = [row]
            atomic_write_json(self.path, {"version": 1, "spaces": rows})
            self._generation = uuid4().hex
            result = self._catalog(catalog, rows)
            self.displays.manager.broadcast("spaces_update", {"revision": result["revision"]})
            return {**result, "space_id": space_id}
