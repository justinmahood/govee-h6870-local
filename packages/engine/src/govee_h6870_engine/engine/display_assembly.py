"""Live display geometry, ordered device membership and joint camera maps."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from ..rendering import Point3D, RGB
from ..rendering.geometry import compose_unified_points, deinterleave, interleave, rotate_points_z

if TYPE_CHECKING:
    from .device_manager import ManagedDevice


VALID_ARRANGEMENTS = ("stacked", "interleaved", "side_by_side", "joint_camera_map")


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
        if not isinstance(members, list) or not members or not all(isinstance(m, str) for m in members):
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


def _sanitize_offsets(raw: Any) -> dict[str, list[float]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[float]] = {}
    for k, val in raw.items():
        if isinstance(val, (list, tuple)) and len(val) >= 3:
            try:
                out[str(k)] = [
                    round(_clamp(float(val[0]), -20.0, 20.0), 3),
                    round(_clamp(float(val[1]), -20.0, 20.0), 3),
                    round(_clamp(float(val[2]), -20.0, 20.0), 3),
                ]
            except (TypeError, ValueError, OverflowError):
                continue
    return out


@dataclass(frozen=True, slots=True)
class DisplayAssembly:
    """A whole-device display. Replace the definition on edit or calibration."""

    name: str
    device_ids: list[str]
    arrangement: str
    offsets: dict[str, list[float]]
    joint_points: list[Point3D] | None
    map_meta: dict[str, Any]

    @classmethod
    def build(cls, name: str, device_ids: list[str], arrangement: str,
              offsets: dict[str, list[float]] | None,
              camera_map: tuple[list[Point3D] | None, dict[str, Any]]) -> DisplayAssembly:
        points, meta = camera_map
        if arrangement not in VALID_ARRANGEMENTS or (arrangement == "joint_camera_map" and points is None):
            arrangement = "stacked"
        positions = _sanitize_offsets(offsets)
        return cls(name, list(device_ids), arrangement, {k: positions[k] for k in device_ids if k in positions},
                   points, meta)

    def with_camera_map(self, points: list[Point3D] | None, meta: dict[str, Any]) -> DisplayAssembly:
        arrangement = "joint_camera_map" if points is not None else (
            "stacked" if self.arrangement == "joint_camera_map" else self.arrangement
        )
        return replace(self, joint_points=points, map_meta=meta, arrangement=arrangement)

    def storage_fields(self) -> dict[str, Any]:
        """Return a detached version 2 assembly definition."""
        return {"name": self.name, "device_ids": list(self.device_ids),
                "arrangement": self.arrangement, "offsets": {k: list(v) for k, v in self.offsets.items()}}

    def layout(self, devices: list[ManagedDevice]) -> AssemblyLayout:
        return AssemblyLayout(devices, tuple(d.capabilities.pixel_count for d in devices),
                              self.arrangement, self.offsets, self.joint_points, [d.points_3d for d in devices])


@dataclass(frozen=True, slots=True)
class AssemblyLayout:
    """One member order for gathering points, scattering colors and routing slices."""

    devices: list[ManagedDevice]
    sizes: tuple[int, ...]
    arrangement: str
    offsets: dict[str, list[float]]
    joint_points: list[Point3D] | None
    member_points: list[list[Point3D]]

    def points_3d(self) -> list[Point3D]:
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
        points = self.points_3d()
        if self.arrangement == "interleaved":
            return interleave(points, self.sizes)
        return points

    def render_points(self, yaw: float) -> list[Point3D]:
        return rotate_points_z(self.base_render_points(), yaw)

    def to_physical_frame(self, frame: list[RGB]) -> list[RGB]:
        if self.arrangement == "interleaved":
            return deinterleave(frame, self.sizes)
        return frame

    def definition(self, display_id: str, name: str, sources: list[dict]) -> dict:
        """Use the same detached sources for both positions and channel bindings."""
        outputs = assembly_outputs(sources, self.arrangement)
        layout = replace(self, member_points=[m["points"] for m in sources])
        return {"id": display_id, "name": name, "kind": "cloud", "outputs": outputs,
                "points": [list(p) for p in layout.base_render_points()]}
