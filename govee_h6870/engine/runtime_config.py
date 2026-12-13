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

    def to_dict(self) -> dict[str, Any]:
        """Detach nested driver options before handing the inventory to the manager."""
        return {
            "default_fps": self.default_fps,
            "max_fps": self.max_fps,
            "auto_discover": self.auto_discover,
            "data_dir": str(self.data_dir),
            "devices": copy_config(self.devices),
        }
