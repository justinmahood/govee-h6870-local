"""Deterministic frame timing and local stream worker regressions."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from govee_h6870.engine.device_manager import DeviceManager
from govee_h6870.engine.pacing import FramePacer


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

    def test_render_cost_jitter_and_missed_slots(self):
        self.pacer.fps = 20
        self.assertEqual(self.pacer.wait_for_frame(), 0)
        self.clock.advance(0.012)
        with patch.object(self.pacer._changed, "wait", lambda delay: self.clock.advance(delay + 0.002)):
            self.assertAlmostEqual(self.pacer.wait_for_frame(), 0.052)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 0.1)
        self.clock.advance(1.023)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 1.15)
        self.assertAlmostEqual(self.pacer.wait_for_frame(), 1.2)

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
        clients = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        self.clients = [Mock(), Mock()]
        for client in self.clients:
            client.get_status.return_value = {"onOff": 1}
        clients.side_effect = self.clients
        manager = DeviceManager({}, Path(folder))
        self.addCleanup(manager.close_all)
        self.left = manager._add_device("192.0.2.1")
        self.right = manager._add_device("192.0.2.2")
        group = manager.create_group(name="pair", member_ids=[self.left.id, self.right.id])
        self.group = manager.groups[group["id"]]

    def test_group_observes_slowest_member_cap_without_partial_frames(self):
        self.left.max_fps = 25
        self.group.stream_fps = 50
        clock = FakeClock()
        pacer = FramePacer(50, clock=clock)
        times = []

        def render(elapsed):
            times.append(elapsed)
            if len(times) == 5:
                pacer.stop()
            return [(1, 2, 3)] * 500

        with (
            patch.object(pacer._changed, "wait", clock.advance),
            patch("govee_h6870.engine.device_manager.time") as device_time,
            patch("govee_h6870.engine.groups.FramePacer", return_value=pacer),
            patch.dict("govee_h6870.engine.groups.STREAM_EFFECTS", {"probe": lambda *_: render}),
        ):
            device_time.monotonic = clock
            self.group._start_stream("probe")
            self.group._stream_thread.join(2)
            self.assertFalse(self.group._stream_thread.is_alive())
        self.assertEqual([round(t, 4) for t in times], [0.0, 0.04, 0.08, 0.12, 0.16])
        # The last render was cancelled before dispatch.
        self.assertEqual([c.razer_colors.call_count for c in self.clients], [4, 4])

    def test_command_changes_rate_without_restarting_either_worker(self):
        for target, minimum, maximum in ((self.left, 5, 50), (self.group, 10, 50)):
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
