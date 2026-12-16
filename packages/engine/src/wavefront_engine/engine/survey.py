"""A single timed beacon sequence across all the physical outputs of a saved space."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, TYPE_CHECKING

from .._async import drain
from .._legacy_calibration import calibration_layout_for
from ..devices import CalibrationLayout
from ..effects.beacons import RedBlueCodebook
from ..effects.registration import Model, register_displays
from ..rendering import RGB
from ..rendering.geometry import SpaceTransform
from .config import atomic_write_json
from .device_manager import ManagedDevice
from .displays import DisplayPlan
from .live_calibration import FixtureScan, _validate_frames
from .placement import LayoutConflictError

if TYPE_CHECKING:
    from .runtime import EngineRuntime, RuntimeTarget


@dataclass(slots=True)
class Route:
    target: RuntimeTarget
    device: ManagedDevice
    revision: int
    layout: CalibrationLayout
    codes: tuple[int, ...]


def bind(plan: DisplayPlan, targets: dict[str, RuntimeTarget]) -> tuple[list[Route], dict[str, Model]]:
    """One code per independently controlled address, even for reversed paired pixels."""
    models = {}
    display_for = {}
    local = {}
    for key, span in plan.spans:
        points = SpaceTransform((0, 0, 0)).place(plan.points[span])
        if len(points) > 1 and len(set(points)) < 4:
            raise ValueError("Scan each display first. A display has fewer than four distinct positions.")
        models[key] = Model({}, max(p[2] for p in points))
        for index, point in enumerate(points, span.start):
            display_for[index] = key
            local[index] = point
    routes = []
    address = 0
    for device_id, count, pairs in plan.routes:
        if len(pairs) != count or device_id not in targets:
            raise ValueError("A space scan requires complete, available outputs")
        target = targets[device_id]
        device = target._target
        assert isinstance(device, ManagedDevice)
        with device._state_lock:
            if device._closed or device._owner is not None or device.mode == "stream":
                raise LayoutConflictError("Pause playback on every display before scanning")
            stamp = device._control_revision
            if device.capabilities.pixel_count != count:
                raise LayoutConflictError("Display order changed. Reload the space.")
            # Raw address groups are before reversal. Areas without raw
            # wiring use logical order, just like a standalone fixture scan.
            wiring = calibration_layout_for(device.capabilities)
            layout = wiring or CalibrationLayout.one_to_one(count)
            reverse = wiring is not None and device.reverse
        slots = {slot: sample for sample, slot in pairs}
        codes = [0] * count
        for group in layout.addresses:
            logical = [count - 1 - s if reverse else s for s in group]
            samples = [slots[s] for s in logical]
            key = display_for[samples[0]]
            if any(display_for[i] != key for i in samples):
                raise ValueError("Paired outputs cannot span displays in a scan")
            for slot in logical:
                codes[slot] = address
            models[key].samples[address] = tuple(sum(axis)/len(samples) for axis in zip(*(local[i] for i in samples)))
            address += 1
        routes.append(Route(target, device, stamp, layout, tuple(codes)))
    if not 8 <= address <= 900:
        raise ValueError("Space scans support 8 to 900 independent channels")
    return routes, models


def replay_survey(data: dict) -> dict:
    """Reconstruct with anonymous display numbers in place of installation identifiers."""
    if not isinstance(data, dict) or data.get("format") != "space_scan_v1":
        raise ValueError("Expected a space scan")
    models = {str(i): Model({int(k): tuple(v) for k, v in row["samples"].items()}, row["height"])
              for i, row in enumerate(data["models"])}
    count = sum(len(m.samples) for m in models.values())
    return register_displays(_validate_frames(data["keyframes"], count), models, str(data["reference"]), data["height_m"])


class SpaceSurvey(FixtureScan):
    """Fit the existing local geometries. Only a later space edit may change placements."""

    @classmethod
    async def open(
        cls, engine: EngineRuntime, space_id: str, revision: str, reference: str, height_m: float, slot_ms: float,
    ) -> SpaceSurvey:
        if not all(isinstance(key, str) and key for key in (space_id, revision, reference)):
            raise ValueError("Choose a saved space and a reference display")
        if type(height_m) not in (int, float) or not .01 <= height_m <= 1000:
            raise ValueError("Enter the vertical distance between the lowest and highest lights in meters")
        targets = dict(engine.devices)
        plan = await engine.compile_space(space_id, revision=revision)
        keys = [key for key, _ in plan.spans]
        # The existing transforms must not bias the fitted transforms.
        local = await engine.compile_displays(keys)
        routes, models = await engine._call(lambda: bind(local, targets))
        if reference not in models or models[reference].height <= 1e-6:
            raise ValueError("Choose a reference display with measurable height")
        await engine.compile_space(space_id, revision=revision)
        engine.require_running()
        layouts = tuple(r.layout for r in routes)
        book = RedBlueCodebook(sum(layout.address_count for layout in layouts))
        scan = cls(routes[0].target, "Space", tuple(r.device for r in routes), revision, layouts, book, slot_ms)
        scan._deadline = scan._loop.time() + 120
        scan._routes = routes
        scan._models = models
        scan._space = space_id
        scan._reference = reference
        scan._height = float(height_m)
        return scan

    async def _write(self, frame: list[RGB], *, arm: bool = False, rearm: bool = False) -> None:
        if self._loop.time() >= self._deadline:
            raise ValueError("Scan timed out. Start a new scan.")

        async def deliver(route: Route) -> None:
            colors = [frame[i] for i in route.codes]

            def write(device: ManagedDevice) -> None:
                if device._control_revision != route.revision:
                    raise LayoutConflictError("Light control changed. Start a new scan.")
                device.scan_beacon(colors, self._source, arm=arm)
                route.revision = device._control_revision

            await route.target._run(write)

        # Drain every writer even when another output fails mid-handshake.
        results = await asyncio.gather(*(deliver(r) for r in self._routes), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def _solve(self, *, preview: bool) -> dict:
        return await asyncio.to_thread(register_displays, list(self._keyframes), self._models,
                                       self._reference, self._height, fast_preview=preview)

    async def _finish(self, release: asyncio.Task[None]) -> dict[str, Any]:
        await drain(release)
        if self._error is not None:
            raise self._error
        engine = self._target._engine
        await engine.compile_space(self._space, revision=self._revision)

        def archive() -> None:
            with engine._spaces.displays.snapshot() as catalog:
                rows = engine._spaces._read()
                engine._spaces._check(catalog, rows, self._revision)
                if not any(r["id"] == self._space for r in rows):
                    raise KeyError(self._space)
                if len(self._keyframes) >= 2:
                    data = {
                        "format": "space_scan_v1", "keyframes": self._keyframes,
                        "models": [dict(height=m.height, samples=m.samples) for m in self._models.values()],
                        "reference": list(self._models).index(self._reference), "height_m": self._height,
                    }
                    atomic_write_json(survey_file(engine, self._space), data)

        try:
            draft = await self._solve(preview=False)
        except (ValueError, ArithmeticError):
            await engine._call(archive)
            raise
        await engine._call(archive)
        return {**draft, "revision": self._revision, "space_id": self._space}


def survey_file(engine: EngineRuntime, space_id: str) -> Path:
    # Only called for IDs resolved by SpaceStore, which validates saved IDs.
    return engine.manager.data_dir / f"scan_space_{space_id}.json"


async def read_survey(engine: EngineRuntime, space_id: str) -> dict:
    await engine.compile_space(space_id)
    try:
        data = await engine._call(lambda: json.loads(survey_file(engine, space_id).read_bytes()))
    except FileNotFoundError as exc:
        raise KeyError("No saved survey") from exc
    if not isinstance(data, dict) or data.get("format") != "space_scan_v1":
        raise ValueError("Invalid space survey")
    return data
