#!/usr/bin/env python3
"""Local built-in scene, RGBWIC color/white, and music-mode controller for Govee H6870.

Uses the cached static H6870 scene catalog (`scenes_h6870_raw.json`, 161 scenes)
and sends raw Govee `0x33` / `0xA3` frames directly over local LAN UDP 4003 via `ptReal`
with zero cloud communication.
"""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from govee_h6870.protocol.lan import GoveeLanClient, build_ble_frame, discover, resolve_device_ip
from govee_h6870.scenes.catalog import CATALOG_PATH

FIRST_CAPACITY = 15
NEXT_CAPACITY = 17
SCENE_HEADERS = {1: 0x01, 2: 0x02, 3: 0x07, 4: 0x04, 5: 0x58, 6: 0x0A}
DIY_HEADERS = {0x00: [0x04], 0x41: [0x58, 0x5A]}


def load_scenes(path: Path = CATALOG_PATH) -> list[dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    scenes: list[dict[str, Any]] = []
    for cat in raw.get("data", {}).get("categories", []):
        cat_name = cat.get("categoryName", "")
        for sc in cat.get("scenes", []):
            eff = (sc.get("lightEffects") or [{}])[0]
            code = eff.get("sceneCode")
            if code is None:
                code = sc.get("sceneCode")
            if code is None:
                continue
            speed_cfg = {}
            si = eff.get("speedInfo") or {}
            if si.get("config"):
                try:
                    speed_cfg = json.loads(si["config"])
                except json.JSONDecodeError:
                    pass
            scenes.append(
                {
                    "category": cat_name,
                    "name": sc.get("sceneName", str(code)),
                    "scene_id": sc.get("sceneId"),
                    "code": int(code),
                    "type": int(eff.get("sceneType") or 0),
                    "cmd_version": int(eff.get("cmdVersion") or 0),
                    "param": eff.get("scenceParam") or "",
                    "diy_code": eff.get("diyEffectCode") or [],
                    "sup_speed": bool(si.get("supSpeed")),
                    "speed_cfg": speed_cfg,
                }
            )
    return scenes


def build_a3_scene_frames(header: list[int], payload: bytes) -> list[bytes]:
    """Pack a scene parameter payload into Govee's 20-byte `A3` multi-frame format."""
    capacity = FIRST_CAPACITY - len(header)
    first = [0xA3, 0x00, 0x01, 0x00, *header, *payload[:capacity]]
    rest = payload[capacity:]
    chunks = [rest[i : i + NEXT_CAPACITY] for i in range(0, len(rest), NEXT_CAPACITY)]
    frames = [first]
    frames.extend([0xA3, idx, *chunk] for idx, chunk in enumerate(chunks[:-1], start=1))
    frames.append([0xA3, 0xFF, *(chunks[-1] if chunks else b"")])
    first[3] = len(frames)
    return [build_ble_frame(bytes(f)) for f in frames]


def _mutate_type5_payload(
    payload: bytes,
    speed: int | None = None,
    colors: list[tuple[int, int, int]] | None = None,
) -> bytes:
    """Optionally override speed and/or RGB palette in a simple 0x49 type=5 scene payload.

    Standard single-layer 0x49 layout (e.g. Christmas Stripe B, Rainbow B):
      [0] 0x49
      [1..2] u16_le remaining length
      [3] layer_count (or effect_id)
      ...
      trailing: <color_count> (R G B)*color_count
    """
    buf = bytearray(payload)
    if speed is not None and len(buf) > 6:
        buf[6] = max(0, min(100, int(speed)))
    if colors:
        # Locate trailing `<N> (R G B)*N` palette at end of payload
        for n in range(1, 16):
            tail_len = 1 + 3 * n
            if len(buf) > tail_len + 4 and buf[-tail_len] == n:
                new_tail = bytearray([len(colors)])
                for r, g, b in colors:
                    new_tail.extend((r & 0xFF, g & 0xFF, b & 0xFF))
                buf = buf[:-tail_len] + new_tail
                # Update u16_le payload length (bytes after byte 2)
                new_len = len(buf) - 3
                buf[1] = new_len & 0xFF
                buf[2] = (new_len >> 8) & 0xFF
                break
    return bytes(buf)


def build_scene_packets(
    scene: dict[str, Any],
    type5_mode: str = "strip-58",
    type2_header: int | None = None,
    speed: int | None = None,
    colors: list[tuple[int, int, int]] | None = None,
) -> list[bytes]:
    """Construct the `ptReal` 20-byte frames for any H6870 scene (type 0, 2, or 5)."""
    code = scene["code"]
    scene_type = scene["type"]
    param_b64 = scene.get("param") or ""
    payload = base64.b64decode(param_b64) if param_b64 else b""

    frames: list[bytes] = []
    if payload:
        if scene_type == 5:
            if speed is not None or colors:
                payload = _mutate_type5_payload(payload, speed=speed, colors=colors)
            if type5_mode == "strip-58":
                prefix = DIY_HEADERS.get(payload[0], [0x58])
                frames = build_a3_scene_frames(prefix, payload[1:])
            elif type5_mode == "keep-raw":
                frames = build_a3_scene_frames([], payload)
            elif type5_mode == "keep-58":
                frames = build_a3_scene_frames([0x58], payload)
            elif type5_mode == "strip-04":
                frames = build_a3_scene_frames([0x04], payload[1:])
            else:
                raise ValueError(f"Unknown type5_mode: {type5_mode}")
        elif scene_type == 2:
            hdr = type2_header if type2_header is not None else 0x02
            frames = build_a3_scene_frames([hdr], payload)
        else:
            hdr = SCENE_HEADERS.get(scene_type)
            if hdr is not None:
                frames = build_a3_scene_frames([hdr], payload)

    # Activation frame: 33 05 04 <code_lo> <code_hi>
    frames.append(build_ble_frame(bytes([0x33, 0x05, 0x04, code & 0xFF, (code >> 8) & 0xFF])))
    return frames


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
    scenes = load_scenes()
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
    scenes = load_scenes()
    scene = find_scene(scenes, args.scene)
    colors = _parse_hex_colors(args.colors)
    frames = build_scene_packets(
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
