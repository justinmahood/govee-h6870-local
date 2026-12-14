"""Camera scans on compact and long application-provided strips."""

import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from govee_h6870.effects.mapper_sfm import solve_sfm_keyframes
from govee_h6870.engine import CalibrationLayout, DeviceCapabilities, DriverRegistry, EngineRuntime, RuntimeConfig
from govee_h6870.outputs import VirtualDriver


def walk_around(count, visible, *, turns=2):
    """Project a helix onto five cameras with known partial visibility."""
    views = []
    for angle, indices in zip((-50, -25, 0, 25, 50), visible):
        points = []
        for i in indices:
            t = i / (count - 1)
            theta = turns * math.tau * t - math.radians(angle)
            scale = 1.6 / (3 - 0.6 * math.cos(theta))
            points.append({"index": i, "u": scale * 0.6 * math.sin(theta), "v": 0.5 + scale * (t - 0.5)})
        views.append({"aspect": 1.0, "points": points})
    return views


class TestCustomCameraScans(unittest.IsolatedAsyncioTestCase):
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
        async with EngineRuntime(config, drivers=registry) as restarted:
            restored = await restarted.devices["strip"].map_info()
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
