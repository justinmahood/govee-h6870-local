"""Persistent logical displays and compilation into device frame addresses."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass, field, replace
from threading import Lock
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ..rendering import PALETTES, Frame, Point3D, RGB
from ..rendering.audio import RenderTuning, SpatialMusicRenderer
from .animations import FIXED_COLORS, STREAM_NAMES, WAVE, Animation, EffectStyle, target_tuning
from .commands import MAX_CUSTOM_COLORS
from .display_definition import (
    DisplayDefinition, OutputMap, assembly_outputs, catalog_digest, physical_outputs, validate_assembly_fields,
)
from .display_storage import fixed_definition, validate_unique
from .placement import LayoutConflictError

if TYPE_CHECKING:
    from .device_manager import DeviceManager, ManagedDevice

PREVIEW_FPS = 15
PREVIEW_EFFECTS = STREAM_NAMES

# Device, logical frame length, then (sample, destination) pairs.
OutputRoutes = tuple[tuple[str, int, tuple[tuple[int, int], ...]], ...]


@dataclass(frozen=True, slots=True)
class DisplayPlan:
    """One immutable render order. Compile again after changing the catalog."""

    revision: str
    points: tuple[Point3D, ...]
    spans: tuple[tuple[str, slice], ...]
    routes: OutputRoutes
    tuning: Callable[[], RenderTuning] = field(default=RenderTuning, kw_only=True, repr=False, compare=False)

    def renderer(self, effect: str, *, style: dict | None = None) -> Animation:
        return Animation(self.points, effect, EffectStyle.parse(style), tuning=self.tuning)

    def preview(self, effect: str, *, style: dict | None = None) -> bytes:
        """Render a four-second RGB clip in sample order, without a device lease."""
        return preview_clip(self.renderer(effect, style=style))

    def scatter(self, frame: Frame, buffers: dict[str, list[RGB]]) -> None:
        """Fill assigned slots only. Check every buffer before touching any of them."""
        if len(frame) != len(self.points):
            raise ValueError("Expected one color per display sample")
        for device_id, count, _ in self.routes:
            if not isinstance(buffers.get(device_id), list) or len(buffers[device_id]) != count:
                raise ValueError(f"Missing or incorrectly sized frame for {device_id}")
        for device_id, _, pairs in self.routes:
            dest = buffers[device_id]
            for sample, slot in pairs:
                dest[slot] = frame[sample]


def preview_clip(render: Callable[[float], Frame]) -> bytes:
    frames = bytearray()
    for i in range(4 * PREVIEW_FPS):
        for rgb in render(i / PREVIEW_FPS):
            frames.extend(rgb)
    return bytes(frames)


def _source(device: ManagedDevice) -> dict[str, Any]:
    # The manager lock pins registration and metadata. A calibration swaps
    # the entire points reference. Neither read needs the driver's I/O lock.
    layout = device.capabilities.display_layout
    points = device.points_3d
    count = len(points)
    outputs = list(physical_outputs(device))
    labels = list(layout.labels) if layout and layout.labels else [f"Pixel {i + 1}" for i in range(count)]
    reverse = device.reverse
    name = device.name
    kind = device.display_type
    if reverse:
        outputs.reverse()
        labels.reverse()
    return {"id": "device:" + device.id, "device_id": device.id, "name": name,
            "kind": kind if kind in ("point", "strip") else "cloud",
            "points": [list(p) for p in points], "labels": labels, "outputs": outputs}


def _sources(manager: DeviceManager) -> tuple[list[dict], list[dict]]:
    """Snapshot the registered geometry, including maps waiting for missing lights."""
    with manager._state_lock:
        devices = {d.id: _source(d) for d in manager.ordered_devices()}
        rows = []
        for display in manager.configured_displays():
            layout = display.layout_snapshot()
            members = [devices[d.id] for d in layout.devices]
            definition = display.definition
            if definition.output_map is None and (not members or len(members) != len(definition.device_ids)):
                continue
            row = layout.definition(display.display_id, display.name, members)
            if definition.output_map is None:
                spec = definition.storage_fields()
                del spec["name"]
                row.update(assembly=spec, has_joint_camera_map=display.has_joint_camera_map)
            else:
                row["missing"] = list(definition.missing)
            rows.append(row)
    return list(devices.values()), rows


def display_definitions(catalog: dict) -> dict[str, dict]:
    """Resolve IDs against the same live and saved geometry as the display list."""
    return {row["id"]: row for key in ("devices", "displays") for row in catalog[key]}


def _routing_sources(devices: list[dict], displays: list[dict]) -> tuple[list[dict], list[dict]]:
    """Address anonymous channels only within a detached catalog snapshot.

    These keys cannot be saved as output IDs. Rebuild them with the current
    membership and strand sizes when checking overlaps or compiling a plan.
    """
    if all(d["outputs"] for d in devices):
        return devices, displays
    routed = {}
    for d in devices:
        key = d["device_id"]
        routed[key] = d if d["outputs"] else {
            **d, "outputs": [f"slot:{key}:{i}" for i in range(len(d["points"]))],
        }
    rows = []
    for row in displays:
        if not row["outputs"]:
            spec = row["assembly"]
            members = [routed[key] for key in spec["device_ids"]]
            row = {**row, "outputs": assembly_outputs(members, spec["arrangement"])}
        rows.append(row)
    return list(routed.values()), rows


def _items(devices: list[dict], displays: list[dict]) -> list[dict]:
    """Build the small display list used by playback, spaces and music.

    Source describes where geometry is edited. It never changes the display
    identity or redirects an existing reference to a different coordinate set.
    """
    devices, displays = _routing_sources(devices, displays)
    sizes = {d["device_id"]: len(d["points"]) for d in devices}
    bindings = {output: d["device_id"] for d in devices for output in d["outputs"]}
    assembled_outputs = {frozenset(d["outputs"]) for d in displays if "assembly" in d}
    covered: set[str] = set()
    owners: dict[str, list[str]] = {}
    conflicts: dict[str, set[str]] = {}
    items = []
    for row in (*devices, *displays):
        source = "device" if "device_id" in row else "assembly" if "assembly" in row else "saved"
        key = row["id"]
        conflicts[key] = set()
        counts: dict[str, int] = {}
        for output in row["outputs"]:
            peers = owners.setdefault(output, [])
            for other in peers:
                conflicts[key].add(other)
                conflicts[other].add(key)
            peers.append(key)
            if output in bindings:
                device = bindings[output]
                counts[device] = counts.get(device, 0) + 1
        missing = len(row.get("missing", ()))
        complete = not missing and all(size == sizes[device] for device, size in counts.items())
        if source != "device" and complete:
            covered.update(counts)
        items.append({"id": key, "name": row["name"], "kind": row["kind"], "source": source,
                      "count": len(row["points"]), "automatic": source != "saved",
                      "device_ids": list(counts), "missing": missing, "complete": complete,
                      "primary": source != "saved" or frozenset(row["outputs"]) not in assembled_outputs})
        if "assembly" in row:
            a = row["assembly"]
            items[-1].update(
                assembly={"device_ids": list(a["device_ids"]), "arrangement": a["arrangement"],
                          "offsets": {k: list(v) for k, v in a["offsets"].items()}},
                has_joint_camera_map=row["has_joint_camera_map"],
            )
    for item in items:
        item["conflicts"] = sorted(conflicts[item["id"]])
        if item["source"] == "device":
            item["primary"] = item["device_ids"][0] not in covered
    return items


def _assembly_fields(values: dict, devices: list[dict], previous: DisplayDefinition | None) -> dict:
    if not isinstance(values, dict):
        raise ValueError("Provide a display name and an assembly of whole devices")
    data = values.get("assembly")
    if (values.keys() != {"name", "assembly"} or not isinstance(data, dict)
            or data.keys() - {"device_ids", "arrangement", "offsets"}):
        raise ValueError("Provide a display name and an assembly of whole devices")
    fields = {"name": values["name"], "member_ids": data.get("device_ids"),
              "arrangement": data.get("arrangement", previous.arrangement if previous else "stacked")}
    if "offsets" in data:
        fields["offsets"] = data["offsets"]
    validate_assembly_fields(fields)
    if len(fields["name"].strip()) > 80:
        raise ValueError("Use a display name of 1 to 80 characters")
    ids = fields["member_ids"]
    if len(set(ids)) != len(ids):
        raise ValueError("Choose each device only once")
    if not set(ids).issubset(d["device_id"] for d in devices):
        raise ValueError("Choose registered devices")
    if fields.get("offsets", {}).keys() - set(ids):
        raise ValueError("Only selected devices can have offsets")
    if fields["arrangement"] == "joint_camera_map" and (
        previous is None or previous.joint_points is None or tuple(ids) != previous.device_ids
    ):
        raise ValueError("Scan these devices in this order before using their joint map")
    if previous and "offsets" in fields and {
        k: tuple(round(float(c), 3) for c in v) for k, v in fields["offsets"].items()
    } == dict(previous.offsets):
        del fields["offsets"]
    return fields


class DisplayStore:
    """Serialize authoring independently of playback. Never persist a driver frame index."""

    def __init__(self, manager: DeviceManager) -> None:
        self.manager = manager
        self._lock = Lock()
        self._generation = uuid4().hex
        self._published: dict | None = None
        self._bindings: tuple = ()
        self._routes: dict[tuple[str, ...], OutputRoutes] = {}

    def _topology(self) -> tuple:
        # Registration and membership are protected by the manager lock.
        # Geometry lists and definitions are replaced as units on commit.
        # Retain the original references so the common case compares by identity.
        return (
            self._generation,
            tuple((d, d.name, d.hardware_id, d.reverse, d.capabilities, d.points_3d)
                  for d in self.manager.ordered_devices()),
            tuple((d, d.definition) for d in self.manager.configured_displays()),
        )

    def _current(self) -> dict:
        with self.manager._state_lock:
            bindings = self._topology()
            if self._published is not None and self._bindings == bindings:
                return self._published
            # A camera commit can publish a new point list during composition.
            # Only publish a catalog built from one stable set of bindings.
            while True:
                sources = _sources(self.manager)
                current = self._topology()
                if bindings == current:
                    break
                bindings = current
        catalog = self._catalog(*sources)
        self._bindings, self._published = bindings, catalog
        self._routes.clear()
        return catalog

    def routes(self, catalog: dict, ids: list[str]) -> OutputRoutes:
        """Cache immutable slot assignments only. Admission always rebinds live handles."""
        key = tuple(ids)
        with self._lock:
            if catalog is not self._published:
                raise LayoutConflictError("Displays changed. Reload before continuing.")
            if key not in self._routes:
                routes = resolve_outputs(catalog, ids)[1]
                if len(self._routes) >= 128:
                    self._routes.pop(next(iter(self._routes)))
                self._routes[key] = routes
            return self._routes[key]

    def _catalog(self, devices: list[dict], rows: list[dict]) -> dict:
        revision = catalog_digest([self._generation, devices, rows])
        return {"revision": revision, "items": _items(devices, rows),
                "devices": devices, "displays": rows,
                "preview_effects": list(PREVIEW_EFFECTS), "preview_fps": PREVIEW_FPS,
                "playback_effects": [WAVE, *PREVIEW_EFFECTS], "wave_effect": WAVE,
                "palettes": {k: [list(c) for c in v] for k, v in PALETTES.items()},
                "fixed_color_effects": list(FIXED_COLORS), "max_custom_colors": MAX_CUSTOM_COLORS,
                "music_effects": list(SpatialMusicRenderer.EFFECTS), "pulse_effect": SpatialMusicRenderer.PULSE}

    @contextmanager
    def snapshot(self, *, editing: bool = False) -> Iterator[dict]:
        """Borrow the internal read-only snapshot. Detach anything returned to a client."""
        with self._lock, self.manager._state_lock if editing else nullcontext():
            yield self._current()

    def catalog(self) -> dict:
        with self.snapshot() as catalog:
            return deepcopy(catalog)

    def edit(self, revision: str, display_id: str | None, values: dict | None) -> dict:
        if not isinstance(revision, str) or not revision:
            raise ValueError("Provide the display catalog revision")
        if display_id is not None and not isinstance(display_id, str):
            raise KeyError(display_id)
        manager = self.manager
        # Resolve the source from the registered display, never from the ID
        # or a replacement payload. Keep the catalog → inventory lock order.
        with self._lock, manager._state_lock:
            target = manager.displays.get(display_id) if display_id is not None else None
            previous = target.definition if target else None
            current = self._current()
            devices, rows = current["devices"], current["displays"]
            if revision != current["revision"]:
                raise LayoutConflictError("Displays or outputs changed. Reload before saving.")
            if display_id is not None and not any(row["id"] == display_id for row in rows):
                raise KeyError(display_id)
            if values is None:
                if target is None:
                    raise ValueError("Expected a new display")
                manager.remove_display(target.display_id)
            elif not isinstance(values, dict) or "id" in values:
                raise ValueError("The engine assigns display IDs")
            elif "assembly" in values:
                if previous is not None and previous.output_map is not None:
                    raise ValueError("A fixed layout cannot be replaced with a device assembly")
                fields = _assembly_fields(values, devices, previous)
                if target is None:
                    display_id = manager.register_display(**fields).display_id
                else:
                    with target._state_lock:
                        if target.definition is not previous:
                            raise LayoutConflictError("The display changed. Reload before saving.")
                        manager.update_display(target.display_id, fields)
            else:
                if previous is not None and previous.output_map is None:
                    raise ValueError("Provide a display name and an assembly of whole devices")
                local_id = target.id if target is not None else manager.allocate_display_id()
                row = fixed_definition({**values, "id": local_id})
                definition = DisplayDefinition.bind(row["name"], OutputMap.from_fields(row), manager.output_index())
                if definition.missing:
                    raise ValueError("Replace or remove missing outputs before saving")
                display_id = manager.save_definition(local_id, definition).display_id
            self._generation = uuid4().hex
            result = self._current()
            manager.broadcast("displays_update", {"revision": result["revision"]})
            return {**deepcopy(result), "display_id": display_id}

    def tuning_for(self, ids: list[str]) -> Callable[[], RenderTuning]:
        """Capture the original registration, never a fresh lookup in the frame loop."""
        if len(ids) != 1:
            return RenderTuning
        key = ids[0]
        target = (self.manager.devices.get(key[7:]) if key.startswith("device:")
                  else self.manager.displays.get(key))
        if target is None:
            return RenderTuning
        return lambda: target_tuning(target)

    def compile(self, ids: list[str]) -> DisplayPlan:
        with self.snapshot() as catalog:
            plan = compile_plan(catalog, ids)
            settings = self.tuning_for(ids)()
            return replace(plan, tuning=lambda: settings)


def resolve_displays(catalog: dict, ids: list[str]) -> list[dict]:
    return _resolve_routes(catalog, ids)[1]


def _resolve_routes(catalog: dict, ids: list[str]) -> tuple[list[dict], list[dict]]:
    if not isinstance(ids, list) or not ids or not all(isinstance(k, str) and k for k in ids):
        raise ValueError("Select at least one display")
    devices, displays = _routing_sources(catalog["devices"], catalog["displays"])
    choices = {row["id"]: row for row in (*devices, *displays)}
    selected = [choices[k] for k in ids]
    validate_unique(selected)
    for row in selected:
        if row.get("missing"):
            raise ValueError(f"Missing output at sample {row['missing'][0] + 1} of {row['name']}")
    return devices, selected


def resolve_outputs(catalog: dict, ids: list[str]) -> tuple[list[dict], OutputRoutes]:
    """Use one slot order for commands and rendering, without placing any points."""
    devices, selected = _resolve_routes(catalog, ids)
    slots = {key: (d["device_id"], i) for d in devices for i, key in enumerate(d["outputs"])}
    sizes = {d["device_id"]: len(d["points"]) for d in devices}
    routes: dict[str, list[tuple[int, int]]] = {}
    sample = 0
    for d in selected:
        for i, key in enumerate(d["outputs"]):
            address = slots.get(key)
            if address is None:
                raise ValueError(f"Missing output at sample {i + 1} of {d['name']}")
            device_id, index = address
            routes.setdefault(device_id, []).append((sample, index))
            sample += 1
    return selected, tuple((key, sizes[key], tuple(pairs)) for key, pairs in routes.items())


def bind_outputs(routes: OutputRoutes, registrations: dict[str, ManagedDevice], *,
                 blackout_unselected: bool = False) -> list[ManagedDevice]:
    """Bind only to the registrations captured before resolving the catalog."""
    outputs = []
    for key, count, pairs in routes:
        if len(pairs) != count and not blackout_unselected:
            raise ValueError("Include every output of each device or explicitly allow unselected lights to go dark")
        device = registrations.get(key)
        if device is None or device._closed or device.capabilities.pixel_count != count:
            raise LayoutConflictError("Outputs changed. Reload before continuing.")
        outputs.append(device)
    return outputs


def compile_plan(catalog: dict, ids: list[str]) -> DisplayPlan:
    selected, routes = resolve_outputs(catalog, ids)
    points, spans = [], []
    for d in selected:
        start = len(points)
        points.extend(tuple(point) for point in d["points"])
        spans.append((d["id"], slice(start, len(points))))
    return DisplayPlan(catalog["revision"], tuple(points), tuple(spans), routes)
