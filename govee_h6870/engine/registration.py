"""Configuration and identity rules for a managed strand. No driver I/O."""

from __future__ import annotations

from collections.abc import Container, Iterable
from copy import deepcopy
from dataclasses import dataclass, field
import ipaddress
import json
import re
from typing import Any, TypeVar

_T = TypeVar("_T")
BUILTIN_DRIVERS = frozenset({"h6870", "virtual"})


def copy_config(value: _T) -> _T:
    """Detach driver settings before passing them across an ownership boundary."""
    try:
        return deepcopy(value)
    except (RecursionError, TypeError) as exc:
        raise ValueError("Expected a copyable device configuration with limited nesting") from exc


@dataclass(frozen=True, slots=True)
class DriverConfig:
    """One resolved registration. The engine owns identity, geometry and display name."""

    driver: str
    device_id: str
    name: str
    sku: str
    reverse: bool = False
    turns: float = 11.0
    top_down: bool = False
    ip: str = ""
    hardware_id: str | None = None
    # Each registration owns a mutable working copy of the driver's settings.
    options: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "options", copy_config(self.options))


def slugify_id(raw: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "_" for ch in raw).strip("_")


def validate_device_metadata(row: dict[str, Any]) -> None:
    name = row.get("name")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise ValueError("Expected a device name")
    turns = row.get("turns", 11.0)
    if type(turns) not in (float, int) or not 1 <= turns <= 40:
        raise ValueError("Expected turns between 1 and 40")
    if any(key in row and type(row[key]) is not bool for key in ("reverse", "top_down")):
        raise ValueError("Expected boolean reverse and top_down options")


def validate_device_entry(
    row: dict[str, Any], *, drivers: Container[str] = (),
) -> tuple[str, str]:
    """Validate against a registry or a collection of additional driver names."""
    if not isinstance(row, dict):
        raise ValueError("Expected a device object")
    validate_device_metadata(row)

    driver = row.get("driver", "h6870")
    if not isinstance(driver, str):
        raise ValueError(f"Unknown device driver: {driver!r}")
    # Plain containers have always listed extra drivers. Only a registry
    # explicitly selects which built-ins are available.
    allowed = getattr(drivers, "enabled_builtins", BUILTIN_DRIVERS) if driver in BUILTIN_DRIVERS else drivers
    if driver not in allowed:
        raise ValueError(f"Unknown device driver: {driver!r}")
    device_id = row.get("device_id")
    if driver in BUILTIN_DRIVERS and "options" in row:
        raise ValueError("Only application drivers accept options")
    if driver != "h6870":
        if not isinstance(device_id, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9_]{0,78}[a-z0-9])?", device_id):
            raise ValueError("Expected device_id with 1–80 lowercase ASCII letters, numbers or internal underscores")
        if device_id.startswith("group_"):
            raise ValueError("The group_ prefix is reserved for groups")
        if driver != "virtual":
            common = {"driver", "device_id", "name", "reverse", "turns", "top_down", "options"}
            if row.keys() - common:
                raise ValueError("Put driver-specific settings inside options")
            _validate_options(row.get("options", {}))
            return driver, device_id
        if row.get("ip") is not None or row.get("hardware_id") is not None:
            raise ValueError("Virtual devices have no IP or hardware ID")
        count = row.get("pixel_count")
        if type(count) is not int or not 1 <= count <= 4096:
            raise ValueError("Virtual pixel_count must be an integer from 1 to 4096")
        return "virtual", device_id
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
    return "h6870", str(addr)


def _physical_identity(ip: str, device_id: str | None, used: Container[str]) -> tuple[str, str]:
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


def _validate_options(value: Any) -> None:
    """Accept only objects that round-trip through the saved inventory unchanged."""
    if isinstance(value, dict):
        try:
            result = json.loads(json.dumps(value, allow_nan=False))
            if isinstance(result, dict) and result == value:
                return
        except (TypeError, ValueError, RecursionError):
            pass
    raise ValueError("Driver options must be a JSON object with string keys and finite values")


def plan_inventory(
    seeds: Iterable[dict[str, Any]], saved: Iterable[dict[str, Any]], registered: Iterable[str],
    *, drivers: Container[str] = (),
) -> list[DriverConfig]:
    """Merge by stable key, keep saved order and preflight IDs before any I/O."""
    configured: dict[tuple[str, str], dict[str, Any]] = {}
    for seed in seeds:
        seed_key = validate_device_entry(seed, drivers=drivers)
        if seed_key in configured:
            if seed_key[0] == "h6870":
                raise ValueError(f"Duplicate physical IP: {seed_key[1]}")
            raise ValueError(f"Duplicate {seed_key[0]} device ID: {seed_key[1]}")
        configured[seed_key] = dict(seed)
    entries = []
    for row in saved:
        saved_key = validate_device_entry(row, drivers=drivers)
        overrides = configured.pop(saved_key, {})
        entry = {**row, **{k: v for k, v in overrides.items() if v is not None}}
        if row.get("device_id"):
            entry["device_id"] = row["device_id"]
        entries.append(entry)
    entries.extend(configured.values())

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

    # Check the entire merged inventory before constructing any LAN client.
    # Resolve physical IDs first so virtual collisions fail in either order.
    used = set(registered)
    plan: list[DriverConfig] = []
    for row in entries:
        driver, key = validate_device_entry(row, drivers=drivers)
        if driver != "h6870":
            plan.append(_fixed_config(driver, key, row))
            continue
        device_id = row.get("device_id")
        if device_id and slugify_id(device_id) in used:
            raise ValueError(f"Duplicate device ID: {device_id}")
        cfg = physical_config(
            key, device_id, row.get("name"), row.get("sku", "H6870"), used,
            reverse=row.get("reverse", False), turns=float(row.get("turns", 11.0)),
            top_down=row.get("top_down", False), hardware_id=row.get("hardware_id"),
        )
        used.add(cfg.device_id)
        plan.append(cfg)
    for cfg in plan:
        if cfg.driver != "h6870":
            if cfg.device_id in used:
                raise ValueError(f"Duplicate device ID: {cfg.device_id}")
            used.add(cfg.device_id)
    return plan


def virtual_config(row: dict[str, Any], *, drivers: Container[str] = ()) -> DriverConfig:
    if not isinstance(row, dict):
        raise ValueError("Expected a device object")
    if row.get("driver", "virtual") != "virtual":
        raise ValueError("Expected a virtual device")
    _, device_id = validate_device_entry({"driver": "virtual", **row}, drivers=drivers)
    return _fixed_config("virtual", device_id, row)


def _fixed_config(driver: str, device_id: str, row: dict[str, Any]) -> DriverConfig:
    name = device_id if row.get("name") is None else row["name"]
    if driver == "virtual":
        sku, options = "Virtual RGB", {"pixel_count": row["pixel_count"]}
    else:
        sku, options = driver, row.get("options", {})
    return DriverConfig(
        driver, device_id, name.strip()[:80], sku,
        reverse=row.get("reverse", False), turns=row.get("turns", 11.0), top_down=row.get("top_down", False),
        options=options,
    )


def physical_config(
    ip: str, device_id: str | None, name: str | None, sku: str, used: Container[str], *,
    reverse: bool, turns: float, top_down: bool, hardware_id: str | None,
) -> DriverConfig:
    resolved, suffix = _physical_identity(ip, device_id, used)
    return DriverConfig(
        "h6870", resolved, (name or f"Govee {sku} ({suffix.upper()})").strip()[:80], sku,
        reverse=reverse, turns=turns, top_down=top_down, ip=ip, hardware_id=hardware_id,
    )
