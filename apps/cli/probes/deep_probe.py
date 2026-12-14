#!/usr/bin/env python3
"""Deep technical probing suite for the Govee H6870 (Area 1: Per-LED & Streaming)."""

from __future__ import annotations

import argparse
import base64
import json
import math
from pathlib import Path
import sys
import time

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from govee_h6870.protocol import (
    GoveeLanClient,
    RGB,
    build_ble_frame,
    build_razer_arm,
    build_razer_frame,
    resolve_device_ip,
    xor_checksum,
)


def cmd_probe_ptreal(args: argparse.Namespace) -> int:
    """Programmatically test if H6870 executes `ptReal` BLE frames sent over LAN UDP 4003."""
    with GoveeLanClient(args.ip) as client:
        before = client.get_status(timeout=2.0)
        print("Before devStatus:", json.dumps(before))

        # Step 1: Set known baseline via standard LAN API
        client.set_power(True)
        client.set_brightness(100)
        client.set_color(10, 20, 30)
        time.sleep(0.4)
        base = client.get_status(timeout=2.0)
        print("Baseline devStatus:", json.dumps(base))

        # Step 2: Send ptReal brightness = 42% (0x2A -> 33 04 2A)
        # Note: some Govee models use 0..100 (0x01..0x64), some use 0..255 (0x01..0xFF)
        f_bri = build_ble_frame(bytes([0x33, 0x04, 42]))
        print(f"Sending ptReal brightness=42 (33 04 2a): {f_bri.hex(' ')}")
        client.send_pt_real([f_bri])
        time.sleep(0.5)
        after_bri = client.get_status(timeout=2.0)
        print("After ptReal brightness devStatus:", json.dumps(after_bri))

        # Step 3: Send ptReal solid color (33 05 02 00 C8 FF) -> RGB(0, 200, 255)
        f_col = build_ble_frame(bytes([0x33, 0x05, 0x02, 0x00, 0xC8, 0xFF]))
        print(f"Sending ptReal legacy color (33 05 02): {f_col.hex(' ')}")
        client.send_pt_real([f_col])
        time.sleep(0.5)
        after_col = client.get_status(timeout=2.0)
        print("After ptReal 33 05 02 devStatus:", json.dumps(after_col))

        # Step 4: Send ptReal RGBIC/RGBWIC whole-color (33 05 0D 00 C8 40) -> RGB(0, 200, 64)
        f_col_0d = build_ble_frame(bytes([0x33, 0x05, 0x0D, 0x00, 0xC8, 0x40]))
        print(f"Sending ptReal 33 05 0D color: {f_col_0d.hex(' ')}")
        client.send_pt_real([f_col_0d])
        time.sleep(0.5)
        after_col_0d = client.get_status(timeout=2.0)
        print("After ptReal 33 05 0D devStatus:", json.dumps(after_col_0d))

        # Restore brightness to 100
        client.set_brightness(100)
        time.sleep(0.3)
        final = client.get_status(timeout=2.0)
        print("Restored devStatus:", json.dumps(final))
    return 0


def cmd_test_gradient(args: argparse.Namespace) -> int:
    """Compare B0 mode=0 (discrete), mode=1 (gradient), and mode=2 using 10 wide zones."""
    count = args.count
    palette: list[RGB] = [(255, 0, 0), (0, 0, 255)]
    colors = [palette[i % 2] for i in range(count)]

    with GoveeLanClient(args.ip) as client:
        client.razer_arm(True)
        time.sleep(0.1)
        for mode in (0, 1, 2):
            length = 2 + 3 * count
            buf = bytearray([0xBB, (length >> 8) & 0xFF, length & 0xFF, 0xB0, mode, count])
            for r, g, b in colors:
                buf.extend((r, g, b))
            buf.append(xor_checksum(buf))
            print(f">>> MODE={mode} (count={count}) — holding {args.hold}s...")
            for _ in range(3):
                client.send_razer_raw(bytes(buf))
                time.sleep(0.1)
            time.sleep(args.hold)
    return 0


def cmd_test_brightness(args: argparse.Namespace) -> int:
    """Test whether LAN `brightness` scales razer output in hardware."""
    count = 243
    colors: list[RGB] = [(0, 180, 255) if i % 2 == 0 else (255, 60, 0) for i in range(count)]
    with GoveeLanClient(args.ip) as client:
        client.set_brightness(100)
        time.sleep(0.2)
        client.razer_arm(True)
        time.sleep(0.1)
        client.razer_colors(colors)
        print(">>> Brightness = 100% (holding 3s)...")
        time.sleep(3.0)

        print(">>> Sending LAN brightness = 15% while in razer mode (holding 3s)...")
        client.set_brightness(15)
        time.sleep(3.0)

        print(">>> Sending another razer frame at brightness = 15% (holding 3s)...")
        client.razer_colors(colors)
        time.sleep(3.0)

        print(">>> Restoring brightness = 100%...")
        client.set_brightness(100)
        time.sleep(0.2)
        client.razer_colors(colors)
    return 0


def cmd_test_white(args: argparse.Namespace) -> int:
    """Compare razer (255,255,255) vs native colorwc warm/cool white (dedicated W diode check)."""
    count = 243
    with GoveeLanClient(args.ip) as client:
        print(">>> [1/4] Native colorwc Warm White (2700K) — 3s")
        client.razer_arm(False)
        time.sleep(0.15)
        client.set_color(0, 0, 0, kelvin=2700)
        time.sleep(3.0)

        print(">>> [2/4] Native colorwc Cool White (6500K) — 3s")
        client.set_color(0, 0, 0, kelvin=6500)
        time.sleep(3.0)

        print(">>> [3/4] Razer RGB (255, 255, 255) — 3s")
        client.razer_arm(True)
        time.sleep(0.1)
        client.razer_colors([(255, 255, 255)] * count)
        time.sleep(3.0)

        print(">>> [4/4] Razer RGB (255, 160, 60) simulated warm white — 3s")
        client.razer_colors([(255, 160, 60)] * count)
        time.sleep(3.0)
    return 0


def cmd_test_fps(args: argparse.Namespace) -> int:
    """Stream a crisp bouncing comet at escalating FPS to find the smooth hardware ceiling."""
    count = args.count
    rates = [int(x) for x in args.rates.split(",")]
    stage_colors: list[tuple[str, RGB]] = [
        ("RED", (255, 40, 20)),
        ("GREEN", (20, 255, 40)),
        ("BLUE", (30, 120, 255)),
        ("WHITE", (255, 255, 255)),
        ("YELLOW", (255, 220, 0)),
    ]
    with GoveeLanClient(args.ip) as client:
        client.razer_arm(True)
        time.sleep(0.1)
        for stage_idx, fps in enumerate(rates):
            cname, base_rgb = stage_colors[stage_idx % len(stage_colors)]
            print(f">>> [{cname}] Streaming at {fps} FPS (count={count}) for {args.hold}s...")
            interval = 1.0 / fps
            t0 = time.monotonic()
            n = 0
            while True:
                elapsed = time.monotonic() - t0
                if elapsed >= args.hold:
                    break
                # Smooth 0..count..0 sweep at constant physical speed (120 pixels/sec)
                pos = (elapsed * 120.0) % (count * 2)
                if pos >= count:
                    pos = (count * 2 - 1) - pos
                head = int(pos)
                colors: list[RGB] = [(0, 0, 0)] * count
                for d in range(-10, 11):
                    idx = head + d
                    if 0 <= idx < count:
                        bright = max(0.0, 1.0 - abs(d) / 11.0) ** 2
                        colors[idx] = (
                            int(base_rgb[0] * bright),
                            int(base_rgb[1] * bright),
                            int(base_rgb[2] * bright),
                        )
                client.razer_colors(colors)
                n += 1
                sleep_s = (t0 + n * interval) - time.monotonic()
                if sleep_s > 0:
                    time.sleep(sleep_s)
            dt = time.monotonic() - t0
            print(f"    sent {n} frames in {dt:.2f}s ({n/dt:.1f} actual FPS)")
    return 0


def cmd_probe_razer_opcodes(args: argparse.Namespace) -> int:
    """Test whether razer accepts alternate B0/B2/B3 or shorter JSON keys or raw binary."""
    # Check 1: Does UDP 4003 accept raw binary BB packets (no JSON wrapper) -> would unlock 250+ LEDs!
    colors_250: list[RGB] = [(255, 0, 255) if i % 2 == 0 else (0, 255, 255) for i in range(250)]
    pkt_250 = build_razer_frame(colors_250, gradient=False)
    with GoveeLanClient(args.ip) as client:
        client.razer_arm(True)
        time.sleep(0.15)
        print(f"Sending raw binary BB frame (250 LEDs, {len(pkt_250)} bytes, NO JSON wrapper)...")
        for _ in range(3):
            client._sock.sendto(pkt_250, (client.ip, client.port))
            time.sleep(0.1)
    return 0


def cmd_probe_indices(args: argparse.Namespace) -> int:
    """Light indices 0=R, 2=G, 4=B, 6=Y, 8=W with OFF spacers so individual bulb counts are unmistakable."""
    count = args.count
    colors: list[RGB] = [(0, 0, 0)] * count
    probes = [
        (0, (255, 0, 0), "Red"),
        (2, (0, 255, 0), "Green"),
        (4, (0, 0, 255), "Blue"),
        (6, (255, 255, 0), "Yellow"),
        (8, (255, 255, 255), "White"),
    ]
    for idx, rgb, label in probes:
        colors[idx] = rgb
        print(f"  index {idx}: {label} {rgb}  (index {idx+1}: OFF)")
    with GoveeLanClient(args.ip) as client:
        client.razer_arm(True)
        time.sleep(0.1)
        for _ in range(3):
            client.razer_colors(colors)
            time.sleep(0.1)
    return 0


def cmd_probe_mapping(args: argparse.Namespace) -> int:
    """Light distinct color markers at the START (0..9) and END (count-10..count-1) of the strand."""
    count = args.count
    colors: list[RGB] = [(0, 0, 0)] * count
    # Start: 0..9 in vivid distinct sequence
    start_colors: list[RGB] = [
        (255, 0, 0),     # 0 Red
        (0, 255, 0),     # 1 Green
        (0, 0, 255),     # 2 Blue
        (255, 255, 0),   # 3 Yellow
        (0, 255, 255),   # 4 Cyan
        (255, 0, 255),   # 5 Magenta
        (255, 255, 255), # 6 White
        (255, 0, 0),     # 7 Red
        (0, 255, 0),     # 8 Green
        (0, 0, 255),     # 9 Blue
    ]
    for i, c in enumerate(start_colors):
        colors[i] = c
    # End: last 10 indices in bright alternating White/Red
    for k in range(10):
        idx = count - 10 + k
        colors[idx] = (255, 255, 255) if k % 2 == 0 else (255, 0, 0)

    print(f"Lighting start indices 0..9 (R,G,B,Y,C,M,W,R,G,B) and end indices {count-10}..{count-1} (W/R alt) out of count={count}...")
    with GoveeLanClient(args.ip) as client:
        client.razer_arm(True)
        time.sleep(0.1)
        for _ in range(3):
            client.razer_colors(colors)
            time.sleep(0.1)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Deep protocol probing for Govee H6870")
    p.add_argument("--ip", default=None, help="Govee H6870 IP (defaults to GOVEE_H6870_IP or LAN discovery)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_pt = sub.add_parser("ptreal", help="Programmatically test LAN ptReal + devStatus")
    s_pt.set_defaults(func=cmd_probe_ptreal)

    s_gr = sub.add_parser("gradient", help="Compare B0 mode=0, 1, 2 on 10 wide zones")
    s_gr.add_argument("--count", type=int, default=10)
    s_gr.add_argument("--hold", type=float, default=3.0)
    s_gr.set_defaults(func=cmd_test_gradient)

    s_br = sub.add_parser("brightness", help="Test if LAN brightness scales razer output")
    s_br.set_defaults(func=cmd_test_brightness)

    s_wh = sub.add_parser("white", help="Compare native kelvin white vs razer RGB white")
    s_wh.set_defaults(func=cmd_test_white)

    s_fps = sub.add_parser("fps", help="Test escalating FPS smoothness")
    s_fps.add_argument("--count", type=int, default=243)
    s_fps.add_argument("--rates", default="15,25,35,50")
    s_fps.add_argument("--hold", type=float, default=3.0)
    s_fps.set_defaults(func=cmd_test_fps)

    s_raw = sub.add_parser("raw-binary", help="Test if UDP 4003 accepts raw BB binary (no JSON)")
    s_raw.set_defaults(func=cmd_probe_razer_opcodes)

    s_map = sub.add_parser("mapping", help="Light start 0..9 and end indices to inspect 1:1 mapping")
    s_map.add_argument("--count", type=int, default=243)
    s_map.set_defaults(func=cmd_probe_mapping)

    s_idx = sub.add_parser("indices", help="Light 0=R, 2=G, 4=B, 6=Y, 8=W with OFF spacers")
    s_idx.add_argument("--count", type=int, default=243)
    s_idx.set_defaults(func=cmd_probe_indices)

    args = p.parse_args()
    args.ip = resolve_device_ip(args.ip)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
