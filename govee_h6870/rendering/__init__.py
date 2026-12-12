"""Logical RGB frames, geometry and synchronous outputs. No device or server dependencies."""

from __future__ import annotations

from typing import Protocol, Sequence, TypeAlias

from .colors import PALETTES, RGB
from .geometry import Point3D, compose_unified_points, generate_cone_spiral, rotate_points_z

Frame: TypeAlias = Sequence[RGB]


class FrameOutput(Protocol):
    """Consume one color per logical point, in order. The caller owns pacing."""

    @property
    def pixel_count(self) -> int: ...

    def write_frame(self, frame: Frame) -> None:
        """Consume the frame synchronously. Copy it if retaining it after return."""
        ...


def check_frame_size(output: FrameOutput, frame: Frame) -> None:
    if len(frame) != output.pixel_count:
        raise ValueError(f"Expected {output.pixel_count} LEDs, got {len(frame)}")


class VirtualOutput:
    """In-memory output for previews and tests, retaining only the latest frame."""

    def __init__(self, pixel_count: int) -> None:
        if type(pixel_count) is not int or pixel_count < 1:
            raise ValueError("Pixel count must be a positive integer")
        self._pixel_count = pixel_count
        self.last_frame: tuple[RGB, ...] | None = None

    @property
    def pixel_count(self) -> int:
        return self._pixel_count

    def write_frame(self, frame: Frame) -> None:
        check_frame_size(self, frame)
        self.last_frame = tuple(frame)


__all__ = [
    "Frame",
    "FrameOutput",
    "PALETTES",
    "Point3D",
    "RGB",
    "VirtualOutput",
    "check_frame_size",
    "compose_unified_points",
    "generate_cone_spiral",
    "rotate_points_z",
]
