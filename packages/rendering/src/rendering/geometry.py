"""Geometry in logical pixel order, independent of the output device."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
import math
from typing import Any, TypeVar

Point3D = tuple[float, float, float]
_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class SpaceTransform:
    """Place the bottom center of a display's local bounds at a point in meters."""

    position: Point3D
    rotation: Point3D = (0.0, 0.0, 0.0)
    scale: Point3D = (1.0, 1.0, 1.0)

    # Legacy tree scans store depth away from the camera. Area scans and
    # the map editor use positive Y toward the viewer.
    mirror_depth: bool = False

    def __post_init__(self) -> None:
        if type(self.mirror_depth) is not bool:
            raise ValueError("Expected a Boolean depth reflection")
        for field in ("position", "rotation", "scale"):
            raw = getattr(self, field)
            if (not isinstance(raw, (tuple, list)) or len(raw) != 3
                    or any(type(v) not in (float, int) or not -math.inf < v < math.inf for v in raw)):
                raise ValueError(f"Expected three finite numbers for {field}")
            try:
                object.__setattr__(self, field, tuple(map(float, raw)))
            except OverflowError:
                raise ValueError(f"Values too large for {field}") from None
        if min(self.scale) <= 0:
            raise ValueError("Scale must be positive on each axis")

    def place(self, points: Sequence[Point3D]) -> tuple[Point3D, ...]:
        """Scale, rotate about X, Y and Z in degrees, then translate. Keep sample order."""
        if not points:
            raise ValueError("Cannot place an empty display")
        xs, ys, zs = zip(*points)
        ox, oy = min(xs) / 2 + max(xs) / 2, min(ys) / 2 + max(ys) / 2
        oz = min(zs)
        sx, sy, sz = self.scale
        if self.mirror_depth:
            sy = -sy
        dx, dy, dz = self.position
        rx, ry, rz = (math.radians(angle % 360) for angle in self.rotation)
        cx, cy, cz = math.cos(rx), math.cos(ry), math.cos(rz)
        ax, ay, az = math.sin(rx), math.sin(ry), math.sin(rz)
        result = []
        for x, y, z in points:
            x, y, z = (x - ox) * sx, (y - oy) * sy, (z - oz) * sz
            y, z = y * cx - z * ax, y * ax + z * cx
            x, z = x * cy + z * ay, z * cy - x * ay
            x, y = x * cz - y * az, x * az + y * cz
            point = (x + dx, y + dy, z + dz)
            # Leave headroom for bounding boxes and effect phase calculations.
            if not all(math.isfinite(v * 1000) for v in point):
                raise ValueError("Transformed coordinates are too large")
            result.append(point)
        return tuple(result)


def effect_coordinates(points: Sequence[Point3D]) -> list[Point3D]:
    """Fit a whole installation into the normalized volume used by legacy generators.

    Leave local geometry untouched when already in bounds. Use a common
    horizontal scale so a path retains its direction and displays stay together.
    """
    if not points:
        return []
    xs, ys, zs = zip(*points)
    if (max(xs) <= 1 and min(xs) >= -1 and max(ys) <= 1 and min(ys) >= -1
            and min(zs) >= 0 and max(zs) <= 1):
        return list(points)
    cx = (max(xs) + min(xs)) / 2
    cy = (max(ys) + min(ys)) / 2
    radius = max(1.0, (max(xs) - min(xs)) / 2, (max(ys) - min(ys)) / 2)
    base = min(zs)
    height = max(zs) - base
    return [((x - cx) / radius, (y - cy) / radius, (z - base) / height if height else .5)
            for x, y, z in points]


def generate_cone_spiral(
    count: int,
    turns: float = 11.0,
    top_down: bool = False,
    clockwise: bool = True,
) -> list[Point3D]:
    """Generate a cone with more pixels near the wide base than near the tip."""
    if type(count) is not int or count < 1:
        raise ValueError("Pixel count must be a positive integer")
    pts: list[Point3D] = []
    direction = -1.0 if clockwise else 1.0
    for i in range(count):
        u = i / max(1, count - 1)
        z = 1.0 - math.sqrt(max(0.0, 1.0 - u))
        if top_down:
            z = 1.0 - z
        radius = max(0.04, 1.0 - 0.92 * z)
        theta = direction * turns * math.tau * z
        pts.append((radius * math.cos(theta), radius * math.sin(theta), z))
    return pts


def compose_unified_points(
    member_points: list[list[Point3D]],
    arrangement: str = "stacked",
    offsets: list[Point3D] | None = None,
) -> list[Point3D]:
    """Combine multiple strand point clouds into one canonical 3D canvas.

    - ``stacked``: maps strand ``i`` into vertical slice ``z in [i/M, (i+1)/M]``
      (ideal for two strands wrapped bottom + top on one tall tree).
    - ``interleaved``: wraps all ``M`` strands across the full height ``z in [0, 1]``
      with each strand rotated by ``i * (2*pi / M)`` around the Z axis for double
      density on the same tree.
    - ``side_by_side``: translates each strand by its ``(dx, dy, dz)`` offset
      (defaulting to evenly spaced positions along X) and normalizes the combined
      bounding volume into ``x, y in [-1, 1]`` and ``z in [0, 1]`` while preserving
      aspect ratio.
    """
    m = len(member_points)
    if m == 0:
        return []
    if m == 1 and not offsets:
        return list(member_points[0])

    arr = (arrangement or "stacked").strip().lower()
    out: list[Point3D] = []
    if arr == "interleaved":
        for i, pts in enumerate(member_points):
            phi = (i * math.tau) / m
            cos_p, sin_p = math.cos(phi), math.sin(phi)
            dx = float(offsets[i][0]) if offsets and i < len(offsets) else 0.0
            dy = float(offsets[i][1]) if offsets and i < len(offsets) else 0.0
            dz = float(offsets[i][2]) if offsets and i < len(offsets) else 0.0
            for x, y, z in pts:
                rx = float(x) * cos_p - float(y) * sin_p + dx
                ry = float(x) * sin_p + float(y) * cos_p + dy
                rz = max(0.0, min(1.0, float(z) + dz))
                out.append((max(-1.1, min(1.1, rx)), max(-1.1, min(1.1, ry)), rz))
        return out

    if arr == "side_by_side":
        raw: list[Point3D] = []
        for i, pts in enumerate(member_points):
            if offsets and i < len(offsets):
                dx, dy, dz = float(offsets[i][0]), float(offsets[i][1]), float(offsets[i][2])
            else:
                dx, dy, dz = (i - (m - 1) / 2.0) * 2.2, 0.0, 0.0
            for x, y, z in pts:
                raw.append((x + dx, y + dy, z + dz))
        if not raw:
            return []
        xs = [p[0] for p in raw]
        ys = [p[1] for p in raw]
        zs = [p[2] for p in raw]
        cx = 0.5 * (min(xs) + max(xs))
        cy = 0.5 * (min(ys) + max(ys))
        span_xy = max(1.0, max(abs(x - cx) for x in xs), max(abs(y - cy) for y in ys))
        zmin, zmax = min(zs), max(zs)
        zspan = zmax - zmin
        if zspan < 1e-4:
            return [((x - cx) / span_xy, (y - cy) / span_xy, 0.5) for x, y, _z in raw]
        return [((x - cx) / span_xy, (y - cy) / span_xy, (z - zmin) / zspan) for x, y, z in raw]

    # Default: stacked vertically along Z (bottom strand -> lower slice, top strand -> upper slice)
    for i, pts in enumerate(member_points):
        dx = float(offsets[i][0]) if offsets and i < len(offsets) else 0.0
        dy = float(offsets[i][1]) if offsets and i < len(offsets) else 0.0
        dz = float(offsets[i][2]) if offsets and i < len(offsets) else 0.0
        for x, y, z in pts:
            zc = max(0.0, min(1.0, float(z)))
            z_new = max(0.0, min(1.0, (i + zc) / m + dz))
            out.append((max(-1.1, min(1.1, float(x) + dx)), max(-1.1, min(1.1, float(y) + dy)), z_new))
    return out


def normalize_yaw_deg(raw: Any) -> int:
    """Normalize a user-supplied yaw angle to integer degrees in [-180, 180], rejecting NaN/Inf/bool."""
    if isinstance(raw, bool):
        return 0
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(val):
        return 0
    deg = int(round(val))
    norm = ((deg + 180) % 360) - 180
    return 180 if norm == -180 and deg > 0 else norm


def rotate_points_z(points: list[Point3D], yaw_deg: float) -> list[Point3D]:
    """Rotate 3D points around the vertical Z axis so azimuth ``yaw_deg`` faces canonical front (-Y).

    Positive ``yaw_deg`` shifts directional 3D effects (such as Tree Face and
    Singing Tree) clockwise / to the right as seen looking at the front of the tree.
    """
    try:
        val = float(yaw_deg)
    except (TypeError, ValueError):
        return list(points)
    if not math.isfinite(val):
        return list(points)
    deg = val % 360.0
    if deg > 180.0:
        deg -= 360.0
    if abs(deg) < 1e-4:
        return list(points)
    rad = math.radians(-deg)
    ca = math.cos(rad)
    sa = math.sin(rad)
    return [(x * ca - y * sa, x * sa + y * ca, z) for x, y, z in points]


def pixel_spans(counts: tuple[int, ...]) -> tuple[slice, ...]:
    """Consecutive ranges in device order. Filters must retain original offsets."""
    start = 0
    spans = []
    for count in counts:
        if type(count) is not int or count <= 0:
            raise ValueError("Expected positive pixel counts")
        spans.append(slice(start, start + count))
        start += count
    return tuple(spans)


@lru_cache(maxsize=8)
def _interleaved_indices(counts: tuple[int, ...]) -> tuple[int, ...]:
    # Take the next pixel of each active strand, dropping exhausted strands.
    active = [(s.start, s.stop) for s in pixel_spans(counts)]
    indices: list[int] = []
    while active:
        indices.extend(index for index, _ in active)
        active = [(index + 1, stop) for index, stop in active if index + 1 < stop]
    return tuple(indices)


def _order(length: int, strands: int | Sequence[int]) -> tuple[int, ...]:
    if type(strands) is int:
        if strands < 1 or length % strands:
            raise ValueError("Interleaving requires equal-length strands")
        if not length:
            return ()
        return _interleaved_indices((length // strands,) * strands)
    if not isinstance(strands, Sequence):
        raise ValueError("Expected a strand count or a sequence of pixel counts")
    strands = tuple(strands)
    # Nested bool/float values can compare equal to cached integer tuples.
    if any(type(count) is not int or count <= 0 for count in strands):
        raise ValueError("Expected positive pixel counts")
    if sum(strands) != length:
        raise ValueError("Frame length does not match strand sizes")
    return _interleaved_indices(strands)


def interleave(items: list[_T], strand_count: int | Sequence[int]) -> list[_T]:
    """Gather by pixel then strand. An integer denotes equal-length strands."""
    return [items[i] for i in _order(len(items), strand_count)]


def deinterleave(items: list[_T], strand_count: int | Sequence[int]) -> list[_T]:
    """Scatter the same render order into contiguous per-strand blocks."""
    result = list(items)
    for i, index in enumerate(_order(len(items), strand_count)):
        result[index] = items[i]
    return result
