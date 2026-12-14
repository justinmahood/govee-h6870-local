"""Camera scans on compact and long application-provided strips."""

import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from govee_h6870.effects.mapper_sfm import solve_sfm_keyframes
from govee_h6870.engine import CalibrationLayout, DeviceCapabilities, DriverRegistry, EngineRuntime, RuntimeConfig
from govee_h6870.outputs import VirtualDriver


def walk_around(count, visible, *, turns=2, angles=(-50, -25, 0, 25, 50)):
    """Project a helix onto cameras with known partial visibility."""
    views = []
    for angle, indices in zip(angles, visible):
        points = []
        for i in indices:
            t = i / (count - 1)
            theta = turns * math.tau * t - math.radians(angle)
            scale = 1.6 / (3 - 0.6 * math.cos(theta))
            points.append({"index": i, "u": scale * 0.6 * math.sin(theta), "v": 0.5 + scale * (t - 0.5)})
        views.append({"aspect": 1.0, "points": points})
    return views


class TestCustomCameraScans(unittest.IsolatedAsyncioTestCase):
    def test_only_narrow_baseline_depth_errors_get_bounded_strand_repairs(self):
        # A center light appears at the same image position five times.
        # A single wide angle constrains its depth even when the rest agree.
        layout = CalibrationLayout.one_to_one(61)
        for last_angle, horizontal, repair in [(2, 0, True), (40, 0, False), (2, 0.3, False)]:
            with self.subTest(last_angle=last_angle, horizontal=horizontal):
                angles = [-60, -45, -2, -1, 0, 1, last_angle, 45, 60]
                visible = [[k for k in range(61) if k != 30 or abs(angle) < 45] for angle in angles]
                views = walk_around(61, visible, angles=angles)
                for frame in views[2:7]:
                    frame["points"][30]["u"] = horizontal
                result = solve_sfm_keyframes(views, layouts=[layout])
                stats = result["stats"]
                self.assertEqual(stats["narrow_baseline_repairs"], int(repair))
                self.assertEqual(stats["outliers_repaired"], int(repair))
                self.assertEqual(stats["outlier_repairs_blocked"], int(not repair))
                led = result["leds"][30]
                self.assertEqual(led["observed_views"], 5)
                if repair:
                    self.assertLess(abs(led["y"] - result["leds"][29]["y"]), 0.2)

    def test_isolated_camera_flip_is_removed_before_refitting(self):
        angles = [-40, -30, -20, 140, 0, 10, 20, 30, 40]
        views = walk_around(60, [range(60)] * len(angles), angles=angles)
        layout = [CalibrationLayout.one_to_one(60)]
        result = solve_sfm_keyframes(views, layouts=layout)
        expected = solve_sfm_keyframes(views[:3] + views[4:], layouts=layout)
        self.assertEqual(result["stats"]["pose_rejected_views"], [3])
        self.assertEqual([c["view"] for c in result["cameras"]], [0, 1, 2, 4, 5, 6, 7, 8])
        self.assertEqual(result["leds"], expected["leds"])
        self.assertEqual(result["stats"]["final_reproj_samples"], 8 * 60)

    def test_sustained_camera_jump_distinguishes_missing_bursts(self):
        angles = [-20, -15, -10, -5, 0, 153, 158, 163, 168, 173]
        views = walk_around(60, [range(60)] * len(angles), angles=angles)
        layout = [CalibrationLayout.one_to_one(60)]
        with self.assertRaisesRegex(ValueError, "jumped .* between bursts 4 and 5"):
            solve_sfm_keyframes(views, layouts=layout)
        for i, frame in enumerate(views):
            frame["burst"] = i if i < 5 else i + 8
        result = solve_sfm_keyframes(views, layouts=layout)
        self.assertGreater(result["stats"]["max_camera_step_deg"], 130)
        self.assertEqual(result["captures_used"], 10)

    def test_recovered_color_needs_a_third_ray_to_anchor_interpolation(self):
        # The first light has two strong observations. The next two have
        # a weak observation, but only the third also has a third angle.
        views = walk_around(40, [range(40), range(3, 40), range(2, 40), range(3, 40), range(40)])
        for point in views[0]["points"][1:3]:
            point["conf"] = 0.7
        result = solve_sfm_keyframes(views, layouts=[CalibrationLayout.one_to_one(40)])
        self.assertEqual([p["observed_views"] for p in result["leds"][:3]], [2, 1, 3])

    async def check_scan(self, count, visible):
        layout = CalibrationLayout.one_to_one(count)

        def create(cfg):
            panel = VirtualDriver(count)
            panel._capabilities = DeviceCapabilities(count, calibration_layout=layout)
            panel.prepare_calibration = Mock()
            panel.write_calibration = Mock()
            return panel

        registry = DriverRegistry(builtins=())
        registry.register("panel", create)
        config = RuntimeConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())), auto_discover=False,
            devices=[{"driver": "panel", "device_id": "strip"}],
        )
        async with EngineRuntime(config, drivers=registry) as runtime:
            target = runtime.devices["strip"]
            async with target.live_calibration() as scan:
                for view in walk_around(count, visible):
                    self.assertIsNotNone(scan.submit_keyframe(view["points"], aspect=view["aspect"]))
                result = await scan.finish()
            self.assertEqual([c["inliers"] for c in result["cameras"]], [len(row) for row in visible])
            self.assertEqual(result["stats"]["multi_view_leds"], count)
            self.assertLess(result["stats"]["reproj_err_pct"], 0.5)
            self.assertEqual([led["strand_index"] for led in result["leds"]], [0] * count)
            saved = await target.map_info()
            self.assertEqual(saved["source"], "camera")
            scan_data = await target.calibration_replay()
            self.assertEqual(scan_data["outcome"], "solved")
            self.assertNotIn("member_ids", scan_data)
            self.assertNotIn("keyframes", saved)
        async with EngineRuntime(config, drivers=registry) as restarted:
            restored_target = restarted.devices["strip"]
            restored = await restored_target.map_info()
            self.assertEqual(await restored_target.calibration_replay(), scan_data)
            await restored_target.reset_calibration(clear_saved=True)
            with self.assertRaises(KeyError):
                await restored_target.calibration_replay()
            self.assertEqual(restored["source"], "camera")
            self.assertEqual(restored["leds"], saved["leds"])
            return restored

    async def test_thirteen_led_strip_keeps_nine_point_bridging_views(self):
        saved = await self.check_scan(13, [range(10), range(9), range(2, 11), range(4, 13), range(3, 13)])
        # The nine-neighbor median spans more than a turn of this helix.
        # The resulting map should retain its horizontal extent in both axes.
        self.assertEqual(saved["stats"]["outliers_repaired"], 0)
        for axis in ("x", "y"):
            coords = [led[axis] for led in saved["leds"]]
            self.assertGreater(max(coords) - min(coords), 1.0)

    async def test_long_strip_remains_one_strand_after_reload(self):
        await self.check_scan(300, [range(300)] * 5)

    def test_ten_led_strip_prunes_a_corrupt_view(self):
        visible = [[i for i in range(10) if i != j] for j in range(5)]
        views = walk_around(10, visible, turns=1)
        for p in views[2]["points"]:
            p.update(u=math.cos(p["index"]) * 0.45, v=0.5 + math.sin(p["index"]) * 0.35)
        result = solve_sfm_keyframes(views, layouts=iter([CalibrationLayout.one_to_one(10)]))
        self.assertEqual([cam["view"] for cam in result["cameras"]], [0, 1, 3, 4])

    def test_unobserved_strand_cannot_borrow_anchors_from_its_neighbor(self):
        views = walk_around(13, [range(13)] * 5)
        layouts = (CalibrationLayout.one_to_one(13), CalibrationLayout.one_to_one(3))
        with self.assertRaisesRegex(ValueError, "every strand"):
            solve_sfm_keyframes(views, layouts=layouts)
