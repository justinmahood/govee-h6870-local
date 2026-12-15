"""DDP (UDP 4048) and Art-Net (UDP 6454) listener for the engine pixel input."""

from __future__ import annotations

from contextlib import ExitStack, suppress
import json
import logging
import select
import socket
import struct
import threading

from typing import TYPE_CHECKING, cast

from ._bindings import VERSION, EngineRuntime, PixelInput, PixelTarget, pixel_spans
from ._host import EMPTY_INVENTORY_PIXELS, resolve_runtime
from .identity import DEFAULT_MANUFACTURER, DEFAULT_MODEL, BridgeIdentity, check_identity

if TYPE_CHECKING:
    from ._bindings import DeviceManager

_LOGGER = logging.getLogger(__name__)

DDP_FLAG_VER1 = 0x40
DDP_FLAG_TIMECODE = 0x10
DDP_FLAG_REPLY = 0x04
DDP_FLAG_QUERY = 0x02
DDP_FLAG_PUSH = 0x01
DDP_ID_CONFIG = 250
DDP_ID_STATUS = 251

ARTNET_HEADER = b"Art-Net\x00"
ARTNET_OP_DMX = 0x5000
ARTNET_OP_SYNC = 0x5200


def _make_udp_socket(port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with suppress(AttributeError, OSError):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        s.bind(("0.0.0.0", port))
        s.setblocking(False)
    except BaseException:
        s.close()
        raise
    return s


class DdpArtnetReceiver:
    """Assemble DDP and Art-Net frames on one worker for the engine pixel input."""

    def __init__(
        self, manager: DeviceManager | EngineRuntime, ddp_port: int = 4048, artnet_port: int = 6454,
        *, identity: BridgeIdentity | None = None,
    ) -> None:
        check_identity(identity)
        self._manufacturer = identity.manufacturer if identity else DEFAULT_MANUFACTURER
        self._model = identity.model if identity else DEFAULT_MODEL
        runtime = resolve_runtime(manager, "DdpArtnetReceiver")
        self.pixel_input = None if runtime is not None else PixelInput(cast("DeviceManager", manager))
        self.ddp_port = ddp_port
        self.artnet_port = artnet_port
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._fb = bytearray(EMPTY_INVENTORY_PIXELS * 3)
        self._dirty_strands: set[int] = set()
        self._devices: tuple[PixelTarget, ...] = ()
        self._spans: tuple[slice, ...] = ()

    def _ensure_fb_size(self) -> int:
        assert self.pixel_input is not None
        devices = self.pixel_input.targets()
        if devices != self._devices:
            # Keep partial updates tied to the same device across reorders.
            spans = pixel_spans(tuple(d.pixel_count * 3 for d in devices))
            fb = bytearray(spans[-1].stop if spans else EMPTY_INVENTORY_PIXELS * 3)
            previous = {d: i for i, d in enumerate(self._devices)}
            dirty = set()
            for i, dev in enumerate(devices):
                old = previous.get(dev)
                if old is not None:
                    fb[spans[i]] = self._fb[self._spans[old]]
                    if old in self._dirty_strands:
                        dirty.add(i)
            self._fb, self._dirty_strands = fb, dirty
            self._devices, self._spans = devices, spans
        return len(self._fb) // 3

    def _mark_dirty_range(self, offset: int, length: int) -> None:
        if length > 0:
            for index, span in enumerate(self._spans):
                if offset < span.stop and offset + length > span.start:
                    self._dirty_strands.add(index)

    def _flush_to_devices(self) -> None:
        # Use the same inventory snapshot that interpreted this packet.
        assert self.pixel_input is not None
        dirty = sorted(self._dirty_strands)
        self._dirty_strands.clear()
        for idx in dirty:
            chunk = self._fb[self._spans[idx]]
            leds = list(zip(chunk[::3], chunk[1::3], chunk[2::3]))
            dev = self._devices[idx]
            try:
                self.pixel_input.push_from_thread(dev, leds)
            except (KeyError, OSError) as exc:
                _LOGGER.debug("External frame delivery failed for %s: %s", dev.id, exc)

    def _handle_ddp(self, data: bytes, addr: tuple[str, int], sock: socket.socket) -> None:
        if len(data) < 10:
            return
        total_leds = self._ensure_fb_size()
        flags1, _f2, _dt, dest_id, offset, length = struct.unpack("!BBBBIH", data[:10])
        if flags1 & DDP_FLAG_REPLY:
            return
        if flags1 & DDP_FLAG_QUERY:
            reply_obj = (
                {"status": {
                    "man": self._manufacturer, "mod": self._model, "ver": VERSION,
                    "push": True, "num_leds": total_leds,
                }}
                if dest_id == DDP_ID_STATUS
                else {"config": {"num_leds": total_leds, "ports": [{"port": 0, "ts": 0, "l": total_leds}]}}
            )
            body = json.dumps(reply_obj, separators=(",", ":")).encode("utf-8")
            hdr = struct.pack("!BBBBIH", DDP_FLAG_VER1 | DDP_FLAG_REPLY | DDP_FLAG_PUSH, 0, 0, dest_id, 0, len(body))
            sock.sendto(hdr + body, addr)
            return

        # The bridge only supports queries for these JSON destinations.
        if dest_id in (DDP_ID_CONFIG, DDP_ID_STATUS):
            return

        hdr_len = 14 if (flags1 & DDP_FLAG_TIMECODE) else 10
        if len(data) < hdr_len:
            return
        payload = data[hdr_len : hdr_len + length] if length > 0 else data[hdr_len:]
        if offset < len(self._fb) and payload:
            n = min(len(payload), len(self._fb) - offset)
            self._fb[offset : offset + n] = payload[:n]
            self._mark_dirty_range(offset, n)
        if flags1 & DDP_FLAG_PUSH:
            self._flush_to_devices()

    def _handle_artnet(self, data: bytes) -> None:
        if len(data) < 14 or data[:8] != ARTNET_HEADER:
            return
        total_leds = self._ensure_fb_size()
        opcode = struct.unpack("<H", data[8:10])[0]
        if opcode == ARTNET_OP_SYNC:
            if self._dirty_strands:
                self._flush_to_devices()
            return
        if opcode != ARTNET_OP_DMX or len(data) < 18:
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
        self._mark_dirty_range(offset, n)
        last_uni = (total_leds * 3 + ch_per_uni - 1) // ch_per_uni - 1
        if universe >= last_uni:
            self._flush_to_devices()

    def start(self) -> None:
        if self.pixel_input is None and (self.ddp_port > 0 or self.artnet_port > 0):
            raise RuntimeError("Reserve a pixel input before starting the receiver")
        sockets: dict[socket.socket, str] = {}
        with ExitStack() as startup:
            for port, kind in ((self.ddp_port, "ddp"), (self.artnet_port, "artnet")):
                if port <= 0:
                    continue
                try:
                    sock = _make_udp_socket(port)
                except OSError as exc:
                    _LOGGER.warning("Could not bind %s port %d: %s", kind, port, exc)
                    continue
                startup.callback(sock.close)
                sockets[sock] = kind
                _LOGGER.info("Listening for %s on udp://0.0.0.0:%d", kind, port)
            if not sockets:
                return
            self._thread = threading.Thread(
                target=self._run, args=(sockets,), name="ddp-artnet-rx", daemon=True,
            )
            self._thread.start()
            startup.pop_all()  # The receiver now owns all bound sockets.

    def _run(self, sockets: dict[socket.socket, str]) -> None:
        sock_list = list(sockets.keys())
        try:
            while not self._stop.is_set():
                readable, _, _ = select.select(sock_list, [], [], 0.2)
                for s in readable:
                    kind = sockets[s]
                    while not self._stop.is_set():
                        try:
                            data, addr = s.recvfrom(4096)
                        except BlockingIOError:
                            break
                        try:
                            if kind == "ddp":
                                self._handle_ddp(data, addr, s)
                            else:
                                self._handle_artnet(data)
                        except Exception:
                            _LOGGER.exception("Failed handling %s packet from %s", kind, addr)
        finally:
            for s in sock_list:
                s.close()

    def stop(self) -> None:
        """Join the receiver and restore any active frames from a worker thread."""
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join()
        if self.pixel_input is not None:
            self.pixel_input.release_from_thread()
