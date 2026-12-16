"""Display geometry and ordered output bindings, independent of the control surface."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
import hashlib
import json
import math
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, TypeVar

from ..rendering import Point3D
from ..rendering.geometry import compose_unified_points, deinterleave, interleave, rotate_points_z

_T = TypeVar("_T")

if TYPE_CHECKING:
    from .device_manager import ManagedDevice


VALID_ARRANGEMENTS = ("stacked", "interleaved", "side_by_side", "joint_camera_map")


def catalog_digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def physical_outputs(device: ManagedDevice) -> tuple[str, ...]:
    """Stable keys in original hardware order, independent of strand reversal."""
    layout = device.capabilities.display_layout
    identity = [device.driver_type, device.id]
    if layout and layout.output_ids:
        keys = layout.output_ids
    elif device.driver_type in ("virtual", "h6870"):
        count = device.capabilities.pixel_count
        identity.extend([device.hardware_id, count])
        keys = (str(i) for i in range(count))
    else:
        # Anonymous channels can only participate through a whole device.
        return ()
    return tuple(catalog_digest([*identity, key]) for key in keys)


def assembly_outputs(members: list[dict], arrangement: str) -> list[str]:
    """A mixed assembly only exposes outputs when every member can name them."""
    if any(not member["outputs"] for member in members):
        return []
    outputs = [key for member in members for key in member["outputs"]]
    if arrangement == "interleaved":
        return interleave(outputs, [len(member["outputs"]) for member in members])
    return outputs


def validate_assembly_fields(values: dict[str, Any]) -> None:
    if values.keys() - {"name", "member_ids", "arrangement", "offsets"}:
        raise ValueError("Expected name, member_ids, arrangement or offsets")
    if "name" in values and (not isinstance(values["name"], str) or not values["name"].strip()):
        raise ValueError("Display name is required")
    if "member_ids" in values:
        members = values["member_ids"]
        if not isinstance(members, list) or not members or not all(isinstance(m, str) and m for m in members):
            raise ValueError("Expected a nonempty list of device IDs")
    if "arrangement" in values and values["arrangement"] not in VALID_ARRANGEMENTS:
        raise ValueError(f"Expected one of {VALID_ARRANGEMENTS}")
    offsets = values.get("offsets", {})
    if not isinstance(offsets, dict) or any(
        not isinstance(key, str) or not isinstance(coords, list) or len(coords) != 3
        or not all(type(n) in (float, int) and -20 <= n <= 20 for n in coords)
        for key, coords in offsets.items()
    ):
        raise ValueError("Each offset needs three coordinates between -20 and 20")


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _sanitize_offsets(raw: Any) -> dict[str, tuple[float, float, float]]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, tuple[float, float, float]] = {}
    for k, val in raw.items():
        if isinstance(val, (list, tuple)) and len(val) >= 3:
            coords = val[:3]
            if any(isinstance(c, bool) for c in coords):
                continue
            try:
                floats = tuple(float(c) for c in coords)
            except (TypeError, ValueError, OverflowError):
                continue
            if not all(math.isfinite(v) for v in floats):
                continue
            out[str(k)] = (
                round(_clamp(floats[0], -20.0, 20.0), 3),
                round(_clamp(floats[1], -20.0, 20.0), 3),
                round(_clamp(floats[2], -20.0, 20.0), 3),
            )
    return out


def _freeze_points(points: Sequence[Point3D] | None) -> tuple[Point3D, ...] | None:
    if points is None:
        return None
    return tuple((float(p[0]), float(p[1]), float(p[2])) for p in points)


def _freeze_meta(meta: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not isinstance(meta, Mapping):
        return MappingProxyType({})
    return MappingProxyType(deepcopy(dict(meta)))


@dataclass(frozen=True, slots=True)
class OutputMap:
    """Explicit samples in display order. Only stable output IDs go to disk."""

    kind: str
    outputs: tuple[str, ...]
    points: tuple[Point3D, ...]

    @classmethod
    def from_fields(cls, row: dict) -> OutputMap:
        return cls(row["kind"], tuple(row["outputs"]), tuple(tuple(p) for p in row["points"]))

    def fields(self) -> dict:
        return {"kind": self.kind, "outputs": list(self.outputs), "points": [list(p) for p in self.points]}


@dataclass(frozen=True, slots=True)
class DisplayDefinition:
    """One immutable definition per display. Replace on edit, calibration or rebinding."""

    name: str
    device_ids: tuple[str, ...]
    arrangement: str
    offsets: Mapping[str, tuple[float, float, float]]
    joint_points: tuple[Point3D, ...] | None
    map_meta: Mapping[str, Any]
    output_map: OutputMap | None = None
    # For each device in first-sample order, index the render frame by device slot.
    # An empty binding on an explicit map prevents whole-device writes.
    sample_indices: tuple[tuple[int, ...], ...] = ()
    missing: tuple[int, ...] = ()

    @property
    def complete(self) -> bool:
        return bool(self.device_ids) and (self.output_map is None or bool(self.sample_indices))

    @classmethod
    def bind(cls, name: str, geometry: OutputMap, outputs: Mapping[str, Sequence[str]]) -> DisplayDefinition:
        """Bind once per inventory edit. Keep unresolved samples available for repair."""
        owners = {key: device for device, keys in outputs.items() for key in keys}
        ids = tuple(dict.fromkeys(owners[k] for k in geometry.outputs if k in owners))
        missing = tuple(i for i, key in enumerate(geometry.outputs) if key not in owners)
        indices = ()
        if not missing and sum(len(outputs[k]) for k in ids) == len(geometry.outputs):
            samples = {key: i for i, key in enumerate(geometry.outputs)}
            indices = tuple(tuple(samples[key] for key in outputs[k]) for k in ids)
        return cls(name, ids, "mapped", MappingProxyType({}), None, MappingProxyType({}),
                   geometry, indices, missing)

    @classmethod
    def build(cls, name: str, device_ids: Sequence[str], arrangement: str,
              offsets: Mapping[str, Sequence[float]] | None,
              camera_map: tuple[Sequence[Point3D] | None, Mapping[str, Any]]) -> DisplayDefinition:
        points, meta = camera_map
        frozen_points = _freeze_points(points)
        if arrangement not in VALID_ARRANGEMENTS or (arrangement == "joint_camera_map" and frozen_points is None):
            arrangement = "stacked"
        ids = tuple(device_ids)
        positions = _sanitize_offsets(offsets)
        return cls(
            name,
            ids,
            arrangement,
            MappingProxyType({k: positions[k] for k in ids if k in positions}),
            frozen_points,
            _freeze_meta(meta),
        )

    def with_camera_map(self, points: Sequence[Point3D] | None, meta: Mapping[str, Any]) -> DisplayDefinition:
        if self.output_map is not None:
            raise ValueError("A saved output map cannot be overwritten by joint calibration")
        frozen_points = _freeze_points(points)
        arrangement = "joint_camera_map" if frozen_points is not None else (
            "stacked" if self.arrangement == "joint_camera_map" else self.arrangement
        )
        return replace(self, joint_points=frozen_points, map_meta=_freeze_meta(meta), arrangement=arrangement)

    def storage_fields(self) -> dict[str, Any]:
        """Persist geometry inputs, never the resolved device slots."""
        if self.output_map is not None:
            return {"name": self.name, **self.output_map.fields()}
        return {"name": self.name, "device_ids": list(self.device_ids),
                "arrangement": self.arrangement, "offsets": {k: list(v) for k, v in self.offsets.items()}}

    def layout(self, devices: list[ManagedDevice]) -> DisplayLayoutSnapshot:
        joint_points = self.joint_points if [d.id for d in devices] == list(self.device_ids) else None
        return DisplayLayoutSnapshot(
            devices, tuple(d.capabilities.pixel_count for d in devices), self.arrangement, self.offsets,
            joint_points, [d.points_3d for d in devices], self.output_map, self.sample_indices,
        )


@dataclass(frozen=True, slots=True)
class DisplayLayoutSnapshot:
    """One member order for gathering points, scattering colors and routing slices."""

    devices: list[ManagedDevice]
    sizes: tuple[int, ...]
    arrangement: str
    offsets: Mapping[str, tuple[float, float, float]]
    joint_points: tuple[Point3D, ...] | None
    member_points: list[list[Point3D]]
    output_map: OutputMap | None
    sample_indices: tuple[tuple[int, ...], ...]

    def points_3d(self) -> list[Point3D]:
        if self.output_map is not None:
            if not self.sample_indices:
                return list(self.output_map.points)
            return [self.output_map.points[i] for i in self._slot_order()]
        devs = self.devices
        arr, joint, offsets = self.arrangement, self.joint_points, self.offsets
        if not devs:
            return []
        expected = sum(self.sizes)
        if arr == "joint_camera_map" and joint and len(joint) == expected:
            return list(joint)
        offsets_list: list[Point3D] | None = None
        if offsets:
            offsets_list = []
            m = len(devs)
            for i, d in enumerate(devs):
                raw = offsets.get(d.id)
                if raw and len(raw) >= 3:
                    offsets_list.append((float(raw[0]), float(raw[1]), float(raw[2])))
                elif arr == "side_by_side":
                    offsets_list.append(((i - (m - 1) / 2.0) * 2.2, 0.0, 0.0))
                else:
                    offsets_list.append((0.0, 0.0, 0.0))
        eff_arr = "stacked" if arr == "joint_camera_map" else arr
        return compose_unified_points(self.member_points, arrangement=eff_arr, offsets=offsets_list)

    def base_render_points(self) -> list[Point3D]:
        if self.output_map is not None:
            return list(self.output_map.points)
        points = self.points_3d()
        if self.arrangement == "interleaved":
            return interleave(points, self.sizes)
        return points

    def render_points(self, yaw: float) -> list[Point3D]:
        return rotate_points_z(self.base_render_points(), yaw)

    def _slot_order(self) -> Iterator[int]:
        for dev, indices in zip(self.devices, self.sample_indices):
            yield from reversed(indices) if dev.reverse else indices

    def to_physical_frame(self, frame: list[_T]) -> list[_T]:
        if self.output_map is not None:
            if (not self.sample_indices or len(frame) != len(self.output_map.points)
                    or tuple(map(len, self.sample_indices)) != self.sizes):
                raise ValueError("A complete output map is required for a device frame")
            return [frame[i] for i in self._slot_order()]
        if self.arrangement == "interleaved":
            return deinterleave(frame, self.sizes)
        return frame

    def definition(self, display_id: str, name: str, sources: list[dict]) -> dict:
        """Use the same detached sources for both positions and channel bindings."""
        if self.output_map is not None:
            return {"id": display_id, "name": name, **self.output_map.fields()}
        outputs = assembly_outputs(sources, self.arrangement)
        layout = replace(self, member_points=[m["points"] for m in sources])
        return {"id": display_id, "name": name, "kind": "cloud", "outputs": outputs,
                "points": [list(p) for p in layout.base_render_points()]}
