"""Device contracts shared by hardware adapters and the engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, Sequence

from .rendering import Frame, FrameOutput, RGB


@dataclass(frozen=True, slots=True)
class CalibrationLayout:
    """Logical LED indices lit by each raw scan address, before reversal."""

    pixel_count: int
    addresses: tuple[tuple[int, ...], ...]

    def __post_init__(self) -> None:
        if type(self.pixel_count) is not int or self.pixel_count < 1:
            raise ValueError("Expected a positive logical pixel count")
        try:
            addresses = tuple(tuple(group) for group in self.addresses)
        except TypeError as exc:
            raise ValueError("Expected a sequence of LED index groups") from exc
        seen: set[int] = set()
        for group in addresses:
            if not group:
                raise ValueError("Every calibration address must light at least one LED")
            for i in group:
                if type(i) is not int or not 0 <= i < self.pixel_count or i in seen:
                    raise ValueError("Expected distinct, in-range logical LED indices")
                seen.add(i)
        if len(seen) != self.pixel_count:
            raise ValueError("Calibration addresses must cover every logical LED")
        object.__setattr__(self, "addresses", addresses)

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
class DeviceCapabilities:
    """RGB, brightness, power and logical frames are common to every strand."""

    pixel_count: int
    calibration_pixel_count: int = 0
    kelvin_range: tuple[int, int] | None = None
    onboard_scenes: bool = False
    status_readback: bool = False
    calibration_layout: CalibrationLayout | None = None

    def __post_init__(self) -> None:
        if type(self.pixel_count) is not int or self.pixel_count < 1:
            raise ValueError("A device needs at least one logical pixel")
        if type(self.calibration_pixel_count) is not int or self.calibration_pixel_count < 0:
            raise ValueError("Expected a nonnegative calibration pixel count")
        layout = self.calibration_layout
        if layout is not None:
            if not isinstance(layout, CalibrationLayout) or layout.pixel_count != self.pixel_count:
                raise ValueError("Calibration layout must match the device's logical pixel count")
            if self.calibration_pixel_count not in (0, layout.address_count):
                raise ValueError("Calibration pixel count does not match the layout")
            object.__setattr__(self, "calibration_pixel_count", layout.address_count)
        if self.kelvin_range is not None:
            bounds = self.kelvin_range
            if (not isinstance(bounds, tuple) or len(bounds) != 2
                    or any(type(k) is not int for k in bounds) or not 0 < bounds[0] <= bounds[1]):
                raise ValueError("Expected an inclusive (minimum, maximum) Kelvin range")
        if not isinstance(self.onboard_scenes, bool) or not isinstance(self.status_readback, bool):
            raise ValueError("Expected boolean scene and readback capabilities")

    def clamp_kelvin(self, value: int) -> int | None:
        """Return a supported temperature, or None when white is unavailable."""
        if self.kelvin_range is None:
            return None
        lo, hi = self.kelvin_range
        return max(lo, min(hi, value))

    @classmethod
    def combined(cls, members: Sequence[DeviceCapabilities]) -> DeviceCapabilities | None:
        """Sum the canvas sizes and expose only controls shared by all members."""
        if not members:
            return None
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
