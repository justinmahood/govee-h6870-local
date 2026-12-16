"""Validate camera geometry before either activating or replacing a saved map."""

from __future__ import annotations

from collections.abc import Container
from copy import deepcopy
import json
import logging
import math
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from .._legacy_calibration import LEGACY_LAYOUT
from ..devices import CalibrationLayout
from ..rendering import Point3D
from ..rendering.geometry import pixel_spans
from .config import atomic_write_bytes

_LOGGER = logging.getLogger(__name__)
_METADATA_KEYS = ("saved_at", "captures_used", "stats", "cameras", "method")


class CalibrationConflictError(ValueError):
    """The target layout or current control lease prevents calibration."""


def import_display_map(
    directory: Path, local_id: str, device_ids: Container[str], *, keep_source: bool = False,
) -> list[tuple[Path, Path]]:
    """Copy a previous installation's camera map and replay into the display directory."""
    # The former map prefix is now also valid in a physical device ID.
    old_id = f"group_{local_id}"
    if old_id in device_ids:
        return []
    source = directory / f"map_{old_id}.json"
    target = directory / "display_maps" / f"map_{local_id}.json"
    migrated: list[tuple[Path, Path]] = []
    for old, new in ((source, target), (replay_path(source), replay_path(target))):
        try:
            if old.is_symlink() or not old.is_file() or os.path.lexists(new):
                continue
            raw = old.read_bytes()
        except OSError as exc:
            _LOGGER.warning("Cannot import camera map %s: %s", old, exc)
            continue
        try:
            data = json.loads(raw)
        except (UnicodeDecodeError, ValueError, RecursionError):
            data = None
        if isinstance(data, dict) and (
            data.get("device_id") == old_id or data.get("member_ids") == [old_id]
        ):
            continue
        try:
            atomic_write_bytes(new, raw)
        except OSError as exc:
            _LOGGER.warning("Cannot import camera map %s: %s", old, exc)
            continue
        if not keep_source:
            try:
                old.unlink(missing_ok=True)
            except OSError as exc:
                _LOGGER.warning("Cannot remove migrated camera map %s: %s", old, exc)
        migrated.append((old, new))
    return migrated


def replay_path(map_file: Path) -> Path:
    """Keep only the last finished live scan, independently of the active geometry."""
    return map_file.with_name(f"scan_{map_file.name}")


def camera_metadata(data: Mapping[str, Any]) -> dict[str, Any]:
    """Detach the public metadata without duplicating the per-LED observations."""
    return {key: deepcopy(data.get(key)) for key in _METADATA_KEYS}


def encode_layouts(layouts: Sequence[CalibrationLayout]) -> list[dict[str, Any]]:
    """Keep the scan order on disk so even equal-size rewiring is detectable."""
    return [
        {"pixel_count": layout.pixel_count, "addresses": [list(group) for group in layout.addresses]}
        for layout in layouts
    ]


def _map_blocks(
    data: dict[str, Any], count: int, member_ids: Sequence[str] | None, layouts: Sequence[CalibrationLayout],
) -> tuple[tuple[slice, ...], list[int]]:
    """Return logical blocks in file order and their indices in the requested order."""
    if member_ids is None:
        ordered = list(layouts)
        order = [0]
    else:
        saved = data.get("member_ids")
        if (
            not isinstance(saved, list)
            or not all(isinstance(mid, str) for mid in saved)
            or len(saved) != len(member_ids)
            or len(layouts) != len(member_ids)
            or not all(isinstance(mid, str) for mid in member_ids)
            or len(set(saved)) != len(saved)
            or set(saved) != set(member_ids)
        ):
            raise ValueError("Saved camera map does not match this display's members")
        by_id = dict(zip(member_ids, layouts))
        ordered = [by_id[mid] for mid in saved]
        positions = {mid: i for i, mid in enumerate(saved)}
        order = [positions[mid] for mid in member_ids]

    if "calibration_layouts" in data:
        raw = data["calibration_layouts"]
        if not ordered or not isinstance(raw, list) or len(raw) != len(ordered):
            raise ValueError("Invalid saved calibration layouts")
        for item, expected in zip(raw, ordered):
            if (not isinstance(item, dict) or not isinstance(item.get("addresses"), list)
                    or CalibrationLayout(item.get("pixel_count"), item["addresses"]) != expected):
                raise ValueError("Saved camera map does not match the calibration layout")
    elif any(layout != LEGACY_LAYOUT for layout in ordered):
        raise ValueError("Cannot verify a legacy map against this calibration layout")

    sizes = tuple(layout.pixel_count for layout in ordered) or (count,)
    if len(sizes) != len(order) or sum(sizes) != count:
        raise ValueError("Camera map sizes do not match the device layout")
    return pixel_spans(sizes), order


def decode_camera_map(
    data: dict[str, Any], count: int, *, member_ids: Sequence[str] | None = None,
    layouts: Sequence[CalibrationLayout] = (),
) -> tuple[list[Point3D], dict[str, Any]]:
    """Decode physical LED order, matching complete strand blocks by stable ID."""
    if not isinstance(data, dict):
        raise ValueError("Expected a camera map object")
    leds = data.get("leds")
    size = data.get("led_count", count)
    if type(size) is not int or size != count or count <= 0 or not isinstance(leds, list) or len(leds) != count:
        raise ValueError(f"Expected a camera map with {count} LEDs")

    blocks, order = _map_blocks(data, count, member_ids, layouts)
    points: list[Point3D] = []
    views: list[int] = []
    strand = 0
    for i, led in enumerate(leds):
        if i == blocks[strand].stop:
            strand += 1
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

    # Validate in scan order first. Reorder only the in-memory view.
    if order != list(range(len(blocks))):
        points = [point for i in order for point in points[blocks[i]]]
        views = [n for i in order for n in views[blocks[i]]]

    meta = camera_metadata(data)
    meta["observed_views"] = views
    return points, meta
