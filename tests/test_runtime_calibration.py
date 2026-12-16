"""Run fixed-angle calibration against an embedded engine and simulated strands."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from govee_h6870.effects.calibration import triangulate_captures
from govee_h6870.engine import CalibrationLayout, EngineConfig, EngineRuntime
from govee_h6870.engine.camera_map import decode_camera_map
from govee_h6870.protocol import LED_COUNT, RAZER_COUNT


class TestCalibrationGeometry(unittest.TestCase):
    def test_interpolation_and_repair_do_not_cross_mixed_layouts(self):
        layouts = (CalibrationLayout.one_to_one(3), CalibrationLayout(4, ((3, 2), (1,), (0,))))
        first = {"index": 0, "u": 0, "v": 0}
        second = {"index": 3, "u": 0.2, "v": 1}
        capture = {"angle_deg": 0, "points": [first, second]}
        result = triangulate_captures([capture], layouts=layouts)
        self.assertEqual([p["observed_views"] for p in result["leds"]], [1, 0, 0, 0, 0, 1, 1])
        self.assertEqual([p["z"] for p in result["leds"]], [0] * 3 + [1] * 4)
        with self.assertRaisesRegex(ValueError, "every strand"):
            triangulate_captures([{**capture, "points": [first]}], layouts=layouts)
        with self.assertRaisesRegex(ValueError, "counts"):
            triangulate_captures([capture], strand_count=1, layouts=layouts)

    def test_edge_outlier_uses_only_its_own_strand_for_repair(self):
        # The last LED on the first strand is a full unit above its neighbors.
        # A median including the next four LEDs would leave it there.
        layouts = [CalibrationLayout.one_to_one(3), CalibrationLayout(4, ((0, 1, 2, 3),))]
        points = [{"index": i, "u": 0, "v": v} for i, v in enumerate([0, 0, 1, 1])]
        result = triangulate_captures([{"angle_deg": 0, "points": points}], layouts=iter(layouts))
        self.assertEqual(result["stats"]["outliers_repaired"], 1)
        self.assertEqual([p["z"] for p in result["leds"]], [0] * 3 + [1] * 4)

    def test_long_panel_is_one_logical_strand(self):
        data = {"leds": [{"strand_index": 0, "x": 0, "y": 0, "z": 0}] * 300}
        self.assertEqual(len(decode_camera_map(data, 300)[0]), 300)


class TestRuntimeCalibration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        client = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        client.return_value.get_status.return_value = {"onOff": 0}
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = EngineConfig(
            data_dir=directory, auto_discover=False,
            devices=[{"ip": "192.0.2.1"}, {"ip": "192.0.2.2"}],
        )
        self.engine = await self.enterAsyncContext(EngineRuntime(self.config))
        self.left, self.right = self.engine.devices.values()
        self.display = await self.engine.assemble_display(name="Pair", member_ids=list(self.engine.devices))

    async def test_capture_solve_and_reset_both_kinds(self):
        for target, size, source in ((self.left, LED_COUNT, "camera"), (self.display, LED_COUNT * 2, "joint_camera")):
            pts = [{"index": i, "u": i / 10, "v": 0.4} for i in range(10)]
            self.assertEqual(await target.add_calibration_capture(0, []), 1)
            self.assertEqual(await target.add_calibration_capture(0, pts), 1)
            self.assertEqual(await target.add_calibration_capture(90, pts), 2)
            pts[0].clear()
            pts.clear()
            result = await target.solve_calibration()
            self.assertEqual(result["led_count"], size)
            self.assertGreater(result["stats"]["multi_view_leds"], 0)
            result["stats"].clear()
            await target.reset_calibration()
            layout = await target.map_info()
            self.assertEqual(layout["pending_captures"], [])
            self.assertEqual(layout["source"], source)
            self.assertGreater(layout["stats"]["multi_view_leds"], 0)
            with self.assertRaisesRegex(ValueError, "No captures"):
                await target.solve_calibration()
            await target.reset_calibration(clear_saved=True)
            self.assertNotEqual((await target.map_info())["source"], source)

    async def test_sessions_address_raw_pixels_and_release_only_their_own_lease(self):
        show = self.display.show_calibration_pattern
        await show("off", session="one", arm=True)
        with self.assertRaises(ValueError):
            await self.left.show_calibration_pattern("all", arm=True, session="two")
        await self.left.show_calibration_pattern("release", session="two")
        right = self.engine.manager.devices[self.right.id]
        with patch.object(right._output, "write_calibration") as write:
            await show("single", k=RAZER_COUNT + 1, session="one")
            self.assertEqual(write.call_args.args[0][1], (255, 255, 255))
        await show("release", session="one")
        await self.left.show_calibration_pattern("all", arm=True, session="two")
        await self.left.show_calibration_pattern("release", session="two")

    async def test_invalid_arguments_cannot_arm_or_clear_state(self):
        for mode, args in (("garbage", {}), ("off", {"session": ""}), ("single", {"k": RAZER_COUNT})):
            with self.assertRaises(ValueError):
                await self.left.show_calibration_pattern(mode, arm=True, **args)
        self.assertIsNone(self.engine.manager.devices[self.left.id]._owner)
        for angle, points in ((float("inf"), []), (True, []), (0, {}), (0, [{}]),
                              (0, [{"index": 0, "x": 1, "y": 2}]),
                              (0, [{"index": 0, "u": 0, "v": float("nan")}])):
            with self.assertRaises(ValueError):
                await self.left.add_calibration_capture(angle, points)
        self.assertEqual((await self.left.map_info())["pending_captures"], [])
        with self.assertRaises(ValueError):
            await self.left.reset_calibration(clear_saved="false")

    async def test_failed_arm_releases_device_and_preserves_first_error(self):
        device = self.engine.manager.devices[self.left.id]
        with patch.object(device._output.client, "set_power", side_effect=[OSError("arm"), OSError("restore")]) as power:
            with self.assertRaisesRegex(OSError, "arm"):
                await self.left.show_calibration_pattern("off", arm=True)
            self.assertEqual(power.call_count, 2)
            self.assertIsNone(device._owner)
        for method, failure in (("prepare_calibration", RuntimeError), ("write_calibration", ValueError)):
            with patch.object(device._output, method, side_effect=failure("arm")):
                with self.assertRaisesRegex(failure, "arm"):
                    await self.left.show_calibration_pattern("off", arm=True)
            self.assertIsNone(device._owner)
            self.assertIsNone(device._arbiter.active_source())

        await self.left.show_calibration_pattern("off", arm=True)
        with patch.object(device._output, "write_calibration", side_effect=OSError("renew")):
            with self.assertRaisesRegex(OSError, "renew"):
                await self.left.show_calibration_pattern("off", arm=True)
        await self.left.show_calibration_pattern("single", k=1)
        await self.left.show_calibration_pattern("release")

    async def test_partial_display_arm_preserves_running_stream(self):
        display = self.engine.manager.displays[self.display.display_id]
        left, right = self.engine.manager.ordered_devices()
        await self.display.command({"effect": "3D: Double Helix"})

        async def streaming():
            async with asyncio.timeout(3):
                while not all(d.mode == "stream" and d._owner == display.display_id for d in (left, right)):
                    await asyncio.sleep(0.01)

        await streaming()
        with patch.object(right._output, "write_calibration", side_effect=RuntimeError("failed")):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                await self.display.show_calibration_pattern("all", arm=True)
        await streaming()
        await self.display.show_calibration_pattern("off", arm=True)
        await self.display.show_calibration_pattern("release")
        await streaming()

    async def test_invalid_geometry_cannot_overwrite_a_saved_map(self):
        device = self.engine.manager.devices[self.left.id]
        await self.left.add_calibration_capture(0, [{"index": 0, "u": 0, "v": 0}])
        await self.left.solve_calibration()
        original = device.map_file.read_bytes()
        for u in (5e306, 1e308):
            await self.left.add_calibration_capture(0, [
                {"index": 0, "u": u, "v": 0}, {"index": RAZER_COUNT - 1, "u": 0, "v": 1},
            ])
            with self.assertRaisesRegex(ValueError, "out of range"):
                await self.left.solve_calibration()
            self.assertEqual(device.map_file.read_bytes(), original)
        await self.engine.stop()
        async with EngineRuntime(self.config) as restarted:
            self.assertEqual((await restarted.devices[self.left.id].map_info())["source"], "camera")

    async def test_unsupported_layouts_and_foreign_loop(self):
        virtual = await self.engine.add_device({"driver": "virtual", "device_id": "desk", "pixel_count": 12})
        await self.display.update_config({"member_ids": [self.left.id, virtual.id]})
        for target in (virtual, self.display):
            for mode in ("single", "off"):
                with self.assertRaisesRegex(ValueError, "calibration"):
                    await target.show_calibration_pattern(mode, arm=True)
        with self.assertRaisesRegex(RuntimeError, "loop"):
            await asyncio.to_thread(asyncio.run, self.left.show_calibration_pattern("off", arm=True))

    async def test_removal_excludes_commit_until_close_and_expires_even_failed_solves(self):
        for target, module, fail in ((self.display, "display_runtime", False), (self.left, "device_manager", False),
                                     (self.right, "device_manager", True)):
            obj = target._target
            entered, resume = threading.Event(), threading.Event()
            closing, finish_close = threading.Event(), threading.Event()
            original = obj.close

            def solve(_captures, count, **kwargs):
                entered.set()
                self.assertTrue(resume.wait(5))
                if fail:
                    raise OverflowError
                return {"leds": [{"x": 1, "y": 2, "z": 3}] * count}

            def close():
                closing.set()
                self.assertTrue(finish_close.wait(5))
                original()

            with patch(f"govee_h6870.engine.{module}.triangulate_captures", solve), patch.object(obj, "close", close):
                solving = asyncio.create_task(target.solve_calibration())
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    removal = asyncio.create_task(target.remove())
                    self.assertTrue(await asyncio.to_thread(closing.wait, 2))
                    # The ID has been deleted, but close has not marked the object closed.
                    acquired = obj._state_lock.acquire(blocking=False)
                    if acquired:
                        obj._state_lock.release()
                    self.assertFalse(acquired)
                finally:
                    resume.set()
                    finish_close.set()
                await removal
                with self.assertRaises(KeyError):
                    await solving
                self.assertFalse(obj.map_file.exists())

    async def test_edits_or_another_solve_invalidate_an_in_progress_solve(self):
        for target, module, edit in (
            (self.left, "device_manager", self.left.reset_calibration),
            (self.display, "display_runtime", self.display.reset_calibration),
            (self.left, "device_manager", lambda: self.left.add_calibration_capture(0, [])),
            (self.display, "display_runtime", lambda: self.display.update_config({"member_ids": [self.right.id]})),
            (self.display, "display_runtime", self.display.solve_calibration),
        ):
            await target.add_calibration_capture(0, [{"index": 0, "u": 0, "v": 0}])
            entered, resume = threading.Event(), threading.Event()

            def solve(*args, **kwargs):
                if not entered.is_set():
                    entered.set()
                    self.assertTrue(resume.wait(5))
                return triangulate_captures(*args, **kwargs)

            with patch(f"govee_h6870.engine.{module}.triangulate_captures", solve):
                solving = asyncio.create_task(target.solve_calibration())
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    await asyncio.wait_for(edit(), 2)
                finally:
                    resume.set()
                with self.assertRaisesRegex(ValueError, "changed during solve"):
                    await solving

    async def test_cancellation_and_shutdown_drain_accepted_solve(self):
        await self.left.add_calibration_capture(0, [{"index": 0, "u": 0, "v": 0}])
        entered, resume = threading.Event(), threading.Event()

        def solve(*args, **kwargs):
            entered.set()
            self.assertTrue(resume.wait(5))
            return triangulate_captures(*args, **kwargs)

        with patch("govee_h6870.engine.device_manager.triangulate_captures", solve):
            solving = asyncio.create_task(self.left.solve_calibration())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                solving.cancel()
                stop = asyncio.create_task(self.engine.stop())
                async with asyncio.timeout(2):
                    while self.engine.running:
                        await asyncio.sleep(0)
                self.assertFalse(solving.done())
                self.assertFalse(stop.done())
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await solving
            await stop
        self.assertTrue(self.left._target.map_file.exists())

    async def test_expired_handles_and_shutdown(self):
        await self.display.remove()
        await self.engine.assemble_display(name="New", member_ids=[self.left.id], local_id=self.display.id)
        for call in (self.display.reset_calibration, self.display.solve_calibration):
            with self.assertRaises(KeyError):
                await call()
        with self.assertRaises(KeyError):
            await self.display.show_calibration_pattern("all", arm=True)
        with self.assertRaises(KeyError):
            await self.display.add_calibration_capture(0, [])
        await self.engine.stop()
        with self.assertRaises(RuntimeError):
            await self.left.add_calibration_capture(0, [])
