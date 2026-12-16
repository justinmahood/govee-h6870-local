"""Map Home Assistant registry identifiers to live Wavefront displays."""

from __future__ import annotations

from typing import Any


def device_display_id(local_id: str) -> str:
    return "device:" + local_id


def registry_id(display: dict[str, Any]) -> str:
    return display["local_id"] if display["kind"] == "device" else display["id"]


def resolve_display_id(
    displays: dict[str, dict[str, Any]], identifier: str, *, registry: bool = False,
) -> str | None:
    """An assembly's local name must never capture a missing hardware ID."""
    key = identifier if ":" in identifier else device_display_id(identifier)
    row = displays.get(key)
    if row is None or (registry and registry_id(row) != identifier):
        return None
    return key
