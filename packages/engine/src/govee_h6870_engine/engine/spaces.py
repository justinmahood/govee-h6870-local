"""Optional named selections of automatic and user-defined displays."""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import uuid4

from .config import atomic_write_json
from .displays import DisplayStore, catalog_digest, resolve_displays
from .placement import LayoutConflictError


def _definition(raw: dict) -> dict:
    if not isinstance(raw, dict) or raw.keys() != {"id", "name", "display_ids"}:
        raise ValueError("Expected a space name and display_ids")
    key, name, ids = raw["id"], raw["name"], raw["display_ids"]
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("Invalid space ID")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("Use a space name of 1 to 80 characters")
    if (not isinstance(ids, list) or len(ids) < 2 or not all(isinstance(k, str) and k for k in ids)
            or len(ids) != len(set(ids))):
        raise ValueError("Choose at least two different displays without duplicates")
    return {"id": key, "name": name.strip(), "display_ids": ids}


def _resolve(catalog: dict, row: dict) -> list[dict]:
    try:
        return resolve_displays(catalog, row["display_ids"])
    except KeyError as exc:
        raise ValueError("A display is unavailable. Replace or remove it.") from exc


def _status(catalog: dict, row: dict) -> dict:
    # Missing members stay in the file. Never silently drop them or match by name.
    try:
        _resolve(catalog, row)
    except ValueError as exc:
        return {**row, "issue": str(exc)}
    return {**row, "issue": None}


def _choices(catalog: dict) -> list[dict]:
    """Only automatic and named displays can overlap. Group layouts are templates."""
    devices = catalog["devices"]
    parents = {key: d["id"] for d in devices for key in d["outputs"]}
    choices = devices + catalog["displays"]
    conflicts: dict[str, set[str]] = {d["id"]: set() for d in choices}
    for d in catalog["displays"]:
        for key in d["outputs"]:
            if key in parents:
                conflicts[d["id"]].add(parents[key])
                conflicts[parents[key]].add(d["id"])
    return [{"id": d["id"], "name": d["name"], "kind": d["kind"], "count": len(d["points"]),
             "automatic": "device_id" in d, "missing": len(d.get("missing", [])),
             "conflicts": sorted(conflicts[d["id"]])} for d in choices]


class SpaceStore:
    """The display store serializes both catalogs. Space writes never rewrite a display."""

    def __init__(self, displays: DisplayStore) -> None:
        self.displays = displays
        self.path = displays.manager.data_dir / "spaces.json"
        self._generation = uuid4().hex

    def _read(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_bytes())
            if (not isinstance(data, dict) or data.keys() != {"version", "spaces"}
                    or type(data["version"]) is not int or data["version"] != 1 or not isinstance(data["spaces"], list)):
                raise ValueError("Invalid space catalog")
            rows = [_definition(row) for row in data["spaces"]]
            if len({row["id"] for row in rows}) != len(rows):
                raise ValueError("Duplicate space ID")
            return rows
        except FileNotFoundError:
            return []
        except (ValueError, RecursionError) as exc:
            raise OSError("Cannot read spaces.json") from exc

    def _revision(self, catalog: dict, rows: list[dict]) -> str:
        return catalog_digest([self._generation, catalog["revision"], rows])

    def _catalog(self, catalog: dict, rows: list[dict]) -> dict:
        return {"revision": self._revision(catalog, rows), "display_revision": catalog["revision"],
                "displays": _choices(catalog), "spaces": [_status(catalog, row) for row in rows]}

    def catalog(self) -> dict:
        with self.displays.snapshot() as catalog:
            return self._catalog(catalog, self._read())

    def _check(self, catalog: dict, rows: list[dict], revision: str) -> None:
        if not isinstance(revision, str) or not revision:
            raise ValueError("Provide the space catalog revision")
        if revision != self._revision(catalog, rows):
            raise LayoutConflictError("Spaces or displays changed. Reload before continuing.")

    def edit(self, revision: str, space_id: str | None, values: dict[str, Any] | None) -> dict:
        with self.displays.snapshot() as catalog:
            rows = self._read()
            self._check(catalog, rows, revision)
            if space_id is None:
                if values is None:
                    raise ValueError("Expected a new space")
                index, space_id = len(rows), uuid4().hex
            else:
                index = next((i for i, row in enumerate(rows) if row["id"] == space_id), -1)
                if index < 0:
                    raise KeyError(space_id)
            if values is None:
                del rows[index]
            else:
                if "id" in values:
                    raise ValueError("The engine assigns space IDs")
                row = _definition({**values, "id": space_id})
                _resolve(catalog, row)
                rows[index:index + 1] = [row]
            atomic_write_json(self.path, {"version": 1, "spaces": rows})
            self._generation = uuid4().hex
            result = self._catalog(catalog, rows)
            self.displays.manager.broadcast("spaces_update", {"revision": result["revision"]})
            return {**result, "space_id": space_id}
