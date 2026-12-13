"""Designer previews with the base wheel, virtual strands and no HTTP server."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from govee_h6870.engine import DesignerFrame, DesignerSession, EngineConfig, EngineRuntime
from govee_h6870.rendering.audio_features import AudioState

RENDER = "govee_h6870.engine.designer.ComposedEffectRenderer.render"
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
            self.assertGreater(frame.audio.downbeat_flash, 0)
            self.assertIsNone(frame.output_disabled)
            self.assertFalse((await self.desk.snapshot())["on"])
            self.assertEqual(await self.engine.list_presets(), [])
        self.assertIsNone(await anext(frames, None))
        with self.assertRaisesRegex(RuntimeError, "closed"):
            preview.tap_beat()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            await preview.configure({})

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
            await preview.configure({"target": self.desk, "live_output": True})
            frames = preview.frames()
            self.assertEqual((await anext(frames)).output_disabled, "off")
            await self.desk.command(SOLID)
            self.assertIsNone((await anext(frames)).output_disabled)
            self.assertEqual((await self.desk.snapshot())["mode"], "color")
            await preview.configure({"live_output": True})
            await anext(frames)
            self.assertEqual((await self.desk.snapshot())["mode"], "designer")
            await preview.configure({"live_output": False})
            self.assertEqual((await self.desk.snapshot())["mode"], "color")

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

    async def test_interleaved_group_releases_original_members_across_edits_and_deletion(self):
        group = await self.engine.create_group(name="Pair", member_ids=["desk", "wall"], arrangement="interleaved")
        await group.command(SOLID)
        async with self.engine.designer() as preview:
            await preview.configure({"target": group, "live_output": True})
            frames = preview.frames()
            pixels = [(i, 0, 0) for i in range(5)]
            with patch(RENDER, return_value=pixels):
                frame = await anext(frames)
            self.assertEqual(frame.pixels, tuple(pixels[i] for i in (0, 2, 1, 3, 4)))
            self.assertEqual(await self.desk.virtual_frame(), frame.pixels[:2])
            self.assertEqual(await self.wall.virtual_frame(), frame.pixels[2:])
            await group.update_config({"member_ids": ["wall"]})
            self.assertEqual(len((await anext(frames)).pixels), 3)
            self.assertEqual((await self.desk.snapshot())["mode"], "color")
            await group.remove()
            self.assertEqual((await anext(frames)).output_disabled, "unavailable")
            self.assertEqual((await self.wall.snapshot())["mode"], "color")

    async def test_failed_member_restore_does_not_skip_other_members(self):
        group = await self.engine.create_group(name="Pair", member_ids=["desk", "wall"])
        await group.command(SOLID)
        restore = self.device.release_realtime_source

        def failed(source):
            restore(source)
            raise OSError("unreachable")

        with self.assertLogs("govee_h6870.engine.designer", "WARNING"), patch.object(
            self.device, "release_realtime_source", failed,
        ):
            async with self.engine.designer() as preview:
                await preview.configure({"target": group, "live_output": True})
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

    async def test_shutdown_wakes_a_paused_reader(self):
        async with self.engine.designer() as preview:
            await preview.configure({"paused": True})
            waiting = asyncio.create_task(anext(preview.frames(), None))
            await asyncio.sleep(0)
            await self.engine.stop()
            self.assertIsNone(await asyncio.wait_for(waiting, 1))

    async def test_shutdown_drains_cancelled_write_before_release_and_driver_close(self):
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
            order.append("release")

        def shutdown():
            order.append("close")
            close()

        await self.desk.command(SOLID)
        self.enterContext(patch.object(self.device, "push_designer_frame", slow_write))
        self.enterContext(patch.object(self.device, "release_realtime_source", restore))
        self.enterContext(patch.object(self.device, "close", shutdown))
        async with self.engine.designer() as preview:
            await preview.configure({"target": self.desk, "live_output": True})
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
