#!/usr/bin/env python3
"""Discovery and capability probing CLI for the Govee H6870 over local LAN UDP."""

from __future__ import annotations

import argparse
import colorsys
import json
from pathlib import Path
import sys
import time

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from govee_h6870.protocol import (
    GoveeLanClient,
    build_ble_frame,
    build_razer_arm,
    build_razer_frame,
    discover,
)


def cmd_discover(args: argparse.Namespace) -> int:
    print(f"Scanning LAN for Govee devices (timeout={args.timeout}s)...")
    devices = discover(timeout=args.timeout)
    if not devices:
        print("No Govee LAN devices responded on UDP 4001/4002.")
        print("Tip: Make sure 'LAN Control' is toggled ON in Govee Home app -> Device Settings.")
        return 1
    for d in devices:
        print(
            f"  SKU={d.sku}  IP={d.ip}  ID={d.device_id}\n"
            f"    WiFi HW/SW: {d.wifi_version_hard} / {d.wifi_version_soft}\n"
            f"    BLE  HW/SW: {d.ble_version_hard} / {d.ble_version_soft}"
        )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    with GoveeLanClient(args.ip) as client:
        status = client.get_status(timeout=args.timeout)
        if status is None:
            print(f"No devStatus response from {args.ip}")
            return 1
        print(json.dumps(status, indent=2))
    return 0


def cmd_color(args: argparse.Namespace) -> int:
    with GoveeLanClient(args.ip) as client:
        client.set_power(True)
        client.set_color(args.r, args.g, args.b, kelvin=args.kelvin)
        print(f"Sent colorwc RGB=({args.r},{args.g},{args.b}) kelvin={args.kelvin} to {args.ip}")
    return 0


def cmd_test_razer(args: argparse.Namespace) -> int:
    """Test whether the H6870 accepts Razer/DreamView UDP 4003 streaming."""
    count = args.count
    with GoveeLanClient(args.ip) as client:
        print(f"Arming razer mode on {args.ip}: {build_razer_arm(True).hex(' ')}")
        client.razer_arm(True)
        time.sleep(0.15)

        if args.pattern == "chase":
            print(
                f"Running single-pixel chase across count={count} "
                f"(gradient={args.gradient}, fps={args.fps}) for {args.duration}s..."
            )
            t0 = time.monotonic()
            step = 0
            interval = 1.0 / args.fps
            while time.monotonic() - t0 < args.duration:
                colors = [(0, 0, 0)] * count
                colors[step % count] = (255, 40, 0)
                if count > 1:
                    colors[(step - 1) % count] = (40, 0, 120)
                client.razer_colors(colors, gradient=args.gradient)
                step += 1
                time.sleep(interval)
        elif args.pattern == "rainbow":
            print(
                f"Running animated rainbow across count={count} "
                f"(gradient={args.gradient}, fps={args.fps}) for {args.duration}s..."
            )
            t0 = time.monotonic()
            interval = 1.0 / args.fps
            while time.monotonic() - t0 < args.duration:
                phase = (time.monotonic() - t0) * 0.4
                colors = []
                for i in range(count):
                    r, g, b = colorsys.hsv_to_rgb((phase + i / count) % 1.0, 1.0, 1.0)
                    colors.append((int(r * 255), int(g * 255), int(b * 255)))
                client.razer_colors(colors, gradient=args.gradient)
                time.sleep(interval)
        elif args.pattern == "split":
            print(f"Sending distinct R/G/B/W/Y/C/M blocks across count={count}...")
            palette = [
                (255, 0, 0),
                (0, 255, 0),
                (0, 0, 255),
                (255, 255, 0),
                (0, 255, 255),
                (255, 0, 255),
                (255, 255, 255),
            ]
            colors = [palette[i % len(palette)] for i in range(count)]
            pkt = build_razer_frame(colors, gradient=args.gradient)
            print(f"Frame length: {len(pkt)} bytes (count={count})")
            t0 = time.monotonic()
            while time.monotonic() - t0 < args.duration:
                client.send_razer_raw(pkt)
                time.sleep(0.25)

        if args.disarm:
            print("Disarming razer mode...")
            client.razer_arm(False)
    return 0


def cmd_alt(args: argparse.Namespace) -> int:
    """Alternate two vivid colors every N indices across `count` LEDs."""
    count = args.count
    step = max(1, args.step)
    c1 = (255, 0, 0)
    c2 = (0, 255, 0)
    colors = [c1 if ((i // step) % 2 == 0) else c2 for i in range(count)]
    pkt = build_razer_frame(colors, gradient=args.gradient)
    print(
        f"Sending alternating Red/Green (count={count}, step={step}, "
        f"gradient={args.gradient}, bytes={len(pkt)})..."
    )
    with GoveeLanClient(args.ip) as client:
        client.razer_arm(True)
        time.sleep(0.1)
        for _ in range(3):
            client.send_razer_raw(pkt)
            time.sleep(0.1)
    return 0


def cmd_beacon(args: argparse.Namespace) -> int:
    """Light only a handful of individual indices out of `count` to verify 1-to-1 LED addressing."""
    count = args.count
    colors = [(0, 0, 0)] * count
    marks = [
        (0, (255, 0, 0), "Red"),
        (1, (0, 255, 0), "Green"),
        (2, (0, 0, 255), "Blue"),
        (count // 5, (255, 255, 255), "White"),
        (count // 2, (255, 255, 0), "Yellow"),
        (count - 1, (255, 0, 255), "Magenta"),
    ]
    for idx, rgb, label in marks:
        if 0 <= idx < count:
            colors[idx] = rgb
            print(f"  index {idx:3d}: {label} {rgb}")

    pkt = build_razer_frame(colors, gradient=args.gradient)
    print(f"Sending razer beacon frame (count={count}, gradient={args.gradient}, bytes={len(pkt)})...")
    with GoveeLanClient(args.ip) as client:
        client.razer_arm(True)
        time.sleep(0.1)
        for _ in range(3):
            client.send_razer_raw(pkt)
            time.sleep(0.1)
    return 0


def cmd_test_ptreal(args: argparse.Namespace) -> int:
    """Test whether the H6870 accepts ptReal (base64 BLE frames) over LAN UDP 4003."""
    # Try simple BLE color commands:
    # 1) Legacy single-color RGB: 33 05 02 R G B
    # 2) RGBIC segment color:     33 05 15 01 R G B 00 00 00 00 00 <mask_lo> <mask_hi>
    with GoveeLanClient(args.ip) as client:
        if args.mode == "solid":
            frame = build_ble_frame(bytes([0x33, 0x05, 0x02, args.r, args.g, args.b]))
            print(f"Sending ptReal solid color (33 05 02): {frame.hex(' ')}")
            client.send_pt_real([frame])
        elif args.mode == "rgbic":
            # Segment color command used on many RGBIC models:
            # 33 05 15 01 R G B 00 00 00 00 00 <bitmask_bytes>
            # Set segments 0..4 red, 5..9 green, 10..14 blue
            f_red = build_ble_frame(bytes([0x33, 0x05, 0x15, 0x01, 255, 0, 0, 0, 0, 0, 0, 0, 0x1F, 0x00]))
            f_grn = build_ble_frame(bytes([0x33, 0x05, 0x15, 0x01, 0, 255, 0, 0, 0, 0, 0, 0, 0xE0, 0x03]))
            f_blu = build_ble_frame(bytes([0x33, 0x05, 0x15, 0x01, 0, 0, 255, 0, 0, 0, 0, 0, 0x00, 0x7C]))
            print("Sending ptReal RGBIC segment frames (33 05 15 01):")
            for f in (f_red, f_grn, f_blu):
                print(" ", f.hex(" "))
            client.send_pt_real([f_red, f_grn, f_blu])
        elif args.mode == "raw":
            raw_bytes = bytes.fromhex(args.hex)
            frame = raw_bytes if len(raw_bytes) == 20 else build_ble_frame(raw_bytes)
            print(f"Sending ptReal raw frame: {frame.hex(' ')}")
            client.send_pt_real([frame])
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Govee H6870 LAN probe tool")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_disc = sub.add_parser("discover", help="Scan LAN for Govee devices")
    s_disc.add_argument("--timeout", type=float, default=3.0)
    s_disc.set_defaults(func=cmd_discover)

    s_stat = sub.add_parser("status", help="Query devStatus from device IP")
    s_stat.add_argument("--ip", required=True)
    s_stat.add_argument("--timeout", type=float, default=2.0)
    s_stat.set_defaults(func=cmd_status)

    s_col = sub.add_parser("color", help="Set uniform color via standard LAN colorwc")
    s_col.add_argument("--ip", required=True)
    s_col.add_argument("r", type=int)
    s_col.add_argument("g", type=int)
    s_col.add_argument("b", type=int)
    s_col.add_argument("--kelvin", type=int, default=0)
    s_col.set_defaults(func=cmd_color)

    s_rz = sub.add_parser("test-razer", help="Probe Razer/DreamView streaming over UDP 4003")
    s_rz.add_argument("--ip", required=True)
    s_rz.add_argument("--count", type=int, default=15, help="Number of RGB entries per frame")
    s_rz.add_argument("--pattern", choices=["chase", "rainbow", "split"], default="rainbow")
    s_rz.add_argument("--gradient", action="store_true", help="Set B0 mode=1 (gradient)")
    s_rz.add_argument("--fps", type=float, default=15.0)
    s_rz.add_argument("--duration", type=float, default=5.0)
    s_rz.add_argument("--disarm", action="store_true")
    s_rz.set_defaults(func=cmd_test_razer)

    s_bc = sub.add_parser("beacon", help="Light sparse single indices out of count to test 1:1 LED mapping")
    s_bc.add_argument("--ip", required=True)
    s_bc.add_argument("--count", type=int, default=250)
    s_bc.add_argument("--gradient", action="store_true")
    s_bc.set_defaults(func=cmd_beacon)

    s_alt = sub.add_parser("alt", help="Alternate Red/Green every `step` indices across `count` LEDs")
    s_alt.add_argument("--ip", required=True)
    s_alt.add_argument("--count", type=int, default=250)
    s_alt.add_argument("--step", type=int, default=1)
    s_alt.add_argument("--gradient", action="store_true")
    s_alt.set_defaults(func=cmd_alt)

    s_pt = sub.add_parser("test-ptreal", help="Probe ptReal (raw BLE frames) over UDP 4003")
    s_pt.add_argument("--ip", required=True)
    s_pt.add_argument("--mode", choices=["solid", "rgbic", "raw"], default="rgbic")
    s_pt.add_argument("--r", type=int, default=0)
    s_pt.add_argument("--g", type=int, default=255)
    s_pt.add_argument("--b", type=int, default=128)
    s_pt.add_argument("--hex", default="", help="Hex bytes for --mode raw")
    s_pt.set_defaults(func=cmd_test_ptreal)

    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
