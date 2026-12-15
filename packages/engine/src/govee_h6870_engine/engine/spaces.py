"""Optional named selections of automatic and user-defined displays."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import re
from typing import Any
from uuid import uuid4

from ..rendering.audio import SpatialMusicRenderer
from ..rendering.composer import SyntheticAudioGenerator
from ..rendering.geometry import SpaceTransform
from ..rendering.spatial import EffectRenderer, traveling_wave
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
                "outputs": [{"device_id": key, "selected": len(pairs), "total": count}
                            for key, count, pairs in self.routes],
                "members": [{"id": key, "start": span.start, "count": span.stop - span.start,
                             **asdict(transform)}
                            for (key, span), transform in zip(self.spans, self.transforms, strict=True)]}

    def renderer(self, effect: str, *, speed_mps: float | None = None) -> EffectRenderer:
        if effect == WAVE:
            speed = 1.0 if speed_mps is None else speed_mps
            if type(speed) not in (int, float) or not 0 < speed <= 100:
                raise ValueError("Wave speed must be positive and at most 100 m/s")
            return traveling_wave(self.points, speed)
        if speed_mps is not None:
            raise ValueError("Only Wave takes a speed in meters per second")
        return DisplayPlan.renderer(self, effect)

    def music_renderer(self, effect: str, *, speed_mps: float | None = None,
                       origin_id: str | None = None) -> SpatialMusicRenderer:
        """Resolve the pulse origin once, in the same coordinates as all output samples."""
        origin = None
        if effect == SpatialMusicRenderer.PULSE or origin_id is not None:
            ids = [key for key, _ in self.spans]
            if origin_id is not None and origin_id not in ids:
                raise ValueError("Choose a pulse origin from the selected displays")
            origin = self.transforms[0 if origin_id is None else ids.index(origin_id)].position
        return SpatialMusicRenderer(self.points, effect, speed_mps=speed_mps, origin=origin)

    def preview(self, effect: str, *, speed_mps: float | None = None, origin_id: str | None = None) -> bytes:
        if effect in SpatialMusicRenderer.EFFECTS:
            render = self.music_renderer(effect, speed_mps=speed_mps, origin_id=origin_id)
            demo = SyntheticAudioGenerator()
            return preview_clip(lambda t: render.render(demo.sample("beat_120", t), t))
        if origin_id is not None:
            raise ValueError("Choose Bass Pulse to set a pulse origin")
        return preview_clip(self.renderer(effect, speed_mps=speed_mps))


def _transform(value: dict) -> SpaceTransform:
    if (not isinstance(value, dict) or "position" not in value
            or value.keys() - {"position", "rotation", "scale"}):
        raise ValueError("A placement requires a position and optional rotation and scale")
    return SpaceTransform(**value)


def _selection(raw: dict, *, temporary: bool = False) -> dict:
    ids = raw.get("display_ids")
    if (not isinstance(ids, list) or not ids or not all(isinstance(k, str) and k for k in ids)
            or len(ids) != len(set(ids))):
        raise ValueError("Choose one or more displays without duplicates")
    if not temporary and len(ids) < 2:
        raise ValueError("Choose at least two different displays to save a space")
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
    """Report physical overlap across devices, live groups and independent copies."""
    choices = catalog["devices"] + catalog["groups"] + catalog["displays"]
    owners: dict[str, list[str]] = {}
    conflicts: dict[str, set[str]] = {d["id"]: set() for d in choices}
    for d in choices:
        for key in d["outputs"]:
            peers = owners.setdefault(key, [])
            for other in peers:
                conflicts[d["id"]].add(other)
                conflicts[other].add(d["id"])
            peers.append(d["id"])
    return [{"id": d["id"], "name": d["name"], "kind": d["kind"], "count": len(d["points"]),
             "automatic": ":" in d["id"], "missing": len(d.get("missing", [])),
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
                "preview_effects": [WAVE, *PREVIEW_EFFECTS], "wave_effect": WAVE, "preview_fps": PREVIEW_FPS,
                "music_effects": list(SpatialMusicRenderer.EFFECTS), "pulse_effect": SpatialMusicRenderer.PULSE,
                "displays": _choices(catalog), "spaces": [_status(catalog, row) for row in rows]}

    def catalog(self) -> dict:
        with self.displays.snapshot() as catalog:
            return self._catalog(catalog, self._read())

    def music_catalog(self) -> dict:
        """Logical music destinations, including hidden copies and unavailable saved rows."""
        with self.displays.snapshot() as catalog:
            spaces = self._read()
            revision = self._revision(catalog, spaces)
        devices = catalog["devices"]
        groups = catalog["groups"]
        named = catalog["displays"]
        by_id = {d["id"]: d for d in devices + groups + named}
        # A live group takes precedence over an exact copy, but a saved space
        # still resolves its original display ID and saved coordinates.
        grouped = {frozenset(d["outputs"]) for d in groups}
        assigned = {k for d in groups for k in d["outputs"]}
        modes = {d.id: d.sync_source for d in self.displays.manager.ordered_devices()}
        names = {d["device_id"]: d["name"] for d in devices}
        targets = []

        def append(row: dict, kind: str, visible: bool) -> None:
            space = kind == "space"
            key = "space:" + row["id"] if space else row["id"]
            ids = row["display_ids"] if space else [key]
            selection = row if space else {"display_ids": ids, "placements": {}}
            members, issue = [], None
            try:
                plan = _compile(catalog, selection, revision)
                for device_id, count, pairs in plan.routes:
                    if len(pairs) != count:
                        issue = "Include every light on each device for automatic playback"
                    members.append({"id": device_id, "name": names[device_id],
                                    "sync_source": modes.get(device_id, "off")})
            except ValueError as exc:
                issue = str(exc)
            if not issue and kind == "display":
                assigned.update(row["outputs"])
            targets.append({"id": key, "name": row["name"], "kind": kind,
                            "default_enabled": visible and not issue, "issue": issue, "devices": members,
                            "display_ids": ids, "signature": catalog_digest(
                                [selection, [by_id.get(k) for k in ids]])})

        for group in groups:
            append(group, "group", True)
        for display in named:
            append(display, "display", frozenset(display["outputs"]) not in grouped)
        for device in devices:
            append(device, "device", assigned.isdisjoint(device["outputs"]))
        for space in spaces:
            append(space, "space", True)
        return {"targets": targets, "revision": revision, "effects": list(SpatialMusicRenderer.EFFECTS)}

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
                row = _selection(selection, temporary=True)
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
