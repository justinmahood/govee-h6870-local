"""Virtual devices use the normal engine lifecycle without LAN hardware."""

from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from govee_h6870.devices import DeviceCapabilities
from govee_h6870.engine.device_manager import H6870Device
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
