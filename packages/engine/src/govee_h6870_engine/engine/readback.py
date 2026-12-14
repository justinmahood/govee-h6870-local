"""Validate driver observations and reconcile them with outstanding commands."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from ..devices import DeviceCapabilities, DeviceDriver


class CommandTarget(Protocol):
    """Current engine state, read only while the caller holds the device lock."""

    on: bool
    brightness: int
    mode: str
    rgb: list[int]
    kelvin: int

    @property
    def capabilities(self) -> DeviceCapabilities: ...


@dataclass(frozen=True, slots=True)
class ReadbackResult:
    """Only command probes have a settlement result. Stale probes have no effect."""

    stale: bool = False
    changed: bool = False
    settled: bool | None = None


def read_status(driver: DeviceDriver) -> dict[str, Any] | None:
    """Read outside the device state and write locks. Discard invalid replies in full."""
    try:
        return _validated_status(driver.read_status())
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return None


def _validated_status(raw: dict[str, Any]) -> dict[str, Any]:
    """Check the whole driver observation before publishing any of it."""
    if not isinstance(raw, dict) or not isinstance(raw.get("on"), bool):
        raise ValueError("Expected a boolean power state")
    reported = {"on": raw["on"]}
    if "brightness" in raw:
        brightness = raw["brightness"]
        if type(brightness) is not int or not 1 <= brightness <= 100:
            raise ValueError("Expected brightness between 1 and 100")
        reported["brightness"] = brightness
    if "kelvin" in raw:
        kelvin = raw["kelvin"]
        if type(kelvin) is not int or kelvin < 0:
            raise ValueError("Expected a nonnegative white temperature")
        reported["kelvin"] = kelvin
    if "rgb" in raw:
        rgb = raw["rgb"]
        if not isinstance(rgb, (tuple, list)) or len(rgb) != 3 or any(
            type(c) is not int or not 0 <= c <= 255 for c in rgb
        ):
            raise ValueError("Expected three RGB channels between 0 and 255")
        reported["rgb"] = list(rgb)
    return reported


class ReadbackState:
    """One device's observations and pending fields. The caller serializes mutations."""

    def __init__(self, capabilities: DeviceCapabilities) -> None:
        self.enabled = capabilities.status_readback
        self.reachable = not self.enabled
        self.last_seen: str | None = None
        self.reported_state: dict[str, Any] = {}
        self.missed_polls = 0
        self.generation = 0
        self._fields: set[str] = set()

    def queue(self, *fields: str, on: bool) -> None:
        """Supersede old reads even without a scheduler. Power-off ends the previous burst."""
        self.generation += 1
        if not on and "on" in fields:
            self._fields.clear()
        self._fields.update(fields)

    def reset_misses(self) -> None:
        """Start a new run of periodic probes without changing the last observation."""
        self.missed_polls = 0

    def record(
        self, generation: int, reported: dict[str, Any] | None, target: CommandTarget, *,
        after_command: bool = False, final_attempt: bool = False,
    ) -> ReadbackResult:
        """Commit a validated reply or a miss only if the probe is still current."""
        if generation != self.generation:
            return ReadbackResult(stale=True)

        changed = False
        if reported is not None:
            changed = not self.reachable or self.reported_state != reported
            self.reset_misses()
            self.reachable = True
            self.last_seen = datetime.now(timezone.utc).isoformat(timespec="seconds")
            # Initial state adoption can reuse the caller's RGB list.
            self.reported_state = deepcopy(reported)
        elif not after_command:
            self.missed_polls += 1
            if self.missed_polls >= 3 and self.reachable:
                self.reachable = False
                changed = True

        if not after_command:
            return ReadbackResult(changed=changed)
        settled = reported is not None and self._matches_command(target, reported)
        if settled or final_attempt:
            self._fields.clear()
        return ReadbackResult(changed=changed, settled=settled)

    def _matches_command(self, target: CommandTarget, reported: dict[str, Any]) -> bool:
        # Only power is mandatory. White replies can carry placeholder RGB,
        # and a scene or live source has no single expected solid color.
        fields = self._fields
        if "on" in fields and reported["on"] != target.on:
            return False
        if "brightness" in fields and reported.get("brightness", target.brightness) != target.brightness:
            return False
        if "solid" not in fields:
            return True
        if target.mode == "white":
            return reported.get("kelvin", target.kelvin) == target.kelvin
        if target.mode == "color":
            white = target.capabilities.kelvin_range is not None and reported.get("kelvin", 0) != 0
            return not white and reported.get("rgb", target.rgb) == target.rgb
        return True
