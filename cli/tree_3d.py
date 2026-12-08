#!/usr/bin/env python3
"""3D Volumetric Animation Engine & xLights 3D Model Exporter for the Govee H6870.

Coordinates are normalized to a right-handed 3D tree space:
  - x, y in [-1.0, +1.0] (horizontal plane; r = sqrt(x^2 + y^2) <= 1 at base)
  - z in [0.0, 1.0]      (0.0 = bottom of tree, 1.0 = top of tree)

Works immediately with a parametric cone-spiral approximation, or with an exact
camera-captured 3D coordinate file (`tree_map_3d.json`) from `mapper_server.py`.
"""

from __future__ import annotations

import argparse
import colorsys
import json
import math
from pathlib import Path
import random
import sys
import time
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from govee_h6870.protocol.lan import GoveeLanClient, RGB, discover, map_250_to_243, resolve_device_ip

DEFAULT_MAP_PATH = Path(__file__).with_name("tree_map_3d.json")
LED_COUNT = 250

Point3D = tuple[float, float, float]


def clamp8(v: float) -> int:
    return max(0, min(255, int(round(v))))


def generate_cone_spiral(
    count: int = LED_COUNT,
    turns: float = 11.0,
    top_down: bool = False,
    clockwise: bool = True,
) -> list[Point3D]:
    """Generate a uniform-arc-length conical spiral of `count` LEDs wrapped around a tree.

    Because LED spacing along the wire is physically constant, the wire spends more
    length near the wide base than near the narrow tip. Integrating arc length on a
    cone gives `z(u) = 1 - sqrt(1 - u)` for constant-pitch wrapping!
    """
    pts: list[Point3D] = []
    direction = -1.0 if clockwise else 1.0
    for i in range(count):
        u = i / max(1, count - 1)
        # Constant-density area distribution on a cone: more wire at bottom, less at top
        z = 1.0 - math.sqrt(max(0.0, 1.0 - u))
        if top_down:
            z = 1.0 - z
        radius = max(0.04, 1.0 - 0.92 * z)
        theta = direction * turns * math.tau * z
        x = radius * math.cos(theta)
        y = radius * math.sin(theta)
        pts.append((x, y, z))
    return pts


def load_map(path: Path | None, turns: float = 11.0, top_down: bool = False) -> list[Point3D]:
    if path and path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        leds = data.get("leds", data)
        pts: list[Point3D] = [(0.0, 0.0, 0.0)] * LED_COUNT
        for item in leds:
            idx = int(item["index"])
            if 0 <= idx < LED_COUNT:
                pts[idx] = (float(item["x"]), float(item["y"]), float(item["z"]))
        print(f"Loaded camera 3D map from {path} ({len(leds)} LEDs)")
        return pts
    print(f"Using parametric 3D cone spiral ({turns} turns, top_down={top_down})")
    return generate_cone_spiral(LED_COUNT, turns=turns, top_down=top_down)


def export_xlights_xmodel(points: list[Point3D], out_path: Path, grid_xy: int = 40, grid_z: int = 60) -> None:
    """Export 3D LED coordinates as an xLights 3D Custom Model (`.xmodel`)."""
    # Map normalized (x,y in [-1,1], z in [0,1]) to integer 3D grid layers (xLights Depth x Height x Width)
    layers: list[list[list[str]]] = [
        [["" for _ in range(grid_xy)] for _ in range(grid_z)] for _ in range(grid_xy)
    ]
    used: set[tuple[int, int, int]] = set()
    for idx, (x, y, z) in enumerate(points, start=1):
        gx = max(0, min(grid_xy - 1, int(round((x + 1.0) * 0.5 * (grid_xy - 1)))))
        gy = max(0, min(grid_xy - 1, int(round((y + 1.0) * 0.5 * (grid_xy - 1)))))
        # xLights row 0 is top of model
        gz = max(0, min(grid_z - 1, int(round((1.0 - z) * (grid_z - 1)))))
        # Avoid voxel collisions by nudging to nearest free neighbor
        if (gy, gz, gx) in used:
            for dx in (0, 1, -1, 2, -2):
                for dz in (0, 1, -1):
                    nx = max(0, min(grid_xy - 1, gx + dx))
                    nz = max(0, min(grid_z - 1, gz + dz))
                    if (gy, nz, nx) not in used:
                        gx, gz = nx, nz
                        break
                else:
                    continue
                break
        used.add((gy, gz, gx))
        layers[gy][gz][gx] = str(idx)

    layer_strs = [";".join(",".join(row) for row in layer) for layer in layers]
    custom_model = "|".join(layer_strs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<custommodel name="Govee H6870 Tree 3D" parm1="{grid_xy}" parm2="{grid_z}" '
        f'Depth="{grid_xy}" StringType="RGB Nodes" Transparency="0" PixelSize="3" '
        f'ModelBrightness="" Antialias="1" StrandNames="" NodeNames="" '
        f'CustomModel="{custom_model}" SourceVersion="2024.1" />\n'
    )
    out_path.write_text(xml, encoding="utf-8")
    print(f"Exported xLights 3D custom model ({len(points)} LEDs) -> {out_path}")


# ---------- 3D Volumetric Effects ----------

def make_rings(points: list[Point3D]) -> Callable[[float], list[RGB]]:
    """Horizontal rainbow rings smoothly rising straight up the tree in Z."""
    def render(t: float) -> list[RGB]:
        out: list[RGB] = []
        for _x, _y, z in points:
            hue = (z * 1.4 - t * 0.45) % 1.0
            band = 0.25 + 0.75 * (0.5 + 0.5 * math.sin((z * 4.0 - t * 1.8) * math.tau))
            r, g, b = colorsys.hsv_to_rgb(hue, 1.0, band)
            out.append((clamp8(r * 255), clamp8(g * 255), clamp8(b * 255)))
        return out
    return render


def make_barber(points: list[Point3D]) -> Callable[[float], list[RGB]]:
    """3D Candy-Cane barber-pole spiral wrapping cleanly around the cone."""
    def render(t: float) -> list[RGB]:
        out: list[RGB] = []
        for x, y, z in points:
            theta = math.atan2(y, x) / math.tau  # [-0.5, 0.5]
            stripe = math.sin((theta * 2.0 + z * 2.5 - t * 0.7) * math.tau)
            if stripe > 0.15:
                out.append((255, 10, 10))        # festive red
            elif stripe < -0.15:
                out.append((255, 235, 200))      # warm white
            else:
                out.append((20, 180, 35))        # thin emerald accent edge
        return out
    return render


def make_plane(points: list[Point3D]) -> Callable[[float], list[RGB]]:
    """A glowing 3D laser plane slicing and tumbling through the tree volume."""
    def render(t: float) -> list[RGB]:
        # Tumbling unit normal vector
        a = t * 0.9
        b = t * 0.55
        nx = math.cos(a) * math.cos(b)
        ny = math.sin(a) * math.cos(b)
        nz = math.sin(b)
        hue = (t * 0.08) % 1.0
        pr, pg, pb = colorsys.hsv_to_rgb(hue, 0.85, 1.0)
        cr, cg, cb = colorsys.hsv_to_rgb((hue + 0.5) % 1.0, 1.0, 0.12)
        out: list[RGB] = []
        for x, y, z in points:
            # Center tree at (0, 0, 0.45)
            d = abs(nx * x + ny * y + nz * (z - 0.45))
            glow = math.exp(-(d / 0.14) ** 2)
            r = cr + (pr - cr) * glow
            g = cg + (pg - cg) * glow
            bl = cb + (pb - cb) * glow
            out.append((clamp8(r * 255), clamp8(g * 255), clamp8(bl * 255)))
        return out
    return render


def make_snow(points: list[Point3D]) -> Callable[[float], list[RGB]]:
    """True 3D snowflakes falling straight downward through the tree volume."""
    rng = random.Random(7)
    flakes = [
        [rng.uniform(-0.9, 0.9), rng.uniform(-0.9, 0.9), rng.uniform(0.0, 1.2), rng.uniform(0.22, 0.48)]
        for _ in range(18)
    ]
    last_t = [0.0]

    def render(t: float) -> list[RGB]:
        dt = max(0.0, min(0.1, t - last_t[0]))
        last_t[0] = t
        for f in flakes:
            f[2] -= f[3] * dt
            if f[2] < -0.15:
                f[0] = rng.uniform(-0.85, 0.85)
                f[1] = rng.uniform(-0.85, 0.85)
                f[2] = 1.15
                f[3] = rng.uniform(0.22, 0.48)

        out: list[RGB] = []
        for x, y, z in points:
            # Soft winter pine / twilight blue ambient base
            br, bg, bb = 6.0, 26.0, 48.0
            bright = 0.0
            for fx, fy, fz, _spd in flakes:
                d2 = (x - fx) ** 2 + (y - fy) ** 2 + (z - fz) ** 2
                if d2 < 0.08:
                    bright = max(bright, math.exp(-d2 / 0.014))
            r = br + (255.0 - br) * bright
            g = bg + (248.0 - bg) * bright
            b = bb + (255.0 - bb) * bright
            out.append((clamp8(r), clamp8(g), clamp8(b)))
        return out
    return render


def make_sphere(points: list[Point3D]) -> Callable[[float], list[RGB]]:
    """3D expanding shockwave / firework shells radiating from random points inside the tree."""
    rng = random.Random(19)
    bursts: list[dict] = []

    def render(t: float) -> list[RGB]:
        # Spawn a new 3D burst every ~1.2s
        if not bursts or (t - bursts[-1]["t0"]) > 1.15:
            z0 = rng.uniform(0.15, 0.85)
            rmax = max(0.1, 0.85 * (1.0 - 0.85 * z0))
            ang = rng.uniform(0.0, math.tau)
            rr = rng.uniform(0.0, rmax)
            bursts.append(
                {
                    "t0": t,
                    "x": rr * math.cos(ang),
                    "y": rr * math.sin(ang),
                    "z": z0,
                    "hue": rng.random(),
                }
            )
            if len(bursts) > 4:
                bursts.pop(0)

        out: list[RGB] = []
        for x, y, z in points:
            tr = tg = tb = 0.0
            for b in bursts:
                age = t - b["t0"]
                if age < 0 or age > 2.2:
                    continue
                radius = age * 0.85
                fade = max(0.0, 1.0 - age / 2.2) ** 1.4
                dist = math.sqrt((x - b["x"]) ** 2 + (y - b["y"]) ** 2 + (z - b["z"]) ** 2)
                shell = math.exp(-((dist - radius) / 0.11) ** 2) * fade
                if shell > 0.01:
                    r, g, bl = colorsys.hsv_to_rgb((b["hue"] + dist * 0.25) % 1.0, 0.95, shell)
                    tr += r
                    tg += g
                    tb += bl
            out.append((clamp8(min(1.0, tr) * 255), clamp8(min(1.0, tg) * 255), clamp8(min(1.0, tb) * 255)))
        return out
    return render


def make_spin(points: list[Point3D]) -> Callable[[float], list[RGB]]:
    """Rotating vertical color wheel around the tree's vertical axis (great 3D calibration check!)."""
    def render(t: float) -> list[RGB]:
        out: list[RGB] = []
        for x, y, _z in points:
            theta = math.atan2(y, x) / math.tau
            hue = (theta - t * 0.35) % 1.0
            r, g, b = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
            out.append((clamp8(r * 255), clamp8(g * 255), clamp8(b * 255)))
        return out
    return render


def make_aurora3d(points: list[Point3D]) -> Callable[[float], list[RGB]]:
    """Volumetric 3D Northern Lights curtains drifting across the tree."""
    def render(t: float) -> list[RGB]:
        out: list[RGB] = []
        for x, y, z in points:
            w1 = math.sin(x * 3.0 + z * 4.5 - t * 1.4)
            w2 = math.cos(y * 3.2 - z * 3.0 + t * 0.9)
            curtain = 0.5 + 0.5 * math.sin((w1 + w2) * 1.8)
            hue = 0.35 + 0.25 * (0.5 + 0.5 * w1) + 0.14 * z
            val = 0.15 + 0.85 * (curtain ** 1.6)
            r, g, b = colorsys.hsv_to_rgb(hue % 1.0, 0.92, val)
            out.append((clamp8(r * 255), clamp8(g * 255), clamp8(b * 255)))
        return out
    return render


EFFECTS = {
    "rings": make_rings,
    "barber": make_barber,
    "plane": make_plane,
    "snow": make_snow,
    "sphere": make_sphere,
    "spin": make_spin,
    "aurora3d": make_aurora3d,
}


def main() -> int:
    p = argparse.ArgumentParser(description="3D volumetric animation engine & xLights exporter for Govee H6870")
    p.add_argument("--ip", default=None, help="Govee H6870 IP (defaults to GOVEE_H6870_IP or LAN discovery)")
    p.add_argument("--map", type=Path, default=DEFAULT_MAP_PATH, help="Path to 3D map JSON (falls back to cone spiral)")
    p.add_argument("--turns", type=float, default=11.0, help="Cone spiral turns if no camera map exists")
    p.add_argument("--top-down", action="store_true", help="Set if LED 0 starts at the top of the tree")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_run = sub.add_parser("run", help="Stream a 3D volumetric animation live to the H6870")
    s_run.add_argument("effect", choices=sorted(EFFECTS.keys()))
    s_run.add_argument("--fps", type=float, default=30.0)
    s_run.add_argument("--duration", type=float, default=12.0, help="Seconds (0 = infinite)")
    s_run.add_argument("--brightness", type=int, default=None)

    s_exp = sub.add_parser("export-xlights", help="Export 3D coordinates to an xLights .xmodel file")
    s_exp.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "exports" / "Govee_H6870_Tree_3D.xmodel",
    )

    args = p.parse_args()
    points = load_map(args.map, turns=args.turns, top_down=args.top_down)

    if args.cmd == "export-xlights":
        export_xlights_xmodel(points, args.out)
        return 0

    args.ip = resolve_device_ip(args.ip)

    render = EFFECTS[args.effect](points)
    interval = 1.0 / args.fps
    t0 = time.monotonic()
    frames = 0

    print(f"Streaming 3D effect '{args.effect}' to {args.ip} at {args.fps:.0f} FPS...")
    with GoveeLanClient(args.ip) as client:
        if args.brightness is not None:
            client.set_brightness(args.brightness)
            time.sleep(0.05)
        client.razer_arm(True)
        time.sleep(0.08)
        try:
            while True:
                elapsed = time.monotonic() - t0
                if args.duration > 0 and elapsed >= args.duration:
                    break
                leds_250 = render(elapsed)
                client.razer_colors(map_250_to_243(leds_250))
                frames += 1
                sleep_s = (t0 + frames * interval) - time.monotonic()
                if sleep_s > 0:
                    time.sleep(sleep_s)
        except KeyboardInterrupt:
            pass

    dt = max(1e-6, time.monotonic() - t0)
    print(f"Sent {frames} 3D frames in {dt:.2f}s ({frames / dt:.1f} FPS).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
