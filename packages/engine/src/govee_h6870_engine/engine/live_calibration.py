"""One structured-light camera scan, independent of the camera and its transport."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from copy import deepcopy
import json
import logging
import math
import time
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from .._async import drain
from ..devices import CalibrationLayout
from ..effects.beacons import RedBlueCodebook
from ..effects.fixtures import MAX_FIXTURES, MIN_FIXTURES, solve_fixture_keyframes
from ..effects.mapper_sfm import CameraPathError, solve_sfm_keyframes
from ..rendering import RGB
from .camera_map import encode_layouts, replay_path
from .config import atomic_write_text
from .device_manager import ManagedDevice
from .display_runtime import ManagedDisplay
from .placement import LayoutConflictError

if TYPE_CHECKING:
    from .runtime import RuntimeTarget

_LOGGER = logging.getLogger(__name__)
_MAX_KEYFRAMES = 36


def _interval(value: float, *, minimum: int, default: int) -> int:
    if type(value) not in (float, int):
        return default
    try:
        return max(minimum, min(400, int(value)))
    except (ValueError, OverflowError):
        return default


def _observations(points: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    """Keep the strongest finite observation for each raw controller address."""
    best: dict[int, dict[str, Any]] = {}
    for item in points[:count * 2]:
        if not isinstance(item, dict) or type(item.get("index")) is not int:
            continue
        index = item["index"]
        if not 0 <= index < count:
            continue
        if any(type(item.get(key, 1.0)) not in (float, int) for key in ("u", "v", "conf")):
            continue
        try:
            u, v = float(item["u"]), float(item["v"])
            confidence = float(item.get("conf", 1.0))
        except (KeyError, OverflowError):
            continue
        if not all(map(math.isfinite, (u, v, confidence))):
            continue
        confidence = max(0.1, min(1.0, confidence))
        if index not in best or confidence >= best[index]["conf"]:
            best[index] = {
                "index": index, "u": max(-2.0, min(2.0, u)),
                "v": max(-1.0, min(2.0, v)), "conf": confidence,
            }
    return list(best.values())


def decode_replay(data: dict[str, Any]) -> tuple[tuple[CalibrationLayout, ...], list[dict[str, Any]]]:
    """Validate a versioned scan in its original raw address order for offline solving."""
    if not isinstance(data, dict) or data.get("format") != "live_video_sfm_v1":
        raise ValueError("Expected a live scan replay. Download the scan instead of the map.")
    raw = data.get("calibration_layouts")
    frames = data.get("keyframes")
    if not isinstance(raw, list) or not raw or not all(isinstance(item, dict) for item in raw):
        raise ValueError("Missing scan layouts")
    layouts = tuple(CalibrationLayout(item.get("pixel_count"), item.get("addresses")) for item in raw)
    size = sum(layout.address_count for layout in layouts)
    return layouts, _validate_frames(frames, size)


def _validate_frames(frames: Any, size: int) -> list[dict[str, Any]]:
    if not isinstance(frames, list) or not 2 <= len(frames) <= _MAX_KEYFRAMES:
        raise ValueError("Invalid number of scan keyframes")
    clean = []
    for frame in frames:
        if not isinstance(frame, dict) or type(frame.get("burst")) is not int:
            raise ValueError("Invalid scan burst")
        aspect, points = frame.get("aspect"), frame.get("points")
        if type(aspect) not in (int, float) or not 0.4 <= aspect <= 3 or not isinstance(points, list):
            raise ValueError("Invalid scan frame")
        observations = _observations(points, size)
        if len(observations) < 6 or observations != points:
            raise ValueError("Invalid or duplicate scan observations")
        clean.append({"burst": frame["burst"], "aspect": aspect, "points": observations})
    return clean


def replay_fixtures(data: dict[str, Any]) -> dict[str, Any]:
    """Re-solve anonymized observations without connecting to a driver."""
    if not isinstance(data, dict):
        raise ValueError("Invalid fixture replay")
    count = data.get("count")
    if data.get("format") != "fixture_scan_v1" or type(count) is not int or not MIN_FIXTURES <= count <= MAX_FIXTURES:
        raise ValueError("Invalid fixture replay")
    return solve_fixture_keyframes(_validate_frames(data.get("keyframes"), count), count)


def read_replay(current: ManagedDevice | ManagedDisplay) -> dict[str, Any]:
    """Check membership and wiring under the registration lock. Never export device IDs."""
    path = replay_path(current.map_file)
    if not path.is_file():
        raise KeyError("No saved live scan")
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("outcome") not in ("solved", "rejected")
            or not isinstance(data.get("captured_at"), str)):
        raise ValueError("Invalid scan metadata")
    if isinstance(current, ManagedDevice) and data.get("format") == "fixture_scan_v1":
        outputs = current.fixture_outputs()
        if data.get("outputs") != list(outputs):
            raise ValueError("The last scan used a different channel order")
        return {
            "format": "fixture_scan_v1", "captured_at": data["captured_at"], "outcome": data["outcome"],
            "count": len(outputs), "keyframes": _validate_frames(data.get("keyframes"), len(outputs)),
        }
    members = current.calibration_members()
    layouts, frames = decode_replay(data)
    if (data.get("member_ids") != [d.id for d in members]
            or layouts != tuple(d.calibration_layout() for d in members)):
        raise ValueError("The last scan used a different strand order or layout")
    return {
        "format": data["format"], "captured_at": data["captured_at"], "outcome": data["outcome"],
        "keyframes": frames, "calibration_layouts": encode_layouts(layouts),
    }


class LiveCalibrationSession:
    """Use a target's live_calibration context to start one scan on the runtime loop."""

    result_type = "saved"

    def __init__(
        self, target: RuntimeTarget, name: str, members: tuple[ManagedDevice, ...],
        revision: int | str, layouts: tuple[CalibrationLayout, ...], codebook: RedBlueCodebook, slot_ms: float,
    ) -> None:
        self._target = target
        self._name = name
        self._members = members
        self._revision = revision
        self._layouts = layouts
        self._led_count = sum(layout.pixel_count for layout in layouts)
        self._codebook = codebook
        self._slot_ms = _interval(slot_ms, minimum=120, default=185)
        self._loop = asyncio.get_running_loop()
        self._source = f"mapper_live:{uuid4()}"
        self._keyframes: list[dict[str, Any]] = []
        self._keyframe_version = 0
        self._views: dict[int, int] = {}
        self._updates: dict[str, dict[str, Any]] = {}
        self._ready = asyncio.Event()
        self._error: Exception | None = None
        self._closing: asyncio.Task[None] | None = None
        self._preview: asyncio.Task[None] | None = None
        self._final: asyncio.Task[dict[str, Any]] | None = None
        self._beacon = asyncio.create_task(self._run_beacons(), name="live-mapper-beacon")

    @classmethod
    async def _start(cls, target: RuntimeTarget, slot_ms: float) -> LiveCalibrationSession:
        def prepare(
            current: ManagedDevice | ManagedDisplay,
        ) -> tuple[str, tuple[ManagedDevice, ...], int, tuple[CalibrationLayout, ...], RedBlueCodebook]:
            members = current.calibration_members()
            layouts = tuple(d.calibration_layout() for d in members)
            addresses = sum(layout.address_count for layout in layouts)
            if addresses < 6 or sum(layout.pixel_count for layout in layouts) < 10:
                raise ValueError("Live calibration requires at least 6 scan addresses and 10 logical LEDs")
            book = RedBlueCodebook(addresses)
            return current.name, members, current._calibration_revision, layouts, book

        name, members, revision, layouts, book = await target._run(prepare)
        # Shutdown may have started while the worker was building the codebook.
        target._engine.require_running()
        return cls(target, name, members, revision, layouts, book, slot_ms)

    @property
    def active(self) -> bool:
        return self._closing is None

    @property
    def info(self) -> dict[str, Any]:
        """Return a detached description of the beacon sequence for the camera."""
        return {
            "target_name": self._name,
            "led_count": self._led_count,
            "razer_count": self._codebook.count,
            "calibration_counts": [layout.address_count for layout in self._layouts],
            "strand_count": len(self._members),
            "slot_ms": self._slot_ms,
            "codebook": self._codebook.to_client_dict(),
        }

    def _publish(self, channel: str, event: dict[str, Any]) -> None:
        # Timing and preview data go stale. Keep only the newest of each
        # if the camera application falls behind or does not read events.
        self._updates[channel] = event
        self._ready.set()

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        """Yield slot timing, previews and terminal errors to a single consumer."""
        while True:
            if self._loop is not asyncio.get_running_loop():
                raise RuntimeError("Use the scan on the loop that started it")
            if self._updates:
                yield self._updates.pop(next(iter(self._updates)))
            elif self._closing is not None and self._closing.done():
                return
            else:
                self._ready.clear()
                await self._ready.wait()

    def set_speed(self, slot_ms: float) -> None:
        """Adjust subsequent beacon slots to between 110 and 400 ms."""
        self._target._engine.require_running()
        self._slot_ms = _interval(slot_ms, minimum=110, default=self._slot_ms)

    def submit_keyframe(
        self, points: list[dict[str, Any]], *, aspect: float = 4 / 3, burst: int | None = None,
    ) -> dict[str, Any] | None:
        """Return coverage for a usable view. Ignore incomplete or late detections."""
        self._target._engine.require_running()
        if not self.active or not isinstance(points, list) or len(points) < 6:
            return None
        if type(aspect) not in (float, int) or (burst is not None and type(burst) is not int):
            return None
        try:
            aspect = float(aspect)
            if not math.isfinite(aspect):
                return None
        except OverflowError:
            return None
        clean = _observations(points, self._codebook.count)
        if len(clean) < 6:
            return None
        if burst is None:
            burst = self._keyframe_version
        self._keyframe_version += 1
        self._keyframes.append({"burst": burst, "aspect": max(0.4, min(3.0, aspect)), "points": clean})
        if len(self._keyframes) > _MAX_KEYFRAMES:
            self._keyframes.pop(len(self._keyframes) // 2)
        for item in clean:
            index = item["index"]
            self._views[index] = self._views.get(index, 0) + 1
        if len(self._keyframes) >= 2 and (self._preview is None or self._preview.done()):
            self._preview = asyncio.create_task(self._run_preview(), name="live-mapper-preview")
        return {
            "keyframes": len(self._keyframes), "points_in_keyframe": len(clean),
            "unique_razer": len(self._views), "multi_view_razer": sum(n >= 2 for n in self._views.values()),
            "led_views": dict(self._views),
        }

    async def _solve(self, *, preview: bool) -> dict[str, Any]:
        # Solving is pure CPU work on a snapshot. Cancelling the await drops
        # its result even if the worker is already running.
        return await asyncio.to_thread(
            solve_sfm_keyframes, list(self._keyframes), count=self._led_count,
            layouts=self._layouts, fast_preview=preview,
        )

    async def _run_preview(self) -> None:
        while self.active:
            version = self._keyframe_version
            try:
                solved = await self._solve(preview=True)
                self._publish("preview", {"type": "preview_3d", "map": solved})
            except ValueError as exc:
                status = {"type": "preview_status", "message": str(exc)}
                if isinstance(exc, CameraPathError):
                    status["reason"] = "camera_path"
                self._publish("preview", status)
            except Exception:
                _LOGGER.debug("Live camera preview skipped", exc_info=True)
            # Coalesce views received during this solve into one follow-up,
            # even if the camera stops sending or the view count hit its cap.
            if version == self._keyframe_version:
                return

    def _check_layouts(self, current: ManagedDevice | ManagedDisplay) -> None:
        if isinstance(current, ManagedDisplay):
            current.calibration_members(self._members)
        if tuple(d.calibration_layout() for d in self._members) != self._layouts:
            raise ValueError("Calibration layout changed during the scan. Start a new scan.")

    async def _write(self, frame: list[RGB], *, arm: bool = False, rearm: bool = False) -> None:
        def write(current: ManagedDevice | ManagedDisplay) -> None:
            self._check_layouts(current)
            if isinstance(current, ManagedDisplay):
                current.mapper_show_colors(
                    frame, arm=arm, source=self._source, rearm=rearm, expected_members=self._members,
                )
            else:
                current.mapper_show_colors(frame, arm=arm, source=self._source, rearm=rearm)

        # Runtime calls drain accepted writes even on cancellation.
        await self._target._run(write)

    async def _run_beacons(self) -> None:
        from .runtime import EngineNotRunningError

        total = self._codebook.total_frames
        burst = 0
        next_tick = self._loop.time()
        try:
            while self.active:
                for slot in range(total):
                    frame = self._codebook.frame_colors_for_slot(slot)
                    first = burst == 0 and slot == 0
                    await self._write(frame, arm=first, rearm=not first and slot == 0 and burst % 4 == 0)
                    now = self._loop.time()
                    if first:
                        next_tick = now
                    self._publish("slot", {
                        "type": "slot", "burst": burst, "slot": slot, "total_slots": total,
                        "slot_ms": self._slot_ms, "server_ms": round(now * 1000, 1),
                    })
                    next_tick = max(now + 0.06, next_tick + self._slot_ms / 1000)
                    if next_tick - now >= 0.08:
                        await asyncio.sleep(0.025)
                        await self._write(frame)
                    remaining = next_tick - self._loop.time()
                    if remaining > 0.005:
                        await asyncio.sleep(remaining)
                burst += 1
        except EngineNotRunningError:
            self._begin_close()
        except Exception as exc:
            self._error = exc
            self._begin_close()

    def _begin_close(self) -> asyncio.Task[None]:
        if self._closing is None:
            self._updates.clear()
            for task in (self._beacon, self._preview):
                if task is not None and task is not asyncio.current_task():
                    task.cancel()
            self._closing = asyncio.create_task(self._release(), name="live-mapper-release")
        return self._closing

    async def _release(self) -> None:
        try:
            await self._release_members()
            if self._error is not None:
                message = str(self._error)
                if isinstance(self._error, KeyError):
                    message = "Calibration target has been removed."
                self._publish("error", {"type": "error", "message": message})
        finally:
            self._ready.set()

    async def _release_members(self) -> None:
        children = [task for task in (self._beacon, self._preview) if task is not None]
        await asyncio.gather(*children, return_exceptions=True)
        # Release the exact registrations armed at start, even after a display
        # edit, a failed first write, or shutdown closing runtime admission.
        results = await asyncio.gather(*(
            asyncio.to_thread(device.release_realtime_source, self._source) for device in self._members
        ), return_exceptions=True)
        for device, result in zip(self._members, results):
            if isinstance(result, OSError):
                # The lease has been released. A transient failure to restore
                # the previous lighting state does not invalidate camera data.
                _LOGGER.warning("Lighting restore failed for %s after calibration: %s", device.id, result)
            elif isinstance(result, Exception) and self._error is None:
                self._error = result

    def _begin_cancel(self) -> asyncio.Task[None]:
        release = self._begin_close()
        if self._final is not None and not self._final.done() and not self._final.cancelling():
            self._final.cancel()
        return release

    async def cancel(self) -> None:
        """Stop emitting frames and discard any outstanding solve. Safe to repeat."""
        if self._loop is not asyncio.get_running_loop():
            raise RuntimeError("Use the scan on the loop that started it")
        release = self._begin_cancel()
        if self._final is not None and not self._final.done():
            await drain(asyncio.gather(release, self._final, return_exceptions=True))
        else:
            await drain(release)

    async def finish(self) -> dict[str, Any]:
        """Release original outputs, then finish this scan exactly once."""
        self._target._engine.require_running()
        if not self.active:
            raise ValueError("No active scan session.")
        release = self._begin_close()
        self._final = asyncio.create_task(self._finish(release), name="live-mapper-solve")
        return await self._final

    async def _finish(self, release: asyncio.Task[None]) -> dict[str, Any]:
        await drain(release)
        if self._error is not None:
            raise self._error

        def archive(current: ManagedDevice | ManagedDisplay, outcome: str) -> None:
            self._check_layouts(current)
            if current._calibration_revision != self._revision:
                raise ValueError("Calibration changed during the scan. Start a new scan.")
            if len(self._keyframes) < 2:
                return
            replay = {
                "format": "live_video_sfm_v1",
                "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "outcome": outcome,
                "member_ids": [d.id for d in self._members],
                "calibration_layouts": encode_layouts(self._layouts),
                "keyframes": self._keyframes,
            }
            atomic_write_text(replay_path(current.map_file), json.dumps(replay, separators=(",", ":")))

        try:
            solved = await self._solve(preview=False)
        except (ValueError, OverflowError):
            # Preserve a failed solve for diagnostics without replacing the active map.
            await self._target._run(lambda current: archive(current, "rejected"))
            raise

        def commit(current: ManagedDevice | ManagedDisplay) -> dict[str, Any]:
            archive(current, "solved")
            if isinstance(current, ManagedDisplay):
                return deepcopy(current.mapper_save_result(solved, expected_members=self._members))
            return deepcopy(current.mapper_save_result(solved))

        return await self._target._run(commit)


class FixtureScan(LiveCalibrationSession):
    """Capture individually addressable channels using the normal RGB stream."""

    result_type = "draft"
    _revision: str

    @classmethod
    async def start(cls, target: RuntimeTarget, revision: str, slot_ms: float) -> FixtureScan:
        if not isinstance(revision, str) or not revision:
            raise ValueError("Provide the current layout revision")

        def prepare(current: ManagedDevice | ManagedDisplay) -> tuple[ManagedDevice, int]:
            if not isinstance(current, ManagedDevice):
                raise ValueError("Choose an individual area display")
            with current._state_lock:
                count = len(current.fixture_outputs(revision))
                if not MIN_FIXTURES <= count <= MAX_FIXTURES:
                    raise ValueError(f"Standalone capture supports {MIN_FIXTURES} to {MAX_FIXTURES} channels")
                if current._owner is not None or current.mode == "stream":
                    raise LayoutConflictError("Pause playback before scanning the lights")
            return current, count

        device, count = await target._run(prepare)
        target._engine.require_running()
        scan = cls(target, device.name, (device,), revision, (CalibrationLayout.one_to_one(count),),
                   RedBlueCodebook(count), slot_ms)
        scan._deadline = scan._loop.time() + 120
        return scan

    async def _write(self, frame: list[RGB], *, arm: bool = False, rearm: bool = False) -> None:
        if self._loop.time() >= self._deadline:
            raise ValueError("Scan timed out. Start a new scan.")
        device, = self._members
        await self._target._run(lambda _: device.fixture_beacon(frame, self._revision, self._source, arm=arm))

    def submit_keyframe(
        self, points: list[dict[str, Any]], *, aspect: float = 4 / 3, burst: int | None = None,
    ) -> dict[str, Any] | None:
        if (type(burst) is not int or burst < 0 or
                (self._keyframes and burst <= self._keyframes[-1]["burst"])):
            return None
        return super().submit_keyframe(points, aspect=aspect, burst=burst)

    async def _solve(self, *, preview: bool) -> dict[str, Any]:
        return await asyncio.to_thread(
            solve_fixture_keyframes, list(self._keyframes), self._led_count, fast_preview=preview,
        )

    async def _finish(self, release: asyncio.Task[None]) -> dict[str, Any]:
        await drain(release)
        if self._error is not None:
            raise self._error
        device, = self._members

        def archive(outcome: str) -> None:
            ids = device.fixture_outputs(self._revision)
            if len(self._keyframes) >= 2:
                atomic_write_text(replay_path(device.map_file), json.dumps({
                    "format": "fixture_scan_v1", "outputs": list(ids), "outcome": outcome,
                    "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "keyframes": self._keyframes,
                }, separators=(",", ":")))

        try:
            draft = await self._solve(preview=False)
        except (ValueError, ArithmeticError):
            await self._target._run(lambda _: archive("rejected"))
            raise
        await self._target._run(lambda _: archive("solved"))
        return {**draft, "revision": self._revision}
