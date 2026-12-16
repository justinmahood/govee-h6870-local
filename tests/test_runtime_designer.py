"""Designer previews with the base wheel, virtual strands and no HTTP server."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

from wavefront.engine import DesignerFrame, DesignerSession, EngineConfig, EngineRuntime
from wavefront.rendering.audio_features import AudioState

RENDER = "wavefront.engine.animations.ComposedEffectRenderer.render"
DESK = {"driver": "virtual", "device_id": "desk", "pixel_count": 2}
SOLID = {"rgb": [10, 20, 30], "brightness": 100}


class TestRuntimeDesigner(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.engine = await self.enterAsyncContext(EngineRuntime(EngineConfig(
            data_dir=directory, auto_discover=False, devices=[
                DESK, {"driver": "virtual", "device_id": "wall", "pixel_count": 3},
            ],
        )))
        self.desk, self.wall = self.engine.devices.values()
        self.device = self.engine.manager.devices["desk"]

    async def test_preview_only_and_detached_draft_and_levels(self):
        async with self.engine.designer() as preview:
            self.assertIsInstance(preview, DesignerSession)
            frames = preview.frames()
            self.assertEqual(len((await anext(frames)).pixels), 250)
            draft = {"name": "Test", "layers": [{"generator": "wave"}]}
            levels = {"bass": 0.8}
            await preview.configure({"target": self.desk, "audio_mode": "manual", "manual": levels,
                                     "preset": draft, "speed": 61})
            draft["layers"].clear()
            levels["bass"] = 0
            preview.tap_downbeat()
            frame = await anext(frames)
            self.assertIsInstance(frame, DesignerFrame)
            self.assertEqual(len(frame.pixels), 2)
            self.assertEqual(frame.audio_source, "synth")
            self.assertEqual(frame.audio.bass, 0.8)
            self.assertEqual((frame.audio.mids, frame.audio.highs, frame.audio.loudness), (0.4, 0.35, 0.45))
            self.assertGreater(frame.audio.downbeat_flash, 0)
            self.assertIsNone(frame.output_disabled)
            await preview.configure({"manual": {"mids": 0.25}})
            updated = (await anext(frames)).audio
            self.assertEqual((updated.bass, updated.mids, updated.highs, updated.loudness), (0.8, 0.25, 0.35, 0.45))
            self.assertFalse((await self.desk.snapshot())["on"])
            self.assertEqual(await self.engine.list_presets(), [])
        self.assertIsNone(await anext(frames, None))
        with self.assertRaisesRegex(RuntimeError, "closed"):
            preview.tap_beat()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            await preview.configure({})

    async def test_draft_tracks_saved_program_across_geometry_and_live_layer_edits(self):
        from wavefront.engine.animations import Animation, EffectStyle
        from wavefront.engine.programs import Program
        from wavefront.rendering.composer import EffectPreset, STARTER_TEMPLATES

        draft = next(p for p in STARTER_TEMPLATES if p["name"] == "Candy Cane Vortex")
        points = [(-4., 2., 3.), (3., -1., 7.)]
        audio = AudioState(playing=True, bass=.8)
        style = EffectStyle(61, custom=tuple(self.device.active_palette_rgb()))
        saved = Program.effect(Animation(tuple(points), "preset:test", style, preset=EffectPreset.from_dict(draft)))
        self.enterContext(patch.object(self.device, "render_points", return_value=points))
        async with self.engine.designer() as preview:
            await preview.configure({"target": self.desk, "preset": draft, "speed": 61})
            self.assertEqual(preview._program.audio, saved.audio)
            samples = []
            for i, t in enumerate((10., 10.1, 10.2)):
                if i == 1:
                    await preview.configure({"preset": {**draft, "name": "Edited in place"}})
                if i == 2:
                    points.reverse()
                    saved.animation.orient(points, 0)
                pixels = preview._render(t, "manual", audio).pixels
                self.assertEqual(pixels, tuple(saved.sample(t, audio)))
                samples.append(pixels)
            self.assertNotEqual(samples[0], samples[1])
        self.assertFalse((await self.desk.snapshot())["on"])

    async def test_preview_size_applies_only_without_target_geometry(self):
        display = await self.engine.assemble_display(name="Pair", member_ids=["desk", "wall"])
        async with self.engine.designer(preview_pixels=37) as preview:
            frames = preview.frames()
            self.assertEqual(len((await anext(frames)).pixels), 37)
            await preview.configure({"target": self.wall})
            self.assertEqual(len((await anext(frames)).pixels), 3)
            await preview.configure({"target": display})
            self.assertEqual(len((await anext(frames)).pixels), 5)
            await preview.configure({"target": None})
            self.assertEqual(len((await anext(frames)).pixels), 37)
        async with self.engine.designer(preview_pixels=1) as preview:
            self.assertEqual(len((await anext(preview.frames())).pixels), 1)
        for size in (0, -1, True, False, None, 2.5):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "positive integer"):
                async with self.engine.designer(preview_pixels=size):
                    self.fail("Invalid preview size accepted")

    async def test_live_audio_uses_loop_and_returns_a_snapshot(self):
        audio = AudioState(bass=0.7, album_colors=[(4, 5, 6)])
        loop = asyncio.get_running_loop()

        def sample():
            self.assertIs(asyncio.get_running_loop(), loop)
            return "player", audio

        async with self.engine.designer(live_audio=sample) as preview:
            await preview.configure({"audio_mode": "live"})
            frame = await anext(preview.frames())
            self.assertEqual(frame.audio_source, "player")
            self.assertEqual(frame.audio, audio)
            frame.audio.album_colors.clear()
            self.assertTrue(audio.album_colors)
        async with self.engine.designer() as preview:
            await preview.configure({"audio_mode": "live"})
            self.assertEqual((await anext(preview.frames())).audio_source, "idle")

    async def test_invalid_live_audio_providers_and_samples(self):
        for provider in (False, AsyncMock()):
            with self.assertRaisesRegex(ValueError, "synchronous"):
                async with self.engine.designer(live_audio=provider):
                    self.fail("Opened an invalid session")
        for sample in (None, ("player",), (1, AudioState()), ("player", None)):
            async with self.engine.designer(live_audio=lambda: sample) as preview:
                await preview.configure({"audio_mode": "live"})
                with self.assertRaisesRegex(ValueError, "AudioState"):
                    await anext(preview.frames())

    async def test_slow_reader_and_closed_preview_skip_pacing_sleep(self):
        async with self.engine.designer() as preview:
            frames = preview.frames()
            with patch("wavefront.engine.designer.time") as clock:
                clock.monotonic.side_effect = [1.0, 1.5, 1.5]
                await anext(frames)
                with patch("wavefront.engine.designer.asyncio", sleep=AsyncMock()) as scheduling:
                    await anext(frames)
                    scheduling.sleep.assert_not_awaited()
        with patch("wavefront.engine.designer.asyncio", sleep=AsyncMock()) as scheduling:
            self.assertIsNone(await anext(frames, None))
            scheduling.sleep.assert_not_awaited()

    async def test_transient_write_failure_skips_one_frame_and_recovers(self):
        await self.desk.command(SOLID)
        output = self.device._output
        write = output.write_frame
        attempts = []

        def flaky(pixels):
            attempts.append(tuple(pixels))
            if len(attempts) == 1:
                raise ConnectionError("temporary driver failure")
            write(pixels)

        async with self.engine.designer() as preview:
            await preview.configure({"target": self.desk, "live_output": True})
            frames = preview.frames()
            with patch.object(output, "write_frame", flaky):
                with self.assertLogs("wavefront.engine.designer", "DEBUG"):
                    first = await anext(frames)
                self.assertEqual((await self.desk.snapshot())["mode"], "color")
                second = await anext(frames)
                self.assertEqual(attempts, [first.pixels, second.pixels])
                self.assertEqual((await self.desk.snapshot())["mode"], "designer")
                self.assertEqual(await self.desk.virtual_frame(), second.pixels)

    async def test_invalid_updates_leave_active_preview_intact(self):
        await self.desk.command(SOLID)
        async with self.engine.designer() as preview:
            await preview.configure({"target": self.desk, "live_output": True})
            frames = preview.frames()
            await anext(frames)
            for invalid in (
                {"unknown": 1}, {"target": "desk"}, {"live_output": "true"}, {"paused": 1},
                {"bpm": float("inf")}, {"speed": False}, {"manual": []}, {"manual": {"bass": float("nan")}},
                {"audio_mode": "unknown"}, {"preset": []}, {"preset": {"name": "Bad", "layers": []}},
                {"preset": {"name": "Bad", "layers": [{"opacity": None}]}},
            ):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    await preview.configure({"paused": True, **invalid})
            self.assertEqual(len((await asyncio.wait_for(anext(frames), 1)).pixels), 2)
            self.assertEqual((await self.desk.snapshot())["mode"], "designer")
        self.assertEqual(await self.desk.virtual_frame(), ((10, 20, 30),) * 2)

    async def test_session_uses_the_owning_runtime_and_loop(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = EngineConfig(data_dir=directory, auto_discover=False, devices=[DESK])
        async with EngineRuntime(config) as second, self.engine.designer() as preview:
            with self.assertRaisesRegex(ValueError, "this engine"):
                await preview.configure({"target": second.devices["desk"]})
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, preview.configure({"target": self.desk}))

    async def test_live_output_requires_on_and_explicit_reenable(self):
        async with self.engine.designer() as preview:
            frames = preview.frames()
            await preview.configure({"target": None, "live_output": True})
            self.assertEqual((await anext(frames)).output_disabled, "unavailable")
            await preview.configure({"target": self.desk, "live_output": True})
            self.assertEqual((await anext(frames)).output_disabled, "off")
            await self.desk.command(SOLID)
            self.assertIsNone((await anext(frames)).output_disabled)
            self.assertEqual((await self.desk.snapshot())["mode"], "color")
            await preview.configure({"live_output": True})
            await anext(frames)
            self.assertEqual((await self.desk.snapshot())["mode"], "designer")
            await preview.configure({"live_output": False})
            self.assertEqual((await self.desk.snapshot())["mode"], "color")

    async def test_preview_disconnect_cannot_revive_a_run_after_off_or_replace_a_new_color(self):
        for replacement in (None, {"rgb": [70, 80, 90]}):
            with self.subTest(replacement=replacement):
                await self.desk.command(SOLID)
                await self.desk.command({"effect": "3D: Rings"})
                async with self.engine.designer() as preview:
                    await preview.configure({"target": self.desk, "live_output": True})
                    await anext(preview.frames())
                    self.assertEqual((await self.desk.snapshot())["mode"], "designer")
                    await self.desk.command({"on": False})
                    if replacement:
                        await self.desk.command(replacement)
                current = await self.desk.snapshot()
                self.assertIsNone(self.engine.manager.control.direct(self.device))
                self.assertEqual(current["on"], bool(replacement))
                if replacement:
                    self.assertEqual(await self.desk.virtual_frame(), ((70, 80, 90),) * 2)

    async def test_switch_pause_and_disconnect_release_only_this_session(self):
        await self.desk.command(SOLID)
        await self.wall.command(SOLID)
        async with self.engine.designer() as preview:
            await preview.configure({"target": self.desk, "live_output": True})
            frames = preview.frames()
            await anext(frames)
            async with self.engine.designer() as other:
                await other.configure({"target": self.desk, "live_output": True})
                await anext(other.frames())
            self.assertEqual((await self.desk.snapshot())["mode"], "designer")
            await preview.configure({"target": self.wall})
            self.assertEqual((await self.desk.snapshot())["mode"], "color")
            self.assertEqual(len((await anext(frames)).pixels), 3)
            await preview.configure({"paused": True})
            self.assertEqual((await self.wall.snapshot())["mode"], "color")
            waiting = asyncio.create_task(anext(frames))
            await asyncio.sleep(0.06)
            self.assertFalse(waiting.done())
            await preview.configure({"paused": False})
            await asyncio.wait_for(waiting, 1)
            self.assertEqual((await self.wall.snapshot())["mode"], "designer")
        self.assertEqual((await self.wall.snapshot())["mode"], "color")

    async def test_interleaved_display_releases_original_members_across_edits_and_deletion(self):
        display = await self.engine.assemble_display(name="Pair", member_ids=["desk", "wall"], arrangement="interleaved")
        await display.command(SOLID)
        async with self.engine.designer() as preview:
            await preview.configure({"target": display, "live_output": True})
            frames = preview.frames()
            pixels = [(i, 0, 0) for i in range(5)]
            with patch(RENDER, return_value=pixels):
                frame = await anext(frames)
            self.assertEqual(frame.pixels, tuple(pixels[i] for i in (0, 2, 1, 3, 4)))
            self.assertEqual(await self.desk.virtual_frame(), frame.pixels[:2])
            self.assertEqual(await self.wall.virtual_frame(), frame.pixels[2:])
            await display.update_config({"member_ids": ["wall"]})
            self.assertEqual(len((await anext(frames)).pixels), 3)
            self.assertEqual((await self.desk.snapshot())["mode"], "color")
            await display.remove()
            self.assertEqual((await anext(frames)).output_disabled, "unavailable")
            self.assertEqual((await self.wall.snapshot())["mode"], "color")

    async def test_failed_member_restore_does_not_skip_other_members(self):
        display = await self.engine.assemble_display(name="Pair", member_ids=["desk", "wall"])
        await display.command(SOLID)
        restore = self.device.release_realtime_source

        def failed(source):
            restore(source)
            raise OSError("unreachable")

        with self.assertLogs("wavefront.engine.designer", "WARNING"), patch.object(
            self.device, "release_realtime_source", failed,
        ):
            async with self.engine.designer() as preview:
                await preview.configure({"target": display, "live_output": True})
                await anext(preview.frames())
                self.assertEqual((await self.wall.snapshot())["mode"], "designer")
        self.assertEqual((await self.wall.snapshot())["mode"], "color")

    async def test_removal_during_render_does_not_retarget_to_reused_id(self):
        entered, resume = threading.Event(), threading.Event()

        def render(*args, **kwargs):
            entered.set()
            resume.wait(4)
            return [(0, 0, 1)] * 2

        await self.desk.command(SOLID)
        async with self.engine.designer() as preview:
            await preview.configure({"target": self.desk, "live_output": True})
            with patch(RENDER, side_effect=render):
                pending = asyncio.create_task(anext(preview.frames()))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                    await asyncio.wait_for(self.desk.remove(), 1)
                    replacement = await self.engine.add_device(DESK)
                    await replacement.command(SOLID)
                finally:
                    resume.set()
                self.assertEqual((await pending).output_disabled, "unavailable")
            await anext(preview.frames())
            self.assertEqual((await replacement.snapshot())["mode"], "color")

    async def test_display_edit_while_rendering_skips_stale_write_then_tracks_member_removal(self):
        display = await self.engine.assemble_display(name="Pair", member_ids=["desk", "wall"])
        await display.command(SOLID)
        entered, resume = threading.Event(), threading.Event()

        def render(points, *args, **kwargs):
            entered.set()
            resume.wait(4)
            return [(1, 2, 3)] * len(points)

        async with self.engine.designer() as preview:
            await preview.configure({"target": display, "live_output": True})
            frames = preview.frames()
            with patch(RENDER, side_effect=render):
                rendering = asyncio.create_task(anext(frames))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                    await asyncio.wait_for(display.update_config({"member_ids": ["wall", "desk"]}), 1)
                finally:
                    resume.set()
                self.assertIsNone((await rendering).output_disabled)
            for target in (self.desk, self.wall):
                self.assertEqual((await target.snapshot())["mode"], "color")
            await anext(frames)
            self.assertEqual((await self.desk.snapshot())["mode"], "designer")
            await self.desk.remove()
            self.assertEqual(len((await anext(frames)).pixels), 3)
            self.assertEqual((await self.wall.snapshot())["mode"], "designer")
        self.assertEqual((await self.wall.snapshot())["mode"], "color")

    async def test_cancelling_pause_drains_inflight_release(self):
        entered, resume = threading.Event(), threading.Event()
        release = self.device.release_realtime_source

        def slow_release(source):
            entered.set()
            resume.wait(4)
            release(source)

        await self.desk.command(SOLID)
        async with self.engine.designer() as preview:
            await preview.configure({"target": self.desk, "live_output": True})
            await anext(preview.frames())
            with patch.object(self.device, "release_realtime_source", slow_release):
                pause = asyncio.create_task(preview.configure({"paused": True}))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                    pause.cancel()
                    await asyncio.sleep(0)
                    self.assertFalse(pause.done())
                finally:
                    resume.set()
                with self.assertRaises(asyncio.CancelledError):
                    await pause
                self.assertEqual((await self.desk.snapshot())["mode"], "color")

    async def test_designer_yields_to_live_camera_scan_then_resumes(self):
        with patch("wavefront.engine.builtin_drivers.GoveeLanClient") as client:
            client.return_value.get_status.return_value = {"onOff": 1}
            strand = await self.engine.add_lan_address("192.0.2.1")
            async with self.engine.designer() as preview:
                await preview.configure({"target": strand, "live_output": True})
                frames = preview.frames()
                await anext(frames)
                self.assertEqual((await strand.snapshot())["mode"], "designer")
                async with strand.live_calibration() as scan:
                    event = await asyncio.wait_for(anext(scan.events()), 2)
                    self.assertEqual(event["type"], "slot")
                    await anext(frames)
                    self.assertEqual((await strand.snapshot())["mode"], "mapper")
                await anext(frames)
                self.assertEqual((await strand.snapshot())["mode"], "designer")

    async def test_shutdown_wakes_a_paused_reader(self):
        async with self.engine.designer() as preview:
            await preview.configure({"paused": True})
            waiting = asyncio.create_task(anext(preview.frames(), None))
            await asyncio.sleep(0)
            await self.engine.stop()
            self.assertIsNone(await asyncio.wait_for(waiting, 1))

    async def test_shutdown_drains_cancelled_write_before_release_and_driver_close(self):
        await self.desk.command(SOLID)
        await self._check_shutdown_order(self.desk)

    async def test_display_shutdown_drains_all_members_and_only_preview_waits_without_timeout(self):
        display = await self.engine.assemble_display(name="Pair", member_ids=["desk", "wall"])
        executor = self.engine.manager.displays[display.display_id]._executor
        submit = executor.submit
        timeouts = []

        def track_submit(*args, **kwargs):
            future = submit(*args, **kwargs)
            result = future.result

            def wait(timeout=None):
                timeouts.append(timeout)
                return result(timeout=timeout)

            future.result = wait
            return future

        with patch.object(executor, "submit", track_submit):
            await display.command(SOLID)
            self.assertEqual(set(timeouts), {3.0})
            timeouts.clear()
            await self._check_shutdown_order(display)
            # Only the two preview writes wait indefinitely. Display cleanup
            # also dispatches to the executor and keeps its usual timeout.
            self.assertEqual(timeouts[:2], [None, None])
            self.assertTrue(all(value == 3.0 for value in timeouts[2:]))

    async def _check_shutdown_order(self, target):
        entered, resume = threading.Event(), threading.Event()
        order = []
        push = self.device.push_designer_frame
        release = self.device.release_realtime_source
        close = self.device.close

        def slow_write(*args, **kwargs):
            entered.set()
            resume.wait(4)
            push(*args, **kwargs)
            order.append("write")

        def restore(source):
            release(source)
            if source.startswith("designer:"):
                order.append("release")

        def shutdown():
            order.append("close")
            close()

        self.enterContext(patch.object(self.device, "push_designer_frame", slow_write))
        self.enterContext(patch.object(self.device, "release_realtime_source", restore))
        self.enterContext(patch.object(self.device, "close", shutdown))
        async with self.engine.designer() as preview:
            await preview.configure({"target": target, "live_output": True})
            writing = asyncio.create_task(anext(preview.frames()))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                writing.cancel()
                stopping = asyncio.create_task(self.engine.stop())
                await asyncio.sleep(0)
                writing.cancel()
                self.assertFalse(stopping.done())
                self.assertFalse(order)
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await writing
            await asyncio.wait_for(stopping, 2)
        self.assertEqual(order, ["write", "release", "close"])
