"""One-packet recovery rules for Govee H6870 solid color and live brightness edits."""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any

from ..devices import DeviceDriver
from ..outputs import H6870Driver
from .recovery import RecoveryEdit, RecoveryPlan

# A busy shared reply port must not turn an old edit into a delayed write.
_RECOVERY_WINDOW = 5.0


def _explicit_solid(edit: RecoveryEdit) -> bool:
    return "solid" in edit.fields and not edit.command.isdisjoint({"rgb", "kelvin"})


def _supported(edit: RecoveryEdit) -> bool:
    return edit.driver == "h6870" and edit.sku.upper() == "H6870"


def plan_recovery(edit: RecoveryEdit, previous: dict[str, Any]) -> RecoveryPlan | None:
    if not _supported(edit) or not previous.get("on") or "kelvin" not in previous or "rgb" not in previous:
        return None
    deadline = edit.sent_at + _RECOVERY_WINDOW
    if edit.was_solid and _explicit_solid(edit):
        return _H6870Check(edit, "solid", deadline, previous)
    # With power already confirmed on, HA/WLED's on=True writes only brightness.
    if (edit.mode == "ddp" and edit.owner == "ddp" and edit.lease_id is not None
            and "brightness" in edit.command and edit.command <= {"on", "brightness"}
            and "brightness" in previous and previous["brightness"] != edit.brightness):
        return _H6870Check(edit, "brightness", deadline, previous)
    return None


@dataclass
class _H6870Check(RecoveryPlan):
    previous: dict[str, Any]
    misses: int = 0

    def confirm_previous(self, prior: RecoveryEdit, reported: dict[str, Any]) -> None:
        """Only a complete confirmation of the preceding solid can replace the baseline."""
        if (self.field != "solid" or not _supported(prior) or not _explicit_solid(prior)
                or self.edit.hardware_id != prior.hardware_id or time.monotonic() > prior.sent_at + _RECOVERY_WINDOW):
            return
        white = prior.mode == "white"
        if reported == {
            "on": True, "brightness": prior.brightness,
            "kelvin": prior.kelvin if white else 0, "rgb": [0, 0, 0] if white else list(prior.rgb),
        }:
            self.previous = reported

    def observe(self, reported: dict[str, Any], *, command: bool, final: bool) -> bool:
        """Count explicit misses of the requested color or DDP brightness."""
        if (not reported["on"] or reported.get("kelvin") != self.previous["kelvin"]
                or reported.get("rgb") != self.previous["rgb"]):
            return False
        if self.field == "brightness":
            if reported.get("brightness") != self.previous["brightness"]:
                return False
        elif reported.get("brightness") != self.edit.brightness:
            # The first reply can still have the old brightness as well.
            return not final and reported.get("brightness") == self.previous.get("brightness")
        if command:
            self.misses += 1
        return not final or self.misses >= 2

    def retry(self, driver: DeviceDriver) -> bool:
        if self.misses < 2 or not isinstance(driver, H6870Driver):
            return False
        if self.field == "brightness":
            driver.set_brightness(self.edit.brightness)
            return True
        kelvin = self.edit.kelvin if self.edit.mode == "white" else 0
        rgb = (0, 0, 0) if kelvin else self.edit.rgb
        return driver.resend_color(rgb, kelvin=kelvin)
