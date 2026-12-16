"""Map Home Assistant registry identifiers to live Wavefront displays."""

from __future__ import annotations

from typing import Any


def device_display_id(local_id: str) -> str:
    return "device:" + local_id


def valid_display(row: Any) -> bool:
    if not isinstance(row, dict) or row.get("kind") not in ("device", "assembly"):
        return False
    local_id = row.get("local_id")
    if not isinstance(local_id, str) or not local_id:
        return False
    expected = device_display_id(local_id) if row["kind"] == "device" else "display:" + local_id
    return row.get("id") == expected


def inventory(snapshot: dict[str, Any], *, scope: str | None = None) -> list[dict[str, Any]]:
    """Read only well-formed rows owned by this update."""
    rows = snapshot.get("live_displays")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if valid_display(row) and (scope is None or row["kind"] == scope)]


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
