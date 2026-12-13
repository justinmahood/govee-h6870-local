"""Live audio input has no socket, server or player dependencies."""

import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from govee_h6870.engine import AudioInput, EngineConfig, EngineRuntime
from govee_h6870.engine.runtime import EngineNotRunningError
from govee_h6870.rendering.audio_features import AudioState


class TestAudioInput(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config = EngineConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())), auto_discover=False,
            devices=[dict(driver="virtual", device_id="desk", pixel_count=37)],
        )
        self.engine = await self.enterAsyncContext(EngineRuntime(config))
        self.desk = self.engine.devices["desk"]
        await self.desk.command({"rgb": [20, 40, 60]})
        self.original = await self.desk.virtual_frame()
        self.audio = AudioState(playing=True, loudness=0.65, mids=0.8, album_colors=[(100, 20, 30)])

    async def test_one_producer_per_channel_across_pauses_and_exit(self):
        async with self.engine.audio_input() as producer:
            self.assertIsInstance(producer, AudioInput)
            await producer.push(self.audio)
            self.assertEqual((await self.desk.snapshot())["mode"], "music")
            await producer.release()
            self.assertEqual(await self.desk.virtual_frame(), self.original)
            with self.assertRaisesRegex(RuntimeError, "producer"):
                async with self.engine.audio_input("sendspin"):
                    self.fail("reserved channel")
            await producer.push(self.audio)
        self.assertEqual(await self.desk.virtual_frame(), self.original)
        async with self.engine.audio_input() as other:
            await other.push(self.audio)
            with self.assertRaisesRegex(RuntimeError, "closed"):
                await producer.release()
            with self.assertRaisesRegex(RuntimeError, "closed"):
                await producer.push(self.audio)
            self.assertEqual((await self.desk.snapshot())["mode"], "music")

    async def test_group_routing_and_competing_sources_restore_original(self):
        other = await self.engine.add_device(dict(driver="virtual", device_id="other", pixel_count=17))
        await other.command({"rgb": [1, 2, 3]})
        group = await self.engine.create_group(name="Pair", member_ids=["desk", "other"])
        async with self.engine.audio_input("wled_audiosync") as wled, self.engine.audio_input() as primary:
            await wled.push(self.audio)
            self.assertTrue((await group.snapshot())["effect"].startswith("WLED Sync (Pair)"))
            await self.desk.arm_speech("sleepy")
            await primary.push(self.audio)
            self.assertEqual((await self.desk.snapshot())["effect"], "Speaking: sleepy")
            self.assertTrue((await other.snapshot())["effect"].startswith("Music (Pair)"))
            await wled.release()
            self.assertTrue((await self.desk.snapshot())["speech_active"])
            await primary.release()
            self.assertFalse((await self.desk.snapshot())["speech_active"])
        self.assertEqual(await self.desk.virtual_frame(), self.original)
        self.assertEqual((await other.virtual_frame())[0], (1, 2, 3))

    async def test_off_veto_and_unused_input_leaves_speech_alone(self):
        await self.desk.command({"sync_source": "off"})
        async with self.engine.audio_input() as source:
            await source.push(self.audio)
            self.assertEqual(await self.desk.virtual_frame(), self.original)
            await source.release()
            await self.desk.arm_speech("santa")
            await source.release()
        self.assertTrue((await self.desk.snapshot())["speech_active"])

    async def test_bad_inputs_are_rejected_before_routing(self):
        for source in ("ddp", "mapper", "wled", None, []):
            with self.assertRaises(ValueError):
                async with self.engine.audio_input(source):
                    self.fail("invalid source")
        async with self.engine.audio_input() as producer:
            route = self.enterContext(patch.object(self.engine.manager, "push_music_audio"))
            for sample in (None, {}, AudioState(playing=1), AudioState(spectrum=[]),
                           AudioState(spectrum=[float("nan")] * 16), AudioState(loudness=1.01),
                           AudioState(peak_flash=True), AudioState(highs=-1), AudioState(bass=float("inf")),
                           AudioState(album_colors=[(1, 2, 256)]), AudioState(title=1)):
                with self.assertRaises(ValueError):
                    await producer.push(sample)
            route.assert_not_called()

    async def test_copies_input_before_worker_and_drains_repeated_cancellation(self):
        entered, resume = threading.Event(), threading.Event()
        done = []
        original = replace(self.audio, album_colors=list(self.audio.album_colors), spectrum=list(self.audio.spectrum))

        def route(audio, source, now):
            entered.set()
            self.assertTrue(resume.wait(3))
            done.append((audio, source))

        async with self.engine.audio_input() as producer:
            with patch.object(self.engine.manager, "push_music_audio", side_effect=route):
                task = asyncio.create_task(producer.push(self.audio))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    self.audio.album_colors.clear()
                    self.audio.spectrum.clear()
                    self.audio.title = "changed"
                    for _ in range(2):
                        task.cancel()
                        await asyncio.sleep(0)
                        self.assertFalse(task.done())
                    release = asyncio.create_task(producer.release())
                    await asyncio.sleep(0)
                    self.assertFalse(release.done())
                finally:
                    resume.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                await release
        self.assertEqual(done, [(original, "sendspin")])

    async def test_foreign_loop_and_stopped_runtime(self):
        async with self.engine.audio_input() as source:
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, source.push(self.audio))
            await self.engine.stop()
            with self.assertRaises(EngineNotRunningError):
                await source.push(self.audio)
        with self.assertRaises(EngineNotRunningError):
            async with self.engine.audio_input():
                self.fail("stopped runtime")

    async def test_stop_drains_and_releases_before_driver_close(self):
        entered, resume = threading.Event(), threading.Event()
        events = []
        manager = self.engine.manager
        dev = manager.devices["desk"]
        write = dev._output.write_frame

        def blocked(frame):
            entered.set()
            self.assertTrue(resume.wait(3))
            write(frame)
            events.append("write")

        def observe(source):
            self.assertFalse(dev._closed)
            events.append(source)

        with patch.object(dev._output, "write_frame", side_effect=blocked), \
                patch.object(manager, "release_source", side_effect=observe):
            async with self.engine.audio_input() as producer:
                push = asyncio.create_task(producer.push(self.audio))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    queued = asyncio.create_task(producer.push(self.audio))
                    stop = asyncio.create_task(self.engine.stop())
                    await asyncio.sleep(0)
                    self.assertFalse(stop.done())
                finally:
                    resume.set()
                await push
                with self.assertRaises(RuntimeError):
                    await queued
                await stop
        self.assertTrue(dev._closed)
        self.assertEqual(events, ["write", "sendspin"])

    async def test_release_error_still_restores_other_devices_and_frees_channel(self):
        second = await self.engine.add_device(dict(driver="virtual", device_id="other", pixel_count=12))
        await second.command({"rgb": [10, 20, 30]})
        with patch.object(self.engine.manager.devices["desk"], "release_realtime_source", side_effect=OSError("bad")):
            with self.assertRaisesRegex(OSError, "bad"):
                async with self.engine.audio_input() as producer:
                    await producer.push(self.audio)
        self.assertEqual((await second.virtual_frame())[0], (10, 20, 30))
        async with self.engine.audio_input() as producer:
            await producer.push(self.audio)
