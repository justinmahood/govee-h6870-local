"""Govee LAN identity rules. Keep address matching separate from driver I/O and persistence."""

from __future__ import annotations

from collections.abc import Container, Iterable
import ipaddress
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .device_manager import ManagedDevice
    from .registration import DriverConfig


def slugify_id(raw: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "_" for ch in raw).strip("_")


def validate_address(row: dict[str, Any]) -> str:
    device_id = row.get("device_id")
    if "pixel_count" in row:
        raise ValueError("Only virtual devices accept pixel_count")
    for key in ("device_id", "hardware_id", "sku"):
        value = row.get(key)
        if key not in row or (value is None and key != "sku"):
            continue
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Expected a nonempty {key}")
    if device_id is not None and (
        not device_id.isascii() or not device_id.isprintable()
        or not slugify_id(device_id) or slugify_id(device_id).startswith("group_")
    ):
        raise ValueError("Invalid or reserved device_id")
    ip = row.get("ip")
    if not isinstance(ip, str) or not ip.strip():
        raise ValueError("ip is required for an H6870 device")
    addr = ipaddress.IPv4Address(ip.strip())
    if addr.is_multicast or addr.is_unspecified or addr.is_reserved:
        raise ValueError(f"Invalid IPv4 address: {ip!r}")
    return str(addr)


def resolve_identity(ip: str, device_id: str | None, used: Container[str]) -> tuple[str, str]:
    """Use the same ID allocation during inventory validation and registration."""
    raw = (device_id or ip).replace(":", "").replace(".", "")
    suffix = slugify_id(raw)[-4:].strip("_") or slugify_id(ip.replace(".", ""))[-4:]
    stem = slugify_id(device_id or f"h6870_{suffix}")
    candidate = stem
    if candidate in used:
        candidate = f"{stem}_{suffix}"
        index = 2
        while candidate in used:
            candidate = f"{stem}_{suffix}_{index}"
            index += 1
    return candidate, suffix


def validate_identities(entries: Iterable[dict[str, Any]]) -> None:
    addresses: set[str] = set()
    hardware_ids: set[str] = set()
    for entry in entries:
        if entry.get("driver", "h6870") == "h6870":
            address = entry["ip"].strip()
            if address in addresses:
                raise ValueError(f"Duplicate physical IP: {address}")
            addresses.add(address)
            hardware_id = entry.get("hardware_id")
            if hardware_id is not None:
                if hardware_id in hardware_ids:
                    raise ValueError(f"Duplicate hardware ID: {hardware_id}")
                hardware_ids.add(hardware_id)


def match_lan_device(
    cfg: DriverConfig, inventory: Iterable[ManagedDevice], *, require_new: bool,
) -> ManagedDevice | None:
    """A DHCP move follows a known hardware ID only into an unoccupied address."""
    lan = [d for d in inventory if d.driver_type == "h6870"]
    by_id = next((d for d in lan if cfg.hardware_id and d.hardware_id == cfg.hardware_id), None)
    by_ip = next((d for d in lan if cfg.ip and d.ip == cfg.ip), None)
    match = by_id or by_ip
    if require_new and match is not None:
        raise ValueError(f"LAN device already registered as {match.id}")
    if by_ip is not None and cfg.hardware_id and by_ip is not by_id:
        if by_id is not None or by_ip.hardware_id is not None:
            raise ValueError(f"Conflicting hardware identity at {cfg.ip}")
    return match
