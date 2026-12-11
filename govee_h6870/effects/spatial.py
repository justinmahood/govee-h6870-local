"""2D & 3D volumetric real-time effects, 3D tree triangulation, and xLights .xmodel export."""

from __future__ import annotations

from collections import Counter
import colorsys
import json
import math
from pathlib import Path
import random
from typing import Any, Callable
from xml.sax.saxutils import escape as xml_escape

from ..protocol.lan import RGB
from ..scenes.catalog import PALETTES

LED_COUNT = 250
RAZER_COUNT = 243
Point3D = tuple[float, float, float]


def clamp8(v: float) -> int:
    return max(0, min(255, int(round(v))))


def scale_rgb(c: RGB, f: float) -> RGB:
    return (clamp8(c[0] * f), clamp8(c[1] * f), clamp8(c[2] * f))


def lerp_palette(palette: list[RGB], u: float) -> RGB:
    if not palette:
        r, g, b = colorsys.hsv_to_rgb(u % 1.0, 1.0, 1.0)
        return (clamp8(r * 255), clamp8(g * 255), clamp8(b * 255))
    if len(palette) == 1:
        return palette[0]
    x = (u % 1.0) * len(palette)
    i0 = int(x) % len(palette)
    i1 = (i0 + 1) % len(palette)
    f = x - int(x)
    c0, c1 = palette[i0], palette[i1]
    return (
        clamp8(c0[0] + (c1[0] - c0[0]) * f),
        clamp8(c0[1] + (c1[1] - c0[1]) * f),
        clamp8(c0[2] + (c1[2] - c0[2]) * f),
    )


def generate_cone_spiral(
    count: int = LED_COUNT,
    turns: float = 11.0,
    top_down: bool = False,
    clockwise: bool = True,
) -> list[Point3D]:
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


def razer_index_to_physical_250(idx_243: int) -> list[int]:
    if idx_243 < 4:
        return [2 * idx_243, 2 * idx_243 + 1]
    if idx_243 < 240:
        return [idx_243 + 4]
    tail = idx_243 - 240
    return [244 + 2 * tail, 244 + 2 * tail + 1]


def _median(vals: list[float]) -> float:
    s = sorted(vals)
    return s[len(s) // 2]


def compose_unified_points(
    member_points: list[list[Point3D]],
    arrangement: str = "stacked",
    offsets: list[Point3D] | None = None,
) -> list[Point3D]:
    """Combine multiple 250-LED strand point clouds into one canonical 3D canvas.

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
    if arr == "interleaved":
        out: list[Point3D] = []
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
    out: list[Point3D] = []
    for i, pts in enumerate(member_points):
        dx = float(offsets[i][0]) if offsets and i < len(offsets) else 0.0
        dy = float(offsets[i][1]) if offsets and i < len(offsets) else 0.0
        dz = float(offsets[i][2]) if offsets and i < len(offsets) else 0.0
        for x, y, z in pts:
            zc = max(0.0, min(1.0, float(z)))
            z_new = max(0.0, min(1.0, (i + zc) / m + dz))
            out.append((max(-1.1, min(1.1, float(x) + dx)), max(-1.1, min(1.1, float(y) + dy)), z_new))
    return out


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


def export_xlights_xml(points: list[Point3D], name: str = "Govee H6870 Tree 3D", grid_xy: int = 40, grid_z: int = 60) -> str:
    layers: list[list[list[str]]] = [[["" for _ in range(grid_xy)] for _ in range(grid_z)] for _ in range(grid_xy)]
    used: set[tuple[int, int, int]] = set()
    max_xy = max(1.0, max((max(abs(p[0]), abs(p[1])) for p in points), default=1.0))
    z_min = min((p[2] for p in points), default=0.0)
    z_max = max((p[2] for p in points), default=1.0)
    z_lo = min(0.0, z_min)
    z_span = max(1.0, z_max - z_lo)
    for idx, (x, y, z) in enumerate(points, start=1):
        nx_norm = x / max_xy
        ny_norm = y / max_xy
        nz_norm = (z - z_lo) / z_span
        gx = max(0, min(grid_xy - 1, int(round((nx_norm + 1.0) * 0.5 * (grid_xy - 1)))))
        gy = max(0, min(grid_xy - 1, int(round((ny_norm + 1.0) * 0.5 * (grid_xy - 1)))))
        gz = max(0, min(grid_z - 1, int(round((1.0 - nz_norm) * (grid_z - 1)))))
        if (gy, gz, gx) in used:
            for dx in (0, 1, -1, 2, -2, 3, -3):
                for dz in (0, 1, -1, 2, -2):
                    nx, nz = max(0, min(grid_xy - 1, gx + dx)), max(0, min(grid_z - 1, gz + dz))
                    if (gy, nz, nx) not in used:
                        gx, gz = nx, nz
                        break
                else:
                    continue
                break
        used.add((gy, gz, gx))
        layers[gy][gz][gx] = str(idx)

    custom_model = "|".join(";".join(",".join(row) for row in layer) for layer in layers)
    safe_name = xml_escape(str(name), {'"': "&quot;", "'": "&apos;"})
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<custommodel name="{safe_name}" parm1="{grid_xy}" parm2="{grid_z}" '
        f'Depth="{grid_xy}" StringType="RGB Nodes" Transparency="0" PixelSize="3" '
        f'ModelBrightness="" Antialias="1" StrandNames="" NodeNames="" '
        f'CustomModel="{custom_model}" SourceVersion="2024.1" />\n'
    )


# ---------- Unified 2D & 3D Real-Time Stream Effects ----------
# Signature: builder(points, speed_getter, palette_getter) -> (t -> list[RGB] of len 250)

EffectRenderer = Callable[[float], list[RGB]]
EffectBuilder = Callable[[list[Point3D], Callable[[], float], Callable[[], list[RGB]]], EffectRenderer]


def _speed_factor(speed_pct: float) -> float:
    return 0.15 + (max(0.0, min(100.0, speed_pct)) / 50.0)


def _eff_3d_rings(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * 0.45 * _speed_factor(get_speed())
        pal = get_pal()
        p = phase[0]
        out: list[RGB] = []
        for _x, _y, z in points:
            band = 0.25 + 0.75 * (0.5 + 0.5 * math.sin((z * 3.5 - p * 3.5) * math.tau))
            out.append(scale_rgb(lerp_palette(pal, z * 1.4 - p), band))
        return out

    return render


def _eff_3d_barber(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * 0.65 * _speed_factor(get_speed())
        pal = get_pal() or [(255, 10, 10), (255, 235, 200), (20, 180, 35)]
        p = phase[0]
        out: list[RGB] = []
        for x, y, z in points:
            theta = math.atan2(y, x) / math.tau
            u = (theta * 2.0 + z * 2.5 - p) % 1.0
            idx = int(u * len(pal)) % len(pal)
            out.append(pal[idx])
        return out

    return render


def _eff_3d_plane(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * _speed_factor(get_speed())
        p = phase[0]
        pal = get_pal()
        a, b = p * 0.9, p * 0.55
        nx, ny, nz = math.cos(a) * math.cos(b), math.sin(a) * math.cos(b), math.sin(b)
        plane_rgb = lerp_palette(pal, p * 0.08)
        bg_rgb = scale_rgb(lerp_palette(pal, p * 0.08 + 0.5), 0.12)
        out: list[RGB] = []
        for x, y, z in points:
            d = abs(nx * x + ny * y + nz * (z - 0.45))
            g = math.exp(-(d / 0.14) ** 2)
            out.append(
                (
                    clamp8(bg_rgb[0] + (plane_rgb[0] - bg_rgb[0]) * g),
                    clamp8(bg_rgb[1] + (plane_rgb[1] - bg_rgb[1]) * g),
                    clamp8(bg_rgb[2] + (plane_rgb[2] - bg_rgb[2]) * g),
                )
            )
        return out

    return render


def _eff_3d_snow(points: list[Point3D], get_speed, _get_pal) -> EffectRenderer:
    rng = random.Random(7)
    flakes = [[rng.uniform(-0.9, 0.9), rng.uniform(-0.9, 0.9), rng.uniform(0.0, 1.2), rng.uniform(0.22, 0.48)] for _ in range(18)]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0])) * _speed_factor(get_speed())
        last_t[0] = t
        for f in flakes:
            f[2] -= f[3] * dt
            if f[2] < -0.15:
                f[0], f[1], f[2], f[3] = rng.uniform(-0.85, 0.85), rng.uniform(-0.85, 0.85), 1.15, rng.uniform(0.22, 0.48)
        out: list[RGB] = []
        for x, y, z in points:
            br, bg, bb = 6.0, 26.0, 48.0
            bright = 0.0
            for fx, fy, fz, _ in flakes:
                d2 = (x - fx) ** 2 + (y - fy) ** 2 + (z - fz) ** 2
                if d2 < 0.08:
                    bright = max(bright, math.exp(-d2 / 0.014))
            out.append((clamp8(br + (255 - br) * bright), clamp8(bg + (248 - bg) * bright), clamp8(bb + (255 - bb) * bright)))
        return out

    return render


def _eff_3d_sphere(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    rng = random.Random(19)
    bursts: list[dict[str, float]] = []
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * _speed_factor(get_speed())
        p = phase[0]
        pal = get_pal()
        if not bursts or (p - bursts[-1]["t0"]) > 1.15:
            z0 = rng.uniform(0.15, 0.85)
            rmax = max(0.1, 0.85 * (1.0 - 0.85 * z0))
            ang, rr = rng.uniform(0.0, math.tau), rng.uniform(0.0, rmax)
            bursts.append({"t0": p, "x": rr * math.cos(ang), "y": rr * math.sin(ang), "z": z0, "hue": rng.random()})
            if len(bursts) > 4:
                bursts.pop(0)
        out: list[RGB] = []
        for x, y, z in points:
            tr = tg = tb = 0.0
            for b in bursts:
                age = p - b["t0"]
                if 0 <= age <= 2.2:
                    dist = math.sqrt((x - b["x"]) ** 2 + (y - b["y"]) ** 2 + (z - b["z"]) ** 2)
                    shell = math.exp(-((dist - age * 0.85) / 0.11) ** 2) * (max(0.0, 1.0 - age / 2.2) ** 1.4)
                    if shell > 0.01:
                        c = lerp_palette(pal, b["hue"] + dist * 0.25)
                        tr += (c[0] / 255.0) * shell
                        tg += (c[1] / 255.0) * shell
                        tb += (c[2] / 255.0) * shell
            out.append((clamp8(min(1.0, tr) * 255), clamp8(min(1.0, tg) * 255), clamp8(min(1.0, tb) * 255)))
        return out

    return render


def _eff_3d_spin(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * 0.35 * _speed_factor(get_speed())
        pal = get_pal()
        p = phase[0]
        return [lerp_palette(pal, math.atan2(y, x) / math.tau - p) for x, y, _z in points]

    return render


def _eff_3d_aurora(points: list[Point3D], get_speed, _get_pal) -> EffectRenderer:
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * _speed_factor(get_speed())
        p = phase[0]
        out: list[RGB] = []
        for x, y, z in points:
            w1 = math.sin(x * 3.0 + z * 4.5 - p * 1.4)
            w2 = math.cos(y * 3.2 - z * 3.0 + p * 0.9)
            curtain = 0.5 + 0.5 * math.sin((w1 + w2) * 1.8)
            r, g, b = colorsys.hsv_to_rgb((0.35 + 0.25 * (0.5 + 0.5 * w1) + 0.14 * z) % 1.0, 0.92, 0.15 + 0.85 * (curtain ** 1.6))
            out.append((clamp8(r * 255), clamp8(g * 255), clamp8(b * 255)))
        return out

    return render


def _eff_3d_metaballs(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    """5 orbiting liquid-energy spheres merging smoothly via a 3D inverse-square isosurface field."""
    # (freq_x, freq_y, freq_z, phase_x, phase_y, phase_z, radius, hue_off)
    specs = (
        (0.73, 0.91, 0.52, 0.0, 1.2, 0.4, 0.27, 0.00),
        (0.61, 0.83, 0.67, 2.1, 0.3, 1.9, 0.25, 0.22),
        (0.89, 0.57, 0.79, 4.0, 2.7, 3.1, 0.24, 0.45),
        (0.53, 0.71, 0.88, 1.1, 4.5, 0.8, 0.26, 0.68),
        (0.79, 0.63, 0.47, 3.4, 5.2, 2.4, 0.23, 0.85),
    )
    pts_iso = [(x, y, (z - 0.48) * 1.55) for x, y, z in points]
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * _speed_factor(get_speed())
        p = phase[0]
        pal = get_pal()

        balls: list[tuple[float, float, float, float, RGB]] = []
        for fx, fy, fz, px, py, pz, rad, hoff in specs:
            zb = 0.5 + 0.38 * math.sin(p * fz + pz)
            rmax = max(0.12, 0.68 * (1.05 - 0.75 * zb))
            bx = rmax * math.sin(p * fx + px)
            by = rmax * math.cos(p * fy + py)
            bz = (zb - 0.48) * 1.55
            balls.append((bx, by, bz, rad * rad, lerp_palette(pal, hoff + p * 0.05)))

        out: list[RGB] = []
        for x, y, zc in pts_iso:
            field = 0.0
            cr = cg = cb = 0.0
            for bx, by, bz, r2, col in balls:
                dx = x - bx
                dy = y - by
                dz = zc - bz
                contrib = r2 / (dx * dx + dy * dy + dz * dz + 0.015)
                field += contrib
                cr += col[0] * contrib
                cg += col[1] * contrib
                cb += col[2] * contrib
            if field < 0.65:
                # Subtle dark ambient glow so unlit tree stays moody
                s = (field / 0.65) ** 2 * 0.14
                inv = 1.0 / max(1e-4, field)
                out.append((clamp8(cr * inv * s), clamp8(cg * inv * s), clamp8(cb * inv * s)))
            else:
                inv = 1.0 / field
                u = min(1.0, (field - 0.65) / 1.15)
                hot = max(0.0, min(1.0, (field - 1.85) / 1.4)) * 0.55
                br = (cr * inv) * (0.35 + 0.65 * u) + (255.0 - cr * inv) * hot
                bg = (cg * inv) * (0.35 + 0.65 * u) + (255.0 - cg * inv) * hot
                bb = (cb * inv) * (0.35 + 0.65 * u) + (255.0 - cb * inv) * hot
                out.append((clamp8(br), clamp8(bg), clamp8(bb)))
        return out

    return render


def _eff_3d_helix(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    """Twin counter-colored 3D DNA ribbons twisting around Z with interior horizontal base-pair rungs."""
    rung_zs = tuple((i + 0.5) / 7.0 for i in range(7))
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * 1.15 * _speed_factor(get_speed())
        p = phase[0]
        pal = get_pal() or PALETTES["Cyberpunk"]
        col_a = lerp_palette(pal, 0.0 + p * 0.03)
        col_b = lerp_palette(pal, 0.5 + p * 0.03)
        col_rung = (255, 232, 175)

        # Precompute the 7 horizontal 3D base-pair rung endpoints for this frame
        rungs: list[tuple[float, float, float, float, float]] = []
        for rz in rung_zs:
            rh = max(0.10, 0.86 * (1.0 - 0.84 * rz))
            ang = rz * 2.0 * math.tau - p
            rungs.append((rh * math.cos(ang), rh * math.sin(ang), rz, rh, ang))

        out: list[RGB] = []
        for x, y, z in points:
            rh = max(0.10, 0.86 * (1.0 - 0.84 * z))
            ang = z * 2.0 * math.tau - p
            ca, sa = math.cos(ang), math.sin(ang)
            ax, ay = rh * ca, rh * sa
            d2a = (x - ax) ** 2 + (y - ay) ** 2
            d2b = (x + ax) ** 2 + (y + ay) ** 2
            # Wider ribbon sigma near the wider base, tighter near the narrow star
            sig = 0.022 + 0.062 * (1.0 - 0.72 * z)
            ga = math.exp(-d2a / sig)
            gb = math.exp(-d2b / sig)

            # Check distance to nearest horizontal 3D base-pair rung bridging (-ax,-ay,rz) <-> (ax,ay,rz)
            gr = 0.0
            for rx, ry, rz, rr, _ in rungs:
                dz = (z - rz) * 1.55
                if abs(dz) > 0.14:
                    continue
                # Project (x, y) onto rung segment from (-rx, -ry) to (+rx, +ry)
                r2 = max(1e-4, rr * rr)
                proj = max(-0.85, min(0.85, (x * rx + y * ry) / r2))
                qx = x - proj * rx
                qy = y - proj * ry
                d2r = qx * qx + qy * qy + dz * dz
                if d2r < 0.048:
                    val = math.exp(-d2r / 0.011)
                    if val > gr:
                        gr = val

            r = 3.0 + col_a[0] * ga + col_b[0] * gb + col_rung[0] * gr * 0.55
            g = 5.0 + col_a[1] * ga + col_b[1] * gb + col_rung[1] * gr * 0.55
            b = 12.0 + col_a[2] * ga + col_b[2] * gb + col_rung[2] * gr * 0.55
            out.append((clamp8(r), clamp8(g), clamp8(b)))
        return out

    return render


def _eff_3d_torus(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    """Glowing 3D geometric torus (SDF donut) tumbling smoothly around all 3 axes inside the tree."""
    pts_iso = [(x, y, (z - 0.46) * 1.55) for x, y, z in points]
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * _speed_factor(get_speed())
        p = phase[0]
        pal = get_pal()

        # Smooth 3-axis tumbling rotation matrix
        a = p * 0.85
        b = p * 0.58
        c = p * 0.37
        ca, sa = math.cos(a), math.sin(a)
        cb, sb = math.cos(b), math.sin(b)
        cc, sc = math.cos(c), math.sin(c)
        # R = Rz(a) * Ry(b) * Rx(c)
        r00 = ca * cb
        r01 = ca * sb * sc - sa * cc
        r02 = ca * sb * cc + sa * sc
        r10 = sa * cb
        r11 = sa * sb * sc + ca * cc
        r12 = sa * sb * cc - ca * sc
        r20 = -sb
        r21 = cb * sc
        r22 = cb * cc

        major_r = 0.52 + 0.06 * math.sin(p * 0.65)
        out: list[RGB] = []
        for x, y, zc in pts_iso:
            ux = r00 * x + r01 * y + r02 * zc
            uy = r10 * x + r11 * y + r12 * zc
            uz = r20 * x + r21 * y + r22 * zc
            q = math.hypot(ux, uy) - major_r
            d = math.hypot(q, uz)
            glow = math.exp(-(d / 0.215) ** 2)
            if glow < 0.02:
                out.append((3, 5, 14))
            else:
                ring_u = (math.atan2(uy, ux) / math.tau + p * 0.12) % 1.0
                col = lerp_palette(pal, ring_u)
                core = max(0.0, glow - 0.72) * 0.42
                out.append(
                    (
                        clamp8(3 + col[0] * glow + (255 - col[0]) * core),
                        clamp8(5 + col[1] * glow + (255 - col[1]) * core),
                        clamp8(14 + col[2] * glow + (255 - col[2]) * core),
                    )
                )
        return out

    return render


def _eff_3d_orbit(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    """3 tilted atomic electron orbits with glowing comets & fading 3D trails wrapping around the tree."""
    pts_iso = [(x, y, (z - 0.48) * 1.55) for x, y, z in points]
    # (tilt_rad, yaw_offset, speed_mult, radius, palette_offset)
    orbits = (
        (0.68, 0.0, 1.45, 0.64, 0.00),
        (-0.74, 2.09, 1.85, 0.56, 0.33),
        (1.12, 4.18, 1.25, 0.60, 0.66),
    )
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * _speed_factor(get_speed())
        p = phase[0]
        pal = get_pal()

        # Precompute rotated basis & comet angle for each tilted orbital plane
        planes: list[tuple[float, float, float, float, float, float, float, float, float, float, float, RGB]] = []
        for tilt, yoff, smult, rad, poff in orbits:
            yaw = yoff + p * 0.28
            cy, sy = math.cos(yaw), math.sin(yaw)
            ct, st = math.cos(tilt), math.sin(tilt)
            # Local frame axes of tilted orbital plane: u_hat, v_hat, n_hat
            ux, uy, uz = cy, sy, 0.0
            vx, vy, vz = -sy * ct, cy * ct, st
            nx, ny, nz = sy * st, -cy * st, ct
            head_ang = (p * smult + yoff) % math.tau
            col = lerp_palette(pal, poff + p * 0.04)
            planes.append((ux, uy, uz, vx, vy, vz, nx, ny, nz, rad, head_ang, col))

        out: list[RGB] = []
        for x, y, zc in pts_iso:
            tr, tg, tb = 3.0, 5.0, 12.0
            for ux, uy, uz, vx, vy, vz, nx, ny, nz, rad, head_ang, col in planes:
                dn = x * nx + y * ny + zc * nz
                if abs(dn) > 0.42:
                    continue
                lu = x * ux + y * uy + zc * uz
                lv = x * vx + y * vy + zc * vz
                dr = math.hypot(lu, lv) - rad
                d2_ring = dn * dn + dr * dr
                if d2_ring > 0.24:
                    continue
                ring_g = math.exp(-d2_ring / 0.055)
                ang = math.atan2(lv, lu)
                # Angular distance behind the comet head in [0, tau)
                lag = (head_ang - ang) % math.tau
                trail = math.exp(-lag / 1.15) if lag < 3.4 else 0.0
                head = math.exp(-((lag if lag < math.pi else math.tau - lag) / 0.32) ** 2)
                w = ring_g * (0.20 + 0.80 * trail)
                white = ring_g * head * 0.90
                tr += col[0] * w + 255.0 * white
                tg += col[1] * w + 255.0 * white
                tb += col[2] * w + 255.0 * white
            out.append((clamp8(tr), clamp8(tg), clamp8(tb)))
        return out

    return render


def _eff_3d_matrix(points: list[Point3D], get_speed, _get_pal) -> EffectRenderer:
    """True vertical 3D digital rain shafts falling straight down -Z across the tree volume."""
    rng = random.Random(314)
    # Each drop: [cx, cy, head_z, vel, tail_len]
    drops: list[list[float]] = []
    for _ in range(32):
        ang = rng.uniform(0.0, math.tau)
        rr = math.sqrt(rng.random()) * 0.68
        drops.append([
            rr * math.cos(ang),
            rr * math.sin(ang),
            rng.uniform(-0.2, 1.35),
            rng.uniform(0.32, 0.68),
            rng.uniform(0.30, 0.55),
        ])
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0])) * _speed_factor(get_speed())
        last_t[0] = t
        for d in drops:
            d[2] -= d[3] * dt
            if d[2] < -d[4] - 0.1:
                ang = rng.uniform(0.0, math.tau)
                rr = math.sqrt(rng.random()) * 0.68
                d[0] = rr * math.cos(ang)
                d[1] = rr * math.sin(ang)
                d[2] = rng.uniform(1.05, 1.32)
                d[3] = rng.uniform(0.32, 0.68)
                d[4] = rng.uniform(0.30, 0.55)

        out: list[RGB] = []
        for x, y, z in points:
            best_head = 0.0
            best_tail = 0.0
            for cx, cy, hz, _vel, tlen in drops:
                d2_xy = (x - cx) ** 2 + (y - cy) ** 2
                if d2_xy > 0.090:
                    continue
                dz = z - hz
                if dz < -0.09 or dz > tlen:
                    continue
                rad_w = math.exp(-d2_xy / 0.030)
                if abs(dz) < 0.09:
                    hw = rad_w * math.exp(-(dz / 0.055) ** 2)
                    if hw > best_head:
                        best_head = hw
                if dz >= 0.0:
                    tw = rad_w * ((1.0 - dz / tlen) ** 1.45)
                    if tw > best_tail:
                        best_tail = tw
            r = 2.0 + 215.0 * best_head + 12.0 * best_tail
            g = 9.0 + 246.0 * max(best_head, best_tail)
            b = 4.0 + 220.0 * best_head + 36.0 * best_tail
            out.append((clamp8(r), clamp8(g), clamp8(b)))
        return out

    return render


def _eff_3d_gyroid(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    """Breathing, rotating 3D triply-periodic Gyroid minimal-surface volumetric lattice."""
    pts_iso = [(x, y, (z - 0.48) * 1.55) for x, y, z in points]
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * _speed_factor(get_speed())
        p = phase[0]
        pal = get_pal()

        ang = p * 0.42
        ca, sa = math.cos(ang), math.sin(ang)
        scale = 3.9 + 0.65 * math.sin(p * 0.5)
        shift_z = p * 1.25

        out: list[RGB] = []
        for x, y, zc in pts_iso:
            rx = (x * ca - y * sa) * scale
            ry = (x * sa + y * ca) * scale
            rz = zc * scale - shift_z
            gyr = (
                math.sin(rx) * math.cos(ry)
                + math.sin(ry) * math.cos(rz)
                + math.sin(rz) * math.cos(rx)
            )
            # Bright luminous sheet along the gyroid zero-isosurface
            sheet = math.exp(-(gyr / 0.36) ** 2)
            # Subtle secondary harmonic coloring across the surface normal
            u = (0.5 + 0.35 * gyr + 0.12 * zc + p * 0.06) % 1.0
            col = lerp_palette(pal, u)
            v = 0.06 + 0.94 * (sheet ** 1.35)
            out.append(scale_rgb(col, v))
        return out

    return render


def _eff_3d_storm(points: list[Point3D], get_speed, _get_pal) -> EffectRenderer:
    """Rolling stormy canopy clouds with branching 3D vertical lightning bolts striking from the star."""
    rng = random.Random(909)
    # Active bolt: {"t0": float, "nodes": list[(x,y,z)], "branch": list[(x,y,z)]}
    bolt: list[dict[str, object] | None] = [None]
    next_strike = [0.4]
    phase = [0.0]
    last_t = [0.0]

    def _spawn_bolt(p: float) -> dict[str, object]:
        az = rng.uniform(-2.2, 2.2)  # bias slightly across visible front/sides
        nodes: list[Point3D] = []
        bx = 0.0
        by = 0.0
        for i in range(9):
            z = 1.0 - i / 8.0
            r_env = max(0.06, 0.84 * (1.0 - 0.82 * z))
            ang = az + rng.uniform(-0.45, 0.45)
            bx = r_env * math.cos(ang) if i > 0 else 0.0
            by = r_env * math.sin(ang) if i > 0 else 0.0
            nodes.append((bx, by, z))
        # Side fork branching off mid-bolt
        fork_start = nodes[3]
        branch: list[Point3D] = [fork_start]
        baz = az + rng.choice((-0.85, 0.85))
        for j in range(1, 5):
            z = max(0.0, fork_start[2] - j * 0.13)
            r_env = max(0.08, 0.88 * (1.0 - 0.80 * z))
            branch.append((r_env * math.cos(baz + rng.uniform(-0.3, 0.3)), r_env * math.sin(baz + rng.uniform(-0.3, 0.3)), z))
        return {"t0": p, "nodes": nodes, "branch": branch}

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * _speed_factor(get_speed())
        p = phase[0]

        if p >= next_strike[0]:
            bolt[0] = _spawn_bolt(p)
            next_strike[0] = p + rng.uniform(1.4, 2.7)

        b_obj = bolt[0]
        strike_amp = 0.0
        segs: list[tuple[Point3D, Point3D, float]] = []
        if b_obj is not None:
            age = p - float(b_obj["t0"])  # type: ignore[arg-type]
            if 0.0 <= age <= 0.62:
                # Realistic double-flash lightning envelope
                f1 = math.exp(-((age - 0.04) / 0.065) ** 2)
                f2 = 0.85 * math.exp(-((age - 0.18) / 0.085) ** 2)
                after = 0.42 * math.exp(-max(0.0, age - 0.15) / 0.22)
                strike_amp = min(1.0, max(f1, f2, after))
                nodes = b_obj["nodes"]  # type: ignore[assignment]
                branch = b_obj["branch"]  # type: ignore[assignment]
                for a_pt, b_pt in zip(nodes, nodes[1:]):
                    segs.append((a_pt, b_pt, 1.0))
                for a_pt, b_pt in zip(branch, branch[1:]):
                    segs.append((a_pt, b_pt, 0.72))

        out: list[RGB] = []
        for x, y, z in points:
            # Moody rolling clouds in upper canopy
            cloud_w = 0.5 + 0.5 * math.sin(x * 3.2 + p * 0.9) * math.cos(y * 3.0 - p * 0.7)
            canopy = max(0.0, (z - 0.45) / 0.55)
            ar = 6.0 + 18.0 * canopy * cloud_w
            ag = 10.0 + 22.0 * canopy * cloud_w
            ab = 28.0 + 55.0 * canopy * cloud_w

            flash = 0.0
            if strike_amp > 0.02:
                for (x0, y0, z0), (x1, y1, z1), weight in segs:
                    if z < min(z0, z1) - 0.14 or z > max(z0, z1) + 0.14:
                        continue
                    dx, dy, dz = x1 - x0, y1 - y0, (z1 - z0) * 1.5
                    l2 = dx * dx + dy * dy + dz * dz + 1e-6
                    u = max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy + ((z - z0) * 1.5) * dz) / l2))
                    px = x0 + u * dx
                    py = y0 + u * dy
                    pz = (z0 * 1.5) + u * dz
                    d2 = (x - px) ** 2 + (y - py) ** 2 + (z * 1.5 - pz) ** 2
                    if d2 < 0.16:
                        val = weight * math.exp(-d2 / 0.036)
                        if val > flash:
                            flash = val
                flash *= strike_amp
                # Canopy sheet-lightning illumination during peak strike
                sheet = 0.28 * strike_amp * canopy
                ar += 120.0 * sheet
                ag += 145.0 * sheet
                ab += 220.0 * sheet

            r = ar + 225.0 * flash
            g = ag + 240.0 * flash
            b = ab + 255.0 * flash
            out.append((clamp8(r), clamp8(g), clamp8(b)))
        return out

    return render


def _eff_3d_campfire(points: list[Point3D], get_speed, _get_pal) -> EffectRenderer:
    """True 3D volumetric rising campfire flames & spiraling glowing embers across (x, y, z)."""
    rng = random.Random(77)
    # Embers: [angle, rad, z, vz, v_ang]
    embers = [
        [rng.uniform(0.0, math.tau), rng.uniform(0.08, 0.55), rng.uniform(0.15, 1.0), rng.uniform(0.24, 0.52), rng.uniform(-1.6, 1.6)]
        for _ in range(14)
    ]
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0])) * _speed_factor(get_speed())
        last_t[0] = t
        phase[0] += dt
        p = phase[0]

        ember_xyz: list[Point3D] = []
        for e in embers:
            e[2] += e[3] * dt
            e[0] += e[4] * dt
            if e[2] > 1.08:
                e[0] = rng.uniform(0.0, math.tau)
                e[1] = rng.uniform(0.08, 0.55)
                e[2] = rng.uniform(0.02, 0.25)
                e[3] = rng.uniform(0.24, 0.52)
            r_cur = e[1] * max(0.22, 1.05 - 0.72 * e[2])
            ember_xyz.append((r_cur * math.cos(e[0]), r_cur * math.sin(e[0]), e[2]))

        out: list[RGB] = []
        for x, y, z in points:
            # Multi-octave rising 3D flame turbulence scrolling strictly upward along +Z
            n1 = math.sin(x * 4.2 + z * 6.0 - p * 4.8) * math.cos(y * 4.0 - p * 2.1)
            n2 = math.sin((x - y) * 5.6 + z * 8.8 - p * 7.2)
            turb = 0.5 + 0.32 * n1 + 0.18 * n2
            # Dramatic flame tongues licking up to z ~ 0.80, dark embers above
            raw_h = max(0.0, (0.92 - z * 1.18) * (0.25 + 1.05 * turb))
            heat = min(1.0, raw_h ** 1.35)

            # Add drifting 3D embers rising above the flames
            spark = 0.0
            for ex, ey, ez in ember_xyz:
                d2 = (x - ex) ** 2 + (y - ey) ** 2 + ((z - ez) * 1.45) ** 2
                if d2 < 0.042:
                    sv = math.exp(-d2 / 0.010)
                    if sv > spark:
                        spark = sv
            heat = min(1.0, max(heat, spark * 0.95))

            if heat < 0.35:
                u = heat / 0.35
                out.append((clamp8((u ** 1.4) * 210), clamp8((u ** 2.0) * 16), 0))
            elif heat < 0.72:
                u = (heat - 0.35) / 0.37
                out.append((255, clamp8(16 + u * 155), 0))
            else:
                u = (heat - 0.72) / 0.28
                out.append((255, clamp8(171 + u * 84), clamp8(u * 185)))
        return out

    return render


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

    Positive ``yaw_deg`` shifts directional 3D effects (such as Talking Face and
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


def compute_face_frame(points: list[Point3D]) -> tuple[float, float, float]:
    """Compute true horizontal trunk center ``(cx, cy, r_med)`` for angular conical face mapping.

    Using the 5th/95th percentile bounding center in the mid-tree band finds the
    physical trunk axis on both symmetric 360-degree cones ``(0, 0)`` and
    corner-mounted scans where one side has denser LEDs. Projecting face
    features in azimuth ``theta = atan2(x - cx, -(y - cy))`` eliminates
    back-of-tree bleed-through and keeps 360-degree rotation uniform.
    """
    if not points:
        return (0.0, 0.0, 0.5)
    mid = [p for p in points if 0.22 <= p[2] <= 0.80]
    src = mid if len(mid) >= 24 else points
    xs = sorted(p[0] for p in src)
    ys = sorted(p[1] for p in src)
    n = len(src)
    cx = 0.5 * (xs[int(n * 0.05)] + xs[min(n - 1, int(n * 0.95))])
    cy = 0.5 * (ys[int(n * 0.05)] + ys[min(n - 1, int(n * 0.95))])
    rs = sorted(math.hypot(p[0] - cx, p[1] - cy) for p in src)
    r_med = max(0.20, rs[n // 2])
    return (cx, cy, r_med)


def render_3d_face(
    points: list[Point3D],
    *,
    face_frame: tuple[float, float, float],
    mouth_open: float = 0.0,
    smile: float = 0.65,
    blink_l: float = 0.0,
    blink_r: float = 0.0,
    look_x: float = 0.0,
    look_z: float = 0.0,
    brow_lift: float = 0.0,
    blush: float = 0.0,
    bg_pulse: float = 0.0,
    eye_rgb: RGB = (115, 245, 255),
    mouth_rgb: RGB = (255, 190, 28),
    inner_mouth_rgb: RGB = (255, 65, 115),
    brow_rgb: RGB = (90, 215, 255),
    star_rgb: RGB = (255, 215, 85),
) -> list[RGB]:
    """Render an expressive high-contrast volumetric cartoon face in conical ``(theta, z)`` space."""
    cx, cy, _r_med = face_frame

    m_open = max(0.0, min(1.0, mouth_open))
    bl = max(0.0, min(1.0, blink_l))
    br = max(0.0, min(1.0, blink_r))
    # Map normalized look_x (-0.07..+0.07) to gentle horizontal gaze angle in degrees
    look_deg = max(-10.0, min(10.0, look_x * 115.0))
    lz = max(-0.03, min(0.03, look_z))
    b_lift = max(-0.03, min(0.06, brow_lift))
    bg_p = max(0.0, min(1.0, bg_pulse))

    # Distinct angular eyes with a strict pitch-black nose bridge in between
    eye_z = 0.64 + lz
    eye_sep_deg = 28.0
    eye_rx_deg = 13.5
    eye_rz_l = max(0.018, 0.092 * (1.0 - 0.84 * bl))
    eye_rz_r = max(0.018, 0.092 * (1.0 - 0.84 * br))
    nose_gap_deg = 11.5

    # Bold angular mouth: thick curved smile -> hollow glowing-rim open talking/singing 'O'
    mouth_z = 0.37 - 0.012 * m_open
    mouth_rx_deg = 44.0 + 6.0 * m_open
    mouth_ry = 0.064 + 0.145 * m_open
    smile_curve = 0.075 * smile * (1.0 - 0.60 * m_open)
    # Smoothly open a dark interior mouth cavity as mouth_open rises above ~0.22
    hole_strength = max(0.0, min(1.0, (m_open - 0.18) / 0.34))

    rad_to_deg = 180.0 / math.pi

    out: list[RGB] = []
    for x, y, z in points:
        r = g = b = 0.0

        # Subtle warm star topper glow at the very tip of the tree
        if z > 0.93:
            sw = ((z - 0.93) / 0.07) ** 1.3 * (0.45 + 0.45 * bg_p)
            r = star_rgb[0] * sw
            g = star_rgb[1] * sw
            b = star_rgb[2] * sw
            out.append((clamp8(r), clamp8(g), clamp8(b)))
            continue

        if 0.10 <= z <= 0.88:
            dx = x - cx
            dy = y - cy
            # Canonical front is -Y: theta = 0 deg dead-center, -90 deg left, +90 deg right
            theta_deg = math.atan2(dx, -dy) * rad_to_deg
            abs_th = abs(theta_deg)

            # Strict front-surface mask: eliminates back-of-tree bleed-through completely
            if abs_th <= 78.0:
                front_w = 1.0 if abs_th <= 66.0 else (78.0 - abs_th) / 12.0

                # --- Distinct left & right eyes (hard dark nose bridge between them) ---
                if 0.48 <= z <= 0.84:
                    th_gaze = theta_deg - look_deg
                    if abs(th_gaze) >= nose_gap_deg:
                        d_th_l = (th_gaze + eye_sep_deg) / eye_rx_deg
                        d_z_l = (z - eye_z) / eye_rz_l
                        d2_l = d_th_l * d_th_l + d_z_l * d_z_l

                        d_th_r = (th_gaze - eye_sep_deg) / eye_rx_deg
                        d_z_r = (z - eye_z) / eye_rz_r
                        d2_r = d_th_r * d_th_r + d_z_r * d_z_r

                        ew = 0.0
                        if d2_l < 1.28:
                            ew = max(ew, 1.0 if d2_l <= 0.85 else math.exp(-((d2_l - 0.85) / 0.25) ** 2))
                        if d2_r < 1.28:
                            ew = max(ew, 1.0 if d2_r <= 0.85 else math.exp(-((d2_r - 0.85) / 0.25) ** 2))
                        if ew > 0.04:
                            w = ew * front_w
                            r = eye_rgb[0] * w
                            g = eye_rgb[1] * w
                            b = eye_rgb[2] * w

                    # Expressive raised eyebrows above eyes on big beats / surprise
                    if b_lift > 0.018 and z > 0.75 and abs(th_gaze) >= nose_gap_deg:
                        brow_z = 0.785 + b_lift * 0.65
                        for side in (-1.0, 1.0):
                            bu = (th_gaze - side * eye_sep_deg) / 14.0
                            if abs(bu) <= 1.15:
                                bz_arc = brow_z - 0.018 * (bu * bu)
                                bd = abs(z - bz_arc) / 0.030
                                if bd < 1.2:
                                    bw = math.exp(-(bd * bd)) * min(1.0, (b_lift - 0.018) / 0.025) * 0.85 * front_w
                                    r = max(r, brow_rgb[0] * bw)
                                    g = max(g, brow_rgb[1] * bw)
                                    b = max(b, brow_rgb[2] * bw)

                # --- Thick curved smile -> hollow glowing-rim open talking/singing mouth ---
                if 0.14 <= z <= 0.56 and abs_th <= mouth_rx_deg * 1.18:
                    nu = theta_deg / mouth_rx_deg
                    z_mid = mouth_z - smile_curve * (1.0 - min(1.25, nu * nu))
                    if m_open < 0.16:
                        # Thick bold curved smile arc (~18-25 front LEDs)
                        if abs(nu) <= 1.06:
                            dz_m = abs(z - z_mid) / 0.068
                            if dz_m < 1.32:
                                end_fade = 1.0 if abs(nu) <= 0.88 else max(0.0, 1.0 - (abs(nu) - 0.88) / 0.18)
                                mw = (
                                    1.0 if dz_m <= 0.75 else math.exp(-((dz_m - 0.75) / 0.38) ** 2)
                                ) * end_fade * front_w
                                if mw > 0.05:
                                    r = mouth_rgb[0] * mw
                                    g = mouth_rgb[1] * mw
                                    b = mouth_rgb[2] * mw
                    else:
                        # Hollow glowing lip ring around an expanding dark singing cavity!
                        nz = (z - z_mid) / mouth_ry
                        rad2 = nu * nu + nz * nz
                        if rad2 < 1.32:
                            rad = math.sqrt(rad2)
                            outer = 1.0 if rad <= 0.94 else math.exp(-((rad - 0.94) / 0.22) ** 2)
                            # Darken center cavity (rad < 0.56) as mouth opens wider so open 'O' reads unmistakably
                            inner_cut = 1.0
                            if hole_strength > 0.02 and rad < 0.62:
                                inner_edge = max(0.0, (rad - 0.44) / 0.18)
                                inner_cut = (1.0 - hole_strength) + hole_strength * inner_edge
                            mw = outer * inner_cut * front_w
                            if mw > 0.05:
                                # Subtle warm lip shading: bright amber-gold outer rim, coral-magenta inner lip
                                rim_t = max(0.0, min(1.0, (rad - 0.52) / 0.45))
                                mr = inner_mouth_rgb[0] * (1.0 - rim_t) + mouth_rgb[0] * rim_t
                                mg = inner_mouth_rgb[1] * (1.0 - rim_t) + mouth_rgb[1] * rim_t
                                mb = inner_mouth_rgb[2] * (1.0 - rim_t) + mouth_rgb[2] * rim_t
                                r = mr * mw
                                g = mg * mw
                                b = mb * mw

        out.append((clamp8(r), clamp8(g), clamp8(b)))
    return out


def _eff_3d_talking_face(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    """Standalone animated 3D face on the tree that chats, blinks, winks, and looks around."""
    face_frame = [compute_face_frame(points)]
    frame_sig: list[tuple[int, float, float] | None] = [
        (len(points), points[0][0], points[0][1]) if points else None
    ]
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        if points:
            sig = (len(points), points[0][0], points[0][1])
            if sig != frame_sig[0]:
                face_frame[0] = compute_face_frame(points)
                frame_sig[0] = sig
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * _speed_factor(get_speed())
        p = phase[0]
        pal = get_pal()

        # 12-second expressive animation cycle:
        # 0..4.5s lively chatting, 4.5..6.5s smile & glance + wink, 6.5..10.2s excited singing/laughing, 10.2..12s cozy smile
        cyc = p % 12.0
        if cyc < 4.5:
            # Natural multi-syllable speech envelope
            syl = (
                0.50
                + 0.32 * math.sin(p * 11.5)
                + 0.24 * math.sin(p * 17.3 + 0.8)
                + 0.18 * math.cos(p * 6.4)
            )
            mouth_open = max(0.0, min(0.88, (syl - 0.25) * 1.15))
            brow_lift = 0.022 * mouth_open
            blush = 0.25
        elif cyc < 6.5:
            mouth_open = 0.0
            brow_lift = 0.015 * max(0.0, math.sin((cyc - 4.5) * math.pi / 2.0))
            blush = 0.45
        elif cyc < 10.2:
            # Joyful chorus / laughing burst
            syl = 0.55 + 0.35 * math.sin(p * 9.2) + 0.22 * math.sin(p * 14.8 + 1.4)
            mouth_open = max(0.08, min(1.0, syl * 0.95))
            brow_lift = 0.036 * max(0.0, math.sin(p * 4.6))
            blush = 0.60
        else:
            mouth_open = 0.0
            brow_lift = 0.0
            blush = 0.20

        # Periodic natural blink every ~3.4s, plus a cheeky right-eye wink at cyc ~ 5.2s
        b_cyc = p % 3.4
        blink = math.sin((b_cyc / 0.20) * math.pi) if b_cyc < 0.20 else 0.0
        wink_r = math.sin(((cyc - 5.05) / 0.42) * math.pi) if 5.05 <= cyc <= 5.47 else 0.0
        blink_l = blink
        blink_r = max(blink, wink_r)

        # Gentle curious gaze left/right across the room
        look_x = 0.052 * math.sin(p * 0.55)
        look_z = 0.018 * math.sin(p * 0.82 + 0.7)
        bg_pulse = 0.15 + 0.15 * math.sin(p * 1.4)

        eye_rgb = (115, 245, 255)
        mouth_rgb = (255, 190, 28)
        inner_rgb = (255, 65, 115)
        if pal and len(pal) >= 2:
            # Let user's palette tint the lips/brows while keeping eyes luminous and readable
            mouth_rgb = pal[0]
            brow_rgb = pal[1]
        else:
            brow_rgb = (90, 215, 255)

        return render_3d_face(
            points,
            face_frame=face_frame[0],
            mouth_open=mouth_open,
            smile=0.75,
            blink_l=blink_l,
            blink_r=blink_r,
            look_x=look_x,
            look_z=look_z,
            brow_lift=brow_lift,
            blush=blush,
            bg_pulse=bg_pulse,
            eye_rgb=eye_rgb,
            mouth_rgb=mouth_rgb,
            inner_mouth_rgb=inner_rgb,
            brow_rgb=brow_rgb,
        )

    return render


def _eff_2d_fire(points: list[Point3D], get_speed, _get_pal) -> EffectRenderer:
    n = len(points)
    rng = random.Random()
    heat = [0.0] * n

    def render(_t: float) -> list[RGB]:
        steps = 1 if get_speed() < 65 else 2
        for _ in range(steps):
            for i in range(n):
                heat[i] = max(0.0, heat[i] - rng.uniform(0.002, 0.014) * (0.5 + i / n))
            for i in range(n - 1, 2, -1):
                heat[i] = (heat[i - 1] + heat[i - 2] + heat[i - 3]) / 3.0
            heat[2] = (heat[1] + heat[0]) / 2.0
            heat[1] = heat[0]
            for i in range(min(18, n)):
                heat[i] = min(1.0, max(heat[i], rng.uniform(0.55, 1.0)))
            for _ in range(3):
                idx = rng.randint(0, min(60, n - 1))
                heat[idx] = min(1.0, heat[idx] + rng.uniform(0.4, 0.9))
        out: list[RGB] = []
        for h in heat:
            if h < 0.35:
                out.append((clamp8((h / 0.35) * 255), 0, 0))
            elif h < 0.72:
                u = (h - 0.35) / 0.37
                out.append((255, clamp8(u * 170), 0))
            else:
                u = (h - 0.72) / 0.28
                out.append((255, 170 + clamp8(u * 85), clamp8(u * 160)))
        return out

    return render


def _eff_2d_twinkle(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    n = len(points)
    rng = random.Random(42)
    idxs = [rng.randint(0, 999) for _ in range(n)]
    phases = [rng.uniform(0.0, math.tau) for _ in range(n)]
    freqs = [rng.uniform(0.6, 2.6) for _ in range(n)]
    sparkle_until = [0.0] * n
    acc = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        acc[0] += dt * _speed_factor(get_speed())
        p = acc[0]
        pal = get_pal() or PALETTES["Christmas Classic"]
        out: list[RGB] = []
        for i in range(n):
            if p < sparkle_until[i]:
                out.append((255, 245, 220))
            else:
                if rng.random() < 0.003:
                    sparkle_until[i] = p + rng.uniform(0.08, 0.22)
                w = 0.25 + 0.55 * (0.5 + 0.5 * math.sin(p * freqs[i] + phases[i]))
                out.append(scale_rgb(pal[idxs[i] % len(pal)], w))
        return out

    return render


def _eff_2d_comet(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    n = len(points)
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * 70.0 * _speed_factor(get_speed())
        pal = get_pal()
        head = phase[0] % (n * 2)
        direction = 1
        if head >= n:
            head = (n * 2 - 1) - head
            direction = -1
        out: list[RGB] = [(4, 6, 14)] * n
        head_i = int(head)
        base = pal[0] if pal else (255, 220, 180)
        for d in range(26):
            idx = head_i - direction * d
            if 0 <= idx < n:
                decay = (1.0 - d / 26.0) ** 2.2
                out[idx] = (clamp8(base[0] * decay), clamp8(base[1] * (decay ** 1.4)), clamp8(base[2] * (decay ** 2.0)))
        return out

    return render


def _eff_2d_rainbow(points: list[Point3D], get_speed, get_pal) -> EffectRenderer:
    n = len(points)
    phase = [0.0]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        phase[0] += dt * 0.28 * _speed_factor(get_speed())
        pal = get_pal()
        p = phase[0]
        return [lerp_palette(pal, i / n * 3.0 - p) for i in range(n)]

    return render


STREAM_EFFECTS: dict[str, EffectBuilder] = {
    "3D: Talking Face": _eff_3d_talking_face,
    "3D: Metaballs": _eff_3d_metaballs,
    "3D: Double Helix": _eff_3d_helix,
    "3D: Torus": _eff_3d_torus,
    "3D: Orbit": _eff_3d_orbit,
    "3D: Matrix": _eff_3d_matrix,
    "3D: Gyroid": _eff_3d_gyroid,
    "3D: Storm": _eff_3d_storm,
    "3D: Campfire": _eff_3d_campfire,
    "3D: Barber": _eff_3d_barber,
    "3D: Snow": _eff_3d_snow,
    "3D: Rings": _eff_3d_rings,
    "3D: Plane": _eff_3d_plane,
    "3D: Fireworks": _eff_3d_sphere,
    "3D: Spin": _eff_3d_spin,
    "3D: Aurora": _eff_3d_aurora,
    "Stream: Fire": _eff_2d_fire,
    "Stream: Twinkle": _eff_2d_twinkle,
    "Stream: Comet": _eff_2d_comet,
    "Stream: Rainbow": _eff_2d_rainbow,
}
