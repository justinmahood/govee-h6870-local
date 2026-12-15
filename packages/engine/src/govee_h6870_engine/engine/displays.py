"""Persistent logical displays and compilation into device frame addresses."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import logging
import re
from threading import Lock
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ..rendering import PALETTES, Frame, Point3D, RGB
from ..rendering.audio import SpatialMusicRenderer
from .animations import FIXED_COLORS, STREAM_NAMES, WAVE, Animation, EffectStyle
from .commands import MAX_CUSTOM_COLORS
from .config import atomic_write_json
from .display_assembly import DisplayAssembly, validate_assembly_fields
from .placement import LayoutConflictError

if TYPE_CHECKING:
    from .device_manager import DeviceManager, ManagedDevice

_LOGGER = logging.getLogger(__name__)
_MAX_COORDINATE = 10_000
PREVIEW_FPS = 15
PREVIEW_EFFECTS = STREAM_NAMES


@dataclass(frozen=True, slots=True)
class DisplayPlan:
    """One immutable render order. Compile again after changing the catalog."""

    revision: str
    points: tuple[Point3D, ...]
    spans: tuple[tuple[str, slice], ...]
    # Device, logical frame length, then (sample, destination) pairs.
    routes: tuple[tuple[str, int, tuple[tuple[int, int], ...]], ...]

    def renderer(self, effect: str, *, style: dict | None = None) -> Animation:
        return Animation(self.points, effect, EffectStyle.parse(style))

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


def catalog_digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _source(device: ManagedDevice) -> dict[str, Any]:
    with device._state_lock:
        layout = device.capabilities.display_layout
        points = device.points_3d
        count = len(points)
        driver = device.driver_type
        identity = [driver, device.id]
        if layout and layout.output_ids:
            keys = layout.output_ids
        elif driver in ("virtual", "h6870"):
            # Logical strand slots are fixed. A resized strip is a different set.
            identity.extend([device.hardware_id, count])
            keys = tuple(str(i) for i in range(count))
        else:
            # An anonymous channel number may mean a different lamp after rediscovery.
            keys = ()
        labels = list(layout.labels) if layout and layout.labels else [f"Pixel {i + 1}" for i in range(count)]
        reverse = device.reverse
        name = device.name
        kind = device.display_type
    outputs = [catalog_digest([*identity, key]) for key in keys]
    if reverse:
        outputs.reverse()
        labels.reverse()
    return {"id": "device:" + device.id, "device_id": device.id, "name": name,
            "kind": kind if kind in ("point", "strip") else "cloud",
            "points": [list(p) for p in points], "labels": labels, "outputs": outputs}


def _sources(manager: DeviceManager) -> tuple[list[dict], list[dict]]:
    with manager._state_lock:
        devices = {d.id: _source(d) for d in manager.ordered_devices()}
        groups = []
        for display in manager.ordered_displays():
            with display._state_lock:
                layout = display.layout_snapshot()
                members = [devices[d.id] for d in layout.devices]
                if not members or any(not m["outputs"] for m in members):
                    continue
                row = layout.definition(display.display_id, display.name, members)
                row["assembly"] = {
                    "device_ids": list(display.member_ids), "arrangement": display.arrangement,
                    "offsets": {k: list(v) for k, v in display.offsets.items()},
                }
                row["has_joint_camera_map"] = display.has_joint_camera_map
                groups.append(row)
    return list(devices.values()), groups


def _definition(raw: dict) -> dict:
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


def _validate_unique(rows: list[dict]) -> None:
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


def display_definitions(catalog: dict) -> dict[str, dict]:
    """Resolve IDs against the same live and saved geometry as the display list."""
    return {row["id"]: row for key in ("devices", "groups", "displays") for row in catalog[key]}


def _items(devices: list[dict], groups: list[dict], saved: list[dict]) -> list[dict]:
    """Build the small display list used by playback, spaces and music.

    Source describes where geometry is edited. It never changes the display
    identity or redirects an existing reference to a different coordinate set.
    """
    sizes = {d["device_id"]: len(d["points"]) for d in devices}
    bindings = {output: d["device_id"] for d in devices for output in d["outputs"]}
    grouped = {frozenset(d["outputs"]) for d in groups}
    covered: set[str] = set()
    owners: dict[str, list[str]] = {}
    conflicts: dict[str, set[str]] = {}
    items = []
    for source, rows in (("device", devices), ("group", groups), ("saved", saved)):
        for row in rows:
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
            if source == "device" and not counts:
                # Drivers without stable channel IDs still support whole-device playback.
                counts[row["device_id"]] = sizes[row["device_id"]]
            missing = len(row.get("missing", ()))
            complete = not missing and all(size == sizes[device] for device, size in counts.items())
            if source != "device" and complete:
                covered.update(counts)
            items.append({"id": key, "name": row["name"], "kind": row["kind"], "source": source,
                          "count": len(row["points"]), "automatic": source != "saved",
                          "device_ids": list(counts), "missing": missing, "complete": complete,
                          "primary": source != "saved" or frozenset(row["outputs"]) not in grouped})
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


def _assembly_fields(values: dict, devices: list[dict], previous: DisplayAssembly | None) -> dict:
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
    if not set(ids).issubset(d["device_id"] for d in devices if d["outputs"]):
        raise ValueError("Choose registered devices with stable outputs")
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
        self.path = manager.data_dir / "displays.json"
        self._lock = Lock()
        self._generation = uuid4().hex

    def _read(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_bytes())
            if (not isinstance(data, dict) or type(data.get("version")) is not int
                    or data["version"] != 1 or not isinstance(data.get("displays"), list)):
                raise ValueError("Expected a version 1 display catalog")
            rows = [_definition(row) for row in data["displays"]]
            _validate_unique(rows)
            return rows
        except FileNotFoundError:
            return []
        except (ValueError, RecursionError) as exc:
            _LOGGER.warning("Cannot read display catalog %s: %s", self.path.name, exc)
            raise OSError("Cannot read displays.json") from exc

    def _catalog(self, devices: list[dict], groups: list[dict], rows: list[dict]) -> dict:
        revision = catalog_digest([self._generation, devices, groups, rows])
        available = {key for device in devices for key in device["outputs"]}
        saved = [{**row, "missing": [i for i, key in enumerate(row["outputs"]) if key not in available]}
                 for row in rows]
        return {"revision": revision, "items": _items(devices, groups, saved),
                "devices": devices, "groups": groups, "displays": saved,
                "preview_effects": list(PREVIEW_EFFECTS), "preview_fps": PREVIEW_FPS,
                "playback_effects": [WAVE, *PREVIEW_EFFECTS], "wave_effect": WAVE,
                "palettes": {k: [list(c) for c in v] for k, v in PALETTES.items()},
                "fixed_color_effects": list(FIXED_COLORS), "max_custom_colors": MAX_CUSTOM_COLORS,
                "music_effects": list(SpatialMusicRenderer.EFFECTS), "pulse_effect": SpatialMusicRenderer.PULSE}

    @contextmanager
    def snapshot(self) -> Iterator[dict]:
        """Serialize dependent edits against one detached set of display definitions."""
        with self._lock:
            yield self._catalog(*_sources(self.manager), self._read())

    def catalog(self) -> dict:
        with self.snapshot() as catalog:
            return catalog

    def _edit_assembly(self, revision: str, key: str | None, values: dict | None) -> dict:
        # Share the existing registration and persistence transaction. Keep the
        # catalog → inventory lock order used by snapshots and space editing.
        manager = self.manager
        with self._lock, manager._state_lock:
            target = manager.displays.get(key) if key else None
            previous = target.assembly if target else None
            devices, groups = _sources(manager)
            rows = self._read()
            if revision != catalog_digest([self._generation, devices, groups, rows]):
                raise LayoutConflictError("Displays or outputs changed. Reload before saving.")
            if key is not None and (not target or not any(row["id"] == key for row in groups)):
                raise KeyError(key)
            if target is None:
                if values is None:
                    raise ValueError("Expected a new display")
                # Never bind an old space, pairing or orphaned camera map by name.
                fields = _assembly_fields(values, devices, None)
                created = manager.register_display(local_id="grp_" + uuid4().hex, **fields)
                key = created.display_id
            else:
                with target._state_lock:
                    # A scan can commit independently of the inventory lock.
                    if target.assembly is not previous:
                        raise LayoutConflictError("The display changed. Reload before saving.")
                    if values is None:
                        manager.remove_display(target.display_id)
                    else:
                        manager.update_display(target.display_id, _assembly_fields(values, devices, previous))
            self._generation = uuid4().hex
            result = self._catalog(*_sources(manager), rows)
            manager.broadcast("displays_update", {"revision": result["revision"]})
            return {**result, "display_id": key}

    def edit(self, revision: str, display_id: str | None, values: dict | None) -> dict:
        if not isinstance(revision, str) or not revision:
            raise ValueError("Provide the display catalog revision")
        if isinstance(display_id, str) and display_id.startswith("group:"):
            return self._edit_assembly(revision, display_id, values)
        if display_id is None and isinstance(values, dict) and "assembly" in values:
            return self._edit_assembly(revision, None, values)
        with self._lock:
            devices, groups = _sources(self.manager)
            rows = self._read()
            if revision != catalog_digest([self._generation, devices, groups, rows]):
                raise LayoutConflictError("Displays or outputs changed. Reload before saving.")
            if display_id is None:
                if values is None:
                    raise ValueError("Expected a new display")
                index, display_id = len(rows), uuid4().hex
            else:
                index = next((i for i, row in enumerate(rows) if row["id"] == display_id), -1)
                if index == -1:
                    raise KeyError(display_id)
            if values is None:
                del rows[index]
            else:
                if not isinstance(values, dict) or "id" in values:
                    raise ValueError("The engine assigns display IDs")
                if "assembly" in values:
                    raise ValueError("A fixed layout cannot be replaced with a device assembly")
                row = _definition({**values, "id": display_id})
                available = {key for d in devices for key in d["outputs"]}
                if not available.issuperset(row["outputs"]):
                    raise ValueError("Replace or remove missing outputs before saving")
                rows[index:index + 1] = [row]
                _validate_unique(rows)
            atomic_write_json(self.path, {"version": 1, "displays": rows})
            self._generation = uuid4().hex
            result = self._catalog(devices, groups, rows)
            self.manager.broadcast("displays_update", {"revision": result["revision"]})
            return {**result, "display_id": display_id}

    def compile(self, ids: list[str]) -> DisplayPlan:
        return compile_plan(self.catalog(), ids)


def resolve_displays(catalog: dict, ids: list[str]) -> list[dict]:
    if not isinstance(ids, list) or not ids or not all(isinstance(k, str) and k for k in ids):
        raise ValueError("Select at least one display")
    choices = display_definitions(catalog)
    selected = [choices[k] for k in ids]
    _validate_unique(selected)
    for row in selected:
        if row.get("missing"):
            raise ValueError(f"Missing output at sample {row['missing'][0] + 1} of {row['name']}")
    return selected


def compile_plan(catalog: dict, ids: list[str]) -> DisplayPlan:
    selected = resolve_displays(catalog, ids)
    slots = {key: (d["device_id"], i) for d in catalog["devices"] for i, key in enumerate(d["outputs"])}
    sizes = {d["device_id"]: len(d["points"]) for d in catalog["devices"]}
    points, spans = [], []
    routes: dict[str, list[tuple[int, int]]] = {}
    for d in selected:
        start = len(points)
        for i, point in enumerate(d["points"]):
            if d["outputs"]:
                address = slots.get(d["outputs"][i])
                if address is None:
                    raise ValueError(f"Missing output at sample {i + 1} of {d['name']}")
                device_id, index = address
            else:
                # A read-only default can still address the complete device in frame order.
                device_id, index = d["device_id"], i
            routes.setdefault(device_id, []).append((len(points), index))
            points.append(tuple(point))
        spans.append((d["id"], slice(start, len(points))))
    return DisplayPlan(catalog["revision"], tuple(points), tuple(spans),
                       tuple((key, sizes[key], tuple(pairs)) for key, pairs in routes.items()))
