#!/usr/bin/env python3
"""Minimal standard DDP (UDP 4048) test sender — verifies ddp_bridge.py end-to-end."""

from __future__ import annotations

import argparse
import colorsys
import math
import socket
import struct
import sys
import time


def send_ddp_frame(
    sock: socket.socket,
    host: str,
    port: int,
    rgb_bytes: bytes,
    seq: int = 0,
    max_chunk: int = 1440,
) -> None:
    """Send an arbitrary-length RGB buffer using standard DDP v1 packets."""
    total = len(rgb_bytes)
    offset = 0
    while offset < total:
        chunk = rgb_bytes[offset : offset + max_chunk]
        is_last = (offset + len(chunk)) >= total
        flags1 = 0x41 if is_last else 0x40  # v1 + PUSH on last packet
        hdr = struct.pack("!BBBBIH", flags1, seq & 0x0F, 0x0B, 0x01, offset, len(chunk))
        sock.sendto(hdr + chunk, (host, port))
        offset += len(chunk)


def main() -> int:
    p = argparse.ArgumentParser(description="Send a live DDP test animation to ddp_bridge.py")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=4048)
    p.add_argument("--leds", type=int, default=250)
    p.add_argument("--fps", type=float, default=30.0)
    p.add_argument("--duration", type=float, default=8.0)
    p.add_argument("--effect", choices=["aurora", "rainbow", "chase"], default="aurora")
    args = p.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    interval = 1.0 / args.fps
    t0 = time.monotonic()
    frames = 0

    print(
        f"Sending DDP '{args.effect}' ({args.leds} LEDs @ {args.fps:.0f} FPS) "
        f"to udp://{args.host}:{args.port} for {args.duration}s..."
    )
    try:
        while True:
            elapsed = time.monotonic() - t0
            if args.duration > 0 and elapsed >= args.duration:
                break
            buf = bytearray(args.leds * 3)
            for i in range(args.leds):
                u = i / args.leds
                if args.effect == "aurora":
                    # Northern lights: flowing emerald, teal, violet waves with soft shimmer
                    w1 = 0.5 + 0.5 * math.sin(u * 10.0 - elapsed * 1.8)
                    w2 = 0.5 + 0.5 * math.sin(u * 17.0 + elapsed * 1.2)
                    hue = 0.36 + 0.28 * w1 + 0.14 * w2  # green -> cyan -> violet
                    val = 0.25 + 0.75 * (w1 * 0.6 + w2 * 0.4)
                    r, g, b = colorsys.hsv_to_rgb(hue % 1.0, 0.92, val)
                elif args.effect == "rainbow":
                    r, g, b = colorsys.hsv_to_rgb((u * 2.5 - elapsed * 0.4) % 1.0, 1.0, 1.0)
                else:
                    head = int((elapsed * 90.0) % args.leds)
                    dist = min(abs(i - head), args.leds - abs(i - head))
                    v = max(0.0, 1.0 - dist / 14.0) ** 2
                    r, g, b = (v, v * 0.75, v * 0.25)
                buf[3 * i] = int(r * 255)
                buf[3 * i + 1] = int(g * 255)
                buf[3 * i + 2] = int(b * 255)

            send_ddp_frame(sock, args.host, args.port, bytes(buf), seq=(frames % 15) + 1)
            frames += 1
            sleep_s = (t0 + frames * interval) - time.monotonic()
            if sleep_s > 0:
                time.sleep(sleep_s)
    finally:
        sock.close()

    dt = max(1e-6, time.monotonic() - t0)
    print(f"Sent {frames} DDP frames in {dt:.2f}s ({frames / dt:.1f} FPS).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
