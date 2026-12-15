"""Reconstruct a downloaded live scan offline or check a map against independent camera pixels."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import median
from typing import Any

from govee_h6870._legacy_calibration import LEGACY_LAYOUT
from govee_h6870.devices import CalibrationLayout
from govee_h6870.effects.calibration import CalibrationGeometry
from govee_h6870.effects.mapper_sfm import CameraPathError, _check_camera_path, _solve_linear, solve_sfm_keyframes
from govee_h6870.engine.survey import replay_survey
from govee_h6870.engine.camera_map import encode_layouts
from govee_h6870.engine.live_calibration import decode_replay, replay_fixtures


def replay(scan: dict[str, Any]) -> dict[str, Any]:
    """Use the production solver and the exact ordered layouts from capture time."""
    if scan.get("format") == "space_scan_v1":
        return replay_survey(scan)
    if scan.get("format") == "fixture_scan_v1":
        return replay_fixtures(scan)
    layouts, frames = decode_replay(scan)
    result = solve_sfm_keyframes(frames, layouts=layouts)
    result["calibration_layouts"] = encode_layouts(layouts)
    return result


def reference_errors(mapping: dict[str, Any], positions: dict[str, Any]) -> dict[int, float]:
    """Leave each address out of its own 3D-to-image affine fit. Distances are in pixels."""
    if not isinstance(positions, dict):
        raise ValueError("Expected positions keyed by raw address")
    layouts = tuple(CalibrationLayout(row["pixel_count"], row["addresses"])
                    for row in mapping["calibration_layouts"])
    leds = mapping["leds"]
    geometry = CalibrationGeometry(layouts, len(leds), None)
    rows = {}
    for key, position in positions.items():
        index = int(key)
        if index not in range(len(geometry.addresses)) or index in rows:
            raise ValueError(f"Invalid reference address {key}")
        group = geometry.addresses[index]
        # One observation per independently addressed light, including paired bulbs.
        xyz = [sum(leds[i][axis] for i in group) / len(group) for axis in "xyz"]
        row = [*xyz, 1.0, float(position["x"]), float(position["y"])]
        if not all(map(math.isfinite, row)):
            raise ValueError(f"Nonfinite coordinates at address {key}")
        rows[index] = row
    if len(rows) < 5:
        raise ValueError("Need at least five independent reference lights")

    # First four columns are X'X, last two are X'Y. Subtracting one outer
    # product per fit avoids rebuilding the entire matrix for every holdout.
    gram = [[sum(row[i] * row[j] for row in rows.values()) for j in range(6)] for i in range(4)]
    errors = {}
    for index, row in rows.items():
        fit = [[gram[i][j] - row[i] * row[j] for j in range(6)] for i in range(4)]
        delta = []
        for axis in (4, 5):
            coefficients = _solve_linear([r[:4] for r in fit], [r[axis] for r in fit])
            if coefficients is None:
                raise ValueError("Insufficient independent 3D positions for an affine camera fit")
            delta.append(sum(a * b for a, b in zip(coefficients, row[:4])) - row[axis])
        errors[index] = math.hypot(*delta)
    return errors


def legacy_camera_check(cameras: list[dict[str, Any]]) -> str:
    """Old maps retain view indices but lack beacon timing. Report an advisory check only."""
    prefix = "Assuming consecutive view indices represent consecutive bursts"
    try:
        largest, dropped = _check_camera_path([dict(c, burst=c["view"]) for c in cameras])
    except CameraPathError as exc:
        return f"{prefix}. {exc}"
    return f"{prefix}. Largest step {largest}°. Suspect views {dropped}."


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Live scan replay or a previously solved map")
    parser.add_argument("--output", type=Path, help="Write the replayed geometry to a new file")
    parser.add_argument("--reference", type=Path, help="Independent pixel positions by raw address")
    parser.add_argument("--h6870", action="store_true", help="Supply H6870 wiring for legacy map exports")
    args = parser.parse_args()
    try:
        data = json.loads(args.input.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Expected a scan or map object")
        if "leds" in data:
            if args.output:
                raise ValueError("Only a live scan can be re-solved")
            result = data
            if args.h6870 and "calibration_layouts" not in result:
                strands, remainder = divmod(len(result["leds"]), LEGACY_LAYOUT.pixel_count)
                if not strands or remainder:
                    raise ValueError("Expected complete H6870 strands")
                result["calibration_layouts"] = encode_layouts([LEGACY_LAYOUT] * strands)
        else:
            result = replay(data)
        print(json.dumps(result["stats"], indent=2))
        cameras = result.get("cameras")
        if cameras and all("view" in c and "burst" not in c for c in cameras):
            print(legacy_camera_check(cameras))
        if args.reference:
            ref = json.loads(args.reference.read_text(encoding="utf-8"))
            if "calibration_layouts" not in result:
                raise ValueError("Map has no wiring. Supply --h6870 only for H6870 maps.")
            errors = sorted(reference_errors(result, ref["positions"]).values())
            p95 = errors[math.ceil(0.95 * len(errors)) - 1]
            print(f"Independent camera check, {len(errors)} addresses, "
                  f"median {median(errors):.1f} px, p95 {p95:.1f} px")
        if args.output:
            with args.output.open("x", encoding="utf-8") as out:
                json.dump(result, out, indent=2, allow_nan=False)
    except (IndexError, KeyError, OSError, TypeError, ValueError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
