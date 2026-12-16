"""Wavefront display identities and compatibility with older engines."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote


def device_display_id(local_id: str) -> str:
    return "device:" + local_id


def registry_id(display: dict[str, Any]) -> str:
    """Keep installed device identifiers and entity unique IDs stable."""
    prefix = "group_" if display["kind"] == "assembly" else ""
    return prefix + display["local_id"]


def resolve_display_id(
    displays: dict[str, dict[str, Any]], identifier: str, *, registry: bool = False,
) -> str | None:
    """Resolve full IDs first. A registry entry must match its exact original identity."""
    if not registry and identifier in displays:
        return identifier
    for key, row in displays.items():
        if registry_id(row) == identifier:
            return key
    if not registry and ":" not in identifier:
        # Old automations can also pass a bare assembly name.
        for key, row in displays.items():
            if row["local_id"] == identifier:
                return key
    return None


def legacy_display(row: dict[str, Any], kind: str) -> dict[str, Any]:
    local_id = row["id"]
    key = device_display_id(local_id) if kind == "device" else row.get("display_id") or "assembly:" + local_id
    return {**row, "id": key, "kind": kind, "local_id": local_id}


def inventory(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    if "live_displays" in snapshot:
        rows = snapshot.get("live_displays")
        if not isinstance(rows, list):
            return []
        return [row for row in rows if isinstance(row, dict) and "id" in row]
    return [
        legacy_display(row, kind)
        for field, kind in (("devices", "device"), ("groups", "assembly"))
        for row in (snapshot.get(field) if isinstance(snapshot.get(field), list) else ())
        if isinstance(row, dict) and "id" in row
    ]


def display_event(msg: dict[str, Any]) -> dict[str, Any]:
    """Translate legacy deltas at the transport boundary."""
    if not isinstance(msg, dict):
        return {}
    mtype = msg.get("type")
    for field, kind in (("device", "device"), ("group", "assembly")):
        if mtype == field + "_update":
            row = msg.get(field)
            if isinstance(row, dict) and "id" in row:
                return {"type": "live_display_update", "display": legacy_display(row, kind)}
            return msg
        if mtype == field + "s_update":
            rows = msg.get(field + "s")
            if isinstance(rows, list):
                return {
                    "type": "live_displays_update",
                    "scope": kind,
                    "live_displays": [
                        legacy_display(row, kind)
                        for row in rows
                        if isinstance(row, dict) and "id" in row
                    ],
                }
            return msg
    return msg


def control_endpoint(display: dict[str, Any], operation: str, *, live_api: bool) -> tuple[str, str]:
    """Select the path and response field before sending a non-idempotent command."""
    if live_api:
        return f"/api/displays/{quote(display['id'], safe='')}/live/{operation}", "display"
    field = "device" if display["kind"] == "device" else "group"
    return f"/api/{field}s/{quote(display['local_id'], safe='')}/{operation}", field
