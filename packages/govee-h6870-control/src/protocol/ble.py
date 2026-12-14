#!/usr/bin/env python3
"""Encrypted BLE controller & packet decryptor for Govee H6870 / H6871.

Protocol (matching H6870/H6871 BLE firmware):
  - Handshake: `e7 01` / `e7 02` encrypted with PSK `"MakingLifeSmarte"`.
    Reply to `e7 01` contains the 16-byte session key in bytes 2..17.
  - Cipher: AES-128-ECB on each 16-byte block + RC4 (restarted per packet) on remaining tail bytes.
  - Plaintext ends with XOR checksum of all preceding bytes.
  - True 250/250-LED onboard DIY drawing (`a4` multi-part + `33 05 0a 20 03 03` activate):
    runs autonomously on the controller with zero ongoing Mac/Wi-Fi traffic!

Also includes a `decrypt-log` utility to decode captured BLE hex traffic from PacketLogger
or Android HCI snoop logs (useful for decoding Govee's onboard 3D shape-map upload packets).
"""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
import os
import struct
import sys

from bleak import BleakClient, BleakScanner
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

WRITE_UUID = "00010203-0405-0607-0809-0a0b0c0d2b11"
NOTIFY_UUID = "00010203-0405-0607-0809-0a0b0c0d2b10"
PSK = b"MakingLifeSmarte"
OFF_BG = b"\x01\x01\x01"
DIY_EFFECTS = {"twinkle": 0x0F, "fade": 0x13, "breathe": 0x14}


def rc4(key: bytes, data: bytes) -> bytes:
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 0xFF
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray()
    for c in data:
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out.append(c ^ s[(s[i] + s[j]) & 0xFF])
    return bytes(out)


def ble_encrypt(key: bytes, data: bytes) -> bytes:
    n = (len(data) // 16) * 16
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return enc.update(data[:n]) + rc4(key, data[n:])


def ble_decrypt(key: bytes, data: bytes) -> bytes:
    n = (len(data) // 16) * 16
    dec = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return dec.update(data[:n]) + rc4(key, data[n:])


def xor_sum(data: bytes) -> int:
    x = 0
    for b in data:
        x ^= b
    return x


def with_xor(body: bytes) -> bytes:
    return body + bytes([xor_sum(body)])


def frame20(*vals: int) -> bytes:
    return with_xor(bytes(vals).ljust(19, b"\x00"))


class GoveeH6870Ble:
    """Encrypted BLE client for Govee H6870 (250 LEDs) / H6871 (375 LEDs)."""

    def __init__(self, address: str, verbose: bool = False) -> None:
        self.address = address
        self.verbose = verbose
        self.client: BleakClient | None = None
        self.session_key: bytes | None = None
        self._rx_queue: asyncio.Queue[bytes] = asyncio.Queue()

    async def __aenter__(self) -> GoveeH6870Ble:
        self.client = BleakClient(self.address, timeout=15.0)
        await self.client.__aenter__()
        await self.client.start_notify(NOTIFY_UUID, self._on_notify)
        await self._handshake()
        return self

    async def __aexit__(self, *args) -> None:
        if self.client:
            try:
                await self.client.stop_notify(NOTIFY_UUID)
            except Exception:
                pass
            await self.client.__aexit__(*args)

    def _on_notify(self, _sender, data: bytearray) -> None:
        raw = bytes(data)
        key = self.session_key or PSK
        plain = ble_decrypt(key, raw)
        if self.verbose:
            print(f"  <- BLE RX: {plain.hex(' ')}")
        self._rx_queue.put_nowait(plain)

    async def _send(self, plain: bytes, key: bytes | None = None, wait_reply: bool = False) -> bytes | None:
        assert self.client is not None
        k = key or self.session_key or PSK
        if self.verbose:
            print(f"  -> BLE TX: {plain.hex(' ')}")
        ct = ble_encrypt(k, plain)
        await self.client.write_gatt_char(WRITE_UUID, ct, response=False)
        if wait_reply:
            return await asyncio.wait_for(self._rx_queue.get(), timeout=5.0)
        return None

    async def _handshake(self) -> None:
        # Both e7 01 and e7 02 are encrypted with PSK; session_key takes effect after e7 02 reply.
        pkt1 = with_xor(b"\xe7\x01" + os.urandom(17))
        reply = await self._send(pkt1, key=PSK, wait_reply=True)
        if not reply or len(reply) < 18 or reply[:2] != b"\xe7\x01":
            raise RuntimeError(f"Unexpected BLE handshake reply: {reply.hex(' ') if reply else None}")
        session_key = reply[2:18]
        pkt2 = with_xor(b"\xe7\x02" + os.urandom(17))
        await self._send(pkt2, key=PSK, wait_reply=True)
        self.session_key = session_key

    async def query(self, reg: int) -> bytes | None:
        return await self._send(frame20(0xAA, reg), wait_reply=True)

    async def set_power(self, on: bool) -> None:
        await self._send(frame20(0x33, 0x01, 1 if on else 0))

    async def set_whole_color(self, r: int, g: int, b: int) -> None:
        await self._send(frame20(0x33, 0x05, 0x15, 0x01, r, g, b, 0, 0, 0, 0, 0, 0xFF, 0x7F))

    async def send_diy_250(
        self,
        led_colors: dict[int, tuple[int, int, int]],
        background: tuple[int, int, int] | None = None,
        effect: str = "fade",
        speed: int = 0,
        brightness: int = 100,
    ) -> None:
        """Upload a true 250/250-LED onboard DIY drawing (`a4` multi-part + `33 05 0a`)."""
        by_color: dict[tuple[int, int, int], list[int]] = defaultdict(list)
        for idx, rgb in sorted(led_colors.items()):
            by_color[rgb].append(idx)

        bg = bytes(background) if background is not None else OFF_BG
        eff_code = DIY_EFFECTS.get(effect, 0x13)

        body = bytearray()
        body.extend([0x00, 0x03, eff_code, speed & 0xFF, brightness & 0xFF])
        body.extend(bg)
        body.extend(struct.pack("<H", len(by_color)))
        for (r, g, b), indices in by_color.items():
            low = [i for i in indices if i < 256]
            high = [i for i in indices if i >= 256]
            body.extend(struct.pack("<H", len(indices)))
            body.extend([r & 0xFF, g & 0xFF, b & 0xFF])
            body.extend(struct.pack("<H", len(high)))
            body.extend(low)
            for h in high:
                body.extend(struct.pack("<H", h))

        # Split into <=500 byte chunks with `a4 <part u16 LE>` header
        max_chunk = 496
        # Part 0 carries a 2-byte prefix: `01 <num_parts>`
        chunks: list[bytes] = []
        first_room = max_chunk - 2
        chunks.append(bytes(body[:first_room]))
        rest = bytes(body[first_room:])
        for off in range(0, len(rest), max_chunk):
            chunks.append(rest[off : off + max_chunk])

        total_parts = len(chunks) + 1  # includes trailing empty `a4 ff ff` terminator
        for part_idx, chunk in enumerate(chunks):
            if part_idx == 0:
                pkt = with_xor(b"\xa4\x00\x00" + bytes([0x01, total_parts]) + chunk)
            else:
                pkt = with_xor(b"\xa4" + struct.pack("<H", part_idx) + chunk)
            await self._send(pkt)
            await asyncio.sleep(0.03)

        # Final empty terminator packet (`a4 ff ff <xor>`)
        await self._send(with_xor(b"\xa4\xff\xff"), wait_reply=True)
        # Switch into DIY mode
        await self._send(frame20(0x33, 0x05, 0x0A, 0x20, 0x03, 0x03), wait_reply=True)


async def cmd_handshake_test(address: str) -> int:
    print(f"Testing encrypted BLE handshake with {address}...")
    async with GoveeH6870Ble(address, verbose=True) as dev:
        assert dev.session_key is not None
        print(f"Handshake SUCCEEDED! Session key: {dev.session_key.hex(' ')}")
        for reg in (0x01, 0x04, 0x05, 0x06, 0x07):
            try:
                reply = await dev.query(reg)
                print(f"  reg 0x{reg:02x} -> {reply.hex(' ') if reply else 'None'}")
            except asyncio.TimeoutError:
                print(f"  reg 0x{reg:02x} -> (timeout)")
    return 0


def cmd_decrypt_hex(lines: list[str]) -> int:
    """Decrypt a sequence of captured BLE hex packets starting with an `e7 01` handshake."""
    session_key: bytes | None = None
    for idx, line in enumerate(lines):
        raw = bytes.fromhex(line.strip())
        if not raw:
            continue
        if session_key is None:
            p = ble_decrypt(PSK, raw)
            print(f"[{idx:03d}] (PSK) {p.hex(' ')}")
            if len(p) >= 18 and p[:2] == b"\xe7\x01" and idx > 0:
                session_key = p[2:18]
                print(f"      >>> Captured session key: {session_key.hex(' ')}")
        else:
            p = ble_decrypt(session_key, raw)
            print(f"[{idx:03d}] (KEY) {p.hex(' ')}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Encrypted BLE controller & decryptor for Govee H6870")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_hs = sub.add_parser("handshake", help="Test encrypted BLE handshake and query status registers")
    s_hs.add_argument("address", help="BLE UUID/address (e.g. XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX)")

    s_dec = sub.add_parser("decrypt", help="Decrypt captured BLE hex packets (one hex packet per line)")
    s_dec.add_argument("file", help="Path to text file containing hex BLE payloads")

    args = p.parse_args()
    if args.cmd == "handshake":
        return asyncio.run(cmd_handshake_test(args.address))
    if args.cmd == "decrypt":
        with open(args.file, encoding="utf-8") as fh:
            return cmd_decrypt_hex([ln for ln in fh if ln.strip() and not ln.strip().startswith("#")])
    return 1


if __name__ == "__main__":
    sys.exit(main())
