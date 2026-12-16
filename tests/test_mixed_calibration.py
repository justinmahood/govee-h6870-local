"""Calibrate a simulated H6870 alongside a registered one-to-one driver."""

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from govee_h6870.engine import CalibrationLayout, DeviceCapabilities, DriverRegistry, EngineRuntime, RuntimeConfig
from govee_h6870.outputs import VirtualDriver


class TestMixedCalibration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient")).return_value
        self.client.get_status.return_value = {"onOff": 0}
        self.enterContext(patch("govee_h6870._h6870_output.time.sleep"))
        self.config = RuntimeConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())), auto_discover=False,
            devices=[{"driver": "panel", "device_id": "strip"}, {"ip": "192.0.2.10", "device_id": "tree"}],
        )
        self.layout = CalibrationLayout.one_to_one(12)

        def create_panel(cfg):
            self.panel = VirtualDriver(self.layout.pixel_count)
            self.panel._capabilities = DeviceCapabilities(self.layout.pixel_count, calibration_layout=self.layout)
            self.panel.prepare_calibration = Mock()
            self.panel.write_calibration = Mock()
            return self.panel

        self.drivers = DriverRegistry()
        self.drivers.register("panel", create_panel)
        self.engine = await self.enterAsyncContext(EngineRuntime(self.config, drivers=self.drivers))
        self.target = await self.engine.assemble_display(name="Mixed", member_ids=["strip", "tree"])
        self.display = self.engine.manager.displays[self.target.display_id]

    async def test_pattern_boundary_and_split_beacon_frames(self):
        snapshot = await self.target.snapshot()
        self.assertEqual(snapshot["calibration_counts"], [12, 243])
        self.assertEqual(snapshot["capabilities"]["calibration_pixel_count"], 255)
        self.assertEqual(snapshot["led_count"], 262)
        with self.assertRaises(ValueError):
            await self.target.show_calibration_pattern("single", k=255, arm=True)
        with self.assertRaises(ValueError):
            self.display.mapper_show_colors([(0, 0, 0)] * 254, arm=True)
        self.panel.write_calibration.assert_not_called()
        self.client.razer_colors.assert_not_called()
        await self.target.show_calibration_pattern("single", k=11, arm=True)
        self.assertEqual(self.panel.write_calibration.call_args.args[0][-1], (255, 255, 255))
        self.assertEqual(self.client.razer_colors.call_args.args[0], [(0, 0, 0)] * 243)
        await self.target.show_calibration_pattern("single", k=12)
        self.assertEqual(self.panel.write_calibration.call_args.args[0], [(0, 0, 0)] * 12)
        self.assertEqual(self.client.razer_colors.call_args.args[0][0], (255, 255, 255))
        await self.target.show_calibration_pattern("release")
        frame = [(i, 0, 0) for i in range(255)]
        self.display.mapper_show_colors(frame, arm=True)
        self.assertEqual(self.panel.write_calibration.call_args.args[0], frame[:12])
        self.assertEqual(self.client.razer_colors.call_args.args[0], frame[12:])
        self.display.mapper_show_pattern("release")
        async with self.target.live_calibration() as scan:
            self.assertEqual(scan.info["calibration_counts"], [12, 243])
            self.assertEqual((scan.info["led_count"], scan.info["codebook"]["count"]), (262, 255))
            async with asyncio.timeout(3):
                self.assertEqual((await anext(scan.events()))["type"], "slot")
            self.assertEqual(len(self.panel.write_calibration.call_args.args[0]), 12)
            self.assertEqual(len(self.client.razer_colors.call_args.args[0]), 243)

    async def test_invalid_rearm_preserves_current_pattern_lease(self):
        await self.target.show_calibration_pattern("off", arm=True)
        members = self.display.members()
        owners = [device._owner for device in members]
        self.assertTrue(all(owners))
        self.panel.write_calibration.reset_mock()
        self.client.razer_colors.reset_mock()
        for invalid in (-1, 255):
            with self.subTest(k=invalid), self.assertRaises(ValueError):
                await self.target.show_calibration_pattern("single", k=invalid, arm=True)
            # Exercise display-level validation directly, bypassing the runtime guard.
            with self.assertRaises(ValueError):
                self.display.mapper_show_pattern("single", k=invalid, arm=True, source=owners[0])
            self.assertEqual([device._owner for device in members], owners)
        self.panel.write_calibration.assert_not_called()
        self.client.razer_colors.assert_not_called()
        await self.target.show_calibration_pattern("single", k=12)
        await self.target.show_calibration_pattern("release")

    async def test_single_device_rewiring_rejects_same_length_map_on_restart(self):
        strip = self.engine.devices["strip"]
        await strip.add_calibration_capture(0, [{"index": 0, "u": 0, "v": 0}])
        await strip.solve_calibration()
        self.assertEqual((await strip.map_info())["source"], "camera")
        path = self.engine.manager.devices["strip"].map_file
        saved = path.read_bytes()
        await self.engine.stop()
        self.layout = CalibrationLayout(12, self.layout.addresses[::-1])
        async with EngineRuntime(self.config, drivers=self.drivers) as restored:
            self.assertEqual((await restored.devices["strip"].map_info())["source"], "cone")
        self.assertEqual(path.read_bytes(), saved)

    async def _solve(self):
        first = {"index": 11, "u": 0, "v": 0}
        second = {"index": 12, "u": 0.5, "v": 1}
        await self.target.add_calibration_capture(0, [first, second])
        await self.target.add_calibration_capture(90, [second])
        return await self.target.solve_calibration()

    async def test_reorder_and_restart_move_coordinates_and_coverage_by_member_id(self):
        saved = await self._solve()
        self.assertEqual([m["pixel_count"] for m in saved["calibration_layouts"]], [12, 250])
        self.assertEqual([p["observed_views"] for p in saved["leds"][10:15]], [0, 1, 2, 2, 0])
        original = self.display.map_file.read_bytes()
        await self.target.update_config({"member_ids": ["tree", "strip"]})
        info = await self.target.map_info()
        self.assertEqual(info["source"], "joint_camera")
        self.assertEqual([p["strand_index"] for p in info["leds"]], [0] * 250 + [1] * 12)
        self.assertEqual([p["z"] for p in info["leds"]], [1] * 250 + [0] * 12)
        self.assertEqual([p["observed_views"] for p in info["leds"]], [2, 2] + [0] * 259 + [1])
        await self.engine.stop()
        async with EngineRuntime(self.config, drivers=self.drivers) as runtime:
            target = runtime.live_displays[self.target.display_id]
            self.assertEqual((await target.map_info())["leds"], info["leds"])
            self.assertEqual((await target.snapshot())["calibration_counts"], [243, 12])
        self.assertEqual(self.display.map_file.read_bytes(), original)

    async def test_changed_wiring_or_missing_metadata_cannot_reactivate_the_map(self):
        saved = await self._solve()
        original = self.display.map_file.read_bytes()
        saved["leds"][12]["strand_index"] = 0
        with self.assertRaisesRegex(ValueError, "index"):
            self.display.mapper_save_result(saved)
        self.assertEqual(self.display.map_file.read_bytes(), original)
        await self.engine.stop()
        self.layout = CalibrationLayout(12, self.layout.addresses[::-1])
        async with EngineRuntime(self.config, drivers=self.drivers) as runtime:
            self.assertEqual((await runtime.live_displays[self.target.display_id].map_info())["source"], "stacked")
        self.assertEqual(self.display.map_file.read_bytes(), original)
        raw = json.loads(original)
        del raw["calibration_layouts"]
        self.display.map_file.write_text(json.dumps(raw))
        async with EngineRuntime(self.config, drivers=self.drivers) as runtime:
            self.assertEqual((await runtime.live_displays[self.target.display_id].map_info())["source"], "stacked")
