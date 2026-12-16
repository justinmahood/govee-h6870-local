"""Camera maps belong to physical strands, including after display edits and restart."""

from concurrent.futures import ThreadPoolExecutor
import json
import threading
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.engine.inventory import read_inventory
from govee_h6870.devices import CalibrationLayout, DeviceCapabilities
from govee_h6870.engine.camera_map import decode_camera_map
from govee_h6870.engine.device_manager import DeviceManager
from govee_h6870.outputs import H6870Output
from govee_h6870.protocol import LED_COUNT


def solved_map(strands=2):
    return {
        "led_count": strands * LED_COUNT,
        "leds": [
            {"index": i, "x": i // LED_COUNT, "y": i % LED_COUNT, "z": 0, "observed_views": 3 + i // LED_COUNT}
            for i in range(strands * LED_COUNT)
        ],
    }


class TestCameraMaps(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        client = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        client.return_value.get_status.return_value = {"onOff": 1}
        self.manager = self._start()
        self.left, self.right, self.spare = [
            self.manager._add_device(f"192.0.2.{i}").id for i in range(1, 4)
        ]
        self.display_id = self.manager.register_display(name="pair", member_ids=[self.left, self.right]).display_id
        self.display = self.manager.displays[self.display_id]
        self.display.mapper_save_result(solved_map())
        self.original = self.display.map_file.read_bytes()

    def _start(self):
        manager = DeviceManager({"auto_discover": False}, self.folder)
        self.addCleanup(manager.close_all)
        manager.initialize_devices()
        return manager

    def test_reorder_remaps_coordinates_and_views_in_memory_and_on_reload(self):
        self.manager.update_display(self.display_id, {"member_ids": [self.right, self.left]})
        for display in (self.display, self._start().displays[self.display_id]):
            info = display.get_map_info()
            self.assertEqual(info["source"], "joint_camera")
            self.assertEqual(info["member_ids"], [self.right, self.left])
            points = display.points_3d
            for i, led in enumerate(info["leds"]):
                block = 1 - i // LED_COUNT
                self.assertEqual(points[i], (block, i % LED_COUNT, 0))
                self.assertEqual(led["observed_views"], 3 + block)
                self.assertEqual((led["index"], led["strand_index"]), (i, i // LED_COUNT))
        self.assertEqual(self.display.map_file.read_bytes(), self.original)

    def test_legacy_joint_map_without_layouts_survives_reorder(self):
        legacy = json.loads(self.original)
        del legacy["calibration_layouts"]
        self.display.map_file.write_text(json.dumps(legacy))
        self.manager.update_display(self.display_id, {"member_ids": [self.right, self.left]})
        restored = self._start().displays[self.display_id].get_map_info()
        self.assertEqual(restored["source"], "joint_camera")
        self.assertEqual([led["observed_views"] for led in restored["leds"]], [4] * 250 + [3] * 250)
        self.assertEqual(json.loads(self.display.map_file.read_text()), legacy)

    def test_legacy_h6870_maps_cannot_activate_on_equal_length_one_to_one_strips(self):
        device = self.manager.devices[self.left]
        device.map_file.write_text(json.dumps(solved_map(1)))
        joint = json.loads(self.original)
        del joint["calibration_layouts"]
        self.display.map_file.write_text(json.dumps(joint))
        before = device.map_file.read_bytes(), self.display.map_file.read_bytes()
        caps = DeviceCapabilities(250, calibration_layout=CalibrationLayout.one_to_one(250))
        with patch.object(H6870Output, "capabilities", caps):
            restored = self._start()
            self.assertEqual(restored.devices[self.left].get_map_info()["source"], "cone")
            self.assertEqual(restored.displays[self.display_id].get_map_info()["source"], "stacked")
        self.assertEqual((device.map_file.read_bytes(), self.display.map_file.read_bytes()), before)

    def test_malformed_layout_metadata_is_rejected(self):
        layout = CalibrationLayout.one_to_one(2)
        data = {"led_count": 2, "leds": [{"x": 0, "y": 0, "z": 0}] * 2}
        valid = {"pixel_count": 2, "addresses": [[0], [1]]}
        for raw in (None, {}, [], [None], [valid, valid], [{}], [{"addresses": [[0], [1]]}],
                    [{**valid, "pixel_count": 2.0}], [{**valid, "addresses": {"0": [0]}}],
                    [{**valid, "addresses": [[0], [True]]}], [{**valid, "addresses": [0, 1]}],
                    [{**valid, "addresses": [[0], [0]]}], [{**valid, "addresses": [[1], [0]]}]):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                decode_camera_map({**data, "calibration_layouts": raw}, 2, layouts=(layout,))

    def test_deeply_nested_joint_map_falls_back_without_rewriting_file(self):
        nested = "[" * 5000 + "]" * 5000
        self.display.map_file.write_text(nested)
        self.assertEqual(self._start().displays[self.display_id].get_map_info()["source"], "stacked")
        self.assertEqual(self.display.map_file.read_text(), nested)

    def test_replacement_preserves_file_and_discards_pending_captures(self):
        self.display.mapper_add_capture(0, [{"index": 1}])
        self.manager.update_display(self.display_id, {"member_ids": [self.left, self.spare]})
        for display in (self.display, self._start().displays[self.display_id]):
            info = display.get_map_info()
            self.assertEqual(info["source"], "stacked")
            self.assertFalse(info["has_joint_camera_map"])
            self.assertEqual(info["pending_captures"], [])
            self.assertIsNone(info["saved_at"])
            self.assertEqual(len(info["leds"]), 2 * LED_COUNT)
        self.assertEqual(self.display.map_file.read_bytes(), self.original)
        self.manager.update_display(self.display_id, {"member_ids": [self.left, self.right], "arrangement": "joint_camera_map"})
        self.assertTrue(self.display.has_joint_camera_map)
        self.assertEqual(self.display.points_3d[LED_COUNT], (1, 0, 0))

    def test_virtual_member_suspends_joint_map_even_at_hardware_length(self):
        preview = self.manager.add_virtual_device({"device_id": "preview", "pixel_count": LED_COUNT})
        self.display.update_config(member_ids=[self.left, preview.id, self.right])
        info = self.display.get_map_info()
        self.assertEqual((info["arrangement"], info["razer_count"]), ("stacked", 0))
        self.assertFalse(info["has_joint_camera_map"])
        self.assertEqual(self.display.map_file.read_bytes(), self.original)
        self.display.update_config(member_ids=[self.left, self.right], arrangement="joint_camera_map")
        self.assertEqual(self.display.get_map_info()["source"], "joint_camera")
        self.assertEqual(self.display.map_file.read_bytes(), self.original)

    def test_last_removal_skips_joint_map_lookup(self):
        self.display.update_config(member_ids=[self.left])
        self.display.mapper_save_result(solved_map(1))
        with self.assertNoLogs("govee_h6870.engine.display_runtime", level="WARNING"):
            self.manager.remove_device(self.left)
        self.assertNotIn(self.display_id, self.manager.displays)

    def test_device_removal_invalidates_joint_map_and_captures(self):
        self.display.mapper_add_capture(0, [{"index": 1}])
        with patch.object(self.manager, "broadcast") as publish:
            self.manager.remove_device(self.left)
            self.assertTrue(any(c.args[0] == "live_displays_update" for c in publish.call_args_list))
        self.assertEqual(read_inventory(self.folder).displays[0]["arrangement"], "stacked")
        self.assertFalse(self.display.has_joint_camera_map)
        self.assertEqual(self.display.get_map_info()["pending_captures"], [])
        self.assertEqual(self.display.arrangement, "stacked")
        self.assertEqual(len(self.display.points_3d), LED_COUNT)
        self.assertEqual(self.display.map_file.read_bytes(), self.original)

    def test_invalid_replacement_cannot_overwrite_active_map(self):
        device = self.manager.devices[self.left]
        device.mapper_save_result(solved_map(1))
        for target, count in ((device, 1), (self.display, 2)):
            before = target.map_file.read_bytes()
            original = target.get_map_info()
            for invalid in ({"x": float("nan")}, {"y": float("inf")}, {"observed_views": "bad"}, {"index": 3},
                            {"x": True}, {"x": "1.0"}, {"index": False}, {"index": 0.0},
                            {"strand_index": False}, {"strand_index": 1}, {"observed_views": True},
                            {"observed_views": -1}):
                result = solved_map(count)
                result["leds"][0].update(invalid)
                with self.subTest(target=target.id, invalid=invalid):
                    with self.assertRaises(ValueError):
                        target.mapper_save_result(result)
                    self.assertEqual(target.map_file.read_bytes(), before)
                    self.assertEqual(target.get_map_info(), original)
            result = solved_map(count)
            result["leds"].pop()
            with self.assertRaises(ValueError):
                target.mapper_save_result(result)
            self.assertEqual(target.map_file.read_bytes(), before)

    def test_capture_replacement_or_reset_during_device_solve_discards_stale_result(self):
        device = self.manager.devices[self.left]
        entered, proceed = threading.Event(), threading.Event()

        def solve(captures, count, *, layouts):
            entered.set()
            self.assertTrue(proceed.wait(3))
            self.assertEqual(captures, [{"angle_deg": 15, "points": [{"index": 1}]}])
            return solved_map(1)

        with patch("govee_h6870.engine.device_manager.triangulate_captures", solve), ThreadPoolExecutor(1) as pool:
            for reset in (False, True):
                entered.clear()
                proceed.clear()
                device.mapper_add_capture(15, [{"index": 1}])
                result = pool.submit(device.mapper_solve)
                try:
                    self.assertTrue(entered.wait(2))
                    if reset:
                        device.mapper_reset()
                    else:
                        self.assertEqual(device.mapper_add_capture(15, [{}, {}]), 1)
                    self.assertEqual(device.get_map_info()["pending_captures"],
                                     [] if reset else [{"angle_deg": 15, "points": 2}])
                finally:
                    proceed.set()
                with self.assertRaisesRegex(ValueError, "changed during solve"):
                    result.result(timeout=2)
                self.assertFalse(device.map_file.exists())

    def test_failed_atomic_replace_keeps_previous_file_and_active_coordinates(self):
        before = self.display.get_map_info()
        changed = solved_map()
        changed["leds"][0]["x"] = 9
        with patch("govee_h6870.engine.config.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.display.mapper_save_result(changed)
        self.assertEqual(self.display.map_file.read_bytes(), self.original)
        self.assertEqual(self.display.get_map_info(), before)

    def test_invalid_saved_geometry_falls_back_for_both_target_types(self):
        device = self.manager.devices[self.left]
        device.mapper_save_result(solved_map(1))
        for target in (device, self.display):
            data = json.loads(target.map_file.read_bytes())
            data["leds"][-1]["x"] = float("nan")
            target.map_file.write_text(json.dumps(data))
        restored = self._start()
        self.assertEqual(restored.displays[self.display_id].get_map_info()["source"], "stacked")
        self.assertEqual(restored.devices[self.left].get_map_info()["source"], "cone")

    def test_unidentified_or_corrupt_map_is_not_activated_on_load(self):
        for ids in (None, [self.left, self.left], [self.left, self.spare], [self.left]):
            data = json.loads(self.original)
            if ids is None:
                del data["member_ids"]
            else:
                data["member_ids"] = ids
            with self.subTest(ids=ids):
                self.display.map_file.write_text(json.dumps(data))
                display = self._start().displays[self.display_id]
                self.assertFalse(display.has_joint_camera_map)
                self.assertEqual(display.arrangement, "stacked")

    def test_reorder_keeps_published_geometry_while_disk_read_blocks(self):
        entered, proceed = threading.Event(), threading.Event()
        from govee_h6870.engine.display_runtime import read_joint_map

        def delayed(manager, key, ids):
            entered.set()
            if not proceed.wait(3):
                raise TimeoutError
            return read_joint_map(manager, key, ids)

        with ThreadPoolExecutor(2) as pool, patch("govee_h6870.engine.display_runtime.read_joint_map", delayed):
            edit = pool.submit(self.display.update_config, member_ids=[self.right, self.left])
            try:
                self.assertTrue(entered.wait(2))
                state = pool.submit(self.display.to_dict).result(timeout=1)
                self.assertEqual(state["member_ids"], [self.left, self.right])
                self.assertTrue(state["has_joint_camera_map"])
                self.assertEqual(pool.submit(lambda: self.display.points_3d[0]).result(timeout=1), (0, 0, 0))
            finally:
                proceed.set()
            edit.result(timeout=2)
        self.assertEqual(self.display.points_3d[0], (1, 0, 0))

    def test_invalid_edit_preserves_calibration_and_name(self):
        self.display.mapper_add_capture(0, [{"index": 1}])
        before = self.display.get_map_info()
        with self.assertRaises(ValueError):
            self.display.update_config(name="new", member_ids=[self.spare], arrangement="bad")
        self.assertEqual(self.display.name, "pair")
        self.assertEqual(self.display.get_map_info(), before)
        self.display.member_ids.append("missing")
        with self.assertRaises(ValueError):
            self.display.mapper_show_pattern("all")

    def test_corrupt_file_or_wrong_display_is_rejected(self):
        for extra in ({"display_id": "display:other"}, {"led_count": 500.0}, {"led_count": 250}):
            with self.assertRaises(ValueError):
                self.display.mapper_save_result({**solved_map(), **extra})
        self.assertEqual(self.display.map_file.read_bytes(), self.original)
        for raw in ("{", "[]", json.dumps({**json.loads(self.original), "display_id": "display:other"})):
            self.display.map_file.write_text(raw)
            self.assertFalse(self._start().displays[self.display_id].has_joint_camera_map)

    def test_failed_strand_replace_preserves_map_and_cleans_temp_file(self):
        device = self.manager.devices[self.left]
        device.mapper_save_result(solved_map(1))
        before = device.get_map_info(), device.map_file.read_bytes(), set(self.folder.iterdir())
        replacement = solved_map(1)
        replacement["leds"][0]["x"] = 99
        with patch("govee_h6870.engine.config.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                device.mapper_save_result(replacement)
        self.assertEqual((device.get_map_info(), device.map_file.read_bytes(), set(self.folder.iterdir())), before)
