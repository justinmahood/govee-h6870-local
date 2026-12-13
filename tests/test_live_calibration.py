"""Live camera calibration with the base engine, without an HTTP server."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig, EngineRuntime, LiveCalibrationSession
from govee_h6870.protocol import LED_COUNT, RAZER_COUNT

SOLVER = "govee_h6870.engine.live_calibration.solve_sfm_keyframes"


def solved(*_args, count, **_kwargs):
    return {"led_count": count, "leds": [{"x": 1, "y": 2, "z": 3}] * count}


async def next_event(scan, kind):
    async with asyncio.timeout(3):
        async for event in scan.events():
            if event["type"] == kind:
                return event
    raise AssertionError(f"Scan ended before {kind}")


class TestLiveCalibration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        client = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        client.return_value.get_status.return_value = {"onOff": 0}
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.engine = await self.enterAsyncContext(EngineRuntime(EngineConfig(
            data_dir=directory, auto_discover=False,
            devices=[{"ip": "192.0.2.1"}, {"ip": "192.0.2.2"}],
        )))
        self.left, self.right = self.engine.devices.values()
        self.device = self.engine.manager.devices[self.left.id]
        self.group = await self.engine.create_group(name="Pair", member_ids=list(self.engine.devices))

    async def test_beacons_observations_preview_and_single_commit(self):
        def solve(views, *, count, strand_count, fast_preview):
            if fast_preview:
                raise ValueError("Move the camera")
            self.assertIsNone(self.device._owner)
            self.assertEqual(strand_count, 2)
            self.assertEqual(views[0]["points"][0], {"index": 0, "u": 2, "v": -1, "conf": 1})
            return solved(count=count)

        points = [{"index": i, "u": i / 10, "v": 0.5} for i in range(6)]
        points.extend([{"index": 0, "u": 4, "v": -2, "conf": 2}, {"index": 0, "u": 1, "v": 0, "conf": 0.4}])
        points.extend([{"index": 6, "u": float("inf"), "v": 1}, {"index": 500, "u": 0, "v": 0}])
        with patch(SOLVER, side_effect=solve) as solver:
            async with self.group.live_calibration(slot_ms=1) as scan:
                self.assertIsInstance(scan, LiveCalibrationSession)
                self.assertEqual(scan.info["slot_ms"], 120)
                self.assertEqual(scan.info["led_count"], 2 * LED_COUNT)
                scan.info["codebook"].clear()
                self.assertEqual(scan.info["codebook"]["count"], 2 * RAZER_COUNT)
                scan.set_speed(1000)
                self.assertEqual((await next_event(scan, "slot"))["slot_ms"], 400)
                self.assertIsNone(scan.submit_keyframe(points[:5]))
                self.assertIsNone(scan.submit_keyframe(points, aspect=float("nan")))
                first = scan.submit_keyframe(points)
                first["led_views"].clear()
                second = scan.submit_keyframe(points)
                self.assertEqual(second["multi_view_razer"], 6)
                self.assertEqual(second["led_views"][0], 2)
                points[6].clear()
                status = await next_event(scan, "preview_status")
                self.assertEqual(status["message"], "Move the camera")
                saved = await scan.finish()
                self.assertEqual(saved["member_ids"], list(self.engine.devices))
                self.assertIsNone(await anext(scan.events(), None))
                with self.assertRaisesRegex(ValueError, "No active"):
                    await scan.finish()
            self.assertEqual(solver.call_count, 2)
        self.assertEqual((await self.group.map_info())["source"], "joint_camera")

    async def test_preview_does_not_block_cancel_or_publish_after_exit(self):
        entered, resume = threading.Event(), threading.Event()

        def preview(*args, **kwargs):
            entered.set()
            resume.wait(5)
            return solved(*args, **kwargs)

        with patch(SOLVER, preview):
            try:
                async with self.left.live_calibration() as scan:
                    await next_event(scan, "slot")
                    for _ in range(2):
                        scan.submit_keyframe([{"index": i, "u": 0, "v": i / 10} for i in range(6)])
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    await asyncio.wait_for(scan.cancel(), 1)
                    self.assertFalse(scan.active)
                    self.assertIsNone(self.device._owner)
            finally:
                resume.set()
        self.assertIsNone(await anext(scan.events(), None))
        self.assertFalse(self.device.map_file.exists())

    async def test_failed_first_frame_releases_before_reporting_error(self):
        with patch.object(self.device._output, "write_calibration", side_effect=OSError("offline")):
            async with self.left.live_calibration() as scan:
                error = await next_event(scan, "error")
                self.assertIn("offline", error["message"])
                self.assertFalse(scan.active)
                self.assertIsNone(self.device._owner)
                self.assertFalse(self.device._hw_brightness_dimmed)
                self.assertIsNone(scan.submit_keyframe([]))

    async def test_reset_or_cancel_during_solve_cannot_commit(self):
        for cancel in (False, True):
            entered, resume = threading.Event(), threading.Event()

            def delayed(*args, **kwargs):
                entered.set()
                resume.wait(5)
                return solved(*args, **kwargs)

            with patch(SOLVER, delayed):
                async with self.left.live_calibration() as scan:
                    await next_event(scan, "slot")
                    finish = asyncio.create_task(scan.finish())
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                        if cancel:
                            await asyncio.wait_for(scan.cancel(), 1)
                        else:
                            await self.left.reset_calibration(clear_saved=True)
                    finally:
                        resume.set()
                    with self.assertRaises(asyncio.CancelledError if cancel else ValueError):
                        await finish
                    self.assertFalse(self.device.map_file.exists())

    async def test_shutdown_waits_for_an_accepted_write_before_release_and_close(self):
        entered, resume = threading.Event(), threading.Event()
        original = self.device.mapper_show_colors
        released = []

        def delayed(*args, **kwargs):
            original(*args, **kwargs)
            entered.set()
            resume.wait(5)

        release = self.device.release_realtime_source

        def record(source):
            if source.startswith("mapper_live:"):
                released.append((resume.is_set(), self.device._closed))
            return release(source)

        with (
            patch.object(self.device, "mapper_show_colors", delayed),
            patch.object(self.device, "release_realtime_source", record),
        ):
            async with self.left.live_calibration() as scan:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                stop = asyncio.create_task(self.engine.stop())
                try:
                    async with asyncio.timeout(2):
                        while scan.active:
                            await asyncio.sleep(0)
                    self.assertFalse(stop.done())
                    self.assertFalse(released)
                finally:
                    resume.set()
                await asyncio.wait_for(stop, 2)
                self.assertTrue(self.device._closed)
                self.assertEqual(released, [(True, False)])
        self.assertFalse(self.engine._scans)

    async def test_start_rejects_unsupported_and_expired_registrations(self):
        virtual = await self.engine.add_device({"driver": "virtual", "device_id": "desk", "pixel_count": 12})
        with self.assertRaisesRegex(ValueError, "calibration"):
            async with virtual.live_calibration():
                self.fail("unsupported scan started")
        await self.left.remove()
        with self.assertRaises(KeyError):
            async with self.left.live_calibration():
                self.fail("expired scan started")
        self.assertFalse(self.engine._scans)
