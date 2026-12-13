"""State subscriptions work in a base installation with no network services."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig, EngineRuntime


class TestRuntimeEvents(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        config = EngineConfig(
            data_dir=Path(tmp), auto_discover=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 12}],
        )
        self.engine = await self.enterAsyncContext(EngineRuntime(config))
        self.device = self.engine.devices["desk"]

    async def test_initial_state_then_ordered_commands_and_group_registration(self):
        async with self.engine.events() as events, asyncio.timeout(3):
            await self.device.command({"rgb": [10, 20, 30]})
            initial = await anext(events)
            self.assertEqual(initial["type"], "snapshot")
            self.assertFalse(initial["devices"][0]["on"])
            self.assertEqual(initial["groups"], [])
            self.assertEqual(await anext(events), {"type": "device_update", "device": await self.device.snapshot()})

            room = await self.engine.create_group(name="Room", member_ids=["desk"])
            self.assertEqual(await anext(events), {"type": "groups_update", "groups": [await room.snapshot()]})
            await room.command({"brightness": 42})
            self.assertEqual((await anext(events))["device"]["brightness"], 42)
            self.assertEqual(await anext(events), {"type": "group_update", "group": await room.snapshot()})
        self.assertFalse(self.engine.manager._streams)

    async def test_changes_during_initial_snapshot_are_queued(self):
        snapshot = self.engine.snapshot

        async def race():
            initial = await snapshot()
            await self.device.command({"brightness": 34})
            return initial

        with patch.object(self.engine, "snapshot", race):
            async with self.engine.events() as events, asyncio.timeout(3):
                self.assertNotEqual((await anext(events))["devices"][0]["brightness"], 34)
                self.assertEqual((await anext(events))["device"]["brightness"], 34)

    async def test_listeners_receive_private_copies_and_no_earlier_broadcasts(self):
        manager = self.engine.manager
        async with self.engine.events() as first, asyncio.timeout(3):
            await anext(first)
            manager.broadcast("old", {})
            async with self.engine.events() as second:
                await anext(second)
                self.assertEqual((await anext(first))["type"], "old")
                payload = {"nested": [[1, 2, 3]]}
                await asyncio.to_thread(manager.broadcast, "custom", payload)
                payload["nested"][0][0] = 99
                event = await anext(first)
                self.assertEqual(event["nested"][0][0], 1)
                event["nested"][0][0] = 200
                self.assertEqual((await anext(second))["nested"][0][0], 1)

                await self.device.command({"rgb": [12, 34, 56]})
                (await anext(first))["device"]["rgb"][0] = 90
                self.assertEqual((await anext(second))["device"]["rgb"][0], 12)
                self.assertEqual((await self.device.snapshot())["rgb"][0], 12)

    async def test_slow_reader_resynchronizes_without_losing_fast_reader_updates(self):
        async with self.engine.events() as slow, self.engine.events() as fast, asyncio.timeout(3):
            await anext(slow)
            await anext(fast)
            for i in range(64):
                self.engine.manager.broadcast("counter", {"value": i})
                self.assertEqual((await anext(fast))["value"], i)
            await self.device.command({"brightness": 27})
            self.assertEqual((await anext(fast))["device"]["brightness"], 27)
            self.assertEqual(await anext(slow), {"type": "snapshot", **await self.engine.snapshot()})
            await self.device.command({"brightness": 60})
            self.assertEqual((await anext(slow))["device"]["brightness"], 60)

    async def test_burst_from_worker_has_one_wakeup_and_bounded_backlog(self):
        def burst():
            for i in range(1000):
                self.engine.manager.broadcast("counter", {"value": i})

        async with self.engine.events() as events, asyncio.timeout(3):
            await anext(events)
            reader = asyncio.create_task(anext(events))
            await asyncio.sleep(0)
            # Delay notification until the worker has published the entire burst.
            with patch("govee_h6870.engine.events.post_to_loop") as wake:
                await asyncio.to_thread(burst)
                wake.assert_called_once()
                wake.call_args.args[1]()
            self.assertEqual((await reader)["type"], "snapshot")

    async def test_context_exit_and_engine_shutdown_release_waiting_readers(self):
        async with self.engine.events() as first, self.engine.events() as second:
            await anext(first)
            await anext(second)
            first_read = asyncio.create_task(anext(first))
            second_read = asyncio.create_task(anext(second))
            await asyncio.sleep(0)
        for task in (first_read, second_read):
            with self.assertRaises(StopAsyncIteration):
                await asyncio.wait_for(task, 2)
        async with self.engine.events() as events:
            await anext(events)
            waiting = asyncio.create_task(anext(events))
            await asyncio.sleep(0)
            await self.engine.stop()
            with self.assertRaises(StopAsyncIteration):
                await asyncio.wait_for(waiting, 2)
        self.assertFalse(self.engine.manager._streams)
        with self.assertRaises(RuntimeError):
            async with self.engine.events():
                self.fail("subscribed after stop")

    async def test_reader_requires_the_owner_loop(self):
        async with self.engine.events() as events:
            await anext(events)

            async def read():
                return await anext(events)

            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, read())
        self.assertFalse(self.engine.manager._streams)

    async def test_cancelled_consumer_and_failed_start_unregister(self):
        started = asyncio.Event()

        async def consume():
            async with self.engine.events() as events:
                await anext(events)
                started.set()
                await anext(events)

        consumer = asyncio.create_task(consume())
        await asyncio.wait_for(started.wait(), 2)
        consumer.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await consumer
        self.assertFalse(self.engine.manager._streams)
        with patch.object(self.engine, "snapshot", side_effect=OSError("read failed")):
            with self.assertRaises(OSError):
                async with self.engine.events():
                    self.fail("entered after failed read")
        self.assertFalse(self.engine.manager._streams)
