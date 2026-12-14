#!/usr/bin/env python3
"""Local DDP (UDP 4048) & Art-Net (UDP 6454) receiver bridge for Govee H6870 lights.

Makes one or more stock Govee H6870 strands appear as a standard addressable pixel
controller to xLights, LedFx, WLED Sync, TouchDesigner, QLC+, or custom scripts —
translating incoming 250-LED RGB frames to H6870 LAN `razer` packets (<2 ms latency).

Zero external dependencies (Python standard library only).
"""

from __future__ import annotations

import argparse
import json
import select
import signal
import socket
import struct
import sys
import time
from pathlib import Path
from dataclasses import dataclass, field

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from govee_h6870.outputs import H6870Output
from govee_h6870.protocol import LED_COUNT, RAZER_COUNT, GoveeLanClient, RGB, discover
from govee_h6870.rendering import Frame

DDP_PORT = 4048
ARTNET_PORT = 6454
ARTNET_HEADER = b"Art-Net\x00"
ARTNET_OP_DMX = 0x5000
ARTNET_OP_SYNC = 0x5200

DDP_FLAG_VER1 = 0x40
DDP_FLAG_TIMECODE = 0x10
DDP_FLAG_REPLY = 0x04
DDP_FLAG_QUERY = 0x02
DDP_FLAG_PUSH = 0x01
DDP_ID_CONFIG = 250
DDP_ID_STATUS = 251

LEDS_PER_STRAND = LED_COUNT


@dataclass
class StrandOutput:
    ip: str
    client: GoveeLanClient
    start_led: int
    led_count: int = LEDS_PER_STRAND
    reverse: bool = False
    _output: H6870Output = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._output = H6870Output(self.client, reverse=self.reverse)

    def write_frame(self, leds: Frame) -> None:
        if len(leds) == LED_COUNT:
            self._output.client = self.client
            self._output.reverse = self.reverse
            self._output.write_frame(leds)
        else:
            # Preserve the CLI's direct Razer mode for custom pixel counts.
            pixels = leds[::-1] if self.reverse else leds
            self.client.razer_colors(pixels[:RAZER_COUNT], gradient=False)


class H6870Bridge:
    def __init__(
        self,
        strands: list[StrandOutput],
        max_fps: float = 50.0,
        brightness: int | None = None,
        idle_rearm_s: float = 20.0,
        disarm_on_exit: bool = False,
        artnet_start_universe: int = 0,
        artnet_channels_per_universe: int = 510,
    ) -> None:
        self.strands = strands
        self.total_leds = sum(s.led_count for s in strands)
        self.framebuffer = bytearray(self.total_leds * 3)
        self.min_frame_interval = (1.0 / max_fps) if max_fps > 0 else 0.0
        self.brightness = brightness
        self.idle_rearm_s = idle_rearm_s
        self.disarm_on_exit = disarm_on_exit
        self.artnet_start_universe = artnet_start_universe
        self.artnet_channels_per_universe = artnet_channels_per_universe
        self.artnet_last_universe = artnet_start_universe + (
            (self.total_leds * 3 + artnet_channels_per_universe - 1)
            // artnet_channels_per_universe
            - 1
        )
        self._last_push = 0.0
        self._last_frame_rx = 0.0
        self._armed = False
        self._dirty = False

        # Stats
        self.packets_rx = 0
        self.frames_tx = 0
        self.frames_dropped_rate = 0
        self._last_stats_t = time.monotonic()

    def arm_all(self) -> None:
        for s in self.strands:
            if self.brightness is not None:
                s.client.set_brightness(self.brightness)
            s.client.razer_arm(True)
        self._armed = True

    def disarm_all(self) -> None:
        for s in self.strands:
            s.client.razer_arm(False)
        self._armed = False

    def push_frame(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and self.min_frame_interval > 0:
            if now - self._last_push < self.min_frame_interval:
                self.frames_dropped_rate += 1
                self._dirty = True
                return

        if not self._armed or (
            self._last_frame_rx > 0 and (now - self._last_frame_rx) > self.idle_rearm_s
        ):
            self.arm_all()

        fb = self.framebuffer
        for s in self.strands:
            base = s.start_led * 3
            end = base + s.led_count * 3
            chunk = fb[base:end]
            leds: list[RGB] = [
                (chunk[i], chunk[i + 1], chunk[i + 2]) for i in range(0, len(chunk), 3)
            ]
            s.write_frame(leds)

        self._last_push = now
        self._last_frame_rx = now
        self._dirty = False
        self.frames_tx += 1

    def handle_ddp(self, data: bytes, addr: tuple[str, int], sock: socket.socket) -> None:
        if len(data) < 10:
            return
        flags1, _flags2, _dtype, dest_id, offset, length = struct.unpack("!BBBBIH", data[:10])

        # Respond to DDP discovery / status / config queries (e.g. from xLights / WLED)
        if flags1 & DDP_FLAG_REPLY:
            return
        if flags1 & DDP_FLAG_QUERY:
            if dest_id == DDP_ID_STATUS:
                reply_obj = {
                    "status": {
                        "man": "GoveeBridge",
                        "mod": "H6870",
                        "ver": "1.0",
                        "push": True,
                        "num_leds": self.total_leds,
                    }
                }
            else:
                reply_obj = {
                    "config": {
                        "ip": self.strands[0].ip,
                        "num_leds": self.total_leds,
                        "ports": [{"port": 0, "ts": 0, "l": self.total_leds}],
                    }
                }
            body = json.dumps(reply_obj, separators=(",", ":")).encode("utf-8")
            hdr = struct.pack(
                "!BBBBIH",
                DDP_FLAG_VER1 | DDP_FLAG_REPLY | DDP_FLAG_PUSH,
                0,
                0,
                dest_id,
                0,
                len(body),
            )
            sock.sendto(hdr + body, addr)
            return

        # The bridge only supports queries for these JSON destinations.
        if dest_id in (DDP_ID_CONFIG, DDP_ID_STATUS):
            return

        hdr_len = 14 if (flags1 & DDP_FLAG_TIMECODE) else 10
        if len(data) < hdr_len:
            return

        payload = data[hdr_len : hdr_len + length] if length > 0 else data[hdr_len:]
        self.packets_rx += 1

        fb_len = len(self.framebuffer)
        if offset < fb_len and payload:
            copy_len = min(len(payload), fb_len - offset)
            self.framebuffer[offset : offset + copy_len] = payload[:copy_len]
            self._dirty = True

        if flags1 & DDP_FLAG_PUSH:
            self.push_frame()

    def handle_artnet(self, data: bytes) -> None:
        if len(data) < 18 or data[:8] != ARTNET_HEADER:
            return
        opcode = struct.unpack("<H", data[8:10])[0]
        if opcode == ARTNET_OP_SYNC:
            if self._dirty:
                self.push_frame()
            return
        if opcode != ARTNET_OP_DMX:
            return

        universe = struct.unpack("<H", data[14:16])[0]
        dmx_len = struct.unpack("!H", data[16:18])[0]
        if universe < self.artnet_start_universe:
            return
        rel_uni = universe - self.artnet_start_universe
        offset = rel_uni * self.artnet_channels_per_universe
        fb_len = len(self.framebuffer)
        if offset >= fb_len:
            return

        payload = data[18 : 18 + min(dmx_len, self.artnet_channels_per_universe)]
        copy_len = min(len(payload), fb_len - offset)
        self.framebuffer[offset : offset + copy_len] = payload[:copy_len]
        self.packets_rx += 1
        self._dirty = True

        if universe >= self.artnet_last_universe:
            self.push_frame()

    def maybe_flush_and_log(self, quiet: bool = False) -> None:
        now = time.monotonic()
        if self._dirty and (now - self._last_push >= self.min_frame_interval):
            self.push_frame()
        if not quiet and (now - self._last_stats_t >= 5.0):
            dt = now - self._last_stats_t
            if self.packets_rx > 0 or self.frames_tx > 0:
                print(
                    f"[stats] rx={self.packets_rx} pkts, tx={self.frames_tx} frames "
                    f"({self.frames_tx / dt:.1f} FPS), rate-limited={self.frames_dropped_rate}",
                    flush=True,
                )
            self.packets_rx = 0
            self.frames_tx = 0
            self.frames_dropped_rate = 0
            self._last_stats_t = now


def resolve_ips(ips: list[str] | None) -> list[str]:
    if ips:
        return ips
    devices = discover(timeout=2.5)
    h6870s = [d.ip for d in devices if d.sku == "H6870"]
    if h6870s:
        print(f"Auto-discovered H6870 strand(s): {', '.join(h6870s)}")
        return h6870s
    if devices:
        print(f"Auto-discovered {devices[0].sku} at {devices[0].ip}")
        return [devices[0].ip]
    raise SystemExit("No Govee LAN device found; pass --ip <DEVICE_IP>.")


def make_udp_socket(bind_host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except (AttributeError, OSError):
        pass
    sock.bind((bind_host, port))
    sock.setblocking(False)
    return sock


def main() -> int:
    p = argparse.ArgumentParser(
        description="DDP (UDP 4048) & Art-Net (UDP 6454) bridge for Govee H6870"
    )
    p.add_argument(
        "--ip",
        action="append",
        help="Target H6870 IP (repeat --ip for multi-strand 500+ LED canvas; auto-discovers if omitted)",
    )
    p.add_argument("--bind", default="0.0.0.0", help="Local interface to bind (default: 0.0.0.0)")
    p.add_argument("--ddp-port", type=int, default=DDP_PORT, help="DDP UDP port (default: 4048, 0 to disable)")
    p.add_argument("--artnet-port", type=int, default=ARTNET_PORT, help="Art-Net UDP port (default: 6454, 0 to disable)")
    p.add_argument("--artnet-universe", type=int, default=0, help="Starting Art-Net universe (default: 0)")
    p.add_argument("--max-fps", type=float, default=50.0, help="Max outgoing FPS to H6870 (default: 50)")
    p.add_argument("--brightness", type=int, default=None, help="Optional hardware brightness (1..100)")
    p.add_argument("--reverse", action="store_true", help="Reverse LED order along strand(s)")
    p.add_argument("--disarm-on-exit", action="store_true", help="Exit razer mode on Ctrl+C")
    p.add_argument("--quiet", action="store_true", help="Suppress periodic stats output")
    args = p.parse_args()

    ips = resolve_ips(args.ip)
    strands: list[StrandOutput] = []
    for idx, ip in enumerate(ips):
        strands.append(
            StrandOutput(
                ip=ip,
                client=GoveeLanClient(ip),
                start_led=idx * LEDS_PER_STRAND,
                led_count=LEDS_PER_STRAND,
                reverse=args.reverse,
            )
        )

    bridge = H6870Bridge(
        strands=strands,
        max_fps=args.max_fps,
        brightness=args.brightness,
        disarm_on_exit=args.disarm_on_exit,
        artnet_start_universe=args.artnet_universe,
    )

    sockets: dict[socket.socket, str] = {}
    if args.ddp_port > 0:
        sockets[make_udp_socket(args.bind, args.ddp_port)] = "ddp"
    if args.artnet_port > 0:
        sockets[make_udp_socket(args.bind, args.artnet_port)] = "artnet"
    if not sockets:
        raise SystemExit("Both DDP and Art-Net are disabled; enable at least one port.")

    running = True

    def handle_sig(_signum, _frame) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    bridge.arm_all()
    print(f"Govee H6870 Bridge ready ({bridge.total_leds} LEDs across {len(strands)} strand(s)):")
    for i, s in enumerate(strands):
        print(
            f"  Strand {i}: {s.ip}  LEDs {s.start_led}..{s.start_led + s.led_count - 1} "
            f"(mapped -> 243 razer pixels{', reversed' if s.reverse else ''})"
        )
    if args.ddp_port > 0:
        print(f"  Listening DDP:     udp://{args.bind}:{args.ddp_port}  ({bridge.total_leds} RGB LEDs / {bridge.total_leds * 3} channels)")
    if args.artnet_port > 0:
        print(
            f"  Listening Art-Net: udp://{args.bind}:{args.artnet_port}  "
            f"(universes {bridge.artnet_start_universe}..{bridge.artnet_last_universe}, 510 ch/universe)"
        )
    print(f"  Max output FPS:    {args.max_fps:.0f} FPS  (Ctrl+C to stop)", flush=True)

    sock_list = list(sockets.keys())
    try:
        while running:
            readable, _, _ = select.select(sock_list, [], [], 0.05)
            for sock in readable:
                kind = sockets[sock]
                while True:
                    try:
                        data, addr = sock.recvfrom(4096)
                    except BlockingIOError:
                        break
                    if kind == "ddp":
                        bridge.handle_ddp(data, addr, sock)
                    else:
                        bridge.handle_artnet(data)
            bridge.maybe_flush_and_log(quiet=args.quiet)
    finally:
        print("\nShutting down bridge...", flush=True)
        if bridge.disarm_on_exit:
            bridge.disarm_all()
        for sock in sock_list:
            sock.close()
        for s in strands:
            s.client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
