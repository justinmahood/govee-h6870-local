"""Live audio input has no socket, server or player dependencies."""

import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from wavefront.engine import AudioInput, EngineConfig, EngineRuntime, LayoutConflictError
from wavefront.engine.runtime import EngineNotRunningError
from wavefront.rendering.audio_features import AudioState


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

    async def test_reclaim_automatic_audio_preserves_direct_playback_and_suppresses_fallback(self):
        other = await self.engine.add_device(dict(driver="virtual", device_id="other", pixel_count=17))
        outside = await self.engine.add_device(dict(driver="virtual", device_id="outside", pixel_count=9))
        pair = await self.engine.assemble_display(name="Pair", member_ids=["desk", "other"])
        key = pair.display_id
        direct = await self.engine.start_display(key, revision=(await self.engine.display_catalog())["revision"],
                                                 effect="3D: Rings")
        async with asyncio.timeout(2):
            while (await self.engine.playback_status())["state"] != "playing":
                await asyncio.sleep(.01)
        async with self.engine.audio_input("wled_audiosync") as feed:
            await feed.push(self.audio)
            owner = (await pair.snapshot())["control"]
            self.assertEqual(owner["owner_target_id"], key)
            self.assertEqual(owner["controller"], "wled_audiosync")
            self.assertEqual(owner["actions"], ["take_control"])
            self.assertEqual((await self.desk.snapshot())["control"]["actions"], [])
            self.assertEqual((await self.engine.playback_status())["state"], "suspended")
            guard = dict(control_session_id=owner["control_session_id"], if_control=owner["guard"])
            with self.assertRaises(LayoutConflictError):
                await self.engine.take_control(self.desk.display_id, **guard)
            result = await self.engine.take_control(key, **guard)
            self.assertEqual(result["departure"], "not_applicable")
            for _ in range(5):
                await feed.push(self.audio)
                await asyncio.sleep(.035)
            for target in (other, self.desk):
                self.assertEqual((await target.snapshot())["control"]["playback_id"], direct["session_id"])
            self.assertEqual((await outside.snapshot())["mode"], "music")
            await feed.release()
            await feed.push(self.audio)
            fresh = (await pair.snapshot())["control"]
            self.assertNotEqual(fresh["control_session_id"], guard["control_session_id"])
            with self.assertRaises(LayoutConflictError):
                await self.engine.take_control(key, **guard)
        await asyncio.sleep(.1)
        resumed = await self.engine.playback_status()
        self.assertEqual((resumed["state"], resumed["session_id"]), ("playing", direct["session_id"]))

    async def test_solo_reclaim_does_not_block_a_new_input_or_passive_modulation(self):
        async with self.engine.audio_input() as feed, self.engine.audio_input("wled_audiosync") as wled:
            await feed.push(self.audio)
            owner = (await self.desk.snapshot())["control"]
            await self.engine.take_control(self.desk.display_id, control_session_id=owner["control_session_id"],
                                           if_control=owner["guard"])
            await feed.push(self.audio)
            self.assertEqual(await self.desk.virtual_frame(), self.original)
            await wled.push(self.audio)
            self.assertEqual((await self.desk.snapshot())["control"]["controller"], "wled_audiosync")
            await wled.release()
            await self.engine.start_display(self.desk.display_id,
                revision=(await self.engine.display_catalog())["revision"], effect="Bass Pulse", inputs={"audio": "sendspin"})
            await feed.push(self.audio)
            async with asyncio.timeout(2):
                while (await self.engine.playback_status())["state"] != "playing":
                    await asyncio.sleep(.01)
            self.assertEqual((await self.desk.snapshot())["control"]["mode"], "direct")

    async def test_sparse_live_sync_uses_display_clock_and_stops_on_release(self):
        await self._blocked_writer(assembled=True)

    async def test_slow_solo_writer_does_not_block_another_display(self):
        await self._blocked_writer(assembled=False)

    async def _blocked_writer(self, *, assembled):
        other = await self.engine.add_device(dict(driver="virtual", device_id="other", pixel_count=17))
        solid = {"rgb": [11, 22, 33], "brightness": 100}
        if assembled:
            display = await self.engine.assemble_display(name="Pair", member_ids=["desk", "other"])
            await display.command(solid)
        else:
            display = self.desk
            await display.command(solid)
            await other.command(solid)
        devices = self.engine.manager.devices
        slow, fast = (devices[k]._output for k in ("desk", "other"))
        entered, resume, advanced = threading.Event(), threading.Event(), threading.Event()
        writes = [[], []]
        write_slow, write_fast = slow.write_frame, fast.write_frame

        def stall(frame):
            if len(writes[0]) == 1:
                entered.set()
                if not resume.wait(4):
                    raise TimeoutError("test did not unblock writer")
            writes[0].append(frame[0])
            write_slow(frame)

        def record(frame):
            writes[1].append(frame[0])
            if entered.is_set() and frame[0][0] == 191:
                advanced.set()
            write_fast(frame)

        def render(effect, audio, points, *args, **kwargs):
            return [(round(audio.bass * 255), 0, 0)] * len(points)

        async with self.engine.audio_input() as producer:
            with patch.object(slow, "write_frame", side_effect=stall), \
                    patch.object(fast, "write_frame", side_effect=record), \
                    patch("wavefront.rendering.audio.MusicEffectEngine.render", side_effect=render):
                try:
                    await producer.push(replace(self.audio, bass=.25))
                    self.assertTrue(await asyncio.to_thread(entered.wait, 1), "one input must advance multiple ticks")
                    await asyncio.wait_for(producer.push(replace(self.audio, bass=.75)), 1)
                    self.assertTrue(await asyncio.to_thread(advanced.wait, 1))
                finally:
                    resume.set()
                async with asyncio.timeout(1):
                    while not writes[0] or writes[0][-1][0] != 191:
                        await asyncio.sleep(.01)
                await producer.release()
                counts = list(map(len, writes))
                await asyncio.sleep(.12)
                self.assertEqual(list(map(len, writes)), counts)
            self.assertEqual((await display.snapshot())["mode"], "color")
            self.assertEqual(await self.desk.virtual_frame(), ((11, 22, 33),) * 37)
            self.assertEqual(await other.virtual_frame(), ((11, 22, 33),) * 17)

    async def test_automatic_gap_drops_edges_and_cannot_release_the_next_admission(self):
        dev = self.engine.manager.devices["desk"]
        flashes = []

        def render(effect, audio, points, *args, **kwargs):
            flashes.append((audio.peak_flash, audio.downbeat_flash))
            return [(100, 0, 0)] * len(points)

        async with self.engine.audio_input("wled_audiosync") as producer:
            with patch("wavefront.engine.delivery.AUDIO_TIMEOUT", .25), \
                    patch("wavefront.rendering.audio.MusicEffectEngine.render", side_effect=render):
                await producer.push(replace(self.audio, peak_flash=1., downbeat_flash=.8))
                old, request = dev._live_output, dev.frame_source
                self.assertIsNotNone(old)
                async with asyncio.timeout(2):
                    while (await self.desk.snapshot())["mode"] == "music":
                        await asyncio.sleep(.01)
                self.assertEqual(await self.desk.virtual_frame(), self.original)
                self.assertGreater(len(flashes), 2)
                self.assertEqual(flashes[0], (1., .8))
                self.assertTrue(all(f == (0., 0.) for f in flashes[1:]))
            await producer.push(self.audio)
            self.assertIsNot(old, dev._live_output)
            dev.finish_music(old, request)
            self.assertEqual((await self.desk.snapshot())["mode"], "music")
            await self.desk.command({"on": False})
            await asyncio.sleep(.1)
            self.assertIsNone(dev._live_output)
            self.assertFalse((await self.desk.snapshot())["on"])

    async def test_terminal_live_sync_write_failure_restores_then_allows_new_admission(self):
        dev = self.engine.manager.devices["desk"]
        async with self.engine.audio_input() as producer:
            await producer.push(self.audio)
            with patch.object(dev._output, "write_frame", side_effect=OSError("lost link")) as writes:
                async with asyncio.timeout(2):
                    while dev._live_output is not None:
                        await asyncio.sleep(.01)
                self.assertEqual(writes.call_count, 3)
            self.assertEqual(await self.desk.virtual_frame(), self.original)
            self.assertIn("lost link", (await self.desk.snapshot())["last_stream_error"])
            await producer.push(self.audio)
            self.assertEqual((await self.desk.snapshot())["mode"], "music")
        self.assertEqual(await self.desk.virtual_frame(), self.original)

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

    async def test_display_routing_and_competing_sources_restore_original(self):
        other = await self.engine.add_device(dict(driver="virtual", device_id="other", pixel_count=17))
        await other.command({"rgb": [1, 2, 3]})
        display = await self.engine.assemble_display(name="Pair", member_ids=["desk", "other"])
        async with self.engine.audio_input("wled_audiosync") as wled, self.engine.audio_input() as primary:
            await wled.push(self.audio)
            self.assertTrue((await display.snapshot())["effect"].startswith("WLED Sync (Pair)"))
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

    async def test_exit_rejects_ready_and_just_awakened_calls_without_clearing_speech(self):
        await self.desk.arm_speech("santa")
        with patch.object(self.engine.manager, "push_music_audio") as route:
            for queued in (False, True):
                async with self.engine.audio_input() as producer:
                    if queued:
                        await producer._lock.acquire()
                    late = asyncio.create_task(producer.push(self.audio))
                    release = asyncio.create_task(producer.release())
                    if queued:
                        # Wake the first waiter in the same turn as context exit.
                        await asyncio.sleep(0)
                        producer._lock.release()
                results = await asyncio.gather(late, release, return_exceptions=True)
                for result in results:
                    self.assertIsInstance(result, RuntimeError)
            route.assert_not_called()
        self.assertTrue((await self.desk.snapshot())["speech_active"])

    async def test_cancelled_context_exit_waits_for_active_write_before_release(self):
        entered, resume = threading.Event(), threading.Event()
        leaving = asyncio.Event()
        dev = self.engine.manager.devices["desk"]
        write = dev._output.write_frame

        def blocked(frame):
            entered.set()
            self.assertTrue(resume.wait(3))
            write(frame)

        push = None

        async def owner():
            nonlocal push
            async with self.engine.audio_input() as producer:
                push = asyncio.create_task(producer.push(self.audio))
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                leaving.set()

        with patch.object(dev._output, "write_frame", side_effect=blocked):
            task = asyncio.create_task(owner())
            try:
                await asyncio.wait_for(leaving.wait(), 2)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                with self.assertRaisesRegex(RuntimeError, "producer"):
                    async with self.engine.audio_input():
                        self.fail("channel reused while draining")
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await push
        self.assertEqual(await self.desk.virtual_frame(), self.original)
        async with self.engine.audio_input():
            pass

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
            for color in ([True, 1, 2], [-1, 2, 3], [1.0, 2, 3], [1, 2], [1, 2, 3, 4], None):
                with self.assertRaises(ValueError):
                    await producer.push(AudioState(album_colors=[color]))
            route.assert_not_called()

    async def test_sample_subclass_is_detached_as_plain_audio_state(self):
        class CustomSample(AudioState):
            def __init__(self, metadata):
                super().__init__(title="track")
                self.metadata = metadata

        async with self.engine.audio_input() as producer:
            with patch.object(self.engine.manager, "push_music_audio") as route:
                await producer.push(CustomSample([]))
            self.assertEqual(route.call_args.args[0], AudioState(title="track"))

    async def test_copies_input_before_worker_and_drains_repeated_cancellation(self):
        entered, resume = threading.Event(), threading.Event()
        done = []
        original = replace(self.audio, album_colors=list(self.audio.album_colors), spectrum=list(self.audio.spectrum))
        self.audio.album_colors = [list(self.audio.album_colors[0])]

        def route(audio, source, now):
            entered.set()
            self.assertTrue(resume.wait(3))
            done.append((audio, source))

        async with self.engine.audio_input() as producer:
            with patch.object(self.engine.manager, "push_music_audio", side_effect=route):
                task = asyncio.create_task(producer.push(self.audio))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    self.audio.album_colors[0].clear()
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
        async def open_input():
            async with self.engine.audio_input("wled_audiosync"):
                self.fail("foreign loop")

        async with self.engine.audio_input() as source:
            for operation in (open_input(), source.push(self.audio), source.release()):
                with self.assertRaisesRegex(RuntimeError, "loop"):
                    await asyncio.to_thread(asyncio.run, operation)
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

    async def test_display_release_drains_members_and_reports_failed_restore(self):
        other = await self.engine.add_device(dict(driver="virtual", device_id="other", pixel_count=12))
        display = await self.engine.assemble_display(name="Pair", member_ids=["desk", "other"])
        await display.command({"rgb": [10, 20, 30]})
        dev = self.engine.manager.devices["desk"]
        raw = self.engine.manager.displays[display.display_id]
        with patch.object(raw, "_dispatch_parallel", wraps=raw._dispatch_parallel) as dispatch:
            async with self.engine.audio_input() as producer:
                await producer.push(self.audio)
                with patch.object(dev, "_restore_saved_state", side_effect=OSError("restore failed")):
                    with self.assertRaisesRegex(OSError, "restore failed"):
                        await producer.release()
            self.assertEqual([c.kwargs["timeout"] for c in dispatch.call_args_list], [None, None])
        self.assertEqual((await display.snapshot())["mode"], "color")
        self.assertEqual((await other.virtual_frame())[0], (10, 20, 30))
        self.assertIsNone(dev._owner)

    async def test_failed_restore_during_stop_still_releases_both_channels_and_closes_driver(self):
        manager = self.engine.manager
        released = []

        def release(source):
            released.append(source)
            if source == "sendspin":
                raise OSError("unavailable")

        async with self.engine.audio_input("wled_audiosync") as wled, self.engine.audio_input() as primary:
            await wled.push(self.audio)
            await primary.push(self.audio)
            with patch.object(manager, "release_source", side_effect=release):
                with self.assertRaisesRegex(OSError, "unavailable"):
                    await self.engine.stop()
        self.assertEqual(released, ["sendspin", "wled_audiosync"])
        self.assertTrue(manager.devices["desk"]._closed)
