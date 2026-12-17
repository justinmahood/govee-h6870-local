"""Compile a display, temporary selection or saved space into one playback plan."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
import json
import logging
import re
from typing import Any
from uuid import uuid4

from ..rendering import Point3D
from ..rendering.audio import RenderTuning, SpatialMusicRenderer
from ..rendering.composer import EffectPreset, SyntheticAudioGenerator
from ..rendering.geometry import SpaceTransform
from .animations import Animation, EffectStyle
from .config import atomic_write_json
from .displays import (
    WAVE, DisplayPlan, DisplayStore, catalog_digest, compile_plan, preview_clip,
    OutputRoutes, display_definitions, resolve_displays,
)
from .placement import LayoutConflictError
from .programs import BoundEffect, Geometry, Program, TimedProgram
from .sources import PlaybackSettings


@dataclass(frozen=True, slots=True)
class DisplaySelection:
    """Keep display IDs distinct from saved space IDs, even for equal UUIDs."""

    id: str

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("Choose a display")


@dataclass(frozen=True, slots=True)
class PlaybackPlan(DisplayPlan):
    """Shared meter coordinates with the exact same route order as the source displays."""

    transforms: tuple[SpaceTransform, ...]
    presets: tuple[tuple[str, EffectPreset], ...] = field(default=(), repr=False, compare=False)

    local_points: tuple[Point3D, ...] = field(default=(), repr=False)

    def snapshot(self) -> PlaybackPlan:
        """Detach preview settings from the live registration and running sessions."""
        tuning = self.tuning()
        return replace(self, tuning=lambda: tuning)

    @property
    def geometry(self) -> Geometry:
        return Geometry(self.local_points or self.points, self.points, self.spans)

    def layout(self) -> dict:
        return {"revision": self.revision, "points": self.points,
                "outputs": [{"device_id": key, "selected": len(pairs), "total": count}
                            for key, count, pairs in self.routes],
                "members": [{"id": key, "start": span.start, "count": span.stop - span.start,
                             **_fields(transform)}
                            for (key, span), transform in zip(self.spans, self.transforms, strict=True)]}

    def renderer(self, effect: str, *, speed_mps: float | None = None, style: dict | None = None) -> Animation:
        preset = next((p for key, p in self.presets if key == effect), None)
        return Animation(self.points, effect, EffectStyle.parse(style), speed_mps, preset, tuning=self.tuning)

    def music_renderer(self, effect: str, *, speed_mps: float | None = None,
                       origin_id: str | None = None, style: dict | None = None) -> SpatialMusicRenderer:
        """Resolve the pulse origin once, in the same coordinates as all output samples."""
        origin = None
        if effect == SpatialMusicRenderer.PULSE or origin_id is not None:
            ids = [key for key, _ in self.spans]
            if origin_id is not None and origin_id not in ids:
                raise ValueError("Choose a pulse origin from the selected displays")
            origin = self.transforms[0 if origin_id is None else ids.index(origin_id)].position
        settings = EffectStyle.parse(style)
        return SpatialMusicRenderer(self.points, effect, speed_mps=speed_mps, origin=origin,
                                    palette=settings.colors, speed=settings.speed, tuning=self.tuning)

    def bind(self, effect: str | TimedProgram, *, speed_mps: float | None = None,
             origin_id: str | None = None, style: dict | None = None) -> BoundEffect:
        """Bind from the effect definition. A provider never selects the renderer."""
        if isinstance(effect, TimedProgram):
            if speed_mps is not None or origin_id is not None:
                raise ValueError("A timed program defines its own cues")
            return BoundEffect(effect.bind(self.geometry),
                               PlaybackSettings(effect.name, effect.name, EffectStyle(), None))
        if effect in SpatialMusicRenderer.EFFECTS:
            music = self.music_renderer(effect, speed_mps=speed_mps, origin_id=origin_id, style=style)
            if music.effect == SpatialMusicRenderer.PULSE and origin_id is None:
                origin_id = self.spans[0][0]
            return BoundEffect(Program.music(music), PlaybackSettings(
                effect, effect, EffectStyle.parse(style), music.speed_mps), origin_id)
        if origin_id is not None:
            raise ValueError("Choose Bass Pulse to set a pulse origin")
        render = self.renderer(effect, speed_mps=speed_mps, style=style)
        return BoundEffect(Program.effect(render), PlaybackSettings(
            effect, render.name, render.style, render.speed_mps))

    def preview(self, effect: str, *, speed_mps: float | None = None, origin_id: str | None = None,
                style: dict | None = None, inputs: dict | None = None) -> bytes:
        bound = self.bind(effect, speed_mps=speed_mps, origin_id=origin_id, style=style)
        if inputs is not None:
            if not isinstance(inputs, dict) or (inputs and (inputs.keys() != {"audio"}
                    or not isinstance(inputs["audio"], str) or not inputs["audio"])):
                raise ValueError("Expected an audio input binding")
            bound.validate_audio(inputs.get("audio"))
        demo = SyntheticAudioGenerator() if inputs or bound.program.audio == "required" else None
        return preview_clip(lambda t: bound.program.sample(t, demo.sample("beat_120", t) if demo else None))


# Preserve the public type used by existing space clients.
SpacePlan = PlaybackPlan


def _fields(transform: SpaceTransform) -> dict:
    # Preserve existing catalog digests and music client signatures.
    fields = asdict(transform)
    if not transform.mirror_depth:
        del fields["mirror_depth"]
    return fields


def _transform(value: dict) -> SpaceTransform:
    if (not isinstance(value, dict) or "position" not in value
            or value.keys() - {"position", "rotation", "scale", "mirror_depth"}):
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
    return {"display_ids": ids, "placements": {k: _fields(_transform(v)) for k, v in placements.items()}}


def _compile(catalog: dict, row: dict, revision: str) -> SpacePlan:
    try:
        plan = compile_plan(catalog, row["display_ids"])
    except KeyError as exc:
        raise ValueError("A display is unavailable. Replace or remove it.") from exc
    return _place(plan, row["placements"], revision)


def _place(plan: DisplayPlan, placements: dict, revision: str) -> PlaybackPlan:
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
    return PlaybackPlan(revision, tuple(points), plan.spans, plan.routes, tuple(transforms), local_points=plan.points)


def _definition(raw: dict) -> dict:
    if not isinstance(raw, dict) or raw.keys() - {"placements"} != {"id", "name", "display_ids"}:
        raise ValueError("Expected a space name and display_ids")
    key, name = raw["id"], raw["name"]
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("Invalid space ID")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("Use a space name of 1 to 80 characters")
    return {"id": key, "name": name.strip(), **_selection(raw)}


def space_records(rows: list[dict]) -> list[dict]:
    if not isinstance(rows, list):
        raise ValueError("Expected a list of spaces")
    result = [_definition(row) for row in rows]
    if len({row["id"] for row in result}) != len(result):
        raise ValueError("Duplicate space ID")
    return result


def _status(catalog: dict, row: dict) -> dict:
    # Keep missing members for repair. Never silently drop them or match by name.
    try:
        resolve_displays(catalog, row["display_ids"])
    except KeyError:
        return {**row, "issue": "A display is unavailable. Replace or remove it."}
    except ValueError as exc:
        return {**row, "issue": str(exc)}
    return {**row, "issue": None}


def _tuning_changes(values: dict) -> dict:
    limits = {"front_yaw_deg": (-180, 180), "music_sensitivity": (10, 300), "music_smoothing": (0, 95)}
    if not isinstance(values, dict) or not values or values.keys() - limits.keys():
        raise ValueError("Choose facing angle, sensitivity or smoothing")
    for key, value in values.items():
        low, high = limits[key]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{key} must be an integer between {low} and {high}")
    return values


class SpaceStore:
    """The display store serializes both catalogs. Space writes never rewrite a display."""

    def __init__(self, displays: DisplayStore) -> None:
        self.displays = displays
        self._generation = uuid4().hex
        self._tuning: dict[str, RenderTuning] = {}

    def _preferences(self, key: str) -> RenderTuning:
        # Call only under the catalog lock, for an existing saved Space ID.
        if key not in self._tuning:
            path = self.displays.manager.data_dir / f"tuning_space_{key}.json"
            try:
                tuning = RenderTuning(**_tuning_changes(json.loads(path.read_bytes())))
            except FileNotFoundError:
                tuning = RenderTuning()
            except (OSError, ValueError, RecursionError) as exc:
                logging.getLogger(__name__).warning("Could not read Space tuning: %s", exc)
                tuning = RenderTuning()
            self._tuning[key] = tuning
        return self._tuning[key]

    def tune(self, key: str, revision: str, values: dict) -> dict:
        # Tuning does not change geometry, pairing signatures or output membership.
        with self.displays.snapshot(editing=True) as catalog:
            rows = self._read()
            self._check(catalog, rows, revision)
            if not any(row["id"] == key for row in rows):
                raise KeyError(key)
            tuning = replace(self._preferences(key), **_tuning_changes(values))
            manager = self.displays.manager
            atomic_write_json(manager.data_dir / f"tuning_space_{key}.json", asdict(tuning))
            self._tuning[key] = tuning
            manager.broadcast("space_tuning_update", {"space_id": key, **asdict(tuning)})
            return asdict(tuning)

    def _read(self) -> list[dict]:
        # Catalog clients and edit proposals own detached copies.
        return deepcopy(self.displays.manager.space_rows)

    def _revision(self, catalog: dict, rows: list[dict]) -> str:
        return catalog_digest([self._generation, catalog["revision"], rows])

    def _presets(self) -> tuple[tuple[str, EffectPreset], ...]:
        # A name can be reused. Bind the preview and start to the same saved definition.
        return tuple(("preset:" + catalog_digest(p.to_dict()), deepcopy(p))
                     for p in self.displays.manager.preset_store.list_presets()
                     if p.category in ("stream", "both"))

    def _catalog(self, catalog: dict, rows: list[dict]) -> dict:
        presets = self._presets()
        return {"revision": self._revision(catalog, rows), "display_revision": catalog["revision"],
                "playback_tuning": True,
                "preview_effects": catalog["playback_effects"], "wave_effect": WAVE,
                "stream_presets": [{"id": key, "name": p.name, "fixed_palette": bool(
                    p.custom_colors or p.palette != "Default")} for key, p in presets],
                "palettes": catalog["palettes"], "fixed_color_effects": catalog["fixed_color_effects"],
                "max_custom_colors": catalog["max_custom_colors"],
                "preview_fps": catalog["preview_fps"], "music_effects": catalog["music_effects"],
                "pulse_effect": catalog["pulse_effect"],
                "displays": catalog["items"], "spaces": [_status(catalog, row) for row in rows]}

    def catalog(self) -> dict:
        with self.displays.snapshot() as catalog:
            return deepcopy(self._catalog(catalog, self._read()))

    def light_targets(self) -> dict:
        """Default lights and optional groups, without exposing geometry or presets."""
        with self.displays.snapshot() as catalog:
            spaces = self._read()
            revision = self._revision(catalog, spaces)
            tuning = {row["id"]: self._preferences(row["id"]) for row in spaces}
        # Use Control's primary layouts. If several whole-device assemblies
        # cover exactly the same hardware, prefer the first in inventory order.
        primary = {}
        for item in catalog["items"]:
            if item["primary"] and item["complete"]:
                primary.setdefault(frozenset(item["device_ids"]), item["id"])
        groups = []
        for row in spaces:
            try:
                routes = compile_plan(catalog, row["display_ids"]).routes
            except (KeyError, ValueError):
                continue  # A saved space may be waiting for a missing output.
            if routes and all(len(pairs) == count for _, count, pairs in routes):
                groups.append({"id": "space:" + row["id"], "name": row["name"],
                               "member_ids": [key for key, _, _ in routes], **asdict(tuning[row["id"]])})
        return {"primary": list(primary.values()), "spaces": groups, "revision": revision}

    def music_catalog(self) -> dict:
        """Logical music destinations, including hidden copies and unavailable saved rows."""
        with self.displays.snapshot() as catalog:
            spaces = self._read()
            revision = self._revision(catalog, spaces)
        devices = catalog["devices"]
        by_id = display_definitions(catalog)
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
            targets.append({"id": key, "name": row["name"], "kind": kind,
                            "default_enabled": visible and not issue, "issue": issue, "devices": members,
                            "display_ids": ids, "signature": catalog_digest(
                                [selection, [by_id.get(k) for k in ids]])})

        # Offer configured displays first, then their individual devices.
        for item in sorted(catalog["items"], key=lambda row: row["source"] == "device"):
            append(item, "device" if item["source"] == "device" else "display", item["primary"])
        for space in spaces:
            append(space, "space", True)
        presets = {key: p.name for key, p in self._presets() if p.category == "both"}
        return {"targets": targets, "revision": revision, "display_revision": catalog["revision"],
                "music_effects": catalog["music_effects"],
                "effects": list(dict.fromkeys([*SpatialMusicRenderer.EFFECTS, *catalog["preview_effects"], *presets])),
                "preset_names": presets}

    def _check(self, catalog: dict, rows: list[dict], revision: str) -> None:
        if not isinstance(revision, str) or not revision:
            raise ValueError("Provide the space catalog revision")
        if revision != self._revision(catalog, rows):
            raise LayoutConflictError("Spaces or displays changed. Reload before continuing.")

    def compile(self, selection: DisplaySelection | str | dict, revision: str | None) -> PlaybackPlan:
        catalog, row, current = self._resolve(selection, revision)
        if isinstance(selection, DisplaySelection):
            plan = _place(compile_plan(catalog, row["display_ids"]), {}, current)
        else:
            plan = _compile(catalog, row, current)
        # Snapshots for private clips, a live preference reader for running sessions.
        reader: Callable[[], RenderTuning]
        with self.displays.snapshot() as latest:
            if latest is not catalog:
                raise LayoutConflictError("Displays changed. Reload before continuing.")
            if isinstance(selection, str):
                self._check(latest, self._read(), current)
                initial = self._preferences(selection)

                def reader() -> RenderTuning:
                    return self._tuning.get(selection, initial)
            else:
                reader = self.displays.tuning_for(row["display_ids"])
        return replace(plan, presets=self._presets(), tuning=reader)

    def routes(self, selection: DisplaySelection | str, revision: str) -> OutputRoutes:
        catalog, row, _ = self._resolve(selection, revision)
        try:
            return self.displays.routes(catalog, row["display_ids"])
        except KeyError as exc:
            if isinstance(selection, DisplaySelection):
                raise
            raise ValueError("A display is unavailable. Replace or remove it.") from exc

    def _resolve(self, selection: DisplaySelection | str | dict, revision: str | None) -> tuple[dict, dict, str]:
        if isinstance(selection, DisplaySelection):
            # A display depends only on its own catalog, even if a saved
            # space was changed or deleted.
            with self.displays.snapshot() as catalog:
                if revision is not None and revision != catalog["revision"]:
                    raise LayoutConflictError("Displays or outputs changed. Reload before continuing.")
                return catalog, {"display_ids": [selection.id]}, catalog["revision"]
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
        return catalog, row, current

    def edit(self, revision: str, space_id: str | None, values: dict[str, Any] | None) -> dict:
        with self.displays.snapshot(editing=True) as catalog:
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
            manager = self.displays.manager
            manager.inventory_store.save(spaces=rows)
            manager.space_rows = deepcopy(rows)
            if values is None:
                try:
                    (manager.data_dir / f"tuning_space_{space_id}.json").unlink(missing_ok=True)
                    (manager.data_dir / f"scan_space_{space_id}.json").unlink(missing_ok=True)
                except OSError as exc:
                    # The deletion already committed. An unreferenced replay
                    # must not suppress the revision change or invite a retry.
                    logging.getLogger(__name__).warning("Could not remove retired space scan: %s", exc)
            self._generation = uuid4().hex
            result = deepcopy(self._catalog(catalog, rows))
            self.displays.manager.broadcast("spaces_update", {"revision": result["revision"]})
            return {**result, "space_id": space_id}
