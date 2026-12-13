"""Direct RGB inputs use registration-bound handles and the existing DDP policy."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig, EngineRuntime, PixelInput, PixelTarget
from govee_h6870.rendering.audio_features import AudioState


class TestPixels(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.entry = dict(driver="virtual", device_id="desk", pixel_count=3)
        config = EngineConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())), auto_discover=False,
            devices=[self.entry],
        )
        self.engine = await self.enterAsyncContext(EngineRuntime(config))
        self.desk = self.engine.devices["desk"]
        await self.desk.command({"rgb": [30, 60, 90]})
        self.original = await self.desk.virtual_frame()
        self.frame = [(10, 20, 30), (40, 50, 60), (70, 80, 90)]

    async def test_both_delivery_paths_restore_original_on_release_and_exit(self):
        async with self.engine.pixel_input() as pixels:
            self.assertIsInstance(pixels, PixelInput)
            desk, = pixels.targets()
            self.assertIsInstance(desk, PixelTarget)
            self.assertEqual((desk.id, desk.pixel_count), ("desk", 3))
            self.assertEqual(repr(desk), "PixelTarget(id='desk', pixel_count=3)")
            await pixels.push(desk, self.frame)
            self.assertEqual(await self.desk.virtual_frame(), tuple(self.frame))
            self.assertEqual((await self.desk.snapshot())["mode"], "ddp")
            await pixels.release()
            self.assertEqual(await self.desk.virtual_frame(), self.original)
            await asyncio.to_thread(pixels.push_from_thread, desk, self.frame)
            self.assertEqual(await self.desk.virtual_frame(), tuple(self.frame))
        self.assertEqual(await self.desk.virtual_frame(), self.original)

    async def test_reorder_preserves_handle_and_replacement_invalidates_it(self):
        async with self.engine.pixel_input() as pixels:
            old, = pixels.targets()
            await self.engine.add_device(dict(driver="virtual", device_id="bar", pixel_count=11))
            await self.engine.reorder_devices(["bar", "desk"])
            current = await asyncio.to_thread(pixels.targets)
            self.assertEqual([t.pixel_count for t in current], [11, 3])
            self.assertEqual(current[1], old)
            await pixels.push(old, self.frame)
            await self.desk.remove()
            replacement = await self.engine.add_device(self.entry)
            await replacement.command({"rgb": [0, 0, 20]})
            self.assertNotEqual(pixels.targets()[1], old)
            with self.assertRaises(KeyError):
                await pixels.push(old, self.frame)
            with self.assertRaises(KeyError):
                await asyncio.to_thread(pixels.push_from_thread, old, self.frame)
            self.assertEqual(await replacement.virtual_frame(), ((0, 0, 20),) * 3)

    async def test_cannot_mix_inputs_or_reuse_closed_handle(self):
        async with self.engine.pixel_input() as first:
            old, = first.targets()
            with self.assertRaisesRegex(RuntimeError, "producer"):
                async with self.engine.pixel_input():
                    self.fail("duplicate producer")
        async with self.engine.pixel_input() as second:
            with self.assertRaises(ValueError):
                await second.push(old, self.frame)
            with self.assertRaises(RuntimeError):
                await first.release()
            with self.assertRaises(RuntimeError):
                await asyncio.to_thread(first.push_from_thread, old, self.frame)
            with self.assertRaises(RuntimeError):
                first.targets()

    async def test_bad_frame_and_wrong_loop_are_rejected_before_driver_io(self):
        async with self.engine.pixel_input() as pixels:
            desk, = pixels.targets()
            for target in (self.desk, "desk", b"desk"):
                with self.assertRaises(ValueError):
                    await pixels.push(target, self.frame)
            for bad in (None, "rgb", b"rgb", self.frame[:-1], self.frame + [(1, 2, 3)], [None] * 3, [(1, 2)] * 3,
                        [(True, 1, 1)] * 3, [(-1, 2, 3)] * 3, [(1, 2, 256)] * 3, [(0.5, 0, 0)] * 3):
                with self.assertRaises(ValueError):
                    await pixels.push(desk, bad)
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, pixels.push(desk, self.frame))
            with self.assertRaisesRegex(RuntimeError, "loop"):
                pixels.push_from_thread(desk, self.frame)
            with self.assertRaisesRegex(RuntimeError, "loop"):
                pixels.release_from_thread()
            self.assertEqual((await self.desk.snapshot())["mode"], "color")
            self.assertEqual(await self.desk.virtual_frame(), self.original)

    async def test_exit_rejects_ready_and_queued_pushes_before_worker_dispatch(self):
        for queued in (False, True):
            with self.subTest(queued=queued), patch.object(PixelInput, "_write") as write:
                async with self.engine.pixel_input() as pixels:
                    desk, = pixels.targets()
                    async with pixels._operations:
                        late = asyncio.create_task(pixels.push(desk, self.frame))
                        if queued:
                            await asyncio.sleep(0)  # Wait for push to queue on the lock.
                with self.assertRaisesRegex(RuntimeError, "closed"):
                    await late
                write.assert_not_called()

    async def test_receiver_cannot_push_between_exit_and_async_cleanup(self):
        close = PixelInput._close

        async def before_cleanup(pixels):
            try:
                with self.assertRaisesRegex(RuntimeError, "closed"):
                    await asyncio.to_thread(pixels.push_from_thread, desk, self.frame)
            finally:
                await close(pixels)

        with patch.object(PixelInput, "_close", before_cleanup):
            async with self.engine.pixel_input() as pixels:
                desk, = pixels.targets()

    async def test_push_waiting_for_removal_rechecks_registration(self):
        manager = self.engine.manager
        dev = manager.devices["desk"]
        saving, resume, waiting = threading.Event(), threading.Event(), threading.Event()
        save = manager._save_inventory
        lock = dev._state_lock

        def blocked_save(inventory):
            saving.set()
            self.assertTrue(resume.wait(3))
            save(inventory)

        class ObservedLock:
            def __enter__(self):
                waiting.set()
                lock.acquire()

            def __exit__(self, *args):
                lock.release()

        async with self.engine.pixel_input() as pixels:
            desk, = pixels.targets()
            with patch.object(manager, "_save_inventory", blocked_save):
                remove = asyncio.create_task(self.desk.remove())
                try:
                    self.assertTrue(await asyncio.to_thread(saving.wait, 2))
                    # Removal holds the real strand lock until after deregistration.
                    with patch.object(dev, "_state_lock", ObservedLock()):
                        write = asyncio.create_task(pixels.push(desk, self.frame))
                        self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                finally:
                    resume.set()
                await remove
                with self.assertRaises(KeyError):
                    await write

    async def test_driver_failures_reach_both_producers(self):
        dev = self.engine.manager.devices["desk"]
        async with self.engine.pixel_input() as pixels:
            desk, = pixels.targets()
            with patch.object(dev._output, "write_frame", side_effect=OSError("write failed")):
                with self.assertRaisesRegex(OSError, "write failed"):
                    await pixels.push(desk, self.frame)
                with self.assertRaisesRegex(OSError, "write failed"):
                    await asyncio.to_thread(pixels.push_from_thread, desk, self.frame)
            self.assertFalse(dev.has_lease("ddp"))

    async def test_restore_failure_releases_other_devices_and_frees_channel(self):
        other = await self.engine.add_device(dict(driver="virtual", device_id="bar", pixel_count=3))
        await other.command({"rgb": [5, 6, 7]})
        dev = self.engine.manager.devices["desk"]
        for explicit in (True, False):
            with self.subTest(explicit=explicit), patch.object(dev, "_restore_saved_state", side_effect=OSError("restore")):
                with self.assertRaisesRegex(OSError, "restore"):
                    async with self.engine.pixel_input() as pixels:
                        for target in pixels.targets():
                            await pixels.push(target, self.frame)
                        self.assertEqual(await other.virtual_frame(), tuple(self.frame))
                        if explicit:
                            await pixels.release()
                self.assertEqual(await other.virtual_frame(), ((5, 6, 7),) * 3)
                self.assertIsNone(self.engine._pixels)

    async def test_stop_clears_input_even_when_restore_fails(self):
        dev = self.engine.manager.devices["desk"]
        async with self.engine.pixel_input() as pixels:
            desk, = pixels.targets()
            await pixels.push(desk, self.frame)
            with patch.object(dev, "_restore_saved_state", side_effect=OSError("restore")):
                with self.assertRaisesRegex(OSError, "restore"):
                    await self.engine.stop()
            self.assertIsNone(self.engine._pixels)
            self.assertTrue(dev._closed)
            with self.assertRaises(RuntimeError):
                await pixels.push(desk, self.frame)
            with self.assertRaises(RuntimeError):
                await pixels.release()
            with self.assertRaisesRegex(RuntimeError, "closed"):
                await asyncio.to_thread(pixels.push_from_thread, desk, self.frame)

    async def test_manual_off_and_audio_priority_are_respected(self):
        async with self.engine.pixel_input() as pixels, self.engine.audio_input() as sendspin, \
                self.engine.audio_input("wled_audiosync") as wled:
            desk, = pixels.targets()
            await self.desk.command({"sync_source": "off"})
            await pixels.push(desk, self.frame)
            self.assertEqual(await self.desk.virtual_frame(), self.original)
            await self.desk.command({"sync_source": "sendspin"})
            sample = AudioState(loudness=0.4, playing=True)
            await wled.push(sample)
            await pixels.push(desk, self.frame)
            self.assertEqual(await self.desk.virtual_frame(), tuple(self.frame))
            await sendspin.push(sample)
            await pixels.push(desk, self.frame)
            self.assertTrue((await self.desk.snapshot())["effect"].startswith("Music:"))
            await pixels.release()
            await sendspin.release()
            await wled.release()
            self.assertEqual(await self.desk.virtual_frame(), self.original)
            await self.desk.command({"on": False})
            await pixels.push(desk, self.frame)
            self.assertFalse((await self.desk.snapshot())["on"])

    async def test_stop_waits_for_worker_and_restores_before_driver_close(self):
        entered, resume = threading.Event(), threading.Event()
        events = []
        dev = self.engine.manager.devices["desk"]
        write = dev._output.write_frame
        restore = dev.release_realtime_source

        def blocked(frame):
            entered.set()
            self.assertTrue(resume.wait(3))
            write(frame)
            events.append("sent")

        def released(source):
            self.assertFalse(dev._closed)
            restore(source)
            events.append(source)

        with patch.object(dev._output, "write_frame", side_effect=blocked), \
                patch.object(dev, "release_realtime_source", side_effect=released):
            async with self.engine.pixel_input() as pixels:
                desk, = pixels.targets()
                task = asyncio.create_task(asyncio.to_thread(pixels.push_from_thread, desk, self.frame))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    stop = asyncio.create_task(self.engine.stop())
                    await asyncio.sleep(0)
                    self.assertFalse(stop.done())
                    with self.assertRaises(RuntimeError):
                        pixels.targets()
                finally:
                    resume.set()
                await task
                await stop
        self.assertTrue(dev._closed)
        self.assertEqual(events, ["sent", "ddp"])

    async def test_cancellation_drains_detached_frame(self):
        entered, resume = threading.Event(), threading.Event()
        dev = self.engine.manager.devices["desk"]
        write = dev._output.write_frame
        mutable = [list(c) for c in self.frame]

        def blocked(frame):
            entered.set()
            self.assertTrue(resume.wait(3))
            write(frame)

        async with self.engine.pixel_input() as pixels:
            desk, = pixels.targets()
            with patch.object(dev._output, "write_frame", side_effect=blocked):
                task = asyncio.create_task(pixels.push(desk, mutable))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    mutable[0].clear()
                    task.cancel()
                    await asyncio.sleep(0)
                    self.assertFalse(task.done())
                finally:
                    resume.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(await self.desk.virtual_frame(), tuple(self.frame))
        self.assertEqual(await self.desk.virtual_frame(), self.original)
