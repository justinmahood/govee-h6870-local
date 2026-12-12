"""Virtual devices use the normal engine lifecycle without LAN hardware."""

import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from govee_h6870.devices import DeviceCapabilities
from govee_h6870.effects.audio import AudioState
from govee_h6870.engine.config import EngineConfig
from govee_h6870.engine.device_manager import DeviceManager, H6870Device
from govee_h6870.outputs import VirtualDriver
from govee_h6870.protocol import SceneCatalog, map_250_to_243


class TestVirtualDriver(unittest.TestCase):
    def test_power_brightness_and_display_order(self):
        driver = VirtualDriver(2, reverse=True)
        self.assertEqual(driver.capabilities, DeviceCapabilities(2))
        self.assertEqual(driver.last_frame, ((0, 0, 0),) * 2)
        driver.ensure_stream(50)
        pixels = [(255, 0, 0), (0, 101, 0)]
        driver.write_frame(pixels)
        pixels.clear()
        self.assertEqual(driver.last_frame, ((0, 51, 0), (128, 0, 0)))
        driver.set_brightness(100)
        self.assertEqual(driver.last_frame, ((0, 101, 0), (255, 0, 0)))
        with self.assertRaises(ValueError):
            driver.write_frame([(0, 0, 0)])
        driver.set_power(False)
        self.assertEqual(driver.last_frame, ((0, 0, 0),) * 2)
        with self.assertRaises(ValueError):
            driver.write_frame([(0, 0, 0)] * 2)
        driver.set_power(True)
        self.assertEqual(driver.last_frame[0], (0, 101, 0))
        driver.set_rgb((100, 0, 40), brightness=25)
        self.assertEqual(driver.last_frame, ((25, 0, 10),) * 2)
        driver.close()
        driver.close()
        with self.assertRaises(OSError):
            driver.ensure_stream(80)

    def test_invalid_size_and_unsupported_operations(self):
        for size in (True, 0, -1, 2.5):
            with self.assertRaises(ValueError):
                VirtualDriver(size)
        driver = VirtualDriver(1)
        with self.assertRaises(ValueError):
            driver.set_brightness(101)
        with self.assertRaises(ValueError):
            driver.set_white(3200)
        with self.assertRaises(ValueError):
            driver.play_scene({}, speed=10, colors=[])
        with self.assertRaises(ValueError):
            driver.prepare_calibration(30)

    def test_real_engine_stream_and_restore(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        lan = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        driver = VirtualDriver(37)
        dev = H6870Device("demo", "", "Demo", SceneCatalog(), directory, Mock(), sku="virtual", driver=driver)
        self.addCleanup(dev.close)
        dev.apply_command({"rgb": [10, 20, 30], "brightness": 50})
        dev.push_external_ddp_frame([(64, 0, 0)] * 37)
        self.assertEqual(driver.last_frame, ((32, 0, 0),) * 37)
        dev.release_realtime_source("ddp")
        self.assertEqual(driver.last_frame, ((5, 10, 15),) * 37)
        wrote = threading.Event()
        original = driver.write_frame

        def record(frame):
            original(frame)
            wrote.set()

        with patch.object(driver, "write_frame", side_effect=record):
            dev.apply_command({"effect": "3D: Rings"})
            self.assertTrue(wrote.wait(2))
            self.assertEqual(len(driver.last_frame), 37)
            dev.apply_command({"stop_effect": True})
        self.assertEqual(driver.last_frame, ((5, 10, 15),) * 37)
        lan.assert_not_called()


class TestVirtualInventory(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lan = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        self.lan.return_value.get_status.return_value = {"onOff": 1}
        self.demo = {"driver": "virtual", "device_id": "demo", "pixel_count": 37}

    def start(self, devices=()):
        manager = DeviceManager({"devices": devices, "auto_discover": False}, self.directory)
        self.addCleanup(manager.close_all)
        manager.initialize_devices()
        return manager

    def test_seed_merge_mixed_restart_and_removal(self):
        options = self.directory / "options.json"
        options.write_text(json.dumps({"devices": [self.demo]}))
        cfg = EngineConfig.from_sources(options_file=options, env={"H6870_IP": "192.0.2.1"})
        manager = self.start(cfg.devices)
        virtual, physical = manager.ordered_devices()
        self.lan.assert_called_once_with("192.0.2.1")
        self.assertEqual(virtual.id, "demo")
        virtual.apply_command({"rgb": [99, 0, 0]})
        other = manager.add_virtual_device({"device_id": "second", "pixel_count": 12})
        manager.update_device(other.id, {"reverse": True})
        manager.reorder_devices([other.id, physical.id, virtual.id])
        manager.close_all()

        rows = json.loads((self.directory / "devices.json").read_text())
        self.assertNotIn("ip", rows[0])
        self.assertNotIn("driver", rows[1])
        self.assertNotIn("capabilities", rows[2])
        manager = self.start([{**self.demo, "name": "Seed name"}])
        self.assertEqual(list(manager.devices), [other.id, physical.id, virtual.id])
        self.assertTrue(manager.devices[other.id].reverse)
        self.assertEqual(manager.devices["demo"].name, "Seed name")
        self.assertEqual(manager.devices["demo"].virtual_frame(), ((0, 0, 0),) * 37)
        manager.remove_device("second")
        manager.close_all()
        self.assertNotIn("second", self.start().devices)

    def test_conflicting_and_invalid_seeds_never_register_lan_clients(self):
        for seed in ({"driver": "unknown", "ip": "192.0.2.1"}, {**self.demo, "ip": "192.0.2.1"},
                     {**self.demo, "device_id": ""}, {**self.demo, "pixel_count": True}):
            with self.assertRaises(ValueError):
                self.start([seed])
        with self.assertRaises(ValueError):
            self.start([self.demo, self.demo])
        self.lan.assert_not_called()


class TestMixedGroup(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("govee_h6870.outputs.time.sleep"))
        lan = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        self.client = lan.return_value
        self.client.get_status.return_value = {"onOff": 1}
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manager = DeviceManager({}, directory)
        self.addCleanup(self.manager.close_all)
        self.virtual = self.manager.add_virtual_device({"device_id": "desk", "pixel_count": 37})
        self.real = self.manager._add_device("192.0.2.1")
        pair = self.manager.create_group(name="Pair", member_ids=[self.virtual.id, self.real.id])
        self.group = self.manager.groups[pair["id"]]
        self.frame = [(i % 256, i // 256, 0) for i in range(287)]

    def test_one_render_drives_37_virtual_and_250_physical_pixels(self):
        wrote = threading.Event()
        delivered = threading.Event()
        self.client.razer_colors.side_effect = lambda _: wrote.set()
        push = self.virtual.push_group_frame

        def record(*args, **kwargs):
            accepted = push(*args, **kwargs)
            if accepted:
                delivered.set()
            return accepted

        self.enterContext(patch.object(self.virtual, "push_group_frame", side_effect=record))
        rendered = []

        def build(points, *_):
            rendered.append(len(points))
            return lambda _: self.frame

        with patch.dict("govee_h6870.engine.groups.STREAM_EFFECTS", {"probe": build}):
            self.group.apply_command({"effect": "probe"})
            self.assertTrue(wrote.wait(2))
            self.assertTrue(delivered.wait(2))
            self.assertTrue(self.virtual.has_lease(self.group._source_id()))
            self.assertEqual(rendered, [287])
            self.assertEqual(self.virtual.virtual_frame(), tuple(self.frame[:37]))
            self.client.razer_colors.assert_called_with(map_250_to_243(self.frame[37:]))
            self.group.apply_command({"stop_effect": True})
        self.assertEqual(self.group.led_count, 287)
        self.assertEqual(self.group.to_dict()["led_count"], 287)
        self.assertEqual(self.group.to_dict()["razer_count"], 0)
        info = self.group.get_map_info()
        self.assertEqual([p["strand_index"] for p in info["leds"]], [0] * 37 + [1] * 250)
        with self.assertRaises(ValueError):
            self.group.calibration_members()

    def test_reorder_and_interleave_match_designer_slices(self):
        self.group.update_config(member_ids=[self.real.id, self.virtual.id], arrangement="interleaved")
        points = self.group.points_3d
        render = self.group.render_points()
        self.assertEqual(render[:4], [points[0], points[250], points[1], points[251]])
        self.assertEqual(render[74:], points[37:250])
        physical = self.group.to_physical_frame(self.frame)
        self.group.push_designer_frame(physical)
        self.assertEqual(self.virtual.virtual_frame(), tuple(self.frame[1:74:2]))
        self.client.razer_colors.assert_called_with(map_250_to_243(self.frame[:74:2] + self.frame[74:]))

    def test_skipped_music_member_still_reserves_its_pixels(self):
        renderer = self.group._music_engine_for("sendspin")
        with patch.object(renderer, "render", return_value=self.frame) as render:
            claimed = self.group.render_and_push_music(AudioState(playing=True), "sendspin", 1.0,
                                                       exclude={self.virtual.id})
        self.assertEqual(claimed, {self.real.id})
        self.assertEqual(len(render.call_args.args[2]), 287)
        self.client.razer_colors.assert_called_with(map_250_to_243(self.frame[37:]))
        self.assertEqual(self.virtual.virtual_frame(), ((0, 0, 0),) * 37)
