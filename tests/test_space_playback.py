"""Exercise playback with real worker clocks, controlled animation time and virtual outputs."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineRuntime, LayoutConflictError, RuntimeConfig, SpacePlan, StreamUnavailableError


class TestSpacePlayback(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.config = RuntimeConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())),
            auto_discover=False,
            devices=[{"driver": "virtual", "device_id": key, "pixel_count": 1} for key in ("left", "right")],
        )
        self.runtime = await self.enterAsyncContext(EngineRuntime(self.config))
        self.left, self.right = self.runtime.devices.values()
        self.outputs = [d._output for d in self.runtime.manager.ordered_devices()]
        self.selection = dict(display_ids=["device:left", "device:right"], placements={
            "device:left": {"position": [0, 0, 0]}, "device:right": {"position": [1, 0, 0]},
        })
        self.plan = await self.runtime.compile_space(self.selection)
        self.revision = self.plan.revision

    async def start(self):
        return await self.runtime.start_space(self.selection, revision=self.revision, speed_mps=2)

    async def wait_for(self, condition):
        async with asyncio.timeout(4):
            while not condition(status := await self.runtime.space_playback()):
                await asyncio.sleep(0.01)
        return status

    async def test_stalled_output_joins_current_tick_and_wave_travels_one_meter_in_half_a_second(self):
        waiting, resume = threading.Event(), threading.Event()
        left, right = self.outputs
        connect = right.ensure_stream

        def block(brightness):
            waiting.set()
            if not resume.wait(3):
                raise TimeoutError()
            connect(brightness)

        for target in (self.left, self.right):
            await target.command({"brightness": 100})
        renderer = self.plan.renderer((await self.runtime.space_catalog())["wave_effect"], speed_mps=2)
        with (patch("govee_h6870.engine.playback.time") as clock,
              patch.object(SpacePlan, "renderer", wraps=renderer, return_value=renderer) as build,
              patch.object(right, "ensure_stream", side_effect=block),
              patch.object(right, "write_frame", wraps=right.write_frame) as writes):
            clock.monotonic.return_value = 10.0
            try:
                started = await self.start()
                await self.wait_for(lambda s: waiting.is_set() and s["frames"]["left"] >= 4)
                initial = left.last_frame
                self.assertEqual(initial, (renderer(0)[0],))
                self.assertFalse(writes.called)
                clock.monotonic.return_value = 10.5
                await self.wait_for(lambda s: left.last_frame != initial)
            finally:
                resume.set()
            await self.wait_for(lambda s: s["state"] == "playing")
            self.assertEqual(right.last_frame, initial)
            self.assertEqual(writes.call_args_list[0].args[0], list(initial))
            self.assertEqual(left.last_frame, (renderer(0.5)[0],))
            build.assert_called_once()
            await self.runtime.stop_space(started["session_id"])

    async def test_first_write_failure_and_later_delivery_failure_restore_both_outputs(self):
        left, right = self.outputs
        for first in (True, False):
            with self.subTest(first=first):
                if not first:
                    await self.start()
                    await self.wait_for(lambda s: s["state"] == "playing")
                with patch.object(right, "write_frame", side_effect=OSError("private key")) as io:
                    if first:
                        await self.start()
                    status = await self.wait_for(lambda s: s["state"] == "failed")
                    self.assertEqual(io.call_count, 1 if first else 3)
                self.assertNotIn("private key", str(status))
                self.assertEqual(left.last_frame, right.last_frame)
                self.assertEqual(left.last_frame, ((0, 0, 0),))
                self.assertFalse(any(d.has_lease(status["session_id"]) for d in self.runtime.manager.ordered_devices()))

    async def test_lost_output_never_reclaims_or_overwrites_a_new_owner(self):
        await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        dev = self.runtime.manager.devices["right"]
        dev.push_designer_frame([(22, 33, 44)])
        before = await self.right.virtual_frame()
        await self.wait_for(lambda s: s["state"] == "failed")
        self.assertTrue(dev.has_lease("designer"))
        self.assertEqual(await self.right.virtual_frame(), before)
        self.assertEqual(await self.left.virtual_frame(), ((0, 0, 0),))

    async def test_cancellation_while_compiling_does_not_orphan_playback(self):
        waiting, resume = threading.Event(), threading.Event()
        compile_plan = self.runtime._spaces.compile

        def block(*args):
            waiting.set()
            if not resume.wait(3):
                raise TimeoutError()
            return compile_plan(*args)

        with patch.object(self.runtime._spaces, "compile", side_effect=block):
            task = asyncio.create_task(self.start())
            self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
            task.cancel()
            resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual((await self.runtime.space_playback())["state"], "stopped")
            self.assertEqual(await self.left.virtual_frame(), ((0, 0, 0),))

    async def test_explicit_stop_during_first_frame_io_error_finishes_stopped(self):
        left, right = self.outputs
        await self.left.command({"rgb": [10, 20, 30], "brightness": 100})
        before = await self.left.virtual_frame()
        waiting, abort = threading.Event(), threading.Event()

        def fail_on_abort(_brightness):
            waiting.set()
            if not abort.wait(3):
                raise TimeoutError()
            raise OSError("connection aborted")

        with patch.object(right, "ensure_stream", side_effect=fail_on_abort):
            started = await self.start()
            try:
                await self.wait_for(lambda s: waiting.is_set() and s["frames"]["left"] >= 1)
                stop_task = asyncio.create_task(self.runtime.stop_space(started["session_id"]))
                await self.wait_for(lambda s: s["state"] == "stopping")
            finally:
                abort.set()
            stopped = await stop_task
        self.assertEqual(stopped["state"], "stopped")
        self.assertIsNone(stopped["error"])
        self.assertEqual((await self.runtime.space_playback())["state"], "stopped")
        self.assertEqual(left.last_frame, before)
        self.assertEqual(right.last_frame, ((0, 0, 0),))
        self.assertFalse(any(d.has_lease(started["session_id"]) for d in self.runtime.manager.ordered_devices()))

    async def test_stream_unavailable_rollback_restores_started_output_without_touching_unavailable_output(self):
        left, right = self.outputs
        await self.left.command({"rgb": [10, 20, 30], "brightness": 100})
        before = await self.left.virtual_frame()
        waiting, fail = threading.Event(), threading.Event()

        def refuse(_brightness):
            waiting.set()
            if not fail.wait(3):
                raise TimeoutError()
            raise StreamUnavailableError("busy elsewhere")

        with (patch.object(right, "ensure_stream", side_effect=refuse),
              patch.object(right, "stop_stream", wraps=right.stop_stream) as stop_stream,
              patch.object(right, "set_power", wraps=right.set_power) as set_power,
              patch.object(right, "set_rgb", wraps=right.set_rgb) as set_rgb,
              patch.object(right, "write_frame", wraps=right.write_frame) as write_frame):
            started = await self.start()
            try:
                await self.wait_for(lambda s: waiting.is_set() and s["frames"]["left"] >= 1)
            finally:
                fail.set()
            status = await self.wait_for(lambda s: s["state"] == "failed")
        self.assertEqual(left.last_frame, before)
        stop_stream.assert_not_called()
        set_power.assert_not_called()
        set_rgb.assert_not_called()
        write_frame.assert_not_called()
        self.assertFalse(any(d.has_lease(started["session_id"]) for d in self.runtime.manager.ordered_devices()))
        self.assertEqual(status["session_id"], started["session_id"])

    async def test_mid_playback_reverse_and_removal_cancel_and_restore_active_session(self):
        left, right = self.outputs
        await self.left.command({"rgb": [10, 20, 30], "brightness": 100})
        await self.right.command({"rgb": [40, 50, 60], "brightness": 100})
        left_before = await self.left.virtual_frame()
        right_before = await self.right.virtual_frame()

        first = await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        await self.right.update_config({"reverse": True})
        status = await self.wait_for(lambda s: s["state"] == "failed")
        self.assertIn("Control changed", status["error"])
        self.assertEqual(left.last_frame, left_before)
        self.assertEqual(right.last_frame, right_before)
        self.assertFalse(any(d.has_lease(first["session_id"]) for d in self.runtime.manager.ordered_devices()))

        self.revision = (await self.runtime.space_catalog())["revision"]
        second = await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        await self.right.remove()
        status = await self.wait_for(lambda s: s["state"] == "failed")
        self.assertIn("Control changed", status["error"])
        self.assertEqual(left.last_frame, left_before)
        self.assertNotIn("right", self.runtime.manager.devices)
        self.assertFalse(self.runtime.manager.devices["left"].has_lease(second["session_id"]))

    async def test_restore_error_during_worker_cleanup_still_completes_session(self):
        left, right = self.outputs
        await self.left.command({"rgb": [10, 20, 30], "brightness": 100})
        await self.right.command({"rgb": [40, 50, 60], "brightness": 100})
        left_before = await self.left.virtual_frame()

        started = await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        with patch.object(right, "set_rgb", side_effect=OSError("private restore failure")):
            async with asyncio.timeout(4):
                stopped = await self.runtime.stop_space(started["session_id"])
        self.assertEqual(stopped["state"], "failed")
        self.assertIn("Could not restore", stopped["error"])
        self.assertNotIn("private restore failure", str(stopped))
        self.assertEqual(left.last_frame, left_before)
        self.assertFalse(any(d.has_lease(started["session_id"]) for d in self.runtime.manager.ordered_devices()))

        follow_up = await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        ended = await self.runtime.stop_space(follow_up["session_id"])
        self.assertEqual(ended["state"], "stopped")

    async def test_concurrent_start_space_allows_only_one_winner_without_leaking_streams(self):
        compile_plan = self.runtime._spaces.compile
        barrier = threading.Barrier(2, timeout=3)

        def synchronized_compile(*args):
            barrier.wait()
            return compile_plan(*args)

        with patch.object(self.runtime._spaces, "compile", side_effect=synchronized_compile):
            results = await asyncio.gather(self.start(), self.start(), return_exceptions=True)
        conflicts = [r for r in results if isinstance(r, LayoutConflictError)]
        winners = [r for r in results if isinstance(r, dict)]
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(len(winners), 1)
        winner = winners[0]
        active = await self.wait_for(lambda s: s["state"] == "playing")
        self.assertEqual(active["session_id"], winner["session_id"])
        stopped = await self.runtime.stop_space(winner["session_id"])
        self.assertEqual(stopped["state"], "stopped")
        self.assertFalse(any(d.has_lease(winner["session_id"]) for d in self.runtime.manager.ordered_devices()))
        for output in self.outputs:
            self.assertEqual(output.last_frame, ((0, 0, 0),))
