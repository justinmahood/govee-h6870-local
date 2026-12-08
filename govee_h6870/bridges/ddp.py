"""Integrated DDP (UDP 4048) & Art-Net (UDP 6454) listener for the H6870 Add-on engine."""

from __future__ import annotations

import json
import logging
import select
import socket
import struct
import threading
import time

from typing import TYPE_CHECKING

from ..effects.spatial import LED_COUNT
from ..protocol.lan import RGB

if TYPE_CHECKING:
    from ..engine.device_manager import DeviceManager

_LOGGER = logging.getLogger(__name__)

DDP_FLAG_VER1 = 0x40
DDP_FLAG_TIMECODE = 0x10
DDP_FLAG_REPLY = 0x04
DDP_FLAG_QUERY = 0x02
DDP_FLAG_PUSH = 0x01

ARTNET_HEADER = b"Art-Net\x00"
ARTNET_OP_DMX = 0x5000
ARTNET_OP_SYNC = 0x5200


def _make_udp_socket(port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except (AttributeError, OSError):
        pass
    s.bind(("0.0.0.0", port))
    s.setblocking(False)
    return s


class DdpArtnetReceiver:
    """Runs DDP & Art-Net reception on a background thread and forwards frames to DeviceManager."""

    def __init__(self, manager: DeviceManager, ddp_port: int = 4048, artnet_port: int = 6454) -> None:
        self.manager = manager
        self.ddp_port = ddp_port
        self.artnet_port = artnet_port
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._fb = bytearray(LED_COUNT * 3)
        self._dirty = False

    def _ensure_fb_size(self) -> int:
        total_leds = max(1, len(self.manager.ordered_devices())) * LED_COUNT
        needed = total_leds * 3
        if len(self._fb) != needed:
            self._fb = bytearray(needed)
        return total_leds

    def _flush_to_devices(self) -> None:
        devs = self.manager.ordered_devices()
        fb = self._fb
        for idx, dev in enumerate(devs):
            base = idx * LED_COUNT * 3
            chunk = fb[base : base + LED_COUNT * 3]
            if len(chunk) < LED_COUNT * 3:
                continue
            leds: list[RGB] = [(chunk[i], chunk[i + 1], chunk[i + 2]) for i in range(0, len(chunk), 3)]
            dev.push_external_ddp_frame(leds)
        self._dirty = False

    def _handle_ddp(self, data: bytes, addr: tuple[str, int], sock: socket.socket) -> None:
        if len(data) < 10:
            return
        total_leds = self._ensure_fb_size()
        flags1, _f2, _dt, dest_id, offset, length = struct.unpack("!BBBBIH", data[:10])
        if flags1 & DDP_FLAG_QUERY:
            reply_obj = (
                {"status": {"man": "GoveeH6870Addon", "mod": "H6870", "ver": "0.1.0", "push": True, "num_leds": total_leds}}
                if dest_id == 250
                else {"config": {"num_leds": total_leds, "ports": [{"port": 0, "ts": 0, "l": total_leds}]}}
            )
            body = json.dumps(reply_obj, separators=(",", ":")).encode("utf-8")
            hdr = struct.pack("!BBBBIH", DDP_FLAG_VER1 | DDP_FLAG_REPLY | DDP_FLAG_PUSH, 0, 0, dest_id, 0, len(body))
            sock.sendto(hdr + body, addr)
            return

        hdr_len = 14 if (flags1 & DDP_FLAG_TIMECODE) else 10
        if len(data) < hdr_len:
            return
        payload = data[hdr_len : hdr_len + length] if length > 0 else data[hdr_len:]
        if offset < len(self._fb) and payload:
            n = min(len(payload), len(self._fb) - offset)
            self._fb[offset : offset + n] = payload[:n]
            self._dirty = True
        if flags1 & DDP_FLAG_PUSH:
            self._flush_to_devices()

    def _handle_artnet(self, data: bytes) -> None:
        if len(data) < 18 or data[:8] != ARTNET_HEADER:
            return
        total_leds = self._ensure_fb_size()
        opcode = struct.unpack("<H", data[8:10])[0]
        if opcode == ARTNET_OP_SYNC:
            if self._dirty:
                self._flush_to_devices()
            return
        if opcode != ARTNET_OP_DMX:
            return
        universe = struct.unpack("<H", data[14:16])[0]
        dmx_len = struct.unpack("!H", data[16:18])[0]
        ch_per_uni = 510
        offset = universe * ch_per_uni
        if offset >= len(self._fb):
            return
        payload = data[18 : 18 + min(dmx_len, ch_per_uni)]
        n = min(len(payload), len(self._fb) - offset)
        self._fb[offset : offset + n] = payload[:n]
        self._dirty = True
        last_uni = (total_leds * 3 + ch_per_uni - 1) // ch_per_uni - 1
        if universe >= last_uni:
            self._flush_to_devices()

    def start(self) -> None:
        sockets: dict[socket.socket, str] = {}
        try:
            if self.ddp_port > 0:
                sockets[_make_udp_socket(self.ddp_port)] = "ddp"
                _LOGGER.info("Listening for DDP on udp://0.0.0.0:%d", self.ddp_port)
        except OSError as exc:
            _LOGGER.warning("Could not bind DDP port %d: %s", self.ddp_port, exc)
        try:
            if self.artnet_port > 0:
                sockets[_make_udp_socket(self.artnet_port)] = "artnet"
                _LOGGER.info("Listening for Art-Net on udp://0.0.0.0:%d", self.artnet_port)
        except OSError as exc:
            _LOGGER.warning("Could not bind Art-Net port %d: %s", self.artnet_port, exc)

        if not sockets:
            return

        def run() -> None:
            sock_list = list(sockets.keys())
            last_tick = time.monotonic()
            try:
                while not self._stop.is_set():
                    readable, _, _ = select.select(sock_list, [], [], 0.2)
                    for s in readable:
                        kind = sockets[s]
                        while True:
                            try:
                                data, addr = s.recvfrom(4096)
                            except BlockingIOError:
                                break
                            if kind == "ddp":
                                self._handle_ddp(data, addr, s)
                            else:
                                self._handle_artnet(data)
                    now = time.monotonic()
                    if now - last_tick >= 1.0:
                        for d in self.manager.ordered_devices():
                            d.tick_ddp_idle()
                        last_tick = now
            finally:
                for s in sock_list:
                    s.close()

        self._thread = threading.Thread(target=run, name="ddp-artnet-rx", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
