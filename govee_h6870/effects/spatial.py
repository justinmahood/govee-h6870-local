"""2D & 3D volumetric real-time effects, 3D tree triangulation, and xLights .xmodel export."""

from __future__ import annotations

from collections import Counter
import colorsys
import json
import math
from pathlib import Path
import random
from typing import Any, Callable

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


def triangulate_captures(captures: list[dict[str, Any]], count: int = LED_COUNT) -> dict[str, Any]:
    if not captures:
        raise ValueError("No captures available.")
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
            if 0 <= r_idx < RAZER_COUNT:
                u = float(item["u"]) - u_med
                v = float(item["v"])
                for phys_idx in razer_index_to_physical_250(r_idx):
                    obs.setdefault(phys_idx, []).append((theta, u, v))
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
        win = norm[max(0, i - 4) : min(count, i + 5)]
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
    for idx, (x, y, z) in enumerate(points, start=1):
        gx = max(0, min(grid_xy - 1, int(round((x + 1.0) * 0.5 * (grid_xy - 1)))))
        gy = max(0, min(grid_xy - 1, int(round((y + 1.0) * 0.5 * (grid_xy - 1)))))
        gz = max(0, min(grid_z - 1, int(round((1.0 - z) * (grid_z - 1)))))
        if (gy, gz, gx) in used:
            for dx in (0, 1, -1, 2, -2):
                for dz in (0, 1, -1):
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
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<custommodel name="{name}" parm1="{grid_xy}" parm2="{grid_z}" '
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
