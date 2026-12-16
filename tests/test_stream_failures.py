"""Failures in local stream workers must leave the published state usable."""

from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from wavefront.effects.audio import AudioState
from wavefront.engine.arbiter import FrameSource
from wavefront.engine.device_manager import DeviceManager
from wavefront.engine.pacing import FramePacer
from wavefront.engine.streaming import StreamRunner
from wavefront.protocol import build_razer_frame

EFFECT = "3D: Rings"


class TestStreamFailures(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("wavefront._h6870_output.time.sleep"))
        clients = self.enterContext(patch("wavefront.engine.builtin_drivers.GoveeLanClient"))
        self.clients = [Mock(), Mock()]
        for client in self.clients:
            client.get_status.return_value = {"onOff": 1}
        clients.side_effect = self.clients
        self.manager = DeviceManager({}, Path(directory))
        self.addCleanup(self.manager.close_all)
        self.left, self.right = [self.manager._add_device(f"192.0.2.{n}") for n in (1, 2)]
        display_id = self.manager.register_display(name="pair", member_ids=[self.left.id, self.right.id]).display_id
        self.display = self.manager.displays[display_id]

    def test_temporary_write_failure_retries_and_keeps_the_animation_running(self):
        recovered = threading.Event()

        def write(_pixels):
            if self.clients[0].razer_colors.call_count == 2:
                raise OSError("connection lost")
            if self.clients[0].razer_colors.call_count > 2:
                recovered.set()

        self.clients[0].razer_colors.side_effect = write
        self.left.apply_command({"effect": EFFECT})
        self.assertTrue(recovered.wait(2))
        state = self.left.to_dict()
        self.assertEqual(state["mode"], "stream")
        self.assertEqual(state["stream_error_count"], 1)
        self.assertIn(self.left.id, state["last_stream_error"])
        self.assertTrue(self.left._stream_thread.is_alive())

    def test_persistent_write_failure_stops_and_publishes_clear_state(self):
        self.left.apply_command({"kelvin": 3100})
        self.clients[0].razer_colors.side_effect = [None, OSError("no route"), OSError("no route"), OSError("no route")]
        with patch.object(self.manager, "broadcast") as publish, patch.object(self.manager, "request_readback") as read:
            self.left.apply_command({"effect": EFFECT})
            self.left._stream_thread.join(2)
            state = publish.call_args.args[1]["display"]
        self.assertEqual(read.call_count, 2)  # Stream start and solid restore.
        self.assertFalse(self.left._stream_thread.is_alive())
        self.assertEqual((state["mode"], state["effect"]), ("white", ""))
        self.assertEqual(state["stream_error_count"], 3)
        self.assertEqual(self.clients[0].razer_colors.call_count, 4)
        self.clients[0].razer_arm.assert_called_with(False)
        self.clients[0].razer_colors.side_effect = None
        self.left.apply_command({"effect": EFFECT})
        self.assertEqual(self.left.to_dict()["stream_error_count"], 0)

    def test_display_renderer_failure_releases_leases_and_restores_members(self):
        def render(_t):
            if self.clients[0].razer_colors.call_count:
                raise ValueError("bad renderer")
            return [(0, 1, 2)] * 500

        self.display.apply_command({"kelvin": 3200})
        with patch.dict("wavefront.engine.display_runtime.STREAM_EFFECTS", {"probe": lambda *_: render}):
            self.display.apply_command({"effect": "probe"})
            self.display._stream_thread.join(2)
        self.assertFalse(self.display._stream_thread.is_alive())
        self.assertEqual((self.display.mode, self.display.effect), ("white", ""))
        self.assertIn("bad renderer", self.display.to_dict()["last_stream_error"])
        for dev in (self.left, self.right):
            self.assertIsNone(dev._owner)
            self.assertEqual(dev.mode, "white")

    def test_replaced_renderer_cannot_publish_a_late_failure(self):
        entered = threading.Event()
        stopped = threading.Event()

        def stalled(_elapsed):
            entered.set()
            stopped.wait(2)
            raise ValueError("retired renderer")

        with patch.dict("wavefront.engine.device_manager.STREAM_EFFECTS", {"old": lambda *_: stalled}):
            self.left.apply_command({"effect": "old"})
            self.assertTrue(entered.wait(1))
            pacer = self.left._stream_pacer
            stop = pacer.stop

            def signal_stop():
                stop()
                stopped.set()

            with patch.object(pacer, "stop", signal_stop):
                self.left.apply_command({"effect": EFFECT})
        self.assertEqual(self.left.effect, EFFECT)
        self.assertIsNone(self.left.to_dict()["last_stream_error"])
        self.assertTrue(self.left._stream_thread.is_alive())

    def test_display_keeps_healthy_strand_running_and_reports_recovery(self):
        failed, recovered = threading.Event(), threading.Event()
        def disconnect(_):
            if self.clients[0].razer_colors.call_count > 1:
                raise OSError("unavailable")

        self.clients[0].razer_colors.side_effect = disconnect
        original = self.display._on_runtime_change

        def observe(display):
            if display.to_dict()["failed_stream_members"] == [self.left.id]:
                failed.set()
            elif failed.is_set():
                recovered.set()
            original(display)

        frame = [(1, 2, 3)] * 250 + [(4, 5, 6)] * 250
        with (
            patch.object(self.display, "_on_runtime_change", observe),
            patch.dict("wavefront.engine.display_runtime.STREAM_EFFECTS", {"probe": lambda *_: lambda _t: frame}),
        ):
            self.display.apply_command({"kelvin": 3200})
            self.display.apply_command({"effect": "probe"})
            self.assertTrue(failed.wait(2))
            self.clients[0].razer_colors.side_effect = None
            self.assertTrue(recovered.wait(2))
            self.assertTrue(self.display._stream_thread.is_alive())
            self.assertGreater(self.clients[1].razer_colors.call_count, 1)
            self.assertEqual(self.display.to_dict()["failed_stream_members"], [])
            self.assertEqual(self.clients[0].razer_colors.call_args.args[0][0], (1, 2, 3))
            self.assertGreaterEqual(self.clients[0].razer_colors.call_count, 2)
            for write in self.clients[1].razer_colors.call_args_list:
                self.assertEqual(write.args[0][0], (4, 5, 6))
            for dev in (self.left, self.right):
                dev.apply_command({"on": False})
            self.display._stream_thread.join(2)
            self.assertIsNotNone(self.display.to_dict()["last_stream_error"])
            self.assertEqual((self.display.on, self.display.mode, self.display.effect), (False, "off", ""))

    def test_all_members_failing_stops_worker(self):
        for client in self.clients:
            client.razer_colors.side_effect = OSError("offline")
        self.display.apply_command({"effect": EFFECT})
        self.display._stream_thread.join(2)
        self.assertFalse(self.display._stream_thread.is_alive())
        # Startup powered the strands on. An unused display's initial idle
        # snapshot must not make the controller report those strands as off.
        self.assertTrue(self.left.on and self.right.on)
        self.assertEqual((self.display.to_dict()["on"], self.display.mode, self.display.effect), (True, "color", ""))
        self.assertTrue(self.display.to_dict()["failed_stream_members"])
        for client in self.clients:
            self.assertLessEqual(client.razer_colors.call_count, 1)
        self.assertTrue(all(dev._owner is None for dev in (self.left, self.right)))

    def test_failed_restore_cannot_leave_a_lease_after_display_worker_exits(self):
        def fail(_frame):
            for client in self.clients:
                client.set_brightness.side_effect = OSError("offline")
            raise OSError("offline")

        for client in self.clients:
            client.razer_colors.side_effect = fail
        self.display.apply_command({"effect": EFFECT})
        self.display._stream_thread.join(2)
        for dev in (self.left, self.right):
            self.assertIsNone(dev._owner)
            self.assertIsNone(dev._baseline)
            self.assertNotEqual(dev.mode, "stream")

    def test_member_structural_exit_during_slow_close_is_silent(self):
        frame, waiting, resume = threading.Event(), threading.Event(), threading.Event()
        self.clients[1].razer_colors.side_effect = lambda *_: frame.set()
        deadline, commit, close = self.left.next_frame_time, self.display.commit_edit, self.left.close

        def pending_deadline(source):
            # Freeze the display worker after delivery, just before its last
            # read of the removed device's lock-protected pacing information.
            if threading.current_thread() is self.display._stream_thread:
                waiting.set()
                if not resume.wait(4):
                    raise AssertionError("Removal did not commit")
            return deadline(source)

        def committed(edit):
            commit(edit)
            resume.set()

        def delayed():
            self.assertTrue(self.left._closed)
            self.assertFalse(worker.is_alive())
            self.assertIsNone(self.display._stream_thread)
            frame.clear()
            close()

        with (patch.object(self.left, "next_frame_time", pending_deadline),
              patch.object(self.display, "commit_edit", committed),
              patch.object(self.left, "close", delayed),
              patch.object(self.left._output, "close", wraps=self.left._output.close) as close_driver):
            try:
                self.display.apply_command({"effect": EFFECT})
                self.assertTrue(waiting.wait(2))
                worker = self.display._stream_thread
                self.manager.remove_device(self.left.id)
                close()
                close_driver.assert_called_once_with()
            finally:
                resume.set()
        self.assertFalse(frame.is_set())
        self.assertNotEqual(self.display.mode, "stream")
        self.assertIsNone(self.display._stream_thread)
        self.assertEqual(self.display.effect, "")
        self.assertIsNone(self.right._owner)

    def test_bad_pixels_in_one_or_both_slices_end_immediately(self):
        for client in self.clients:
            client.razer_colors.side_effect = build_razer_frame
        for invalid, count in (((1, 2), 1), ((1.0, 2, 3), 2)):
            frame = [(0, 1, 2)] * 500
            for i in range(count):
                frame[100 + 250 * i] = invalid
            renderer = Mock(return_value=frame)
            with patch.dict("wavefront.engine.display_runtime.STREAM_EFFECTS", {"bad": lambda *_: renderer}):
                self.display.apply_command({"effect": "bad"})
                self.display._stream_thread.join(2)
            self.assertFalse(self.display._stream_thread.is_alive())
            renderer.assert_called_once()
            self.assertRegex(self.display.to_dict()["last_stream_error"], "TypeError|ValueError|IndexError")
            self.assertEqual(self.display.to_dict()["failed_stream_members"], [])

    def test_strand_renderer_arm_and_restore_failures(self):
        self.clients[0].set_color.side_effect = OSError("restore error")
        with patch.dict("wavefront.engine.device_manager.STREAM_EFFECTS",
                        {"bad": lambda *_: Mock(side_effect=ValueError("bad pixels"))}):
            self.left.apply_command({"effect": "bad"})
            self.left._stream_thread.join(2)
        self.assertRegex(self.left.to_dict()["last_stream_error"], "bad pixels.*restore error")
        self.assertEqual(self.left.mode, "color")
        self.clients[1].razer_arm.side_effect = OSError("cannot arm")
        self.right.apply_command({"effect": EFFECT})
        self.right._stream_thread.join(2)
        self.assertEqual(self.right.to_dict()["stream_error_count"], 1)
        self.clients[1].razer_colors.assert_not_called()
        self.assertEqual(self.right.mode, "color")

    def test_failed_writes_do_not_extend_lease_and_restore_clears_owner(self):
        request = FrameSource("stream", "display:pair", "display:pair", override="stream")
        def send():
            self.left.push_display_frame([(1, 2, 3)] * 250, source=request, mode="stream", label="pair")

        with patch("time.monotonic", return_value=100.0) as clock:
            send()
            self.assertEqual(self.left.mode, "stream")
            self.clients[0].razer_colors.side_effect = OSError("no route")
            self.clients[0].set_brightness.side_effect = OSError("unavailable")
            for now in (101, 102, 103):
                clock.return_value = now
                with self.assertRaisesRegex(OSError, "no route"):
                    send()
            self.assertFalse(self.left.has_lease(request.session_id))
            self.assertIsNone(self.left._owner)
            self.assertIsNone(self.left._baseline)
            self.assertNotEqual(self.left.mode, "stream")

    def test_failed_power_restore_after_speech_keeps_manual_off(self):
        self.left.apply_command({"on": False})
        self.left.arm_speech()
        self.left.render_and_push_music(AudioState(playing=True), "sendspin", time.monotonic())
        self.clients[0].set_power.side_effect = OSError("offline")
        with self.assertRaises(OSError):
            self.left.disarm_speech()
        self.assertTrue(self.left._manual_off)
        self.assertEqual((self.left.on, self.left.mode), (False, "off"))

    def test_failed_animation_does_not_restart_after_display_music(self):
        ready, resume = threading.Event(), threading.Event()

        def render(_):
            ready.set()
            resume.wait(3)
            raise ValueError("bad renderer")

        self.display.apply_command({"kelvin": 3500})
        with patch.dict("wavefront.engine.display_runtime.STREAM_EFFECTS", {"bad": lambda *_: render}):
            self.display.apply_command({"effect": "bad"})
            self.assertTrue(ready.wait(2))
            self.manager.push_display_audio(AudioState(playing=True), "sendspin", time.monotonic())
            resume.set()
            worker = self.display._stream_thread
            worker.join(2)
            self.assertEqual(self.display.mode, "music")
            self.manager.release_source("sendspin")
            self.assertEqual(self.display.mode, "white")
            self.assertFalse(worker.is_alive())
            self.assertIs(self.display._stream_thread, worker)

    def test_recoveries_do_not_count_as_new_failures(self):
        runner = StreamRunner(FramePacer(50), threading.RLock(), Mock())
        runner.report_members(("first", "second"))
        runner.report_members(("second",))
        self.assertEqual(runner.status.errors, 1)
        self.assertEqual(runner.status.failed_members, ("second",))

    def test_stop_during_lock_contention_suppresses_retired_worker(self):
        lock, tried, publish = threading.RLock(), threading.Event(), Mock()
        wrapper = Mock(wraps=lock)
        def acquire(timeout):
            result = lock.acquire(timeout=timeout)
            tried.set()
            return result
        wrapper.acquire.side_effect = acquire
        runner = StreamRunner(FramePacer(50), wrapper, publish)
        with lock:
            worker = threading.Thread(target=runner.run, args=(Mock(side_effect=ValueError()),))
            worker.start()
            self.assertTrue(tried.wait(1))
            runner.pacer.stop()
            worker.join(1)
            self.assertFalse(worker.is_alive())
        publish.assert_not_called()
