"""Engine-owned, local display coordinates. Driver defaults remain immutable."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..devices import DisplayLayout
from ..effects.fixtures import MIN_FIXTURES, MAX_FIXTURES
from ..rendering import Point3D
from .config import atomic_write_json


class LayoutConflictError(ValueError):
    """An editor is using an obsolete registration, output order or revision."""


class DisplayPlacement:
    """The device lock guards edits. Files and defaults always use physical outputs."""

    def __init__(self, directory: Path, device_id: str, driver: str, layout: DisplayLayout) -> None:
        self.path = directory / f"layout_{device_id}.json"
        self.identity = {"version": 1, "device_id": device_id, "driver": driver, "kind": layout.kind}
        self.layout = layout
        self.revision = uuid4().hex
        self.stale = False
        self.saved: tuple[Point3D, ...] | None = None
        try:
            raw = json.loads(self.path.read_bytes())
            if not isinstance(raw, dict) or any(
                type(raw.get(k)) is not type(v) or raw.get(k) != v for k, v in self.identity.items()
            ):
                raise ValueError("Different display")
            positions = raw.get("positions")
            if not isinstance(positions, dict) or positions.keys() != set(layout.output_ids):
                raise ValueError("Different outputs")
            ordered = tuple(positions[key] for key in layout.output_ids)
            self.saved = DisplayLayout(layout.kind, ordered).points
        except FileNotFoundError:
            pass
        except (ValueError, OSError, RecursionError):
            self.stale = True
            logging.getLogger(__name__).warning("Ignoring invalid or incompatible display layout %s", self.path)

    def points(self, reverse: bool) -> list[Point3D]:
        positions = self.saved or self.layout.points
        return list(reversed(positions)) if reverse else list(positions)

    def info(self, reverse: bool) -> dict[str, Any]:
        labels = self.layout.labels or tuple(f"Output {i + 1}" for i in range(len(self.layout.points)))
        return {"revision": self.revision, "stale": self.stale,
                "fixture_scan": self.layout.kind == "area" and MIN_FIXTURES <= len(labels) <= MAX_FIXTURES,
                "labels": list(reversed(labels)) if reverse else list(labels)}

    def edit(self, revision: str, points: list | tuple | None, reverse: bool) -> None:
        if revision != self.revision:
            raise LayoutConflictError("The layout changed. Reload the map before editing.")
        if points is None:
            self.path.unlink(missing_ok=True)
            self.saved = None
        else:
            if self.stale:
                raise LayoutConflictError("Discard the incompatible saved layout before editing.")
            if not isinstance(points, (list, tuple)) or len(points) != len(self.layout.points):
                raise ValueError("Provide one position for every output")
            ordered = DisplayLayout(self.layout.kind, points).points
            physical = ordered[::-1] if reverse else ordered
            positions = dict(zip(self.layout.output_ids, physical, strict=True))
            atomic_write_json(self.path, {**self.identity, "positions": positions})
            self.saved = physical
        self.stale = False
        self.revision = uuid4().hex
