"""Device contracts shared by hardware adapters and the engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True, slots=True)
class DeviceCapabilities:
    """RGB, brightness, power and logical frames are common to every strand."""

    pixel_count: int
    calibration_pixel_count: int = 0
    kelvin_range: tuple[int, int] | None = None
    onboard_scenes: bool = False
    status_readback: bool = False

    def __post_init__(self) -> None:
        if type(self.pixel_count) is not int or self.pixel_count < 1:
            raise ValueError("A device needs at least one logical pixel")
        if type(self.calibration_pixel_count) is not int or self.calibration_pixel_count < 0:
            raise ValueError("Expected a nonnegative calibration pixel count")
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
