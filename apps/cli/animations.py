#!/usr/bin/env python3
"""Local real-time per-LED animation engine for the Govee H6870 via LAN UDP `razer` mode.

Verified on H6870 (WiFi 1.03.08 / BLE 1.01.15):
  - Max single-frame UDP payload is 1024 bytes -> up to 243 RGB pixels (1023-byte JSON).
  - Real-time streaming over UDP 4003 with zero cloud dependency.
"""

from __future__ import annotations

import argparse
import colorsys
import math
from pathlib import Path
import random
import sys
import time
from typing import Callable

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from govee_h6870.protocol import RAZER_COUNT, GoveeLanClient, RGB, discover

DEFAULT_COUNT = RAZER_COUNT


def clamp8(v: float) -> int:
    return max(0, min(255, int(round(v))))


def scale_rgb(c: RGB, factor: float) -> RGB:
    return (clamp8(c[0] * factor), clamp8(c[1] * factor), clamp8(c[2] * factor))


def make_rainbow(count: int, speed: float = 0.25, cycles: float = 3.0) -> Callable[[float], list[RGB]]:
    def frame(t: float) -> list[RGB]:
        out: list[RGB] = []
        for i in range(count):
            h = (i / count * cycles - t * speed) % 1.0
            r, g, b = colorsys.hsv_to_rgb(h, 1.0, 1.0)
            out.append((clamp8(r * 255), clamp8(g * 255), clamp8(b * 255)))
        return out

    return frame


def make_twinkle(count: int, palette_name: str = "christmas") -> Callable[[float], list[RGB]]:
    palettes: dict[str, list[RGB]] = {
        "christmas": [
            (255, 20, 10),   # deep red
            (10, 220, 35),   # pine green
            (255, 160, 25),  # warm gold
            (255, 220, 130), # warm starlight
            (25, 120, 255),  # ice blue
        ],
        "warm": [
            (255, 150, 30),
            (255, 190, 60),
            (255, 110, 15),
            (255, 220, 120),
        ],
        "winter": [
            (140, 200, 255),
            (40, 120, 255),
            (220, 240, 255),
            (120, 60, 255),
        ],
    }
    palette = palettes.get(palette_name, palettes["christmas"])
    rng = random.Random(42)
    base_colors = [rng.choice(palette) for _ in range(count)]
    phases = [rng.uniform(0.0, math.tau) for _ in range(count)]
    freqs = [rng.uniform(0.6, 2.6) for _ in range(count)]
    sparkle_until = [0.0] * count

    def frame(t: float) -> list[RGB]:
        out: list[RGB] = []
        for i in range(count):
            # Gentle organic breathing + occasional bright white sparkle flash
            wave = 0.25 + 0.55 * (0.5 + 0.5 * math.sin(t * freqs[i] + phases[i]))
            if t < sparkle_until[i]:
                out.append((255, 245, 220))
            else:
                if rng.random() < 0.003:
                    sparkle_until[i] = t + rng.uniform(0.08, 0.22)
                out.append(scale_rgb(base_colors[i], wave))
        return out

    return frame


def make_comet(count: int, tail: int = 24, speed: float = 75.0) -> Callable[[float], list[RGB]]:
    def frame(t: float) -> list[RGB]:
        head = (t * speed) % (count * 2)
        if head >= count:
            head = (count * 2 - 1) - head
            direction = -1
        else:
            direction = 1
        out: list[RGB] = [(4, 6, 14)] * count
        head_i = int(head)
        for d in range(tail):
            idx = head_i - direction * d
            if 0 <= idx < count:
                decay = (1.0 - d / tail) ** 2.2
                # White-hot head fading into warm gold and deep red tail
                r = clamp8(255 * decay)
                g = clamp8(220 * (decay ** 1.6))
                b = clamp8(180 * (decay ** 3.2))
                out[idx] = (r, g, b)
        return out

    return frame


def make_candy_cane(count: int, stripe_width: int = 6, speed: float = 12.0) -> Callable[[float], list[RGB]]:
    def frame(t: float) -> list[RGB]:
        shift = t * speed
        out: list[RGB] = []
        period = stripe_width * 2
        for i in range(count):
            pos = (i + shift) % period
            if pos < stripe_width:
                out.append((255, 10, 10))
            else:
                out.append((255, 220, 180))
        return out

    return frame


def make_fire(count: int) -> Callable[[float], list[RGB]]:
    rng = random.Random()
    heat = [0.0] * count

    def frame(_t: float) -> list[RGB]:
        # Gentle cooling so flames climb high up the tree
        for i in range(count):
            cool = rng.uniform(0.002, 0.014) * (0.5 + i / count)
            heat[i] = max(0.0, heat[i] - cool)
        # Advect & diffuse upward by 2 pixels per frame for lively rising flames
        for i in range(count - 1, 2, -1):
            heat[i] = (heat[i - 1] + heat[i - 2] + heat[i - 3]) / 3.0
        heat[2] = (heat[1] + heat[0]) / 2.0
        heat[1] = heat[0]
        # Hot ember bed at the base + occasional rising sparks
        for i in range(min(18, count)):
            heat[i] = min(1.0, max(heat[i], rng.uniform(0.55, 1.0)))
        for _ in range(3):
            idx = rng.randint(0, min(60, count - 1))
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

    return frame


def make_step_index(count: int, hold: float = 0.6) -> Callable[[float], list[RGB]]:
    """Light one single index at a time (0, 1, 2, ...) to inspect exact physical LED mapping."""
    def frame(t: float) -> list[RGB]:
        idx = int(t / hold) % count
        out: list[RGB] = [(0, 0, 0)] * count
        out[idx] = (255, 255, 255)
        return out

    return frame


def resolve_ip(ip: str | None) -> str:
    if ip:
        return ip
    devices = discover(timeout=2.5)
    for d in devices:
        if d.sku == "H6870":
            print(f"Auto-discovered H6870 at {d.ip}")
            return d.ip
    if devices:
        print(f"Auto-discovered {devices[0].sku} at {devices[0].ip}")
        return devices[0].ip
    raise SystemExit("No Govee device discovered; pass --ip explicitly.")


def main() -> int:
    p = argparse.ArgumentParser(description="Real-time local per-LED animations for Govee H6870")
    p.add_argument(
        "effect",
        choices=["twinkle", "rainbow", "comet", "candy-cane", "fire", "step"],
        help="Animation effect to run",
    )
    p.add_argument("--ip", help="Device IP (auto-discovers H6870 if omitted)")
    p.add_argument("--count", type=int, default=DEFAULT_COUNT, help="Pixel count (max 243 on H6870)")
    p.add_argument("--fps", type=float, default=20.0, help="Frames per second (default: 20)")
    p.add_argument("--duration", type=float, default=12.0, help="Seconds to run (0 = infinite)")
    p.add_argument("--palette", choices=["christmas", "warm", "winter"], default="christmas")
    p.add_argument("--gradient", action="store_true", help="Enable firmware B0 gradient mode")
    p.add_argument("--disarm", action="store_true", help="Exit razer mode when done")
    args = p.parse_args()

    ip = resolve_ip(args.ip)
    builders = {
        "twinkle": lambda: make_twinkle(args.count, palette_name=args.palette),
        "rainbow": lambda: make_rainbow(args.count),
        "comet": lambda: make_comet(args.count),
        "candy-cane": lambda: make_candy_cane(args.count),
        "fire": lambda: make_fire(args.count),
        "step": lambda: make_step_index(args.count),
    }
    render = builders[args.effect]()

    interval = 1.0 / args.fps
    frames_sent = 0
    t0 = time.monotonic()

    print(
        f"Streaming '{args.effect}' to {ip} "
        f"(count={args.count}, fps={args.fps}, gradient={args.gradient}, "
        f"duration={'inf' if args.duration <= 0 else f'{args.duration}s'})..."
    )

    with GoveeLanClient(ip) as client:
        client.razer_arm(True)
        time.sleep(0.08)
        try:
            while True:
                now = time.monotonic()
                elapsed = now - t0
                if args.duration > 0 and elapsed >= args.duration:
                    break
                colors = render(elapsed)
                client.razer_colors(colors, gradient=args.gradient)
                frames_sent += 1
                next_t = t0 + frames_sent * interval
                sleep_s = next_t - time.monotonic()
                if sleep_s > 0:
                    time.sleep(sleep_s)
        except KeyboardInterrupt:
            pass
        finally:
            if args.disarm:
                client.razer_arm(False)

    actual_s = max(1e-6, time.monotonic() - t0)
    print(f"Sent {frames_sent} frames in {actual_s:.2f}s ({frames_sent / actual_s:.1f} FPS).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
