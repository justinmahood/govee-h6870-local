"""Compose the selected hardware adapters and onboard scene catalog for one engine."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..devices import DeviceDriver
from ..outputs import H6870Driver, VirtualDriver
from ..protocol import GoveeLanClient, SceneCatalog
from .driver_registry import DriverDiscovery, DriverRegistry
from .h6870_recovery import plan_recovery
from .recovery import RecoveryPolicy
from .registration import DriverConfig, validate_device_entry


def builtin_recovery(name: str, driver: DeviceDriver) -> RecoveryPolicy | None:
    if name == "h6870" and isinstance(driver, H6870Driver):
        return plan_recovery
    return None


class _EmptyScenes:
    """Keep legacy manager catalog reads available without loading a scene file."""

    @property
    def scenes(self) -> list[dict[str, Any]]:
        return []

    def all_labels(self) -> list[str]:
        return []

    def find(self, query: str | int) -> None:
        return None

    def favorite_labels(self) -> list[str]:
        return []

    def summary_list(self) -> list[dict[str, Any]]:
        return []


def _validate_builtin(config: DriverConfig) -> None:
    row: dict[str, Any] = {
        "driver": config.driver, "device_id": config.device_id, "name": config.name, "sku": config.sku,
        "reverse": config.reverse, "turns": config.turns, "top_down": config.top_down,
    }
    if config.driver == "virtual":
        if config.ip or config.hardware_id is not None or set(config.options) != {"pixel_count"}:
            raise ValueError("Expected a virtual driver with only a pixel_count option")
        row["pixel_count"] = config.options["pixel_count"]
    else:
        if config.options:
            raise ValueError("H6870 drivers do not accept options")
        row.update(ip=config.ip, hardware_id=config.hardware_id)
    _, key = validate_device_entry(row)
    if config.driver == "h6870" and key != config.ip:
        raise ValueError("Expected a normalized IPv4 address")


def bind_builtin_drivers(
    registry: DriverRegistry, client: Callable[[str], GoveeLanClient], discover: DriverDiscovery,
) -> tuple[DriverRegistry, SceneCatalog | _EmptyScenes]:
    """Preserve host registrations and load scenes only for an enabled provider."""
    def h6870(config: DriverConfig) -> DeviceDriver:
        return H6870Driver(client(config.ip), reverse=config.reverse)

    def virtual(config: DriverConfig) -> DeviceDriver:
        return VirtualDriver(config.options["pixel_count"], reverse=config.reverse)

    drivers = registry._copy()
    if "virtual" in drivers:
        drivers._bind_builtin("virtual", virtual, _validate_builtin)
    if "h6870" in drivers:
        drivers._bind_builtin("h6870", h6870, _validate_builtin, discover=discover)
        return drivers, SceneCatalog()
    return drivers, _EmptyScenes()
