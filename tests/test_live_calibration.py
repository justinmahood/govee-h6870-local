"""Live camera calibration with the base engine, without an HTTP server."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from govee_h6870.engine import (
    CalibrationLayout, DeviceCapabilities, DisplayLayout, DriverRegistry, EngineConfig, EngineRuntime,
    LayoutConflictError, LiveCalibrationSession,
)
from govee_h6870.engine.camera_map import replay_path
from govee_h6870.effects.mapper_sfm import CameraPathError
from govee_h6870.outputs import VirtualDriver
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
        client = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        client.return_value.get_status.return_value = {"onOff": 0}
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.engine = await self.enterAsyncContext(EngineRuntime(EngineConfig(
            data_dir=directory, auto_discover=False,
            devices=[{"ip": "192.0.2.1"}, {"ip": "192.0.2.2"}],
        )))
        self.left, self.right = self.engine.devices.values()
        self.device = self.engine.manager.devices[self.left.id]
        self.display = await self.engine.assemble_display(name="Pair", member_ids=list(self.engine.devices))

    async def test_beacons_observations_preview_and_single_commit(self):
        def solve(views, *, count, layouts, fast_preview):
            if fast_preview:
                raise ValueError("Move the camera")
            self.assertIsNone(self.device._owner)
            self.assertEqual([layout.address_count for layout in layouts], [243, 243])
            self.assertEqual(views[0]["points"][0], {"index": 0, "u": 2, "v": -1, "conf": 1})
            return solved(count=count)

        points = [{"index": i, "u": i / 10, "v": 0.5} for i in range(6)]
        points.extend([{"index": 0, "u": 4, "v": -2, "conf": 2}, {"index": 0, "u": 1, "v": 0, "conf": 0.4}])
        points.extend([{"index": 6, "u": float("inf"), "v": 1}, {"index": 500, "u": 0, "v": 0}])
        with patch(SOLVER, side_effect=solve) as solver:
            async with self.display.live_calibration(slot_ms=1) as scan:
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
        self.assertEqual((await self.display.map_info())["source"], "joint_camera")
        record = await self.display.calibration_replay()
        self.assertEqual(record["keyframes"][0]["points"][0], {"index": 0, "u": 2, "v": -1, "conf": 1})
        self.assertNotIn("member_ids", record)
        await self.display.update_config({"member_ids": list(self.engine.devices)[::-1]})
        with self.assertRaisesRegex(ValueError, "strand order"):
            await self.display.calibration_replay()

    async def test_rejected_finish_preserves_map_and_archives_only_bounded_solver_input(self):
        self.device.mapper_save_result(solved(count=LED_COUNT))
        original = self.device.map_file.read_bytes()
        points = [{"index": i, "u": i / 10, "v": 0.5, "unused": "omit"} for i in range(9)]
        with patch(SOLVER, side_effect=CameraPathError("Camera position jumped")):
            async with self.left.live_calibration() as scan:
                for burst in range(44):
                    scan.submit_keyframe(points, burst=burst, aspect=1.5)
                self.assertEqual((await next_event(scan, "preview_status"))["reason"], "camera_path")
                with self.assertRaisesRegex(ValueError, "jumped"):
                    await scan.finish()
        self.assertEqual(self.device.map_file.read_bytes(), original)
        data = await self.left.calibration_replay()
        self.assertEqual(data["outcome"], "rejected")
        self.assertEqual(len(data["keyframes"]), 36)
        self.assertEqual(data["keyframes"][-1]["burst"], 43)
        self.assertNotIn("unused", data["keyframes"][0]["points"][0])
        async with self.left.live_calibration() as scan:
            scan.submit_keyframe(points)
            scan.submit_keyframe(points)
            await scan.cancel()
        self.assertEqual(await self.left.calibration_replay(), data)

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
                if kwargs.get("fast_preview"):
                    raise ValueError("Preview skipped")
                entered.set()
                resume.wait(5)
                return solved(*args, **kwargs)

            with patch(SOLVER, delayed):
                async with self.left.live_calibration() as scan:
                    await next_event(scan, "slot")
                    for burst in range(2):
                        scan.submit_keyframe([{"index": i, "u": i / 10, "v": 0.4} for i in range(8)])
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
                    with self.assertRaises(KeyError):
                        await self.left.calibration_replay()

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

    async def test_too_few_addresses_or_logical_leds_never_arm(self):
        for layout in (CalibrationLayout.one_to_one(9), CalibrationLayout(10, tuple((i, i + 5) for i in range(5)))):
            caps = DeviceCapabilities(layout.pixel_count, calibration_layout=layout)
            with (
                self.subTest(layout=layout),
                patch.object(self.device._output, "capabilities", caps),
                patch.object(self.device._output, "prepare_calibration") as arm,
                patch.object(self.device._output, "write_calibration") as write,
            ):
                with self.assertRaisesRegex(ValueError, "at least"):
                    async with self.left.live_calibration():
                        self.fail("scan started")
                arm.assert_not_called()
                write.assert_not_called()
                self.assertIsNone(self.device._owner)

    async def test_count_only_nonstandard_device_rejects_patterns_before_arming(self):
        with (
            patch.object(self.device._output, "capabilities", DeviceCapabilities(250, 100)),
            patch.object(self.device._output, "prepare_calibration") as arm,
            patch.object(self.device._output, "write_calibration") as write,
        ):
            self.assertEqual((await self.left.snapshot())["capabilities"]["calibration_pixel_count"], 0)
            for mode in ("off", "single", "all"):
                with self.assertRaisesRegex(ValueError, "layout"):
                    await self.left.show_calibration_pattern(mode, arm=True)
            with self.assertRaisesRegex(ValueError, "layout"):
                self.device.mapper_show_colors([(0, 0, 0)] * 100, arm=True)
            arm.assert_not_called()
            write.assert_not_called()
            self.assertIsNone(self.device._owner)

    async def test_rewiring_stops_beacons_and_invalidates_live_and_fixed_solves(self):
        old = self.device.calibration_layout()
        rewired = CalibrationLayout(old.pixel_count, old.addresses[::-1])
        replacement = DeviceCapabilities(old.pixel_count, calibration_layout=rewired)
        driver = self.device._output
        async with self.left.live_calibration() as scan:
            await next_event(scan, "slot")
            with patch.object(driver, "capabilities", replacement):
                self.assertIn("layout changed", (await next_event(scan, "error"))["message"])
        self.assertIsNone(self.device._owner)

        def change_layout(*args, **kwargs):
            driver.capabilities = replacement
            return solved(count=old.pixel_count)

        with patch.object(driver, "capabilities", driver.capabilities), patch(SOLVER, change_layout):
            async with self.left.live_calibration() as scan:
                with self.assertRaisesRegex(ValueError, "layout changed"):
                    await scan.finish()
        self.assertFalse(self.device.map_file.exists())
        with (
            patch.object(driver, "capabilities", driver.capabilities),
            patch("govee_h6870.engine.device_manager.triangulate_captures", change_layout),
            self.assertRaisesRegex(ValueError, "changed during solve"),
        ):
            await self.left.solve_calibration()
        self.assertFalse(self.device.map_file.exists())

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

    async def test_stop_before_first_beacon_ends_events_cleanly(self):
        with patch.object(self.device, "mapper_show_colors") as write:
            async with self.left.live_calibration() as scan:
                await self.engine.stop()
                self.assertIsNone(await anext(scan.events(), None))
            write.assert_not_called()

    async def test_stop_between_slots_wakes_reader_without_error(self):
        async with self.left.live_calibration(slot_ms=400) as scan:
            await next_event(scan, "slot")
            waiting = asyncio.create_task(anext(scan.events(), None))
            await asyncio.sleep(0)
            await self.engine.stop()
            self.assertIsNone(await asyncio.wait_for(waiting, 2))
            self.assertIsNone(self.device._owner)

    async def test_inflight_preview_catches_up_even_at_view_cap(self):
        entered, resume = threading.Event(), threading.Event()
        observed = []

        def preview(views, **kwargs):
            observed.append((len(views), views[-1]["burst"]))
            entered.set()
            resume.wait(5)
            return {"burst": views[-1]["burst"]}

        points = [{"index": i, "u": 0, "v": i / 10} for i in range(6)]
        with patch(SOLVER, preview):
            async with self.left.live_calibration() as scan:
                try:
                    for _ in range(36):
                        scan.submit_keyframe(points)
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    for _ in range(3):
                        progress = scan.submit_keyframe(points)
                    self.assertEqual(progress["keyframes"], 36)
                    self.assertEqual(progress["led_views"][0], 39)
                finally:
                    resume.set()
                await asyncio.wait_for(scan._preview, 2)
                self.assertEqual(observed, [(36, 35), (36, 38)])
                self.assertEqual((await next_event(scan, "preview_3d"))["map"], {"burst": 38})

    async def test_strict_numeric_inputs_and_loop_ownership(self):
        points = [{"index": i, "u": 0, "v": i / 10} for i in range(6)]
        async with self.left.live_calibration(slot_ms=True) as scan:
            scan.set_speed(False)
            self.assertEqual(scan.info["slot_ms"], 185)
            for invalid in ({"index": True}, {"index": 1.5}, {"u": False}, {"v": True}, {"conf": True}):
                self.assertIsNone(scan.submit_keyframe([points[0], {**points[1], **invalid}, *points[2:]]))
            self.assertIsNone(scan.submit_keyframe(points, aspect=True))
            self.assertIsNone(scan.submit_keyframe(points, burst=False))

            async def foreign():
                for call in (scan.cancel, scan.finish):
                    with self.assertRaisesRegex(RuntimeError, "loop"):
                        await call()
                with self.assertRaisesRegex(RuntimeError, "loop"):
                    await anext(scan.events())
                with self.assertRaisesRegex(RuntimeError, "loop"):
                    scan.submit_keyframe(points)

            await asyncio.to_thread(asyncio.run, foreign())
            self.assertTrue(scan.active)

    async def test_transient_restore_failure_does_not_discard_scan(self):
        async with self.left.live_calibration() as scan:
            await next_event(scan, "slot")
            with (
                patch(SOLVER, solved),
                patch.object(self.device._output, "set_brightness", side_effect=OSError("offline")),
                self.assertLogs("govee_h6870.engine.live_calibration", level="WARNING"),
            ):
                saved = await scan.finish()
            self.assertEqual(saved["led_count"], LED_COUNT)
            self.assertTrue(self.device.map_file.exists())
            self.assertIsNone(self.device._owner)

    async def test_overlapping_scans_leave_first_session_in_control(self):
        async with self.left.live_calibration() as first:
            await next_event(first, "slot")
            owner = self.device._owner
            for target in (self.left, self.display):
                async with target.live_calibration() as second:
                    self.assertIn("Another session", (await next_event(second, "error"))["message"])
                self.assertEqual(self.device._owner, owner)
                self.assertIsNone(self.right._target._owner)
                await next_event(first, "slot")

    async def test_display_edits_stop_beacons_and_release_original_members(self):
        members = self.engine.manager.ordered_devices()
        for ids in ([self.right.id, self.left.id], [self.left.id]):
            async with self.display.live_calibration() as scan:
                await next_event(scan, "slot")
                await self.display.update_config({"member_ids": ids})
                self.assertIn("member", (await next_event(scan, "error"))["message"])
                self.assertTrue(all(d._owner is None and not d._hw_brightness_dimmed for d in members))

    async def test_final_solve_rejects_reverted_edits_and_reused_ids(self):
        for edit in ("revert", "replace", "replace_failed_solve"):
            entered, resume = threading.Event(), threading.Event()

            def delayed(*args, **kwargs):
                entered.set()
                resume.wait(5)
                if edit == "replace_failed_solve":
                    raise ValueError("failed solve")
                return solved(*args, **kwargs)

            with patch(SOLVER, delayed):
                async with self.display.live_calibration() as scan:
                    finish = asyncio.create_task(scan.finish())
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                        if edit == "revert":
                            await self.display.update_config({"member_ids": [self.right.id, self.left.id]})
                            await self.display.update_config({"member_ids": [self.left.id, self.right.id]})
                        else:
                            await self.display.remove()
                            self.display = await self.engine.assemble_display(
                                name="New", local_id=self.display.id, member_ids=list(self.engine.devices),
                            )
                    finally:
                        resume.set()
                    with self.assertRaises(ValueError if edit == "revert" else KeyError):
                        await finish
                    self.assertFalse(self.display._target.map_file.exists())

    async def test_cancellation_and_shutdown_wait_for_accepted_commit(self):
        entered, resume = threading.Event(), threading.Event()
        save = self.device.mapper_save_result

        def delayed(result):
            entered.set()
            self.assertTrue(resume.wait(5))
            return save(result)

        with patch(SOLVER, solved), patch.object(self.device, "mapper_save_result", delayed):
            async with self.left.live_calibration() as scan:
                finish = asyncio.create_task(scan.finish())
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    finish.cancel()
                    stop = asyncio.create_task(self.engine.stop())
                    async with asyncio.timeout(2):
                        while self.engine.running:
                            await asyncio.sleep(0)
                    self.assertFalse(stop.done())
                    self.assertFalse(finish.done())
                    self.assertFalse(self.device._closed)
                finally:
                    resume.set()
                with self.assertRaises(asyncio.CancelledError):
                    await finish
                await stop
        self.assertTrue(self.device.map_file.exists())

    async def test_non_dict_replay_json_raises_value_error(self):
        path = replay_path(self.device.map_file)
        for bad in ("[]", "null", "123", '"hello"'):
            path.write_text(bad, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid scan metadata"):
                await self.left.calibration_replay()

    async def test_fixture_scan_rejects_busy_device_synchronously(self):
        pts = [(i / 10, (i % 3) / 10, (i % 2) / 2) for i in range(10)]
        area_driver = VirtualDriver(10, display_layout=DisplayLayout("area", pts, [f"L{i}" for i in range(10)]))
        self.engine.manager._drivers.register("area10", lambda _cfg: area_driver)
        area = await self.engine.add_device({"driver": "area10", "device_id": "room10"})
        revision = (await area.map_info())["placement"]["revision"]
        # Busy via active owner (e.g., another scan)
        async with area.fixture_scan(revision=revision) as first:
            await next_event(first, "slot")
            with self.assertRaisesRegex(LayoutConflictError, "Pause playback"):
                async with area.fixture_scan(revision=revision):
                    self.fail("busy fixture scan started")
        # Busy via running stream effect
        await area.command({"effect": "3D: Spin"})
        with self.assertRaisesRegex(LayoutConflictError, "Pause playback"):
            async with area.fixture_scan(revision=revision):
                self.fail("streaming fixture scan started")
