"""Device contracts shared by hardware adapters and the engine."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass
from typing import Any, Literal, Protocol, Sequence

from .rendering import Frame, FrameOutput, Point3D, RGB


class StreamUnavailableError(OSError):
    """Opening was refused. No output was acquired and no restoration is needed."""


def _ordered_items(items: Any) -> Iterable[Any]:
    if isinstance(items, (Mapping, Set, str, bytes, bytearray, memoryview)):
        raise ValueError("Expected an ordered sequence of calibration addresses or LED indices")
    try:
        return iter(items)
    except TypeError as exc:
        raise ValueError("Expected an iterable of calibration addresses or LED indices") from exc


@dataclass(frozen=True, slots=True)
class CalibrationLayout:
    """Logical LED indices lit by each raw scan address, before reversal."""

    pixel_count: int
    addresses: tuple[tuple[int, ...], ...]

    def __post_init__(self) -> None:
        if type(self.pixel_count) is not int or self.pixel_count < 1:
            raise ValueError("Expected a positive logical pixel count")
        # Reject duplicates and excess indices while consuming the input,
        # before an unbounded iterable could be materialized.
        addresses: list[tuple[int, ...]] = []
        seen: set[int] = set()
        for group in _ordered_items(self.addresses):
            indices: list[int] = []
            for i in _ordered_items(group):
                if type(i) is not int or not 0 <= i < self.pixel_count or i in seen:
                    raise ValueError("Expected distinct, in-range logical LED indices")
                seen.add(i)
                indices.append(i)
            if not indices:
                raise ValueError("Every calibration address must light at least one LED")
            addresses.append(tuple(indices))
        if len(seen) != self.pixel_count:
            raise ValueError("Calibration addresses must cover every logical LED")
        object.__setattr__(self, "addresses", tuple(addresses))

    @property
    def address_count(self) -> int:
        return len(self.addresses)

    @classmethod
    def one_to_one(cls, pixel_count: int) -> CalibrationLayout:
        """Each scan address lights the corresponding logical LED."""
        if type(pixel_count) is not int or pixel_count < 1:
            raise ValueError("Expected a positive logical pixel count")
        return cls(pixel_count, tuple((i,) for i in range(pixel_count)))


@dataclass(frozen=True, slots=True)
class DisplayLayout:
    """Default points in output order. Stable output IDs opt into engine placement."""

    kind: Literal["point", "strip", "area"]
    points: tuple[Point3D, ...]
    output_ids: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in ("point", "strip", "area"):
            raise ValueError("Expected a point, strip or area display")
        if not isinstance(self.points, (tuple, list)) or not self.points:
            raise ValueError("Expected an ordered, nonempty list of display points")
        if self.kind == "point" and len(self.points) != 1:
            raise ValueError("A point display has exactly one position")
        points = []
        for xyz in self.points:
            if (not isinstance(xyz, (tuple, list)) or len(xyz) != 3
                    or any(type(v) not in (int, float) for v in xyz)):
                raise ValueError("Expected three numeric coordinates per display point")
            x, y, z = xyz
            if not (-1 <= x <= 1 and -1 <= y <= 1 and 0 <= z <= 1):
                raise ValueError("Expected x and y in [-1, 1] and z in [0, 1]")
            points.append((float(x), float(y), float(z)))
        object.__setattr__(self, "points", tuple(points))
        for field in ("output_ids", "labels"):
            values = getattr(self, field)
            if not isinstance(values, (list, tuple)) or (values and len(values) != len(points)):
                raise ValueError(f"Expected {field} in point order")
            if any(not isinstance(v, str) or not v.strip() or len(v) > 256 for v in values):
                raise ValueError(f"Expected nonempty {field} up to 256 characters")
            object.__setattr__(self, field, tuple(values))
        if len(set(self.output_ids)) != len(self.output_ids):
            raise ValueError("Expected distinct display output IDs")


class _Unset:
    """Distinguish an omitted scan count from an explicit zero."""


_UNSET = _Unset()


@dataclass(frozen=True, slots=True, init=False)
class DeviceCapabilities:
    """RGB, brightness, power and logical frames are common to every strand."""

    pixel_count: int
    calibration_pixel_count: int
    kelvin_range: tuple[int, int] | None
    onboard_scenes: bool
    status_readback: bool
    follow_external_state: bool
    calibration_layout: CalibrationLayout | None
    display_layout: DisplayLayout | None

    def __init__(
        self, pixel_count: int, calibration_pixel_count: int | _Unset = _UNSET,
        kelvin_range: tuple[int, int] | None = None, onboard_scenes: bool = False,
        status_readback: bool = False, calibration_layout: CalibrationLayout | None = None,
        display_layout: DisplayLayout | None = None, *, follow_external_state: bool = False,
    ) -> None:
        if type(pixel_count) is not int or pixel_count < 1:
            raise ValueError("A device needs at least one logical pixel")
        if display_layout is not None and (
            not isinstance(display_layout, DisplayLayout) or len(display_layout.points) != pixel_count
        ):
            raise ValueError("Display layout must match the logical pixel count")
        if calibration_layout is not None and (
            not isinstance(calibration_layout, CalibrationLayout) or calibration_layout.pixel_count != pixel_count
        ):
            raise ValueError("Calibration layout must match the device's logical pixel count")
        if calibration_pixel_count is _UNSET:
            calibration_pixel_count = calibration_layout.address_count if calibration_layout else 0
        if type(calibration_pixel_count) is not int or calibration_pixel_count < 0:
            raise ValueError("Expected a nonnegative calibration pixel count")
        if calibration_layout is not None and calibration_pixel_count != calibration_layout.address_count:
            raise ValueError("Calibration pixel count does not match the layout")
        if kelvin_range is not None:
            bounds = kelvin_range
            if (not isinstance(bounds, tuple) or len(bounds) != 2
                    or any(type(k) is not int for k in bounds) or not 0 < bounds[0] <= bounds[1]):
                raise ValueError("Expected an inclusive (minimum, maximum) Kelvin range")
        if not isinstance(onboard_scenes, bool) or not isinstance(status_readback, bool):
            raise ValueError("Expected boolean scene and readback capabilities")
        if type(follow_external_state) is not bool or (follow_external_state and not status_readback):
            raise ValueError("Following external state requires status readback")
        object.__setattr__(self, "pixel_count", pixel_count)
        object.__setattr__(self, "calibration_pixel_count", calibration_pixel_count)
        object.__setattr__(self, "kelvin_range", kelvin_range)
        object.__setattr__(self, "onboard_scenes", onboard_scenes)
        object.__setattr__(self, "status_readback", status_readback)
        object.__setattr__(self, "follow_external_state", follow_external_state)
        object.__setattr__(self, "calibration_layout", calibration_layout)
        object.__setattr__(self, "display_layout", display_layout)

    def clamp_kelvin(self, value: int) -> int | None:
        """Return a supported temperature, or None when white is unavailable."""
        if self.kelvin_range is None:
            return None
        lo, hi = self.kelvin_range
        return max(lo, min(hi, value))

    @classmethod
    def combined(cls, members: Sequence[DeviceCapabilities]) -> DeviceCapabilities | None:
        """Keep a single layout intact. Multi-device totals omit the per-driver layouts."""
        if not members:
            return None
        if len(members) == 1:
            return members[0]
        ranges = [m.kelvin_range for m in members if m.kelvin_range is not None]
        shared = None
        if len(ranges) == len(members):
            lo, hi = max(r[0] for r in ranges), min(r[1] for r in ranges)
            if lo <= hi:
                shared = (lo, hi)
        counts = [m.calibration_pixel_count for m in members]
        return cls(
            pixel_count=sum(m.pixel_count for m in members),
            calibration_pixel_count=sum(counts) if all(counts) else 0,
            kelvin_range=shared,
            onboard_scenes=all(m.onboard_scenes for m in members),
            status_readback=all(m.status_readback for m in members),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "pixel_count": self.pixel_count,
            "calibration_pixel_count": self.calibration_pixel_count,
            "kelvin_range": list(self.kelvin_range) if self.kelvin_range else None,
            "onboard_scenes": self.onboard_scenes,
            "status_readback": self.status_readback,
        }


class DeviceDriver(FrameOutput, Protocol):
    """Synchronous strand I/O. The engine serializes writes and owns the driver.

    A status read may overlap writes or close(). Drivers must tolerate shutdown
    during a read. The engine ignores late results and only calls readback,
    white, scene and calibration methods when the device supports them.
    Drivers that follow external state start asynchronously and adopt idle
    observations. They can share a readback_lock across a common transport.
    These drivers may implement restore_stream_state() to release a stream
    and restore native settings. Return the restored target in read_status()
    format, or None if acquisition never succeeded. Explicit power or color
    commands discard the old snapshot. Optional settle_stream_restore(reported)
    sees current idle observations (None for a miss) under the write lock.
    Any follow-up must be bounded and yield to subsequent commands.

    set_rgb(), set_white() and play_scene() must leave frame mode and turn
    power on. The engine can call them directly from an off or streaming state.
    """

    reverse: bool

    @property
    def capabilities(self) -> DeviceCapabilities: ...

    def read_status(self) -> dict[str, Any]:
        """Return a boolean on and optional brightness (1–100), rgb (three
        byte values) and kelvin (nonnegative integer), or raise on failure.
        """
        ...

    def update_address(self, address: str) -> None: ...

    def set_power(self, on: bool) -> None: ...

    def set_brightness(self, brightness: int) -> None: ...

    def set_rgb(self, rgb: RGB, *, brightness: int | None = None) -> None:
        """Display a solid color, optionally restoring brightness."""
        ...

    def set_white(self, kelvin: int, *, brightness: int | None = None) -> None: ...

    def play_scene(self, scene: dict[str, Any], *, speed: int, colors: list[RGB]) -> None: ...

    def ensure_stream(self, brightness: int, *, force: bool = False) -> None:
        """Prepare for logical frames. Reuse an active session unless forced."""
        ...

    def stop_stream(self) -> None: ...

    def prepare_calibration(self, brightness: int) -> None:
        """Set scan brightness so the engine can restore it even if a later write fails."""
        ...

    def write_calibration(self, frame: Frame, *, arm: bool, rearm: bool, pattern: bool) -> None:
        """Write in raw calibration order, bypassing logical frame transforms."""
        ...

    def close(self) -> None: ...
