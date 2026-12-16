"""Deterministic frame timing and local stream worker regressions."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from govee_h6870.engine.device_manager import DeviceManager
from govee_h6870.engine.pacing import FramePacer
from govee_h6870.engine.streaming import StreamRunner


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class TestFramePacer(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.pacer = FramePacer(30, clock=self.clock)
        self.enterContext(patch.object(self.pacer._changed, "wait", self.clock.advance))

    def test_retries_use_pacer_clock_and_only_count_consecutive_failures(self):
        self.pacer.fps = 50
        publish = Mock()
        runner = StreamRunner(self.pacer, threading.RLock(), publish)
        step = Mock(side_effect=[OSError(), 0, OSError(), 0, OSError(), OSError(), None])
        runner.run(step)
        times = [round(c.args[0], 3) for c in step.call_args_list]
        self.assertEqual(times, [0, 0.05, 0.07, 0.12, 0.14, 0.19, 0.29])
        publish.assert_called_with("ended")

    def test_rate_changes_after_ten_minutes_keep_animation_time(self):
        for _ in range(18001):
            elapsed = self.pacer.wait_for_frame()
        self.assertAlmostEqual(elapsed, 600.0)
        self.pacer.fps = 10
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 600.1)
        self.pacer.fps = 40
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 600.125)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 600.15)

    def test_rate_change_during_wait_recomputes_deadline(self):
        self.pacer.fps = 5
        self.assertEqual(self.pacer.wait_for_frame(), 0)

        waits = []

        def change_rate(delay):
            waits.append(delay)
            if len(waits) == 1:
                self.clock.advance(0.01)
                self.pacer.fps = 40
            else:
                self.clock.advance(delay)

        with patch.object(self.pacer._changed, "wait", change_rate):
            self.assertAlmostEqual(self.pacer.wait_for_frame(), 0.025)
        self.assertEqual([round(delay, 4) for delay in waits], [0.2, 0.015])

    def test_rate_change_wakes_a_sleeping_worker(self):
        pacer = FramePacer(1, clock=self.clock)
        pacer.wait_for_frame()
        entered = threading.Event()
        wait = pacer._changed.wait

        def signal_wait(delay):
            entered.set()
            # Only a notification should wake this waiter during the test.
            return wait(5)

        with patch.object(pacer._changed, "wait", signal_wait), ThreadPoolExecutor(1) as pool:
            future = pool.submit(pacer.wait_for_frame)
            try:
                self.assertTrue(entered.wait(1))
                self.clock.advance(0.025)
                pacer.fps = 50
                self.assertAlmostEqual(future.result(timeout=1), 0.025)
            finally:
                pacer.stop()

    def test_invalid_rates_are_rejected_without_changing_the_current_rate(self):
        for rate in (0, -5, float("nan"), float("inf"), -float("inf"), True, False):
            with self.subTest(rate=rate):
                with self.assertRaises(ValueError):
                    FramePacer(rate)
                with self.assertRaises(ValueError):
                    self.pacer.fps = rate
                self.assertEqual(self.pacer.fps, 30)

    def test_delayed_first_tick_starts_a_full_interval_at_the_new_rate(self):
        def late_wake(delay):
            self.pacer.fps = 50
            self.clock.advance(delay + 0.004)

        with patch.object(self.pacer._changed, "wait", late_wake):
            self.assertEqual(self.pacer.wait_for_frame(not_before=self.clock() + 0.1), 0)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 0.02)

    def test_render_cost_jitter_and_stall(self):
        self.pacer.fps = 20
        self.assertEqual(self.pacer.wait_for_frame(), 0)
        self.clock.advance(0.012)
        with patch.object(self.pacer._changed, "wait", lambda delay: self.clock.advance(delay + 0.002)):
            self.assertAlmostEqual(self.pacer.wait_for_frame(), 0.052)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 0.1)
        self.clock.advance(1.023)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 1.123)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 1.173)

    def test_over_budget_frames_run_at_the_renderers_throughput(self):
        for fps, cost in ((50, 0.021), (30, 0.034)):
            with self.subTest(fps=fps):
                pacer = FramePacer(fps, clock=self.clock)
                with patch.object(pacer._changed, "wait", self.clock.advance):
                    pacer.wait_for_frame()
                    for _ in range(100):
                        self.clock.advance(cost)
                        elapsed = pacer.wait_for_frame()
                    self.assertAlmostEqual(elapsed, 100 * cost)
                    self.assertAlmostEqual(pacer.wait_for_frame(), elapsed + 1 / fps)

    def test_wakeup_jitter_followed_by_a_short_overrun_does_not_drop_a_frame(self):
        self.pacer.fps = 50
        self.pacer.wait_for_frame()
        with patch.object(self.pacer._changed, "wait", lambda delay: self.clock.advance(delay + 0.004)):
            self.assertAlmostEqual(self.pacer.wait_for_frame(), 0.024)
        self.clock.advance(0.017)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 0.041)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 0.061)

    def test_output_deadline_survives_a_rate_change(self):
        self.pacer.wait_for_frame()
        self.pacer.fps = 50
        self.assertAlmostEqual(self.pacer.wait_for_frame(not_before=self.clock() + 0.15), 0.15)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 0.17)

    def test_late_wakeup_does_not_trigger_a_catch_up_burst(self):
        self.pacer.fps = 20
        self.pacer.wait_for_frame()
        with patch.object(self.pacer._changed, "wait", lambda _: self.clock.advance(1.049)):
            self.assertAlmostEqual(self.pacer.wait_for_frame(), 1.049)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 1.099)

    def test_stop_interrupts_pending_wait(self):
        pacer = FramePacer(30)
        pacer.wait_for_frame()
        entered = threading.Event()
        wait = pacer._changed.wait

        def signal_wait(delay):
            entered.set()
            return wait(delay)

        with patch.object(pacer._changed, "wait", signal_wait), ThreadPoolExecutor(1) as pool:
            future = pool.submit(pacer.wait_for_frame, not_before=pacer._clock() + 5)
            self.assertTrue(entered.wait(1))
            pacer.stop()
            self.assertIsNone(future.result(timeout=1))
        self.assertIsNone(pacer.wait_for_frame())


class TestStreamWorkers(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        clients = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        self.clients = [Mock(), Mock()]
        for client in self.clients:
            client.get_status.return_value = {"onOff": 1}
        clients.side_effect = self.clients
        manager = DeviceManager({}, Path(folder))
        self.addCleanup(manager.close_all)
        self.left = manager._add_device("192.0.2.1")
        self.right = manager._add_device("192.0.2.2")
        display = manager.register_display(name="pair", member_ids=[self.left.id, self.right.id])
        self.display = display

    def test_next_frame_time_uses_the_same_source_alias_as_delivery(self):
        with patch("govee_h6870.engine.device_manager.time") as device_time:
            device_time.monotonic.return_value = 1000.0
            self.left.push_music_frame([(1, 2, 3)] * 250, source="wled")
        expected = 1000.0 + 1 / self.left.max_fps
        self.assertEqual(self.left.next_frame_time("wled"), expected)
        self.assertEqual(self.left.next_frame_time("wled_audiosync"), expected)
        self.assertEqual(self.left.next_frame_time("sendspin"), 0)

    def _display_clock(self):
        clock = FakeClock()
        self.display.stream_fps = 50
        pacer = FramePacer(50, clock=clock)
        for module in ("device_manager", "display_runtime", "arbiter"):
            self.enterContext(patch(f"govee_h6870.engine.{module}.time")).monotonic = clock
        self.enterContext(patch("govee_h6870.engine.display_runtime.FramePacer", return_value=pacer))
        return clock, pacer

    def _run_display(self, clock, pacer, frames, *, render_cost=0.0, wait=None):
        """Run a fixed number of frames, cancelling the final render before dispatch."""
        times = []

        def render(elapsed):
            times.append(elapsed)
            clock.advance(render_cost)
            if len(times) == frames:
                pacer.stop()
            return [(1, 2, 3)] * 500

        with (
            patch.dict("govee_h6870.engine.display_runtime.STREAM_EFFECTS", {"probe": lambda *_: render}),
            patch.object(pacer._changed, "wait", wait or clock.advance),
        ):
            self.display._start_stream("probe")
            self.display._stream_thread.join(2)
            self.assertFalse(self.display._stream_thread.is_alive())
        return [round(t, 4) for t in times]

    def test_display_observes_slowest_member_cap_without_partial_frames(self):
        self.left.max_fps = 25
        clock, pacer = self._display_clock()
        times = self._run_display(clock, pacer, 5)
        self.assertEqual(times, [0.0, 0.04, 0.08, 0.12, 0.16])
        self.assertEqual([c.razer_colors.call_count for c in self.clients], [4, 4])

    def test_slow_member_retry_is_measured_from_failure_completion(self):
        clock, pacer = self._display_clock()
        starts = []

        def fail(*args, **kwargs):
            starts.append(clock())
            clock.advance(0.2)
            raise OSError("slow write")

        with patch.object(self.left, "push_display_frame", side_effect=fail):
            self._run_display(clock, pacer, 13)
        self.assertGreaterEqual(len(starts), 2)
        self.assertGreaterEqual(starts[1] - starts[0], 0.35)

    def test_display_waits_for_last_write_when_dispatch_is_staggered(self):
        clock, pacer = self._display_clock()
        self.left.max_fps = self.right.max_fps = 50

        def stagger(devs, send, **kwargs):
            first = send(0, devs[0])
            clock.advance(0.003)
            return [first, send(1, devs[1])]

        with patch.object(self.display, "_dispatch_parallel", stagger):
            times = self._run_display(clock, pacer, 4, render_cost=0.008)
        # Each render takes 8 ms, the second write trails by 3 ms, then its cap adds 20 ms.
        self.assertEqual(times, [0, 0.031, 0.062, 0.093])
        self.assertEqual([c.razer_colors.call_count for c in self.clients], [3, 3])

    def _preempt_display(self):
        for dev, client in zip((self.left, self.right), self.clients):
            dev.push_designer_frame([(1, 2, 3)] * 250)
            client.razer_colors.reset_mock()

    def test_preempted_display_backs_off_then_resumes(self):
        clock, pacer = self._display_clock()
        self._preempt_display()

        def release_during_wait(delay):
            clock.advance(delay)
            for dev in (self.left, self.right):
                dev.release_realtime_source("designer")

        times = self._run_display(clock, pacer, 3, wait=release_during_wait)
        self.assertEqual(times, [0, 0.15, 0.17])
        self.assertEqual([c.razer_colors.call_count for c in self.clients], [1, 1])

    def test_stopping_preempted_display_interrupts_backoff(self):
        _, pacer = self._display_clock()
        self._preempt_display()
        entered = threading.Event()
        wait = pacer._changed.wait
        delays = []

        def signal_wait(delay):
            delays.append(delay)
            entered.set()
            return wait(5)

        with patch.object(pacer._changed, "wait", signal_wait):
            self.display._start_stream("3D: Double Helix")
            worker = self.display._stream_thread
            try:
                self.assertTrue(entered.wait(1))
            finally:
                self.display._stop_stream()
            self.assertFalse(worker.is_alive())
        self.assertAlmostEqual(delays[0], 0.15)
        self.assertTrue(pacer.stopped)
        self.assertEqual([c.razer_colors.call_count for c in self.clients], [0, 0])

    def test_command_changes_rate_without_restarting_either_worker(self):
        for target, minimum, maximum in ((self.left, 5, 50), (self.display, 10, 50)):
            with self.subTest(target=target.id):
                target.apply_command({"effect": "3D: Double Helix", "stream_fps": 30})
                worker = target._stream_thread
                pacer = target._stream_pacer
                try:
                    target.apply_command({"stream_fps": 1})
                    self.assertEqual(pacer.fps, minimum)
                    target.apply_command({"stream_fps": 80})
                    self.assertEqual(pacer.fps, maximum)
                    self.assertIs(target._stream_thread, worker)
                    self.assertTrue(worker.is_alive())
                finally:
                    target.apply_command({"stop_effect": True})
                self.assertTrue(pacer.stopped)
                self.assertFalse(worker.is_alive())
