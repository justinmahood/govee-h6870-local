"""Run fixed-angle calibration against an embedded engine and simulated strands."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig, EngineRuntime
from govee_h6870.protocol import LED_COUNT, RAZER_COUNT


class TestRuntimeCalibration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        client = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        client.return_value.get_status.return_value = {"onOff": 0}
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.engine = await self.enterAsyncContext(EngineRuntime(EngineConfig(
            data_dir=directory, auto_discover=False,
            devices=[{"ip": "192.0.2.1"}, {"ip": "192.0.2.2"}],
        )))
        self.left, self.right = self.engine.devices.values()
        self.group = await self.engine.create_group(name="Pair", member_ids=list(self.engine.devices))

    async def test_capture_solve_and_reset_both_kinds(self):
        for target, size, source in ((self.left, LED_COUNT, "camera"), (self.group, LED_COUNT * 2, "joint_camera")):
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
        show = self.group.show_calibration_pattern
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
                              (0, [{"index": 0, "u": 0, "v": float("nan")}])):
            with self.assertRaises(ValueError):
                await self.left.add_calibration_capture(angle, points)
        self.assertEqual((await self.left.map_info())["pending_captures"], [])
        with self.assertRaises(ValueError):
            await self.left.reset_calibration(clear_saved="false")

    async def test_failed_arm_releases_device(self):
        device = self.engine.manager.devices[self.left.id]
        with patch.object(device._output, "write_calibration", side_effect=OSError("disconnected")):
            with self.assertRaisesRegex(OSError, "disconnected"):
                await self.left.show_calibration_pattern("off", arm=True)
        self.assertIsNone(device._owner)

    async def test_reset_can_invalidate_an_in_progress_solve(self):
        for target, module in ((self.left, "device_manager"), (self.group, "groups")):
            entered, resume = threading.Event(), threading.Event()

            def solve(*args, **kwargs):
                entered.set()
                self.assertTrue(resume.wait(5))
                return {}

            with patch(f"govee_h6870.engine.{module}.triangulate_captures", solve):
                solving = asyncio.create_task(target.solve_calibration())
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    await asyncio.wait_for(target.reset_calibration(), 2)
                finally:
                    resume.set()
                with self.assertRaisesRegex(ValueError, "changed during solve"):
                    await solving

    async def test_expired_handles_and_shutdown(self):
        await self.group.remove()
        await self.engine.create_group(name="New", member_ids=[self.left.id], group_id=self.group.id)
        for call in (self.group.reset_calibration, self.group.solve_calibration):
            with self.assertRaises(KeyError):
                await call()
        await self.engine.stop()
        with self.assertRaises(RuntimeError):
            await self.left.add_calibration_capture(0, [])
