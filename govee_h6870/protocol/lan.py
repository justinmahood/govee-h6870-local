"""Govee Local LAN UDP protocol helpers (standard API + undocumented razer & ptReal).

Zero external dependencies — uses Python standard library only.
Ports:
  - UDP 4001 (multicast 239.255.255.250): scan / discovery
  - UDP 4002 (local bind): discovery & devStatus replies
  - UDP 4003 (device unicast): control commands (turn, brightness, colorwc, razer, ptReal)
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import socket
import struct
import time
from dataclasses import dataclass
from typing import Iterable, Sequence

MULTICAST_GROUP = "239.255.255.250"
SCAN_PORT = 4001
LISTEN_PORT = 4002
CONTROL_PORT = 4003
LED_COUNT = 250
RAZER_COUNT = 243

RGB = tuple[int, int, int]


@dataclass
class GoveeDevice:
    ip: str
    device_id: str
    sku: str
    ble_version_hard: str = ""
    ble_version_soft: str = ""
    wifi_version_hard: str = ""
    wifi_version_soft: str = ""
    raw: dict | None = None


def xor_checksum(data: bytes | bytearray) -> int:
    c = 0
    for b in data:
        c ^= b
    return c


def build_ble_frame(payload: bytes | bytearray) -> bytes:
    """Build a standard 20-byte Govee BLE packet padded with zeros and XOR checksum in byte 19."""
    if len(payload) > 19:
        raise ValueError(f"BLE frame payload must be <= 19 bytes, got {len(payload)}")
    buf = bytearray(20)
    buf[: len(payload)] = payload
    buf[19] = xor_checksum(buf[:19])
    return bytes(buf)


def build_a3_multipart(data: bytes) -> list[bytes]:
    """Split an arbitrary payload into Govee 20-byte 0xA3 multi-packet frames.

    Format:
      Byte 0: 0xA3
      Byte 1: chunk index (0x00, 0x01, ..., final chunk is 0xFF)
      Bytes 2..18: up to 17 payload bytes (zero-padded)
      Byte 19: XOR checksum of bytes 0..18
    """
    chunks = [data[i : i + 17] for i in range(0, len(data), 17)] or [b""]
    frames: list[bytes] = []
    for idx, chunk in enumerate(chunks):
        header_idx = 0xFF if idx == len(chunks) - 1 else idx
        frames.append(build_ble_frame(bytes([0xA3, header_idx]) + chunk))
    return frames


def build_razer_arm(enable: bool = True) -> bytes:
    """BB 00 01 B1 <01|00> <xor>."""
    body = bytes([0xBB, 0x00, 0x01, 0xB1, 0x01 if enable else 0x00])
    return body + bytes([xor_checksum(body)])


def build_razer_frame(colors: Sequence[RGB], gradient: bool = False) -> bytes:
    """Build a Govee Razer/DreamView B0 LED frame.

    Layout:
      BB <len_hi> <len_lo> B0 <mode> <count> (R G B)*count <xor>
    where len = 2 + 3 * count (bytes after B0, excluding checksum).
    """
    count = len(colors)
    if not (1 <= count <= 255):
        raise ValueError(f"count must be 1..255, got {count}")
    length = 2 + 3 * count
    mode = 0x01 if gradient else 0x00
    buf = bytearray([0xBB, (length >> 8) & 0xFF, length & 0xFF, 0xB0, mode, count])
    for r, g, b in colors:
        buf.extend((r & 0xFF, g & 0xFF, b & 0xFF))
    buf.append(xor_checksum(buf))
    return bytes(buf)


def razer_index_to_physical_250(idx_243: int) -> list[int]:
    """Return the physical LEDs driven by a single H6870 Razer pixel."""
    if not 0 <= idx_243 < RAZER_COUNT:
        raise ValueError(f"Expected a Razer index in 0..{RAZER_COUNT - 1}, got {idx_243}")
    if idx_243 < 4:
        return [2 * idx_243, 2 * idx_243 + 1]
    if idx_243 < 240:
        return [idx_243 + 4]
    tail = idx_243 - 240
    return [244 + 2 * tail, 244 + 2 * tail + 1]


def map_250_to_243(leds_250: Sequence[RGB]) -> list[RGB]:
    """Map a 250-LED frame onto the H6870's 243-pixel razer layout.

    Verified H6870 firmware mapping at count=243 (rem = 250 - 243 = 7):
      - Indices   0..3   -> 2 physical LEDs each (physical 0..7)
      - Indices   4..239 -> 1 physical LED each  (physical 8..243)
      - Indices 240..242 -> 2 physical LEDs each (physical 244..249)
    Paired physical LEDs are averaged so animations written for 250 LEDs stay spatially aligned.
    """
    if len(leds_250) != LED_COUNT:
        raise ValueError(f"Expected {LED_COUNT} LEDs, got {len(leds_250)}")

    def avg(a: RGB, b: RGB) -> RGB:
        return ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2, (a[2] + b[2]) // 2)

    out: list[RGB] = []
    # First 4 indices cover physical LEDs 0..7 in pairs
    for i in range(4):
        out.append(avg(leds_250[2 * i], leds_250[2 * i + 1]))
    # Middle 236 indices map 1-to-1 to physical LEDs 8..243
    out.extend(leds_250[8:244])
    # Final 3 indices cover physical LEDs 244..249 in pairs
    for i in range(3):
        out.append(avg(leds_250[244 + 2 * i], leds_250[244 + 2 * i + 1]))
    return out


def primary_lan_ip() -> str | None:
    """Choose a local IPv4 address for discovery and service advertisements."""
    for target in ("192.168.1.1", "10.0.0.1", "8.8.8.8"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((target, 80))
                ip = s.getsockname()[0]
            if ip and not ip.startswith("127.") and not ip.startswith("172.30."):
                return ip
        except OSError:
            pass
    return None


def discover(timeout: float = 3.0, retries: int = 2) -> list[GoveeDevice]:
    """Broadcast Govee LAN discovery scan on UDP 4001 and collect replies on UDP 4002."""
    listen_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except (AttributeError, OSError):
        pass
    listen_sock.bind(("", LISTEN_PORT))
    listen_sock.settimeout(0.3)

    send_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    send_sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("b", 2))
    send_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

    lan_ip = primary_lan_ip()
    subnet_bcast: str | None = None
    if lan_ip:
        try:
            send_sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(lan_ip))
            parts = lan_ip.split(".")
            if len(parts) == 4:
                subnet_bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
        except OSError:
            pass

    scan_payload = json.dumps(
        {"msg": {"cmd": "scan", "data": {"account_topic": "reserve"}}}
    ).encode("utf-8")

    found: dict[str, GoveeDevice] = {}
    deadline = time.monotonic() + timeout
    next_send = 0.0
    sent_count = 0

    try:
        while time.monotonic() < deadline:
            now = time.monotonic()
            if sent_count < retries and now >= next_send:
                for dest in [MULTICAST_GROUP, subnet_bcast, "255.255.255.255"]:
                    if not dest:
                        continue
                    try:
                        send_sock.sendto(scan_payload, (dest, SCAN_PORT))
                    except OSError:
                        pass
                sent_count += 1
                next_send = now + 0.8

            try:
                raw_data, addr = listen_sock.recvfrom(4096)
            except socket.timeout:
                continue

            try:
                parsed = json.loads(raw_data.decode("utf-8", errors="replace").rstrip("\x00"))
            except json.JSONDecodeError:
                continue

            msg = parsed.get("msg", {})
            if msg.get("cmd") != "scan":
                continue
            data = msg.get("data", {})
            ip = data.get("ip") or addr[0]
            dev = GoveeDevice(
                ip=ip,
                device_id=data.get("device", ""),
                sku=data.get("sku", ""),
                ble_version_hard=data.get("bleVersionHard", ""),
                ble_version_soft=data.get("bleVersionSoft", ""),
                wifi_version_hard=data.get("wifiVersionHard", ""),
                wifi_version_soft=data.get("wifiVersionSoft", ""),
                raw=data,
            )
            found[dev.device_id or dev.ip] = dev
    finally:
        listen_sock.close()
        send_sock.close()

    return list(found.values())


class GoveeLanClient:
    """Unicast UDP 4003 control client for a single Govee LAN-enabled device."""

    def __init__(self, ip: str, port: int = CONTROL_PORT) -> None:
        self.ip = ip
        self.port = port
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def close(self) -> None:
        self._sock.close()

    def __enter__(self) -> GoveeLanClient:
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def send_raw(self, payload: dict, null_terminate: bool = False) -> bytes:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        if null_terminate:
            raw += b"\x00"
        self._sock.sendto(raw, (self.ip, self.port))
        return raw

    def get_status(self, timeout: float = 2.0) -> dict | None:
        """Send devStatus to UDP 4003 and listen for reply on UDP 4002."""
        listen_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except (AttributeError, OSError):
            pass
        try:
            listen_sock.bind(("", LISTEN_PORT))
            listen_sock.settimeout(timeout)
            self.send_raw({"msg": {"cmd": "devStatus", "data": {}}})
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    data, addr = listen_sock.recvfrom(4096)
                except socket.timeout:
                    return None
                if addr[0] != self.ip:
                    continue
                try:
                    parsed = json.loads(data.decode("utf-8", errors="replace").rstrip("\x00"))
                except json.JSONDecodeError:
                    continue
                msg = parsed.get("msg") if isinstance(parsed, dict) else None
                if isinstance(msg, dict) and msg.get("cmd") == "devStatus":
                    return msg.get("data", {})
        finally:
            listen_sock.close()
        return None

    def set_power(self, on: bool) -> None:
        self.send_raw({"msg": {"cmd": "turn", "data": {"value": 1 if on else 0}}})

    def set_brightness(self, percent: int) -> None:
        value = max(1, min(100, int(percent)))
        self.send_raw({"msg": {"cmd": "brightness", "data": {"value": value}}})

    def set_color(self, r: int, g: int, b: int, kelvin: int = 0) -> None:
        self.send_raw(
            {
                "msg": {
                    "cmd": "colorwc",
                    "data": {
                        "color": {"r": r & 0xFF, "g": g & 0xFF, "b": b & 0xFF},
                        "colorTemInKelvin": int(kelvin),
                    },
                }
            }
        )

    def send_razer_raw(self, packet: bytes, null_terminate: bool = False) -> None:
        b64 = base64.b64encode(packet).decode("ascii")
        self.send_raw(
            {"msg": {"cmd": "razer", "data": {"pt": b64}}},
            null_terminate=null_terminate,
        )

    def razer_arm(self, enable: bool = True) -> None:
        self.send_razer_raw(build_razer_arm(enable))

    def razer_colors(self, colors: Sequence[RGB], gradient: bool = False) -> None:
        self.send_razer_raw(build_razer_frame(colors, gradient=gradient))

    def send_pt_real(self, frames: Iterable[bytes]) -> None:
        """Send one or more raw 20-byte BLE frames wrapped in LAN ptReal JSON."""
        encoded = [base64.b64encode(f).decode("ascii") for f in frames]
        self.send_raw({"msg": {"cmd": "ptReal", "data": {"command": encoded}}})


def _read_dotenv_var(key: str) -> str:
    """Read `KEY=VALUE` from a local gitignored `.env` file if present."""
    candidates = [Path.cwd() / ".env"]
    # The checkout's CLI scripts also support a repository-level .env.
    source = Path(__file__).resolve().parent
    root = source.parent.parent
    if (source / "pyproject.toml").is_file() and (root / "pyproject.toml").is_file():
        candidates.append(root / ".env")
    for path in candidates:
        if not path.is_file():
            continue
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                if k.strip() == key:
                    return v.strip().strip('"').strip("'")
        except OSError:
            continue
    return ""


def resolve_device_ip(
    explicit_ip: str | None = None,
    env_var: str = "GOVEE_H6870_IP",
    timeout: float = 2.5,
) -> str:
    """Resolve H6870 IP from CLI arg, env var, local `.env`, or LAN auto-discovery."""
    if explicit_ip:
        return explicit_ip.strip()
    env_val = os.environ.get(env_var, "").strip() or _read_dotenv_var(env_var)
    if env_val:
        return env_val
    found = discover(timeout=timeout)
    for dev in found:
        if dev.sku.upper().startswith("H687"):
            return dev.ip
    if found:
        return found[0].ip
    raise RuntimeError(
        f"No Govee H6870 found on LAN. Pass --ip <DEVICE_IP> or set {env_var} in your environment or .env file."
    )
