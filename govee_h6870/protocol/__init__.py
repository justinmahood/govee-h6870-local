"""Local H6870 control. The optional encrypted Bluetooth client lives in .ble."""

from typing import TYPE_CHECKING

from .colors import PALETTES, RGB
from .layout import LED_COUNT, RAZER_COUNT, map_250_to_243, razer_index_to_physical_250

if TYPE_CHECKING:
    from .catalog import SceneCatalog, build_scene_frames
    from .lan import (
        CONTROL_PORT,
        LISTEN_PORT,
        MULTICAST_GROUP,
        SCAN_PORT,
        GoveeDevice,
        GoveeLanClient,
        build_ble_frame,
        build_razer_arm,
        build_razer_frame,
        discover,
        primary_lan_ip,
        resolve_device_ip,
        xor_checksum,
    )

__all__ = [
    "CONTROL_PORT",
    "LED_COUNT",
    "LISTEN_PORT",
    "MULTICAST_GROUP",
    "PALETTES",
    "RAZER_COUNT",
    "RGB",
    "SCAN_PORT",
    "GoveeDevice",
    "GoveeLanClient",
    "SceneCatalog",
    "build_ble_frame",
    "build_razer_arm",
    "build_razer_frame",
    "build_scene_frames",
    "discover",
    "map_250_to_243",
    "primary_lan_ip",
    "razer_index_to_physical_250",
    "resolve_device_ip",
    "xor_checksum",
]


def __getattr__(name: str):
    """Keep the shared palettes and pixel layout usable without loading network code."""
    if name in {"SceneCatalog", "build_scene_frames"}:
        from . import catalog as module
    elif name in __all__:
        from . import lan as module
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
