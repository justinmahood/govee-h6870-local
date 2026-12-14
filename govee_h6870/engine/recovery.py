"""Optional, per-command recovery for drivers with status readback."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
import logging
import math
from typing import Any, Literal, TypeAlias

from ..devices import DeviceDriver
from ..rendering import RGB

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RecoveryEdit:
    """Values at dispatch, including normalized command keys and expected readback fields."""

    driver: str
    sku: str
    hardware_id: str | None
    command: frozenset[str]
    fields: frozenset[str]
    was_solid: bool
    mode: str
    brightness: int
    rgb: RGB
    kelvin: int
    owner: str | None
    lease_id: int | None
    sent_at: float


@dataclass
class RecoveryPlan(ABC):
    """Evidence for one edit. Only retry() may write, once, under the driver's write lock."""

    edit: RecoveryEdit
    field: Literal["solid", "brightness"]
    deadline: float  # monotonic seconds

    def confirm_previous(self, prior: RecoveryEdit, reported: dict[str, Any]) -> None:
        """Optionally refine the baseline from the immediately preceding edit's late reply."""

    @abstractmethod
    def observe(self, reported: dict[str, Any], *, command: bool, final: bool) -> bool:
        """Return False to cancel. Only a successful final command probe can authorize retry."""

    @abstractmethod
    def retry(self, driver: DeviceDriver) -> bool:
        """Return True after a corrective write to schedule read-only verification."""


# Each call receives an immutable edit and a detached copy of the last observation.
RecoveryPolicy: TypeAlias = Callable[[RecoveryEdit, dict[str, Any]], RecoveryPlan | None]


def valid_deadline(value: object) -> bool:
    """Check mutable policy deadlines both at planning and immediately before dispatch."""
    return type(value) is int or (type(value) is float and math.isfinite(value))


def plan_edit(policy: RecoveryPolicy, edit: RecoveryEdit, previous: dict[str, Any]) -> RecoveryPlan | None:
    """A broken optional policy must not fail an already delivered command."""
    try:
        plan = policy(edit, deepcopy(previous))
        if plan is None:
            return None
        if (not isinstance(plan, RecoveryPlan) or plan.edit is not edit
                or plan.field not in ("solid", "brightness") or plan.field not in edit.fields
                or not valid_deadline(plan.deadline)):
            raise ValueError("Expected a bounded recovery plan for a field of the current edit")
        return plan
    except Exception:
        _LOGGER.exception("Could not plan command recovery for %s", edit.driver)
        return None


def observe_reply(
    plan: RecoveryPlan, reported: dict[str, Any], *, command: bool, final: bool,
    prior: RecoveryEdit | None = None,
) -> bool:
    """Isolate policy errors and mutations from published observations."""
    edit = None
    try:
        edit = plan.edit
        field = plan.field
        if prior is not None:
            # A read can already be in flight when a live source restarts.
            if prior.owner != edit.owner or (
                prior.owner is not None and (prior.lease_id is None or prior.lease_id != edit.lease_id)
            ):
                return True
            plan.confirm_previous(prior, deepcopy(reported))
        elif not plan.observe(deepcopy(reported), command=command, final=final):
            return False
        return plan.edit is edit and plan.field == field
    except Exception:
        _LOGGER.exception("Could not assess command recovery for %s", getattr(edit, "driver", "unknown"))
        return False
