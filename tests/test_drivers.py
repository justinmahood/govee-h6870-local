"""Check both sides of the synchronous device driver boundary without sockets."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch

from govee_h6870.devices import DeviceCapabilities, DeviceDriver
from govee_h6870.effects.audio import AudioState
from govee_h6870.engine.device_manager import H6870Device
from govee_h6870.outputs import H6870Driver
from govee_h6870.protocol import GoveeLanClient, SceneCatalog
from govee_h6870.rendering import VirtualOutput


class TestH6870Driver(unittest.TestCase):
    def setUp(self):
        self.client = Mock(spec=GoveeLanClient)
        self.driver = H6870Driver(self.client, reverse=True)
        self.clock = self.enterContext(patch("govee_h6870._h6870_output.time"))
        self.clock.monotonic.return_value = 0.0
        self.trace = Mock()
        self.trace.attach_mock(self.client, "lan")
        self.trace.attach_mock(self.clock.sleep, "sleep")

    def test_reverse_is_always_boolean(self):
        driver = H6870Driver(self.client, reverse=1)
        self.assertIs(driver.reverse, True)
        driver.reverse = 0
        self.assertIs(driver.reverse, False)

    def test_rgb_waits_once_when_starting_off_then_uses_normal_spacing(self):
        self.client.get_status.return_value = {"onOff": 0}
        self.driver.read_status()
        self.trace.reset_mock()
        self.driver.set_rgb((1, 2, 3))
        self.clock.monotonic.return_value = 0.5
        self.driver.set_rgb((4, 5, 6))
        self.assertEqual(self.trace.mock_calls, [
            call.lan.set_power(True), call.sleep(0.45),
            call.lan.set_color(1, 2, 3, kelvin=0),
            call.lan.set_power(True), call.sleep(0.03),
            call.lan.set_color(4, 5, 6, kelvin=0),
        ])

    def test_rgb_restore_after_power_off_ignores_stale_on_reply(self):
        self.driver.set_power(False)
        self.client.get_status.return_value = {"onOff": 1}
        for _ in range(2):
            self.assertTrue(self.driver.read_status()["on"])
        self.trace.reset_mock()
        self.driver.set_rgb((4, 5, 6), brightness=65)
        self.assertEqual(self.trace.mock_calls, [
            call.lan.set_power(True), call.sleep(0.45),
            call.lan.set_brightness(65), call.sleep(0.02),
            call.lan.set_color(4, 5, 6, kelvin=0),
        ])

    def test_rgb_from_unknown_power_waits_even_after_failed_power_write(self):
        self.client.set_power.side_effect = [OSError("unreachable"), None]
        with self.assertRaises(OSError):
            self.driver.set_rgb((1, 2, 3))
        self.driver.set_rgb((4, 5, 6))
        self.clock.sleep.assert_called_once_with(0.45)
        self.client.set_color.assert_called_once_with(4, 5, 6, kelvin=0)

    def test_address_change_forgets_power_and_old_wake_deadline(self):
        self.clock.monotonic.return_value = -1.0
        self.driver.set_power(True)
        self.driver.update_address("192.0.2.2")
        self.client.get_status.return_value = {"onOff": 1}
        self.driver.read_status()
        self.driver.set_rgb((1, 2, 3))
        self.driver.update_address("192.0.2.3")
        self.clock.monotonic.return_value = 0.0
        self.driver.set_rgb((4, 5, 6))
        self.assertEqual(self.clock.sleep.call_args_list, [call(0.03), call(0.45)])

    @contextmanager
    def _in_flight_poll(self, on_off):
        entered, finish = threading.Event(), threading.Event()

        def delayed_status(*, timeout):
            entered.set()
            self.assertTrue(finish.wait(2))
            return {"onOff": on_off}

        with (
            patch.object(self.client, "get_status", side_effect=delayed_status),
            ThreadPoolExecutor(max_workers=1) as worker,
        ):
            poll = worker.submit(self.driver.read_status)
            try:
                self.assertTrue(entered.wait(1))
                yield
            finally:
                finish.set()
            self.assertEqual(poll.result(timeout=1), {"on": bool(on_off)})

    def test_poll_overlapping_power_on_cannot_restart_wake_delay(self):
        with self._in_flight_poll(on_off=0):
            self.driver.set_power(True)
        self.clock.monotonic.return_value = 0.5
        self.driver.set_rgb((1, 2, 3))
        self.clock.sleep.assert_called_once_with(0.03)

    def test_poll_overlapping_power_off_cannot_confirm_it(self):
        with self._in_flight_poll(on_off=0):
            self.driver.set_power(False)
        self.client.get_status.return_value = {"onOff": 1}
        self.assertTrue(self.driver.read_status()["on"])
        self.driver.set_rgb((1, 2, 3))
        self.clock.sleep.assert_called_once_with(0.45)

    def test_poll_overlapping_address_change_cannot_mark_new_address_on(self):
        with self._in_flight_poll(on_off=1):
            self.driver.update_address("192.0.2.2")
        self.driver.set_rgb((1, 2, 3))
        self.clock.sleep.assert_called_once_with(0.45)

    def test_scene_and_calibration_start_the_same_solid_wake_interval(self):
        with patch("govee_h6870._h6870_output.build_scene_frames", return_value=[]):
            self.driver.play_scene({}, speed=50, colors=[])
        self.clock.monotonic.return_value = 0.2
        self.driver.set_rgb((1, 2, 3))
        self.assertEqual(self.clock.sleep.call_args_list, [call(0.03), call(0.25)])
        self.clock.sleep.reset_mock()
        self.driver.set_power(False)
        self.driver.prepare_calibration(50)
        self.clock.monotonic.return_value = 0.64
        self.driver.set_rgb((4, 5, 6))
        self.assertEqual(self.clock.sleep.call_args_list, [call(0.05), call(0.03)])

    def test_white_waits_once_when_starting_off_then_uses_normal_spacing(self):
        self.client.get_status.return_value = {"onOff": 0}
        self.driver.read_status()
        self.trace.reset_mock()
        self.driver.set_white(3200)
        self.clock.monotonic.return_value = 0.5
        self.driver.set_white(3500)
        self.assertEqual(self.trace.mock_calls, [
            call.lan.set_power(True), call.sleep(0.45),
            call.lan.set_color(0, 0, 0, kelvin=3200),
            call.lan.set_power(True), call.sleep(0.03),
            call.lan.set_color(0, 0, 0, kelvin=3500),
        ])

    def test_white_waits_only_for_remaining_wake_time_after_power_on(self):
        self.driver.set_power(True)
        self.clock.monotonic.return_value = 0.2
        self.driver.set_white(3500)
        self.clock.sleep.assert_called_once_with(0.25)
        self.client.set_color.assert_called_once_with(0, 0, 0, kelvin=3500)

    def test_confirmed_on_does_not_shorten_or_restart_the_original_wake_interval(self):
        self.driver.set_power(True)
        for power in (0, 1):
            self.client.get_status.return_value = {"onOff": power}
            self.driver.read_status()
        self.clock.monotonic.return_value = 0.2
        self.driver.set_rgb((1, 2, 3))
        self.clock.sleep.assert_called_once_with(0.25)

    def test_off_reply_without_confirmation_of_wake_requires_full_solid_delay(self):
        self.driver.set_white(3200)
        self.client.get_status.return_value = {"onOff": 0}
        self.driver.read_status()
        self.clock.monotonic.return_value = 0.6
        self.clock.sleep.reset_mock()
        self.driver.set_rgb((1, 2, 3))
        self.clock.sleep.assert_called_once()
        self.assertAlmostEqual(self.clock.sleep.call_args.args[0], 0.45)

    def test_power_off_then_external_on_discards_previous_wake_deadline(self):
        self.driver.set_power(True)
        self.clock.monotonic.return_value = 0.1
        self.driver.set_power(False)
        for power in (0, 1):
            self.client.get_status.return_value = {"onOff": power}
            self.driver.read_status()
        self.clock.monotonic.return_value = 0.2
        self.driver.set_rgb((4, 5, 6))
        self.clock.sleep.assert_called_once_with(0.03)

    def test_rgb_uses_normal_spacing_until_an_external_power_off(self):
        self.client.get_status.return_value = {"onOff": 1}
        self.driver.read_status()
        self.driver.set_rgb((1, 2, 3))
        self.client.get_status.return_value = {"onOff": 0}
        self.driver.read_status()
        self.driver.set_rgb((4, 5, 6))
        self.assertEqual(self.clock.sleep.call_args_list, [call(0.03), call(0.45)])

    def test_reuse_stream_then_restore_brightness_and_color_in_order(self):
        self.driver.ensure_stream(42)
        self.driver.ensure_stream(42)
        self.clock.monotonic.return_value = 1.0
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

    def test_direct_power_off_invalidates_stream(self):
        self.driver.ensure_stream(80)
        self.driver.set_power(False)
        self.client.reset_mock()
        self.driver.ensure_stream(75)
        self.assertEqual(self.client.mock_calls, [
            call.set_power(True), call.set_brightness(75), call.razer_arm(True),
        ])

    def test_white_from_unknown_power_waits_before_restoring_brightness(self):
        self.driver.set_white(3500, brightness=42)
        self.assertEqual(self.trace.mock_calls, [
            call.lan.set_power(True), call.sleep(0.45),
            call.lan.set_brightness(42), call.sleep(0.02),
            call.lan.set_color(0, 0, 0, kelvin=3500),
        ])

    def test_white_uses_normal_spacing_until_an_external_power_off(self):
        for power in (1, 0):
            self.client.get_status.return_value = {"onOff": power}
            self.driver.read_status()
            self.driver.set_white(3500)
        self.assertEqual(self.clock.sleep.call_args_list, [call(0.03), call(0.45)])

    def test_white_uses_remaining_wake_time_after_scene(self):
        with patch("govee_h6870._h6870_output.build_scene_frames", return_value=[]):
            self.driver.play_scene({}, speed=50, colors=[])
        self.clock.monotonic.return_value = 0.2
        self.driver.set_white(3500)
        self.assertEqual(self.clock.sleep.call_args_list, [call(0.03), call(0.25)])

    def test_white_exits_frame_mode_and_optionally_restores_brightness(self):
        for brightness in (None, 42):
            self.driver.ensure_stream(80)
            self.clock.monotonic.return_value = 0.2
            self.trace.reset_mock()
            self.driver.set_white(3500, brightness=brightness)
            expected = [
                call.lan.razer_arm(False), call.sleep(0.05),
                call.lan.set_power(True), call.sleep(0.25),
            ]
            if brightness is not None:
                expected.extend([call.lan.set_brightness(brightness), call.sleep(0.02)])
            self.assertEqual(self.trace.mock_calls, [*expected, call.lan.set_color(0, 0, 0, kelvin=3500)])

    def test_scene_upload_exits_frame_mode_and_respects_customization(self):
        palette = [(1, 2, 3)]
        for customizable, colors in ((True, palette), (True, []), (False, palette)):
            self.driver.ensure_stream(80)
            self.client.reset_mock()
            scene = {"customizable": customizable}
            with patch("govee_h6870._h6870_output.build_scene_frames", return_value=[b"frame"]) as build:
                self.driver.play_scene(scene, speed=60, colors=colors)
                build.assert_called_once_with(scene, speed=60 if customizable else None,
                                              colors=colors if customizable and colors else None)
            self.assertEqual(self.client.mock_calls, [
                call.razer_arm(False), call.set_power(True), call.send_pt_real([b"frame"]),
            ])

    def test_status_translation_and_client_lifecycle(self):
        self.driver.update_address("192.0.2.2")
        self.assertEqual(self.client.ip, "192.0.2.2")
        self.client.get_status.return_value = {
            "onOff": 1, "brightness": 100, "colorTemInKelvin": 3200, "color": {"r": 4, "g": 5, "b": 6},
        }
        self.assertEqual(self.driver.read_status(),
                         {"on": True, "brightness": 100, "kelvin": 3200, "rgb": [4, 5, 6]})
        self.client.get_status.assert_called_once_with(timeout=1.0)
        self.client.get_status.return_value = {"onOff": 0, "brightness": 1, "color": None}
        self.assertEqual(self.driver.read_status(), {"on": False, "brightness": 1})
        for raw in (None, {}, {"onOff": 2}, {"onOff": 1, "brightness": "invalid"}):
            self.client.get_status.return_value = raw
            with self.assertRaises(ValueError):
                self.driver.read_status()
        self.driver.close()
        self.client.close.assert_called_once()

    def test_invalid_status_cannot_mark_a_strand_awake(self):
        for fields in (
            {"brightness": 0}, {"brightness": 255}, {"colorTemInKelvin": -1},
            {"color": dict(r=-1, g=2, b=3)}, {"color": dict(r=1, g=256, b=3)},
            {"color": 0}, {"color": False}, {"color": ""}, {"color": []}, {"color": {}},
        ):
            with self.subTest(fields=fields):
                self.client.get_status.return_value = {"onOff": 1, **fields}
                with self.assertRaises(ValueError):
                    self.driver.read_status()
                self.assertFalse(self.driver.resend_color((1, 2, 3), kelvin=0))
        self.driver.set_white(3500)
        self.clock.sleep.assert_called_once_with(0.45)

    def test_resend_color_requires_an_awake_unarmed_strand_and_sends_only_color(self):
        self.assertFalse(self.driver.resend_color((1, 2, 3), kelvin=0))
        self.client.get_status.return_value = {"onOff": 1}
        self.driver.read_status()
        self.trace.reset_mock()
        self.assertTrue(self.driver.resend_color((1, 2, 3), kelvin=0))
        self.assertTrue(self.driver.resend_color((0, 0, 0), kelvin=3200))
        self.assertEqual(self.trace.mock_calls, [
            call.lan.set_color(1, 2, 3, kelvin=0), call.lan.set_color(0, 0, 0, kelvin=3200),
        ])
        self.driver.ensure_stream(80)
        self.driver.read_status()
        self.trace.reset_mock()
        self.assertFalse(self.driver.resend_color((1, 2, 3), kelvin=0))
        self.assertEqual(self.trace.mock_calls, [])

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
        self.lan = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        self.preview = VirtualOutput(37)
        self.driver = Mock(spec=DeviceDriver)
        self.driver.pixel_count = self.preview.pixel_count
        self.driver.capabilities = DeviceCapabilities(pixel_count=37)
        self.driver.write_frame.side_effect = self.preview.write_frame
        self.readback = Mock()
        self.changed = Mock()

    def create_device(self, *, schedule=True):
        dev = H6870Device("preview", "", "Preview", SceneCatalog(), self.folder, self.changed,
                          sku="preview", request_readback=self.readback if schedule else None, driver=self.driver)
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

    def test_write_only_brightness_updates_reuse_power_and_stream(self):
        dev = self.create_device()
        dev.apply_command({"on": True})
        self.driver.set_rgb.assert_called_once()
        dev.apply_command({"on": True, "brightness": 75})
        self.driver.set_power.assert_not_called()
        wrote = threading.Event()

        def record(frame):
            self.preview.write_frame(frame)
            wrote.set()

        self.driver.write_frame.side_effect = record
        dev.apply_command({"effect": "3D: Rings"})
        self.assertTrue(wrote.wait(2))
        self.assertEqual(len(self.preview.last_frame), 37)
        dev.apply_command({"on": True, "brightness": 50})
        self.driver.set_brightness.assert_called_with(50)
        dev.close()
        self.assertFalse(any(c.kwargs.get("force") for c in self.driver.ensure_stream.call_args_list))
        self.driver.set_power.assert_not_called()

    def test_write_only_address_and_music_use_the_injected_driver(self):
        dev = self.create_device()
        dev.update_address("test-address")
        self.driver.update_address.assert_called_once_with("test-address")
        self.assertEqual(dev.ip, "test-address")
        self.changed.assert_called_once_with(dev)
        self.driver.read_status.assert_not_called()
        dev.render_and_push_music(AudioState(playing=True, bass=0.8), "sendspin", 1.0)
        self.assertEqual(dev.mode, "music")
        self.assertEqual(len(self.preview.last_frame), 37)

    def test_standalone_rgb_driver_supersedes_late_status_and_ignores_kelvin(self):
        self.driver.capabilities = DeviceCapabilities(37, status_readback=True)
        self.driver.read_status.return_value = {"on": False}
        dev = self.create_device(schedule=False)

        def write_during_read():
            dev.apply_command({"rgb": [1, 2, 3]})
            return {"on": False, "brightness": 57}

        self.driver.read_status.side_effect = write_during_read
        dev.poll_status_once()
        self.assertEqual(dev.reported_state, {"on": False})
        self.driver.read_status.side_effect = None
        self.driver.read_status.return_value = {"on": True, "kelvin": 4000, "rgb": [1, 2, 3]}
        self.assertIs(dev.poll_status_once(after_command=True), True)
        self.readback.assert_not_called()

    def test_invalid_status_never_partially_updates_the_device(self):
        self.driver.capabilities = DeviceCapabilities(37, status_readback=True)
        self.driver.read_status.return_value = {}
        dev = self.create_device()
        self.assertFalse(dev.reachable)
        self.assertIsNone(dev.last_seen)
        self.driver.read_status.return_value = {"on": True, "kelvin": 4000, "brightness": 53}
        dev.poll_status_once(initial=True)
        self.assertEqual((dev.mode, dev.brightness), ("color", 53))
        observed = dev.reported_state.copy()
        for bad in ({"on": True, "kelvin": None}, {"on": "no"}, {"on": False, "rgb": [1, 2]},
                    {"on": False, "brightness": -1}):
            self.driver.read_status.return_value = bad
            dev.poll_status_once(initial=True)
            self.assertEqual(dev.reported_state, observed)
            self.assertEqual((dev.mode, dev.brightness), ("color", 53))
        self.assertFalse(dev.reachable)

    def test_inconsistent_driver_is_rejected_before_io(self):
        self.driver.pixel_count = 250
        with self.assertRaisesRegex(ValueError, "frame size"):
            self.create_device()
        self.assertEqual(self.driver.mock_calls, [])
        self.lan.assert_not_called()
