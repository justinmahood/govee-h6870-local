"""Inventory, storage and frame pacing for an embedded engine."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .registration import configured_builtins, copy_config


def default_data_dir() -> Path:
    if Path("/data").is_dir():
        return Path("/data")
    current = Path("/tmp/wavefront_data")
    legacy = Path("/tmp/h6870_data")
    # Keep an existing standalone inventory in place until its owner moves it.
    if not current.exists() and any((legacy / name).is_file() for name in (
        "inventory.sqlite3", "devices.json", "wled_identity.json", "sendspin_identity",
    )):
        return legacy
    return current


@dataclass(kw_only=True)
class RuntimeConfig:
    """Settings consumed by EngineRuntime. The host configures its own listeners."""

    default_fps: int = 30
    max_fps: int = 50
    auto_discover: bool = True
    data_dir: Path = field(default_factory=default_data_dir)
    devices: list[dict[str, Any]] = field(default_factory=list)
    builtin_drivers: list[str] | None = None

    def __post_init__(self) -> None:
        self._validate()
        if self.builtin_drivers is not None:
            self.builtin_drivers = configured_builtins(self.builtin_drivers)

    def _validate(self) -> None:
        for name in ("default_fps", "max_fps"):
            if type(getattr(self, name)) is not int:
                raise TypeError(f"{name} must be an integer")
        if type(self.auto_discover) is not bool:
            raise TypeError("auto_discover must be a boolean")
        if not isinstance(self.data_dir, Path):
            raise TypeError("data_dir must be a Path")
        if not isinstance(self.devices, list):
            raise TypeError("devices must be a list")

    def to_dict(self) -> dict[str, Any]:
        """Detach nested driver options before handing the inventory to the manager."""
        self._validate()  # Hosts can edit settings between construction and startup.
        return {
            "default_fps": self.default_fps,
            "max_fps": self.max_fps,
            "auto_discover": self.auto_discover,
            "data_dir": str(self.data_dir),
            "devices": copy_config(self.devices),
            **({"builtin_drivers": configured_builtins(self.builtin_drivers)} if self.builtin_drivers is not None else {}),
        }
