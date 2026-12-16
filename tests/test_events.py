"""State subscriptions work in a base installation with no network services."""

import asyncio
from pathlib import Path
import tempfile
import threading
from types import MappingProxyType
import unittest
from unittest.mock import patch

from govee_h6870.engine import live_display
from govee_h6870.engine import DeviceManager, EngineConfig, EngineRuntime


class TestRuntimeEvents(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        config = EngineConfig(
            data_dir=Path(tmp), auto_discover=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 12}],
        )
        self.engine = await self.enterAsyncContext(EngineRuntime(config))
        self.device = self.engine.devices["desk"]

    async def test_initial_state_then_ordered_commands_and_display_registration(self):
        async with self.engine.events() as events, asyncio.timeout(3):
            await self.device.command({"rgb": [10, 20, 30]})
            initial = await anext(events)
            self.assertEqual(initial["type"], "snapshot")
            self.assertFalse(initial["live_displays"][0]["on"])
            self.assertEqual(len(initial["live_displays"]), 1)
            self.assertEqual(await anext(events), {"type": "live_display_update", "display": live_display(await self.device.snapshot())})

            room = await self.engine.assemble_display(name="Room", member_ids=["desk"])
            self.assertEqual(await anext(events), {"type": "live_displays_update", "scope": "assembly", "live_displays": [live_display(await room.snapshot())]})
            await room.command({"brightness": 42})
            self.assertEqual((await anext(events))["display"]["brightness"], 42)
            self.assertEqual(await anext(events), {"type": "live_display_update", "display": live_display(await room.snapshot())})
        self.assertFalse(self.engine.manager._streams)

    async def test_member_edits_update_both_display_geometries_without_overwriting_settings(self):
        other = await self.engine.add_device({"driver": "virtual", "device_id": "side", "pixel_count": 1})
        assembly = await self.engine.assemble_display(name="Tree", member_ids=["desk", "side"])
        catalog = await self.engine.display_catalog()
        row, = catalog["displays"]
        saved = await self.engine.save_display(
            {k: row[k] for k in ("name", "kind", "outputs", "points")}, revision=catalog["revision"],
        )
        key = saved["display_id"]
        await self.engine.command_display(key, {"on": True, "brightness": 60, "rgb": [1, 2, 3]},
                                          revision=saved["revision"])
        before = (self.engine.manager.data_dir / "displays.json").read_bytes()
        async with self.engine.events() as events, asyncio.timeout(3):
            await anext(events)
            await other.command({"brightness": 21})
            await other.command({"on": False})
            pending = {assembly.display_id, key}
            while pending:
                row = (await anext(events)).get("display", {})
                if row.get("id") in pending and row["light_state"]["mixed_power"]:
                    state = row["light_state"]
                    self.assertTrue(state["on"])
                    self.assertTrue(state["mixed_brightness"])
                    self.assertEqual(state["brightness"], 41)
                    pending.remove(row["id"])
        self.assertEqual((self.engine.manager.data_dir / "displays.json").read_bytes(), before)
        self.assertEqual((await self.engine.display_catalog())["revision"], saved["revision"])

    async def test_bridge_status_from_worker_is_detached_for_each_reader(self):
        legacy = self.engine.manager.subscribe()
        self.addCleanup(self.engine.manager.unsubscribe, legacy)
        async with self.engine.events() as first, self.engine.events() as second, asyncio.timeout(3):
            await anext(first)
            await anext(second)
            status = {"colors": [[1, 2, 3]]}

            def publish():
                self.engine.publish_bridge_status("music", status)
                status["colors"][0][0] = 99

            await asyncio.to_thread(publish)
            expected = {"type": "music_status", "music": {"colors": [[1, 2, 3]]}}
            update = await anext(first)
            self.assertEqual(update, expected)
            update["music"]["colors"].clear()
            self.assertEqual(await anext(second), expected)
            self.assertEqual(await legacy.get(), expected)

    async def test_bridge_cannot_overwrite_event_type_or_queue_invalid_json(self):
        class Name(str):
            pass

        cyclic = {}
        cyclic["status"] = cyclic
        async with self.engine.events() as events, asyncio.timeout(3):
            await anext(events)
            for name in ("", "type", "not a name", None, "α", "müsic", Name("music")):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    self.engine.publish_bridge_status(name, {})
            for status in (
                [], None, {1: 2}, {"invalid": object()}, {"level": float("nan")}, cyclic,
                {"level": float("inf")}, {"level": float("-inf")}, {"nested": [{True: 1}]},
                {"nested": {None: 2}}, MappingProxyType({}), {"nested": MappingProxyType({})},
            ):
                with self.subTest(status=status), self.assertRaises(ValueError):
                    self.engine.publish_bridge_status("music", status)
            self.engine.publish_bridge_status("music", {"connected": True})
            self.assertEqual(await anext(events), {"type": "music_status", "music": {"connected": True}})

    async def test_bridge_nesting_is_bounded_before_any_reader_is_notified(self):
        async with self.engine.events() as events, asyncio.timeout(3):
            await anext(events)
            status = {"connected": True}
            for depth in range(2, 501):
                status = {"nested": status}
                if depth == 32:
                    self.engine.publish_bridge_status("music", status)
                    self.assertEqual((await anext(events))["music"], status)
                elif depth in (33, 500):
                    with self.assertRaisesRegex(ValueError, "nesting"):
                        self.engine.publish_bridge_status("music", status)
            self.engine.publish_bridge_status("music", {})
            self.assertEqual((await anext(events))["music"], {})

    async def test_bridge_from_another_loop_normalizes_rgb_tuples(self):
        async def send():
            self.engine.publish_bridge_status("music", {"colors": [(255, 0, 0)]})

        async with self.engine.events() as events, asyncio.timeout(3):
            await anext(events)
            await asyncio.to_thread(asyncio.run, send())
            self.assertEqual((await anext(events))["music"], {"colors": [[255, 0, 0]]})

    async def test_bridge_validates_but_does_not_deliver_outside_running_lifetime(self):
        def late_callback():
            engine.publish_bridge_status("music", {"connected": False})
            with self.assertRaises(ValueError):
                engine.publish_bridge_status("music", {"level": float("inf")})

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            DeviceManager, "close_all", side_effect=late_callback,
        ) as close:
            engine = EngineRuntime(EngineConfig(data_dir=Path(tmp), auto_discover=False))
            with patch.object(engine.manager, "initialize_devices", side_effect=late_callback) as initialize:
                with patch.object(engine.manager, "broadcast") as broadcast:
                    late_callback()
                    async with engine:
                        broadcast.assert_not_called()
                        engine.publish_bridge_status("music", {})
                    late_callback()
                    broadcast.assert_called_once_with("music_status", {"music": {}})
            initialize.assert_called_once()
            close.assert_called_once()

    async def test_bridge_notifications_resync_without_becoming_inventory_state(self):
        async with self.engine.events() as events, asyncio.timeout(3):
            initial = await anext(events)
            for value in range(65):
                self.engine.publish_bridge_status("music", {"value": value})
            self.assertEqual(await anext(events), initial)
            self.engine.publish_bridge_status("music", {"value": 66})
            self.assertEqual((await anext(events))["music"], {"value": 66})

    async def test_bridge_disconnect_after_stop_cannot_publish(self):
        await self.engine.stop()
        with patch.object(self.engine.manager, "broadcast") as broadcast:
            await asyncio.to_thread(self.engine.publish_bridge_status, "music", {"connected": False})
        broadcast.assert_not_called()

    async def test_changes_during_initial_snapshot_are_queued(self):
        snapshot = self.engine.snapshot

        async def race():
            initial = await snapshot()
            await self.device.command({"brightness": 34})
            return initial

        with patch.object(self.engine, "snapshot", race):
            async with self.engine.events() as events, asyncio.timeout(3):
                self.assertNotEqual((await anext(events))["live_displays"][0]["brightness"], 34)
                self.assertEqual((await anext(events))["display"]["brightness"], 34)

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
                (await anext(first))["display"]["rgb"][0] = 90
                self.assertEqual((await anext(second))["display"]["rgb"][0], 12)
                self.assertEqual((await self.device.snapshot())["rgb"][0], 12)

    async def test_slow_reader_resynchronizes_without_losing_fast_reader_updates(self):
        async with self.engine.events() as slow, self.engine.events() as fast, asyncio.timeout(3):
            await anext(slow)
            await anext(fast)
            for i in range(64):
                self.engine.manager.broadcast("counter", {"value": i})
                self.assertEqual((await anext(fast))["value"], i)
            await self.device.command({"brightness": 27})
            self.assertEqual((await anext(fast))["display"]["brightness"], 27)
            self.assertEqual(await anext(slow), {"type": "snapshot", **await self.engine.snapshot()})
            await self.device.command({"brightness": 60})
            self.assertEqual((await anext(slow))["display"]["brightness"], 60)

    def overrun(self):
        for i in range(65):
            self.engine.manager.broadcast("counter", {"value": i})

    async def test_change_and_second_overrun_during_recovery(self):
        snapshot = self.engine.snapshot

        async def race():
            state = await snapshot()
            await self.device.command({"brightness": 31})
            return state

        async def burst():
            state = await snapshot()
            self.overrun()
            await self.device.command({"brightness": 72})
            return state

        async with self.engine.events() as events, asyncio.timeout(3):
            await anext(events)
            self.overrun()
            with patch.object(self.engine, "snapshot", race):
                self.assertEqual((await anext(events))["type"], "snapshot")
            self.assertEqual((await anext(events))["display"]["brightness"], 31)
            self.overrun()
            with patch.object(self.engine, "snapshot", burst):
                self.assertEqual((await anext(events))["live_displays"][0]["brightness"], 31)
            recovered = await anext(events)
            self.assertEqual(recovered, {"type": "snapshot", **await snapshot()})
            self.assertEqual(recovered["live_displays"][0]["brightness"], 72)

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

    async def test_stop_wakes_readers_before_drivers_finish_closing(self):
        manager = self.engine.manager
        desk = manager.devices["desk"]
        entered, release = threading.Event(), threading.Event()
        close = desk.close

        def blocked_close():
            entered.set()
            self.assertTrue(release.wait(5))
            close()

        async with self.engine.events() as first, self.engine.events() as second:
            await anext(first)
            await anext(second)
            waiting = asyncio.create_task(anext(first))
            await asyncio.sleep(0)
            with patch.object(desk, "close", blocked_close):
                stopping = asyncio.create_task(self.engine.stop())
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    self.assertFalse(manager._streams)
                    manager.broadcast("during_shutdown", {})
                    async with asyncio.timeout(2):
                        with self.assertRaises(StopAsyncIteration):
                            await waiting
                        with self.assertRaises(StopAsyncIteration):
                            await anext(second)
                    self.assertFalse(stopping.done())
                finally:
                    release.set()
                    await stopping

    async def stop_during_read(self, read, error):
        desk = self.engine.manager.devices["desk"]
        entered, release = threading.Event(), threading.Event()
        state = desk.to_dict

        def blocked():
            entered.set()
            self.assertTrue(release.wait(5))
            self.assertFalse(desk._closed)
            return state()

        with patch.object(desk, "to_dict", blocked):
            reading = asyncio.create_task(read)
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                stopping = asyncio.create_task(self.engine.stop())
                await asyncio.sleep(0)
                self.assertFalse(self.engine.running)
                self.assertFalse(stopping.done())
                self.assertFalse(desk._closed)
            finally:
                release.set()
            with self.assertRaises(error):
                await reading
            await stopping
        self.assertTrue(desk._closed)
        self.assertFalse(self.engine.manager._streams)

    async def test_stop_drains_initial_snapshot(self):
        async def subscribe():
            async with self.engine.events():
                self.fail("entered after shutdown")

        await self.stop_during_read(subscribe(), RuntimeError)

    async def test_stop_drains_recovery_snapshot(self):
        async with self.engine.events() as events:
            await anext(events)
            self.overrun()
            await self.stop_during_read(anext(events), StopAsyncIteration)

    async def test_early_exit_and_legacy_queue_isolation(self):
        manager = self.engine.manager
        legacy = manager.subscribe()
        async with self.engine.events() as events, asyncio.timeout(3):
            await anext(events)
            manager.broadcast("custom", {"data": [1]})
            queued = await legacy.get()
            queued["data"][0] = 2
            async for change in events:
                self.assertEqual(change["data"], [1])
                change["data"][0] = 3
                self.assertEqual(queued["data"], [2])
                break
        self.assertFalse(manager._streams)
        with self.assertRaises(StopAsyncIteration):
            await anext(events)
        await self.engine.stop()
        self.assertFalse(manager._subscribers)
        self.assertIsNone(manager._loop)

    async def test_subscription_and_first_read_require_the_owner_loop(self):
        async def subscribe():
            async with self.engine.events():
                self.fail("subscribed on a foreign loop")

        with self.assertRaisesRegex(RuntimeError, "loop"):
            await asyncio.to_thread(asyncio.run, subscribe())
        async with self.engine.events() as events:
            async def read():
                return await anext(events)

            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, read())
        self.assertFalse(self.engine.manager._streams)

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
