"""Validate camera geometry before either activating or replacing a saved map."""

from __future__ import annotations

from copy import deepcopy
import math
from typing import Any, Sequence

from ..protocol import LED_COUNT
from ..rendering import Point3D


_METADATA_KEYS = ("saved_at", "captures_used", "stats", "cameras", "method")


class CalibrationConflictError(ValueError):
    """The target layout or current control lease prevents calibration."""


def camera_metadata(data: dict[str, Any]) -> dict[str, Any]:
    """Detach the public metadata without duplicating the per-LED observations."""
    return {key: deepcopy(data.get(key)) for key in _METADATA_KEYS}


def decode_camera_map(
    data: dict[str, Any], count: int, *, member_ids: Sequence[str] | None = None
) -> tuple[list[Point3D], dict[str, Any]]:
    """Decode physical LED order, matching complete strand blocks by stable ID."""
    if not isinstance(data, dict):
        raise ValueError("Expected a camera map object")
    leds = data.get("leds")
    size = data.get("led_count", count)
    if type(size) is not int or size != count or count <= 0 or not isinstance(leds, list) or len(leds) != count:
        raise ValueError(f"Expected a camera map with {count} LEDs")

    points: list[Point3D] = []
    views: list[int] = []
    for i, led in enumerate(leds):
        strand = 0 if member_ids is None else i // LED_COUNT
        if not isinstance(led, dict):
            raise ValueError(f"Expected a camera map object at LED {i}")
        index, block = led.get("index", i), led.get("strand_index", strand)
        if type(index) is not int or type(block) is not int or index != i or block != strand:
            raise ValueError(f"Invalid camera map index at LED {i}")
        if any(type(led.get(key)) not in (int, float) for key in ("x", "y", "z")):
            raise ValueError(f"Invalid coordinates at LED {i}")
        try:
            point = (float(led["x"]), float(led["y"]), float(led["z"]))
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Invalid coordinates at LED {i}") from exc
        if not all(math.isfinite(v) for v in point):
            raise ValueError(f"Non-finite coordinates at LED {i}")
        observed = led.get("observed_views", 0)
        if type(observed) is not int or observed < 0:
            raise ValueError(f"Invalid observation count at LED {i}")
        points.append(point)
        views.append(observed)

    if member_ids is not None:
        saved = data.get("member_ids")
        if (
            not isinstance(saved, list)
            or not all(isinstance(mid, str) for mid in saved)
            or len(saved) != len(member_ids)
            or count != len(member_ids) * LED_COUNT
            or not all(isinstance(mid, str) for mid in member_ids)
            or len(set(saved)) != len(saved)
            or len(set(member_ids)) != len(member_ids)
            or set(saved) != set(member_ids)
        ):
            raise ValueError("Saved camera map does not match this group's members")
        # Keep the original scan order on disk. Only the in-memory view follows edits.
        if saved != list(member_ids):
            blocks = {mid: slice(i * LED_COUNT, (i + 1) * LED_COUNT) for i, mid in enumerate(saved)}
            points = [point for mid in member_ids for point in points[blocks[mid]]]
            views = [n for mid in member_ids for n in views[blocks[mid]]]

    meta = camera_metadata(data)
    meta["observed_views"] = views
    return points, meta
