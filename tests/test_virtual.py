"""Virtual devices use the normal engine lifecycle without LAN hardware."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from govee_h6870.devices import DeviceCapabilities
from govee_h6870.effects.audio import AudioState
from govee_h6870.engine.config import EngineConfig
from govee_h6870.engine.device_manager import DeviceManager, H6870Device
from govee_h6870.outputs import VirtualDriver
from govee_h6870.protocol import SceneCatalog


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

    def test_pixels_are_copied_and_invalid_writes_are_atomic(self):
        driver = VirtualDriver(2)
        rgb = [12, 24, 36]
        driver.set_rgb(rgb)
        rgb[0] = 99
        self.assertEqual(driver.last_frame, ((12, 24, 36),) * 2)
        driver.ensure_stream(100)
        pixels = [[20, 40, 60], [4, 8, 12]]
        driver.write_frame(pixels)
        pixels[0][0] = 99
        expected = ((20, 40, 60), (4, 8, 12))
        self.assertEqual(driver.last_frame, expected)
        for bad in (None, "rgb", (1, 2), (1, 2, 3, 4), (256, 0, 0), (-1, 0, 0), (True, 0, 0), (1.5, 0, 0)):
            with self.subTest(pixel=bad):
                with self.assertRaises(ValueError):
                    driver.set_rgb(bad, brightness=25)
                with self.assertRaises(ValueError):
                    driver.write_frame([(0, 0, 0), bad])
                self.assertEqual(driver.last_frame, expected)
        driver.set_brightness(50)
        self.assertEqual(driver.last_frame, ((10, 20, 30), (2, 4, 6)))

    def test_stream_lifecycle_and_closed_driver(self):
        driver = VirtualDriver(2)
        with self.assertRaises(AttributeError):
            driver.capabilities = DeviceCapabilities(3)
        frame = [(100, 0, 0), (0, 100, 0)]
        driver.ensure_stream(100)
        driver.write_frame(frame)
        for level in (0, -1, True, 50.0, 101):
            for change in (driver.set_brightness, driver.ensure_stream):
                with self.assertRaises(ValueError):
                    change(level)
            with self.assertRaises(ValueError):
                driver.ensure_stream(level, force=True)
        driver.ensure_stream(50)
        self.assertEqual(driver.last_frame, tuple(frame))
        driver.ensure_stream(50, force=True)
        driver.reverse = True
        driver.stop_stream()
        self.assertEqual(driver.last_frame, ((0, 50, 0), (50, 0, 0)))
        with self.assertRaises(ValueError):
            driver.write_frame(frame)
        driver.ensure_stream(100)
        driver.set_rgb(frame[0])
        with self.assertRaises(ValueError):
            driver.write_frame(frame)
        with self.assertRaises(ValueError):
            driver.read_status()
        with self.assertRaises(ValueError):
            driver.update_address("192.0.2.1")
        with self.assertRaises(ValueError):
            driver.write_calibration(frame, arm=True, rearm=False, pattern=False)
        driver.close()
        self.assertEqual(driver.last_frame, ((0, 0, 0),) * 2)
        for change, args in ((driver.set_power, (True,)), (driver.set_brightness, (50,)),
                             (driver.set_rgb, (frame[0],)), (driver.ensure_stream, (50,)),
                             (driver.write_frame, (frame,)), (driver.stop_stream, ())):
            with self.assertRaises(OSError):
                change(*args)

    def test_concurrent_snapshots_never_mix_color_and_brightness(self):
        driver = VirtualDriver(2)
        start = threading.Barrier(2)
        pattern = ((0, 100, 0), (0, 0, 100))
        valid = {((0, 0, 0),) * 2, ((100, 0, 0),) * 2, ((0, 0, 25),) * 2,
                 ((0, 0, 100),) * 2, pattern, pattern[::-1]}

        def write():
            start.wait(timeout=2)
            for i in range(5000):
                driver.set_rgb((100, 0, 0), brightness=100)
                driver.set_rgb((0, 0, 100), brightness=25)
                driver.set_brightness(100)
                driver.ensure_stream(100)
                driver.write_frame(pattern)
                driver.reverse = bool(i % 2)
                driver.set_power(False)

        with ThreadPoolExecutor(max_workers=1) as pool:
            writer = pool.submit(write)
            start.wait(timeout=2)
            for _ in range(10000):
                self.assertIn(driver.last_frame, valid)
            writer.result(timeout=5)

    def test_real_engine_stream_and_restore(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        lan = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        driver = VirtualDriver(37)
        dev = H6870Device("demo", "", "Demo", SceneCatalog(), directory, Mock(), sku="virtual", driver=driver)
        self.addCleanup(dev.close)
        dev.apply_command({"rgb": [10, 20, 30], "brightness": 50})
        dev.apply_command({"on": False})
        self.assertEqual(driver.last_frame, ((0, 0, 0),) * 37)
        dev.apply_command({"on": True})
        for cmd in ({"kelvin": 3000}, {"scene": "Classic Christmas"}):
            with self.assertRaises(ValueError):
                dev.apply_command(cmd)
            self.assertEqual(driver.last_frame, ((5, 10, 15),) * 37)
        dev.push_external_ddp_frame([(64, 0, 0)] * 36 + [(0, 0, 80)])
        self.assertEqual(driver.last_frame[0], (32, 0, 0))
        dev.update_config(reverse=True)
        self.assertEqual(driver.last_frame[0], (0, 0, 40))
        dev.release_realtime_source("ddp")
        self.assertEqual(driver.last_frame, ((5, 10, 15),) * 37)
        dev.render_and_push_music(AudioState(loudness=0.8, playing=True), "sendspin", time.monotonic())
        self.assertEqual(dev.mode, "music")
        dev.release_realtime_source("sendspin")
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

    def test_preflight_rejects_bad_seeds_before_any_lan_io(self):
        physical = {"ip": "192.0.2.1"}
        for invalid in ({"name": ""}, {"name": False}, {"name": []}, {"name": 0},
                        {"reverse": 0}, {"top_down": "false"}, {"turns": 99}, {"turns": True}):
            for seed in (self.demo, {"ip": "192.0.2.2"}):
                with self.subTest(seed=seed, invalid=invalid), self.assertRaises(ValueError):
                    self.start([physical, {**seed, **invalid}])
        for bad in ({"ip": ["192.0.2.2"]}, {"ip": "invalid"}, {"ip": "192.0.2.2", "device_id": []},
                    {"driver": "h6870", "ip": "192.0.2.2", "pixel_count": 37},
                    {**self.demo, "device_id": "group_tree"}, {**self.demo, "device_id": "灯"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.start([physical, bad])
        for pair in ([{**physical, "device_id": "demo"}, self.demo],
                     [self.demo, {**physical, "device_id": "DEMO"}],
                     [physical, {**self.demo, "device_id": "h6870_2021"}]):
            with self.assertRaisesRegex(ValueError, "Duplicate device ID"):
                self.start(pair)
        saved = self.directory / "devices.json"
        saved.write_text(json.dumps([{**physical, "device_id": "demo"}]))
        with self.assertRaisesRegex(ValueError, "Duplicate device ID"):
            self.start([self.demo])
        self.lan.assert_not_called()

    def test_incomplete_config_is_not_silently_dropped(self):
        data = {"devices": [{"device_id": "demo", "pixel_count": 37}]}
        options = self.directory / "options.json"
        options.write_text(json.dumps(data))
        for cfg in (EngineConfig.from_mapping(data), EngineConfig.from_sources(options_file=options, env={})):
            with self.assertRaisesRegex(ValueError, "virtual"):
                self.start(cfg.devices)
        manager = self.start()
        with self.assertRaises(ValueError):
            manager.add_virtual_device({**self.demo, "driver": "h6870"})
        self.assertEqual(manager.add_virtual_device({**self.demo, "name": None}).name, "demo")
        self.lan.assert_not_called()

    def test_conflicting_and_invalid_seeds_never_register_lan_clients(self):
        for seed in ({"driver": "unknown", "ip": "192.0.2.1"}, {**self.demo, "ip": "192.0.2.1"},
                     {**self.demo, "device_id": ""}, {**self.demo, "pixel_count": True}):
            with self.assertRaises(ValueError):
                self.start([seed])
        with self.assertRaises(ValueError):
            self.start([self.demo, self.demo])
        self.lan.assert_not_called()
