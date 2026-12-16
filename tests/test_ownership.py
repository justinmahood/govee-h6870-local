"""Transitions that involve more than one input on the same strand."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from wavefront.engine.device_manager import DeviceManager


class TestOwnership(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        transport = self.enterContext(patch("wavefront.engine.builtin_drivers.GoveeLanClient"))
        self.client = transport.return_value
        self.client.get_status.return_value = {"onOff": 1}
        self.manager = DeviceManager({}, Path(directory))
        self.dev = self.manager._add_device("127.0.0.1")
        self.addCleanup(self.manager.close_all)
        self.frame = [(12, 34, 56)] * 250

    def test_power_off_while_frame_is_being_sent(self):
        sending = threading.Event()
        finish = threading.Event()

        def wait_for_send(_frame):
            sending.set()
            self.assertTrue(finish.wait(2))

        self.client.razer_colors.side_effect = wait_for_send
        with ThreadPoolExecutor(max_workers=2) as pool:
            frame = pool.submit(self.dev.push_external_ddp_frame, self.frame)
            self.assertTrue(sending.wait(2))
            off = pool.submit(self.dev.apply_command, {"on": False})
            finish.set()
            frame.result()
            off.result()

        self.client.reset_mock()
        self.dev.push_external_ddp_frame(self.frame)
        self.dev.push_music_frame(self.frame)
        self.dev.push_designer_frame(self.frame)
        self.assertEqual(self.dev.mode, "off")
        self.assertFalse(self.client.mock_calls)
        self.dev.apply_command({"on": True})
        self.dev.push_music_frame(self.frame)
        self.assertEqual(self.dev.mode, "music")

    def test_tuple_frames_reach_each_live_input_with_boolean_reverse(self):
        self.dev.reverse = 1
        self.assertIs(self.dev.reverse, True)
        frame = tuple((i, 0, 0) for i in range(250))
        for push in (self.dev.push_external_ddp_frame, self.dev.push_music_frame, self.dev.push_designer_frame):
            with self.subTest(push=push.__name__):
                self.client.razer_colors.reset_mock()
                push(frame)
                self.client.razer_colors.assert_called_once()
                self.assertEqual(self.client.razer_colors.call_args.args[0][0], (248, 0, 0))
        self.dev.reverse = 0
        self.assertIs(self.dev.reverse, False)

    def test_invalid_frame_cannot_claim_output(self):
        self.client.reset_mock()
        with self.assertRaises(ValueError):
            self.dev.push_designer_frame(self.frame[:-1])
        self.assertFalse(self.client.mock_calls)
        self.assertIsNone(self.dev._arbiter.active_source())
        self.dev.push_external_ddp_frame(self.frame)
        self.assertEqual(self.dev.mode, "ddp")

    def test_invalid_frame_cannot_interrupt_active_stream(self):
        sent = threading.Event()
        self.client.razer_colors.side_effect = lambda _: sent.set()
        effect = self.dev.stream_effect_names()[0]
        self.dev.apply_command({"effect": effect})
        self.assertTrue(sent.wait(2))
        worker = self.dev._stream_thread
        owner = self.dev._arbiter.active_source()
        with self.assertRaises(ValueError):
            self.dev.push_designer_frame(tuple(self.frame[:-1]))
        self.assertIs(self.dev._stream_thread, worker)
        self.assertEqual((self.dev.mode, self.dev.effect), ("stream", effect))
        self.assertEqual(self.dev._arbiter.active_source(), owner)
        sent.clear()
        self.assertTrue(sent.wait(2))

    def test_worker_and_live_input_share_strand_mapping(self):
        colors = [(i, 0, 0) for i in range(250)]
        sent = threading.Event()
        self.client.razer_colors.side_effect = lambda _: sent.set()
        self.dev.update_config(reverse=True)
        with patch.dict("wavefront.engine.device_manager.STREAM_EFFECTS",
                        {"ramp": lambda *_: lambda _t: colors}):
            self.dev.apply_command({"effect": "ramp"})
            self.assertTrue(sent.wait(2))
            self.dev._stop_stream()
            worker_frame = self.client.razer_colors.call_args.args[0]
            self.assertEqual((len(worker_frame), worker_frame[0]), (243, (248, 0, 0)))
            self.client.razer_colors.reset_mock()
            self.dev.push_external_ddp_frame(colors)
            self.client.razer_colors.assert_called_once_with(worker_frame)
            self.dev.update_config(reverse=False)
            self.dev.push_music_frame(colors)
            self.assertEqual(self.client.razer_colors.call_args.args[0][0], (0, 0, 0))

    def test_nested_preview_disconnect_restores_scene(self):
        scene = self.dev.apply_command({"scene": "Classic Christmas"})["effect"]
        self.dev.push_music_frame(self.frame)
        self.dev.push_designer_frame(self.frame, "first", "designer:first")
        self.dev.push_designer_frame(self.frame, "second", "designer:second")
        self.dev.release_realtime_source("designer:second")
        self.dev.release_realtime_source("sendspin")
        self.assertEqual(self.dev.effect, "first")
        self.dev.release_realtime_source("designer:first")
        self.assertEqual((self.dev.mode, self.dev.effect), ("scene", scene))

    def test_preview_release_hands_back_to_music_without_disarming(self):
        self.dev.push_music_frame(self.frame)
        self.dev.push_designer_frame(self.frame)
        self.client.reset_mock()
        self.dev.release_realtime_source("designer")
        self.assertFalse(self.client.mock_calls)
        self.dev.push_music_frame(self.frame)
        self.assertEqual(self.dev.mode, "music")
        self.client.razer_arm.assert_not_called()
        self.dev.release_realtime_source("sendspin")
        self.assertEqual(self.dev.mode, "color")
        self.client.razer_arm.assert_called_once_with(False)

    def test_ddp_timeout_and_policy_change_restore_white(self):
        self.dev.apply_command({"kelvin": 3200})
        with patch("time.monotonic", return_value=10):
            self.dev.push_external_ddp_frame(self.frame)
        with patch("time.monotonic", return_value=14):
            self.dev.expire_source()
        self.assertEqual(self.dev.mode, "white")
        self.assertEqual(self.dev.ddp_fps, 0)
        self.client.razer_arm.assert_called_with(False)
        self.dev.push_external_ddp_frame(self.frame)
        self.dev.apply_command({"sync_source": "off"})
        self.assertEqual((self.dev.mode, self.dev.kelvin), ("white", 3200))

    def test_nested_preemption_restores_baseline_without_restarting_a_retired_stream(self):
        effect = self.dev.stream_effect_names()[0]
        self.dev.apply_command({"kelvin": 3450})
        self.dev.apply_command({"effect": effect})
        original = self.dev._stream_thread
        self.dev.push_music_frame(self.frame)
        self.assertFalse(original.is_alive())
        self.dev.push_designer_frame(self.frame)
        self.dev.release_realtime_source("sendspin")
        self.dev.release_realtime_source("designer")
        self.assertEqual((self.dev.mode, self.dev.kelvin, self.dev.effect), ("white", 3450, ""))
        self.assertIsNone(self.dev._stream_thread)

    def test_stalled_renderer_cannot_write_after_stream_replacement(self):
        entered = threading.Event()
        resume = threading.Event()

        def stalled_renderer(_elapsed):
            entered.set()
            resume.wait(5)
            return self.frame

        with patch.dict("wavefront.engine.device_manager.STREAM_EFFECTS",
                        {"stalled": lambda *_: stalled_renderer}):
            self.dev.apply_command({"effect": "stalled"})
            try:
                self.assertTrue(entered.wait(2))
                worker = self.dev._stream_thread
                self.dev.apply_command({"rgb": [1, 2, 3]})
                self.dev.push_external_ddp_frame(self.frame)
                self.client.razer_colors.assert_called_once()
            finally:
                resume.set()
            worker.join(2)
            self.assertFalse(worker.is_alive())
            self.client.razer_colors.assert_called_once()

    def test_calibration_session_preempts_inputs_and_expires(self):
        with patch("time.monotonic", return_value=10):
            self.dev.mapper_show_pattern("off", arm=True, source="mapper:first")
            with self.assertRaises(ValueError):
                self.dev.mapper_show_pattern("off", arm=True, source="mapper:second")
            self.dev.push_designer_frame(self.frame)
            self.dev.mapper_show_pattern("release", source="mapper:second")
            self.assertEqual(self.dev.mode, "mapper")
        with patch("time.monotonic", return_value=16):
            self.dev.expire_source()
        self.assertEqual(self.dev.mode, "color")
        with self.assertRaises(ValueError):
            self.dev.mapper_show_pattern("single", 1, source="mapper:first")
