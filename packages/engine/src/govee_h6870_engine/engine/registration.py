"""Configuration and identity rules for a managed strand. No driver I/O."""

from __future__ import annotations

from collections.abc import Container, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
import json
import re
from typing import TYPE_CHECKING, Any, TypeVar

from .._installation import CONTROL_AVAILABLE
from .h6870_identity import (
    match_lan_device, resolve_identity, slugify_id as slugify_id, validate_address, validate_identities,
)

if TYPE_CHECKING:
    from .device_manager import ManagedDevice

_T = TypeVar("_T")
# Both names stay reserved, including in virtual-only installations.
BUILTIN_DRIVERS = frozenset({"h6870", "virtual"})
AVAILABLE_BUILTINS = BUILTIN_DRIVERS if CONTROL_AVAILABLE else frozenset({"virtual"})
CONTROL_REQUIRED = "Install govee-h6870-engine[h6870] to enable the H6870 driver"


def configured_builtins(value: Any) -> list[str]:
    """Validate an explicit allowlist. An empty list disables every built-in."""
    if not isinstance(value, (list, tuple)):
        raise TypeError("builtin_drivers must be a list of built-in driver names")
    for name in value:
        if not isinstance(name, str) or name not in BUILTIN_DRIVERS:
            raise ValueError(f"Unknown built-in driver: {name!r}")
        if name not in AVAILABLE_BUILTINS:
            raise ValueError(CONTROL_REQUIRED)
    return list(dict.fromkeys(value))


def installation_hint(name: str) -> str:
    """Only suggest installation when a built-in is missing from this environment."""
    return f". {CONTROL_REQUIRED}" if name == "h6870" and not CONTROL_AVAILABLE else ""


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
    # Provenance is set by the inventory loader, never by a registration body.
    restored: bool = field(default=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "options", copy_config(self.options))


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
    allowed = getattr(drivers, "enabled_builtins", AVAILABLE_BUILTINS) if driver in BUILTIN_DRIVERS else drivers
    if driver not in allowed:
        raise ValueError(f"Unknown device driver: {driver!r}{installation_hint(driver)}")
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
    return driver, validate_address(row)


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
    saved_count = len(entries)
    entries.extend(configured.values())

    validate_identities(entries)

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
    return [replace(cfg, restored=True) if i < saved_count else cfg for i, cfg in enumerate(plan)]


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
    resolved, suffix = resolve_identity(ip, device_id, used)
    return DriverConfig(
        "h6870", resolved, (name or f"Govee {sku} ({suffix.upper()})").strip()[:80], sku,
        reverse=reverse, turns=turns, top_down=top_down, ip=ip, hardware_id=hardware_id,
    )


def inventory_entry(device: ManagedDevice) -> dict[str, Any]:
    """Serialize a registration in the same format accepted by plan_inventory."""
    row: dict[str, Any] = {
        "device_id": device.id, "name": device.name,
        "reverse": device.reverse, "turns": device.turns, "top_down": device.top_down,
    }
    if device.driver_type == "virtual":
        row.update(driver="virtual", pixel_count=device.capabilities.pixel_count)
    elif device.driver_type == "h6870":
        # Rows predating driver selection have no driver field.
        row.update(ip=device.ip, hardware_id=device.hardware_id, sku=device.sku)
    else:
        row.update(driver=device.driver_type, options=device._driver_options)
    return row


def match_registration(
    cfg: DriverConfig, inventory: Iterable[ManagedDevice], *, require_new: bool,
) -> ManagedDevice | None:
    """Only LAN registrations support identifying an existing device by address."""
    if cfg.driver != "h6870":
        return None
    return match_lan_device(cfg, inventory, require_new=require_new)


def lan_registration(
    row: dict[str, Any], used: Container[str], *, drivers: Container[str],
) -> DriverConfig:
    """Legacy LAN adds and discovery treat device_id as a suggested name."""
    driver, address = validate_device_entry(row, drivers=drivers)
    if driver != "h6870":
        raise ValueError("Expected an H6870 device")
    return physical_config(
        address, row.get("device_id"), row.get("name"), row.get("sku", "H6870"), used,
        reverse=row.get("reverse", False), turns=row.get("turns", 11.0),
        top_down=row.get("top_down", False), hardware_id=row.get("hardware_id"),
    )


def discovery_registration(
    driver: str, reply: Mapping[str, Any], devices: Mapping[str, ManagedDevice], *, drivers: Container[str],
) -> DriverConfig | None:
    """Resolve discovery against a stable inventory without opening any drivers."""
    if not isinstance(reply, Mapping) or reply.get("driver", driver) != driver:
        raise ValueError(f"Expected a {driver} registration")
    row = copy_config(dict(reply))
    if driver == "h6870":
        sku = row.get("sku")
        if not isinstance(sku, str) or (not sku.upper().startswith("H687") and devices):
            return None
        identity = row.get("device_id")
        return lan_registration(
            {"ip": row.get("ip"), "sku": sku, "device_id": identity, "hardware_id": identity},
            devices, drivers=drivers,
        )

    row["driver"] = driver
    _, key = validate_device_entry(row, drivers=drivers)
    existing = devices.get(key)
    if existing is not None and existing.driver_type == driver:
        return None  # Preserve settings when a provider returns the same device.
    cfg, = plan_inventory([row], [], devices, drivers=drivers)
    return cfg
