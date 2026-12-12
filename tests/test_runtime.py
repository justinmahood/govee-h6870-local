"""The engine owns resources even when startup, a caller or a driver fails."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig, EngineRuntime


class TestEngineRuntime(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.config = EngineConfig(
            auto_discover=False, data_dir=Path(tmp),
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 37}],
        )
        self.engine = EngineRuntime(self.config)
        self.addAsyncCleanup(self.engine.stop)

    async def test_context_owns_loop_tasks_and_drivers_even_on_error(self):
        manager = self.engine.manager
        self.assertFalse(self.engine.running)
        with self.assertRaisesRegex(ValueError, "caller"):
            async with self.engine as engine:
                self.assertIs(engine, self.engine)
                self.assertTrue(engine.running)
                self.assertIsNotNone(manager.request_readback)
                device = manager.devices["desk"]
                events = manager.subscribe()
                await asyncio.to_thread(device.apply_command, {"on": True})
                update = await asyncio.wait_for(events.get(), 2)
                self.assertEqual(update["device"]["id"], "desk")
                raise ValueError("caller")
        self.assertFalse(self.engine.running)
        self.assertIsNone(manager.request_readback)
        self.assertIsNone(manager._loop)
        self.assertFalse(manager._subscribers)
        self.assertTrue(device._closed)

    async def test_explicit_lifecycle_is_single_use_and_stop_is_idempotent(self):
        await self.engine.start()
        with self.assertRaises(RuntimeError):
            await self.engine.start()
        device = self.engine.manager.devices["desk"]
        with patch.object(device, "close", wraps=device.close) as close:
            await asyncio.gather(self.engine.stop(), self.engine.stop())
            close.assert_called_once_with()
        with self.assertRaises(RuntimeError):
            await self.engine.start()

    async def test_failed_start_closes_partial_inventory(self):
        manager = self.engine.manager
        with patch.object(manager, "_load_groups", side_effect=OSError("bad groups")):
            with self.assertRaisesRegex(OSError, "bad groups"):
                await self.engine.start()
        self.assertTrue(manager.devices["desk"]._closed)
        self.assertFalse(self.engine.running)
        self.assertIsNone(manager._loop)
        with self.assertRaises(RuntimeError):
            await self.engine.start()

    async def test_cancelled_start_waits_for_registration_before_closing(self):
        manager = self.engine.manager
        initialize = manager.initialize_devices
        entered, release = threading.Event(), threading.Event()

        def slow_initialize():
            entered.set()
            release.wait(3)
            return initialize()

        with patch.object(manager, "initialize_devices", slow_initialize):
            start = asyncio.create_task(self.engine.start())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                start.cancel()
                await asyncio.sleep(0)
                self.assertFalse(start.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await start
        self.assertFalse(self.engine.running)
        self.assertTrue(manager.devices["desk"]._closed)

    async def test_old_handle_cannot_command_a_replacement_with_the_same_id(self):
        async with self.engine:
            stale = self.engine.devices["desk"]
            manager = self.engine.manager
            await asyncio.to_thread(manager.remove_device, "desk")
            await asyncio.to_thread(manager.add_virtual_device, self.config.devices[0])
            with self.assertRaises(KeyError):
                await stale.command({"on": True})
            self.assertFalse((await self.engine.devices["desk"].snapshot())["on"])

    async def test_stop_waits_for_inflight_commands_even_after_cancellation(self):
        await self.engine.start()
        handle = self.engine.devices["desk"]
        device = self.engine.manager.devices["desk"]
        entered, release = threading.Event(), threading.Event()
        apply = device.apply_command

        def blocked(command):
            entered.set()
            release.wait(3)
            self.assertFalse(device._closed)
            return apply(command)

        with patch.object(device, "apply_command", blocked):
            command = asyncio.create_task(handle.command({"on": True}))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                command.cancel()
                stop = asyncio.create_task(self.engine.stop())
                async with asyncio.timeout(2):
                    while self.engine.running:
                        await asyncio.sleep(0)
                stop.cancel()
                await asyncio.sleep(0)
                self.assertFalse(stop.done())
                with self.assertRaises(RuntimeError):
                    await handle.command({"on": False})
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await command
            with self.assertRaises(asyncio.CancelledError):
                await stop
        self.assertTrue(device._closed)
        self.assertFalse(self.engine._pending)

    async def test_close_failure_still_releases_other_devices_and_loop(self):
        await self.engine.start()
        manager = self.engine.manager
        other = manager.add_virtual_device({"device_id": "second", "pixel_count": 1})
        first = manager.devices["desk"]
        original_close = first.close

        def broken_close():
            original_close()
            raise OSError("close failed")

        with patch.object(first, "close", broken_close):
            with self.assertRaisesRegex(OSError, "close failed"):
                await self.engine.stop()
        self.assertTrue(other._closed)
        self.assertIsNone(manager._loop)
        self.assertIsNone(manager.request_readback)
