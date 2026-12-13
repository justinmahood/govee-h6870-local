"""Fixed-angle H6870 camera calibration in controller pixel order."""

from __future__ import annotations

from collections import Counter
import math
from typing import Any

from ..protocol import LED_COUNT, RAZER_COUNT, razer_index_to_physical_250
from ..rendering import Point3D


def _median(vals: list[float]) -> float:
    s = sorted(vals)
    return s[len(s) // 2]


def triangulate_captures(
    captures: list[dict[str, Any]],
    count: int = LED_COUNT,
    *,
    strand_count: int | None = None,
) -> dict[str, Any]:
    if not captures:
        raise ValueError("No captures available.")
    strands = max(1, int(strand_count if strand_count is not None else max(1, round(count / LED_COUNT))))
    total_razer = RAZER_COUNT * strands
    obs: dict[int, list[tuple[float, float, float]]] = {}
    for cap in captures:
        theta = math.radians(float(cap["angle_deg"]))
        pts_list = cap.get("points", [])
        if not pts_list:
            continue
        bins = Counter((round(float(p["u"]) * 25), round(float(p["v"]) * 25)) for p in pts_list)
        bad_bins = {b for b, cnt in bins.items() if cnt >= 4}
        clean_pts = [
            p for p in pts_list if (round(float(p["u"]) * 25), round(float(p["v"]) * 25)) not in bad_bins
        ]
        if not clean_pts:
            continue
        u_med = _median([float(p["u"]) for p in clean_pts])
        for item in clean_pts:
            r_idx = int(item["index"])
            if 0 <= r_idx < total_razer:
                u = float(item["u"]) - u_med
                v = float(item["v"])
                strand_i = r_idx // RAZER_COUNT
                local_r = r_idx % RAZER_COUNT
                base_phys = strand_i * LED_COUNT
                for phys_idx in razer_index_to_physical_250(local_r):
                    target_idx = base_phys + phys_idx
                    if 0 <= target_idx < count:
                        obs.setdefault(target_idx, []).append((theta, u, v))
    if not obs:
        raise ValueError("No valid LED observations found across captures.")

    raw_pts: dict[int, Point3D] = {}
    multi_view = 0
    single_view = 0
    for idx, samples in obs.items():
        z_est = sum(v for _, _, v in samples) / len(samples)
        if len(samples) >= 2:
            a00 = a01 = a11 = b0 = b1 = 0.0
            for th, u, _v in samples:
                c0, c1 = -math.sin(th), math.cos(th)
                a00 += c0 * c0
                a01 += c0 * c1
                a11 += c1 * c1
                b0 += c0 * u
                b1 += c1 * u
            det = a00 * a11 - a01 * a01
            if abs(det) > 1e-3:
                raw_pts[idx] = ((a11 * b0 - a01 * b1) / det, (-a01 * b0 + a00 * b1) / det, z_est)
                multi_view += 1
                continue
        th, u, _v = samples[0]
        raw_pts[idx] = (-u * math.sin(th) + 0.15 * math.cos(th), u * math.cos(th) + 0.15 * math.sin(th), z_est)
        single_view += 1

    known = sorted(raw_pts.keys())
    pts: list[Point3D] = [(0.0, 0.0, 0.0)] * count
    for i in range(count):
        if i in raw_pts:
            pts[i] = raw_pts[i]
        else:
            prev_i = max((k for k in known if k < i), default=None)
            next_i = min((k for k in known if k > i), default=None)
            if prev_i is not None and next_i is not None:
                a = (i - prev_i) / (next_i - prev_i)
                p0, p1 = raw_pts[prev_i], raw_pts[next_i]
                pts[i] = (p0[0] + a * (p1[0] - p0[0]), p0[1] + a * (p1[1] - p0[1]), p0[2] + a * (p1[2] - p0[2]))
            elif prev_i is not None:
                pts[i] = raw_pts[prev_i]
            else:
                assert next_i is not None
                pts[i] = raw_pts[next_i]

    cx = sum(p[0] for p in pts) / count
    cy = sum(p[1] for p in pts) / count
    zs = [p[2] for p in pts]
    zmin, zmax = min(zs), max(zs)
    zspan = max(1e-4, zmax - zmin)
    radii = sorted(math.hypot(p[0] - cx, p[1] - cy) for p in pts)
    scale_r = max(1e-4, radii[int(len(radii) * 0.97)])
    # Clamping a NaN would turn overflow into a plausible, but corrupt, map.
    if not all(math.isfinite(n) for n in (cx, cy, zmin, zmax, zspan, scale_r, max(radii))):
        raise ValueError("Calibration coordinates out of range")

    norm = [
        (max(-1.1, min(1.1, (x - cx) / scale_r)), max(-1.1, min(1.1, (y - cy) / scale_r)), (z - zmin) / zspan)
        for x, y, z in pts
    ]

    outliers = 0
    final_leds = []
    for i in range(count):
        strand_start = (i // LED_COUNT) * LED_COUNT
        strand_end = min(count, strand_start + LED_COUNT)
        win = norm[max(strand_start, i - 4) : min(strand_end, i + 5)]
        mx, my, mz = _median([p[0] for p in win]), _median([p[1] for p in win]), _median([p[2] for p in win])
        x, y, z = norm[i]
        if math.sqrt((x - mx) ** 2 + (y - my) ** 2 + (z - mz) ** 2) > 0.40:
            x, y, z = mx, my, mz
            outliers += 1
        final_leds.append(
            {"index": i, "x": round(x, 4), "y": round(y, 4), "z": round(z, 4), "observed_views": len(obs.get(i, []))}
        )

    return {
        "sku": "H6870",
        "led_count": count,
        "captures_used": len(captures),
        "stats": {
            "multi_view_leds": multi_view,
            "single_view_leds": single_view,
            "interpolated_leds": count - multi_view - single_view,
            "outliers_repaired": outliers,
        },
        "leds": final_leds,
    }
