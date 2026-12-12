"""Check both sides of the synchronous device driver boundary without sockets."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from govee_h6870.devices import DeviceCapabilities, DeviceDriver
from govee_h6870.engine.device_manager import H6870Device
from govee_h6870.outputs import H6870Driver
from govee_h6870.protocol import GoveeLanClient, SceneCatalog
from govee_h6870.rendering import VirtualOutput


class TestH6870Driver(unittest.TestCase):
    def setUp(self):
        self.client = Mock(spec=GoveeLanClient)
        self.driver = H6870Driver(self.client, reverse=True)
        self.clock = self.enterContext(patch("govee_h6870.outputs.time"))
        self.trace = Mock()
        self.trace.attach_mock(self.client, "lan")
        self.trace.attach_mock(self.clock.sleep, "sleep")

    def test_reuse_stream_then_restore_brightness_and_color_in_order(self):
        self.driver.ensure_stream(42)
        self.driver.ensure_stream(42)
        self.driver.set_rgb((1, 2, 3), brightness=65)
        self.driver.stop_stream()
        self.assertEqual(self.trace.mock_calls, [
            call.lan.set_power(True), call.sleep(0.03),
            call.lan.set_brightness(42), call.sleep(0.03),
            call.lan.razer_arm(True), call.sleep(0.05),
            call.lan.razer_arm(False), call.sleep(0.05),
            call.lan.set_power(True), call.sleep(0.03),
            call.lan.set_brightness(65), call.sleep(0.02),
            call.lan.set_color(1, 2, 3, kelvin=0),
        ])

    def test_failed_forced_start_retries_before_next_frame(self):
        self.driver.ensure_stream(90)
        self.client.razer_arm.side_effect = [OSError("unreachable"), None]
        with self.assertRaises(OSError):
            self.driver.ensure_stream(90, force=True)
        self.driver.ensure_stream(90)
        self.assertEqual(self.client.razer_arm.call_args_list, [call(True)] * 3)

    def test_calibration_bypasses_pairing_and_reversal(self):
        frame = [(i, 0, 0) for i in range(243)]
        with self.assertRaises(ValueError):
            self.driver.write_calibration(frame[:-1], arm=True, rearm=False, pattern=True)
        self.assertEqual(self.client.mock_calls, [])
        self.driver.prepare_calibration(50)
        self.driver.write_calibration(frame, arm=True, rearm=False, pattern=True)
        self.assertEqual(self.trace.mock_calls, [
            call.lan.set_power(True), call.sleep(0.05),
            call.lan.set_brightness(50), call.sleep(0.05),
            call.lan.razer_arm(True), call.sleep(0.05),
            call.lan.razer_arm(True), call.sleep(0.06),
            call.lan.razer_colors(frame), call.sleep(0.012), call.lan.razer_colors(frame),
        ])
        self.trace.reset_mock()
        self.driver.write_calibration(frame, arm=False, rearm=True, pattern=False)
        self.assertEqual(self.trace.mock_calls, [
            call.lan.razer_arm(True), call.sleep(0.03), call.lan.razer_colors(frame),
        ])

    def test_partial_calibration_start_restores_brightness_and_disarms_on_release(self):
        self.client.get_status.return_value = {"onOff": 1, "brightness": 80}
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dev = H6870Device("tree", "192.0.2.1", "Tree", SceneCatalog(), folder, Mock(), driver=self.driver)
        self.addCleanup(dev.close)
        self.client.razer_arm.side_effect = [None, OSError("second arm failed"), None]
        with self.assertRaisesRegex(OSError, "second arm"):
            dev.mapper_show_colors([(1, 2, 3)] * 243, arm=True)
        self.assertEqual(self.client.set_brightness.call_args_list, [call(30), call(80)])
        self.client.razer_colors.assert_not_called()
        dev.release_realtime_source("mapper")
        self.client.razer_arm.assert_called_with(False)
        self.assertEqual(dev.mode, "color")


class TestInjectedDriver(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lan = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        self.preview = VirtualOutput(37)
        self.driver = Mock(spec=DeviceDriver)
        self.driver.pixel_count = self.preview.pixel_count
        self.driver.capabilities = DeviceCapabilities(pixel_count=37)
        self.driver.write_frame.side_effect = self.preview.write_frame
        self.readback = Mock()

    def create_device(self):
        dev = H6870Device("preview", "", "Preview", SceneCatalog(), self.folder, Mock(),
                          sku="preview", request_readback=self.readback, driver=self.driver)
        self.addCleanup(dev.close)
        return dev

    def test_logical_frames_and_manual_restore_without_lan_or_polling(self):
        dev = self.create_device()
        self.assertEqual(len(dev.render_points()), 37)
        self.assertTrue(dev.reachable)
        self.assertIsNone(dev.last_seen)
        dev.apply_command({"rgb": [4, 5, 6], "brightness": 71})
        with self.assertRaisesRegex(ValueError, "Expected 37"):
            dev.push_external_ddp_frame([(0, 0, 0)] * 250)
        self.driver.ensure_stream.assert_not_called()
        frame = [(i, 0, 0) for i in range(37)]
        dev.push_external_ddp_frame(frame)
        self.driver.ensure_stream.assert_called_once_with(71)
        self.assertEqual(self.preview.last_frame, tuple(frame))
        self.assertEqual(dev.mode, "ddp")
        dev.release_realtime_source("ddp")
        self.assertEqual(dev.mode, "color")
        self.driver.set_rgb.assert_called_with((4, 5, 6))
        dev.poll_status_once()
        dev.close()
        dev.close()
        self.driver.close.assert_called_once()
        self.driver.read_status.assert_not_called()
        self.readback.assert_not_called()
        self.lan.assert_not_called()

    def test_inconsistent_driver_is_rejected_before_io(self):
        self.driver.pixel_count = 250
        with self.assertRaisesRegex(ValueError, "frame size"):
            self.create_device()
        self.assertEqual(self.driver.mock_calls, [])
        self.lan.assert_not_called()
