#!/usr/bin/env python3
"""BLE scanner and GATT inspector for the Govee H6870 (requires `bleak`)."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import sys

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

try:
    from bleak import BleakClient, BleakScanner
except ImportError:
    print(
        "Missing dependency: bleak. Install with:\n"
        "  python3 -m venv .venv && .venv/bin/pip install bleak",
        file=sys.stderr,
    )
    sys.exit(1)

GOVEE_WRITE_UUID = "00010203-0405-0607-0809-0a0b0c0d2b11"
GOVEE_NOTIFY_UUID = "00010203-0405-0607-0809-0a0b0c0d2b10"


async def cmd_scan(timeout: float, show_all: bool) -> int:
    print(f"Scanning BLE for {timeout}s...")
    devices = await BleakScanner.discover(timeout=timeout, return_adv=True)
    matches = []
    for addr, (dev, adv) in devices.items():
        name = dev.name or adv.local_name or ""
        is_govee = (
            "govee" in name.lower()
            or "ihoment" in name.lower()
            or "h6870" in name.lower()
            or "gbk" in name.lower()
            or 0xEC88 in adv.manufacturer_data
        )
        if show_all or is_govee:
            matches.append((addr, name, adv))

    if not matches:
        print("No Govee BLE devices found. Try --all to list all nearby BLE peripherals.")
        return 1

    for addr, name, adv in sorted(matches, key=lambda x: x[2].rssi, reverse=True):
        mfr = {f"0x{k:04x}": v.hex(" ") for k, v in adv.manufacturer_data.items()}
        print(f"  {addr}  name={name!r}  rssi={adv.rssi}  uuids={adv.service_uuids}  mfr={mfr}")
    return 0


async def cmd_inspect(address: str, timeout: float) -> int:
    print(f"Connecting to {address}...")
    async with BleakClient(address, timeout=timeout) as client:
        print(f"Connected: {client.is_connected}")
        for svc in client.services:
            print(f"\nService {svc.uuid} ({svc.description})")
            for ch in svc.characteristics:
                props = ",".join(ch.properties)
                print(f"  Char {ch.uuid}  handle=0x{ch.handle:04x}  props=[{props}]  ({ch.description})")
                for desc in ch.descriptors:
                    print(f"    Desc {desc.uuid}  handle=0x{desc.handle:04x}")
    return 0


async def cmd_write(address: str, hex_frames: list[str], listen_s: float) -> int:
    from govee_h6870.protocol import build_ble_frame

    frames = []
    for h in hex_frames:
        raw = bytes.fromhex(h)
        frames.append(raw if len(raw) == 20 else build_ble_frame(raw))

    def on_notify(_sender, data: bytearray) -> None:
        print(f"  <- NOTIFY: {bytes(data).hex(' ')}")

    async with BleakClient(address) as client:
        # Subscribe to Govee notify characteristic if present
        notify_char = client.services.get_characteristic(GOVEE_NOTIFY_UUID)
        if notify_char:
            await client.start_notify(GOVEE_NOTIFY_UUID, on_notify)

        for f in frames:
            print(f"  -> WRITE:  {f.hex(' ')}")
            await client.write_gatt_char(GOVEE_WRITE_UUID, f, response=False)
            await asyncio.sleep(0.05)

        if listen_s > 0:
            await asyncio.sleep(listen_s)

        if notify_char:
            await client.stop_notify(GOVEE_NOTIFY_UUID)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Govee H6870 BLE scanner & GATT inspector")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_scan = sub.add_parser("scan", help="Scan for nearby Govee BLE devices")
    s_scan.add_argument("--timeout", type=float, default=6.0)
    s_scan.add_argument("--all", action="store_true", help="Show all BLE peripherals")

    s_insp = sub.add_parser("inspect", help="Connect and dump all GATT services/characteristics")
    s_insp.add_argument("address", help="BLE UUID/address from scan")
    s_insp.add_argument("--timeout", type=float, default=15.0)

    s_wr = sub.add_parser("write", help="Write one or more hex frames to Govee GATT write char")
    s_wr.add_argument("address", help="BLE UUID/address from scan")
    s_wr.add_argument("frames", nargs="+", help="Hex payload(s); padded+checksummed if <20 bytes")
    s_wr.add_argument("--listen", type=float, default=2.0, help="Seconds to wait for notifications")

    args = p.parse_args()
    if args.cmd == "scan":
        return asyncio.run(cmd_scan(args.timeout, args.all))
    if args.cmd == "inspect":
        return asyncio.run(cmd_inspect(args.address, args.timeout))
    if args.cmd == "write":
        return asyncio.run(cmd_write(args.address, args.frames, args.listen))
    return 1


if __name__ == "__main__":
    sys.exit(main())
