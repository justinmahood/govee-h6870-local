"""Deterministic frame timing and local stream worker regressions."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from wavefront.engine.animations import EffectStyle, LocalAnimation, WAVE
from wavefront.engine.delivery import Timeline
from wavefront.engine.spaces import PlaybackPlan
from wavefront.rendering.geometry import rotate_points_z
from wavefront.engine.device_manager import DeviceManager
from wavefront.engine.pacing import FramePacer
from wavefront.engine.streaming import StreamRunner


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
        clients = self.enterContext(patch("wavefront.engine.builtin_drivers.GoveeLanClient"))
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
        with patch("wavefront.engine.device_manager.time") as device_time:
            device_time.monotonic.return_value = 1000.0
            self.left.push_music_frame([(1, 2, 3)] * 250, source="wled")
        expected = 1000.0 + 1 / self.left.max_fps
        self.assertEqual(self.left.next_frame_time("wled"), expected)
        self.assertEqual(self.left.next_frame_time("wled_audiosync"), expected)
        self.assertEqual(self.left.next_frame_time("sendspin"), 0)

    def test_local_and_coordinated_renderers_agree_at_the_same_ticks(self):
        preset = self.display.preset_store.save({
            "name": "Palette test", "category": "stream", "layers": [{"generator": "helix"}],
        })
        points = [(1., 0., .1), (.1, .9, .5), (-.3, -.5, .8)]
        for scale in (1, 4):
            for effect in ("3D: Spin", "3D: Rings", "3D: Barber", WAVE, preset.name):
                with self.subTest(scale=scale, effect=effect):
                    geometry = [(x * scale, y * scale, z * scale) for x, y, z in points]
                    style = EffectStyle(60, custom=((255, 0, 0), (10, 255, 100)))
                    yaw = 20
                    local = LocalAnimation(geometry, effect, preset if effect == preset.name else None,
                                           lambda: (yaw, style))
                    plan = PlaybackPlan("v1", tuple(rotate_points_z(geometry, yaw)), (), (), (),
                                        ((preset.name, preset),))
                    coordinated = plan.renderer(effect, style=style.as_dict())
                    for t in (0, .04, .08, .12):
                        if t == .08 and effect != WAVE:
                            style = EffectStyle(79, "Aurora")
                            coordinated.style = style
                        self.assertEqual(local(t), coordinated(t))
                    if effect == "3D: Spin":
                        # Compare against a renderer that has always faced the new
                        # direction and advanced through the same speed change.
                        yaw = -45
                        reference = PlaybackPlan("v2", tuple(rotate_points_z(geometry, yaw)), (), (), ())
                        rotated = reference.renderer(effect, style={"speed": 60})
                        for t in (0, .04, .08, .12):
                            if t == .08:
                                rotated.style = style
                            rotated(t)
                        self.assertEqual(local(.16), rotated(.16))

    def test_member_caps_and_deadlines_are_independent(self):
        clock = FakeClock()
        group = FramePacer(50, clock=clock)
        slow, fast = group.fork(), group.fork()
        with patch.object(group._changed, "wait", clock.advance):
            self.assertEqual((slow.wait_for_frame(), fast.wait_for_frame()), (0, 0))
            deadline = clock() + 1 / 25
            self.assertAlmostEqual(fast.wait_for_frame(), .02)
            self.assertAlmostEqual(slow.wait_for_frame(not_before=deadline), .04)
            self.assertAlmostEqual(fast.wait_for_frame(), .04)
            group.fps = 10
            self.assertEqual((slow.fps, fast.fps), (10, 10))
            group.stop()
            self.assertIsNone(fast.wait_for_frame())
            self.assertIsNone(slow.wait_for_frame())

    def test_staggered_reads_sample_once_and_skip_missed_ticks(self):
        clock = FakeClock()
        render = Mock(side_effect=lambda t: [(round(t * 50), 0, 0)])
        timeline = Timeline(render, 50, clock=clock)
        first = timeline.sample()
        clock.advance(.003)
        self.assertIs(first, timeline.sample())
        clock.advance(.12)
        self.assertEqual(timeline.sample(), [(6, 0, 0)])
        self.assertEqual(render.call_count, 2)

    def test_slow_handshake_samples_the_current_tick_before_first_delivery(self):
        import time
        starts, writes = [], []
        ready = threading.Event()

        def build(points, *_):
            def render(t):
                starts.append(t)
                return [(round(100 * t), 0, 0)] * len(points)
            return render

        original = self.left._output.ensure_stream

        def handshake(*args, **kwargs):
            if not writes:
                time.sleep(.16)
            original(*args, **kwargs)

        def record(frame):
            writes.append(frame[0][0])
            ready.set()

        with (patch.dict("wavefront.engine.display_runtime.STREAM_EFFECTS", {"clock": build}),
              patch.object(self.left._output, "ensure_stream", side_effect=handshake),
              patch.object(self.left._output, "write_frame", side_effect=record)):
            self.display.apply_command({"effect": "clock"})
            try:
                self.assertTrue(ready.wait(2))
                self.assertGreaterEqual(writes[0], round(starts[0] * 100) + 10)
                self.assertEqual(starts, sorted(set(starts)))
            finally:
                self.display.apply_command({"stop_effect": True})

    def test_slow_member_retry_is_measured_from_failure_completion(self):
        import time
        finished = []
        retried = threading.Event()

        push = self.left.push_display_frame

        def fail(*args, **kwargs):
            if not self.clients[0].razer_colors.call_count:
                return push(*args, **kwargs)
            if finished:
                finished.append(time.monotonic())
                retried.set()
            else:
                time.sleep(.05)
                finished.append(time.monotonic())
            raise OSError("slow write")

        with patch.object(self.left, "push_display_frame", side_effect=fail):
            self.display.apply_command({"effect": "3D: Spin"})
            try:
                self.assertTrue(retried.wait(2))
                self.assertGreaterEqual(finished[1] - finished[0], .145)
                self.assertGreater(self.clients[1].razer_colors.call_count, 1)
            finally:
                self.display.apply_command({"stop_effect": True})

    def test_preempted_display_backs_off_then_resumes(self):
        sent, waiting = threading.Event(), threading.Event()
        for dev, client in zip((self.left, self.right), self.clients):
            dev.push_designer_frame([(1, 2, 3)] * 250)
            client.razer_colors.reset_mock()
        original = FramePacer.wait_for_frame
        delays = []

        def observe(pacer, *, not_before=0):
            if not_before > pacer.now() + .1:
                delays.append(not_before - pacer.now())
                waiting.set()
            return original(pacer, not_before=not_before)

        with patch.object(FramePacer, "wait_for_frame", observe):
            self.display._start_stream("3D: Double Helix")
            try:
                self.assertTrue(waiting.wait(1))
                self.assertAlmostEqual(delays[0], .15, delta=.03)
                self.assertEqual([c.razer_colors.call_count for c in self.clients], [0, 0])
                self.clients[0].razer_colors.side_effect = lambda *_: sent.set()
                self.left.release_realtime_source("designer")
                self.assertTrue(sent.wait(2))
                self.assertEqual(self.clients[1].razer_colors.call_count, 0)
            finally:
                self.display._stop_stream()
            self.assertTrue(self.display._stream_pacer.stopped)

    def test_stopping_preempted_display_interrupts_backoff(self):
        entered = threading.Event()
        pacer = FramePacer(50)
        wait = pacer._changed.wait
        for dev in (self.left, self.right):
            dev.push_designer_frame([(1, 2, 3)] * 250)

        def hold(delay):
            entered.set()
            return wait(5)

        with patch("wavefront.engine.display_runtime.FramePacer", return_value=pacer), \
                patch.object(pacer._changed, "wait", hold):
            self.display._start_stream("3D: Double Helix")
            worker = self.display._stream_thread
            try:
                self.assertTrue(entered.wait(1))
            finally:
                self.display._stop_stream()
            self.assertFalse(worker.is_alive())
            self.assertTrue(pacer.stopped)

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
