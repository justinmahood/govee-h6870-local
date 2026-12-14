#!/usr/bin/env python3
"""Local built-in scene, RGBWIC color/white, and music-mode controller for Govee H6870.

Uses the cached static H6870 scene catalog (`scenes_h6870_raw.json`, 161 scenes)
and sends raw Govee `0x33` / `0xA3` frames directly over local LAN UDP 4003 via `ptReal`
with zero cloud communication.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time
from typing import Any

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from govee_h6870.protocol import (
    GoveeLanClient,
    SceneCatalog,
    build_ble_frame,
    build_scene_frames,
    resolve_device_ip,
)


def find_scene(scenes: list[dict[str, Any]], query: str) -> dict[str, Any]:
    q = query.strip()
    if q.isdigit():
        num = int(q)
        for s in scenes:
            if s["code"] == num:
                return s
    ql = q.lower()
    exact = [s for s in scenes if s["name"].lower() == ql]
    if exact:
        return exact[0]
    partial = [s for s in scenes if ql in s["name"].lower() or ql in f"{s['category']} {s['name']}".lower()]
    if partial:
        return partial[0]
    raise SystemExit(f"No scene matching {query!r}. Use `scenes.py list` to browse all {len(scenes)} scenes.")


def cmd_list(args: argparse.Namespace) -> int:
    scenes = SceneCatalog().scenes
    if args.category:
        scenes = [s for s in scenes if args.category.lower() in s["category"].lower()]
    if args.search:
        scenes = [s for s in scenes if args.search.lower() in s["name"].lower()]
    if args.type is not None:
        scenes = [s for s in scenes if s["type"] == args.type]

    print(f"Showing {len(scenes)} H6870 scenes:")
    for s in scenes:
        spd = "spd" if s["sup_speed"] else "   "
        print(
            f"  [{s['category']:10s}] {s['name']:24s}  "
            f"code={s['code']:5d}  type={s['type']}  v{s['cmd_version']}  {spd}"
        )
    return 0


def _parse_hex_colors(spec: str | None) -> list[tuple[int, int, int]] | None:
    if not spec:
        return None
    out: list[tuple[int, int, int]] = []
    for part in spec.split(","):
        h = part.strip().lstrip("#")
        if len(h) != 6:
            raise SystemExit(f"Invalid hex color {part!r}; expected RRGGBB (e.g. FF0000,00FF00)")
        out.append((int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)))
    return out


def cmd_play(args: argparse.Namespace) -> int:
    scenes = SceneCatalog().scenes
    scene = find_scene(scenes, args.scene)
    colors = _parse_hex_colors(args.colors)
    frames = build_scene_frames(
        scene,
        type5_mode=args.type5_mode,
        type2_header=args.type2_header,
        speed=args.speed,
        colors=colors,
    )
    print(
        f"Playing [{scene['category']}] {scene['name']!r} "
        f"(code={scene['code']}, type={scene['type']}, cmdVer={scene['cmd_version']}, "
        f"{len(frames)} frames) on {args.ip}:"
    )
    for f in frames:
        print(f"  {f.hex(' ')}")

    with GoveeLanClient(args.ip) as client:
        # Ensure we are out of razer mode and powered on
        if not args.no_disarm:
            client.razer_arm(False)
            time.sleep(0.08)
        client.set_power(True)
        time.sleep(0.05)
        if args.split:
            for f in frames:
                client.send_pt_real([f])
                time.sleep(0.04)
        else:
            client.send_pt_real(frames)
    return 0


def cmd_white(args: argparse.Namespace) -> int:
    """Set native RGBWIC white temperature (2000K-9000K) and optional brightness."""
    with GoveeLanClient(args.ip) as client:
        client.razer_arm(False)
        time.sleep(0.08)
        client.set_power(True)
        if args.brightness is not None:
            client.set_brightness(args.brightness)
            time.sleep(0.05)
        client.set_color(0, 0, 0, kelvin=args.kelvin)
        print(f"Set native RGBWIC white temperature to {args.kelvin}K on {args.ip}")
    return 0


def cmd_music(args: argparse.Namespace) -> int:
    """Probe built-in Govee music mode via ptReal (33 05 13 <mode> <sensitivity> ...)."""
    # Common Govee music mode opcodes:
    #   legacy: 33 05 01 <mode> <sensitivity>
    #   newer:  33 05 13 <mode> <sensitivity>
    op = 0x13 if args.opcode == "13" else 0x01
    frame = build_ble_frame(bytes([0x33, 0x05, op, args.mode, args.sensitivity]))
    print(f"Sending music mode (33 05 {op:02x} mode={args.mode} sens={args.sensitivity}): {frame.hex(' ')}")
    with GoveeLanClient(args.ip) as client:
        client.razer_arm(False)
        time.sleep(0.08)
        client.set_power(True)
        time.sleep(0.05)
        client.send_pt_real([frame])
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Local H6870 scene, RGBWIC white, and music-mode CLI")
    p.add_argument("--ip", default=None, help="Govee H6870 IP (defaults to GOVEE_H6870_IP or LAN discovery)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_list = sub.add_parser("list", help="List all 161 cached H6870 scenes")
    s_list.add_argument("--category", help="Filter by category (Natural, Festival, Funny, ...)")
    s_list.add_argument("--search", help="Substring search on scene name")
    s_list.add_argument("--type", type=int, help="Filter by sceneType (0, 2, or 5)")
    s_list.set_defaults(func=cmd_list)

    s_play = sub.add_parser("play", help="Play any H6870 scene locally over LAN ptReal")
    s_play.add_argument("scene", help="Scene name (substring) or numeric sceneCode")
    s_play.add_argument(
        "--type5-mode",
        choices=["strip-58", "keep-raw", "keep-58", "strip-04"],
        default="strip-58",
        help="Framing variant for sceneType=5 (0x49) payloads",
    )
    s_play.add_argument("--type2-header", type=int, default=None, help="Override header byte for sceneType=2")
    s_play.add_argument("--speed", type=int, default=None, help="Override animation speed (0..100, type=5)")
    s_play.add_argument("--colors", default=None, help="Override RGB palette hex list, e.g. 0060FF,FF00C0,FFFFFF (type=5)")
    s_play.add_argument("--split", action="store_true", help="Send each 20-byte frame in its own ptReal UDP packet")
    s_play.add_argument("--no-disarm", action="store_true", help="Skip razer disarm packet")
    s_play.set_defaults(func=cmd_play)

    s_wh = sub.add_parser("white", help="Set native RGBWIC white color temperature (Kelvin)")
    s_wh.add_argument("kelvin", type=int, help="Color temperature in Kelvin (e.g. 2700, 4000, 6500)")
    s_wh.add_argument("--brightness", type=int, default=None)
    s_wh.set_defaults(func=cmd_white)

    s_mu = sub.add_parser("music", help="Trigger built-in controller microphone music mode")
    s_mu.add_argument("--mode", type=int, default=0, help="Music mode index (0..N)")
    s_mu.add_argument("--sensitivity", type=int, default=75, help="Mic sensitivity (0..100)")
    s_mu.add_argument("--opcode", choices=["13", "01"], default="13")
    s_mu.set_defaults(func=cmd_music)

    args = p.parse_args()
    if args.cmd != "list":
        args.ip = resolve_device_ip(args.ip)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
