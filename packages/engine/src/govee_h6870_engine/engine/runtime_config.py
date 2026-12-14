"""Inventory, storage and frame pacing for an embedded engine."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .registration import copy_config


def default_data_dir() -> Path:
    return Path("/data") if Path("/data").is_dir() else Path("/tmp/h6870_data")


@dataclass(kw_only=True)
class RuntimeConfig:
    """Settings consumed by EngineRuntime. The host configures its own listeners."""

    default_fps: int = 30
    max_fps: int = 50
    auto_discover: bool = True
    data_dir: Path = field(default_factory=default_data_dir)
    devices: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._validate()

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
        }
