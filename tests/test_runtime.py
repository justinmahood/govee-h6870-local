"""The engine owns resources even when startup, a caller or a driver fails."""

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig, EngineRuntime
from govee_h6870.engine.groups import StrandGroup


@contextmanager
def pause_before_first_lock(owner):
    """Pause one worker immediately before taking the real registration or target lock."""
    lock = owner._state_lock
    waiting, resume = threading.Event(), threading.Event()

    def acquire():
        if not waiting.is_set():
            waiting.set()
            if not resume.wait(3):
                raise TimeoutError("test did not release worker")
        return lock.__enter__()

    with patch.object(owner, "_state_lock") as gate:
        gate.__enter__.side_effect = acquire
        gate.__exit__.side_effect = lock.__exit__
        try:
            yield waiting
        finally:
            resume.set()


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

    async def test_stop_before_start_and_wrong_loop(self):
        unused = EngineRuntime(self.config)
        await unused.stop()
        with self.assertRaises(RuntimeError):
            await unused.start()

        await self.engine.start()
        with self.assertRaisesRegex(RuntimeError, "loop"):
            await asyncio.to_thread(asyncio.run, self.engine.stop())
        self.assertTrue(self.engine.running)
        await self.engine.stop()
        self.assertTrue(self.engine.manager.devices["desk"]._closed)

    async def test_serialized_start_and_stop_while_initializing(self):
        manager = self.engine.manager
        initialize = manager.initialize_devices
        entered, release = threading.Event(), threading.Event()

        def blocked():
            entered.set()
            release.wait(3)
            return initialize()

        with patch.object(manager, "initialize_devices", blocked):
            first = asyncio.create_task(self.engine.start())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                second = asyncio.create_task(self.engine.start())
                stop = asyncio.create_task(self.engine.stop())
                await asyncio.sleep(0)
                self.assertFalse(second.done())
                self.assertFalse(stop.done())
            finally:
                release.set()
            await first
            with self.assertRaises(RuntimeError):
                await second
            await stop
        self.assertTrue(manager.devices["desk"]._closed)

    async def test_repeated_cancel_during_close_still_detaches_loop(self):
        await self.engine.start()
        manager = self.engine.manager
        device = manager.devices["desk"]
        close = device.close
        entered, release = threading.Event(), threading.Event()

        def blocked():
            entered.set()
            release.wait(3)
            close()

        with patch.object(device, "close", blocked):
            stop = asyncio.create_task(self.engine.stop())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                for _ in range(2):
                    stop.cancel()
                    await asyncio.sleep(0)
                    self.assertFalse(stop.done())
                    self.assertIsNotNone(manager._loop)
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await stop
        self.assertTrue(device._closed)
        self.assertIsNone(manager._loop)

    async def test_failed_maintenance_does_not_displace_existing_owner(self):
        manager = self.engine.manager
        owner = manager.request_readback = lambda dev: None
        with self.assertRaisesRegex(RuntimeError, "owner"):
            await self.engine.start()
        self.assertIs(manager.request_readback, owner)
        self.assertIsNone(manager._loop)
        self.assertTrue(manager.devices["desk"]._closed)

    async def test_late_broadcast_to_closed_loop(self):
        manager = self.engine.manager
        loop = asyncio.new_event_loop()
        manager.attach_loop(loop)
        manager.subscribe()
        loop.close()
        await asyncio.to_thread(manager.broadcast, "state", {})
        manager.detach_loop()

    async def test_partial_group_load_closes_constructed_groups(self):
        manager = self.engine.manager
        rows = [{"id": gid, "member_ids": ["desk"]} for gid in ("one", "two")]
        (self.config.data_dir / "groups.json").write_text(json.dumps(rows))

        def create(gid, *args, **kwargs):
            if gid == "two":
                raise OSError("invalid group")
            return StrandGroup(gid, *args, **kwargs)

        with patch("govee_h6870.engine.device_manager.StrandGroup", side_effect=create):
            with self.assertRaisesRegex(OSError, "invalid group"):
                await self.engine.start()
        self.assertTrue(manager.groups["one"]._closed)
        self.assertTrue(manager.devices["desk"]._closed)
        self.assertIsNone(manager._loop)

    async def test_group_failure_still_closes_remaining_groups_before_devices(self):
        await self.engine.start()
        manager = self.engine.manager
        for name in ("one", "two"):
            manager.create_group(name=name, member_ids=["desk"])
        order = []

        def record(target):
            close = target.close

            def wrapped():
                order.append(target.id)
                close()
                if target.id == "grp_one":
                    raise OSError("group close failed")

            self.enterContext(patch.object(target, "close", wrapped))

        for target in [*manager.ordered_groups(), *manager.ordered_devices()]:
            record(target)
        with self.assertRaisesRegex(OSError, "group close failed"):
            await self.engine.stop()
        self.assertEqual(order, ["grp_one", "grp_two", "desk"])
        self.assertIsNone(manager._loop)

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

    async def test_snapshot_serializes_membership_and_drains_before_close(self):
        await self.engine.start()
        manager = self.engine.manager
        await self.engine.create_group(name="Room", member_ids=["desk"])
        device = manager.devices["desk"]
        with pause_before_first_lock(device) as waiting:
            read = asyncio.create_task(self.engine.snapshot())
            self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
            if manager._state_lock.acquire(blocking=False):
                manager._state_lock.release()
                self.fail("Membership was unlocked during the snapshot")
            stop = asyncio.create_task(self.engine.stop())
            await asyncio.sleep(0)
            self.assertFalse(self.engine.running)
            self.assertFalse(stop.done())
            self.assertFalse(device._closed)
        state = await read
        await stop
        self.assertEqual(state["groups"][0]["member_ids"], [state["devices"][0]["id"]])
        self.assertTrue(device._closed)

    async def test_cancelled_snapshot_still_drains_before_close(self):
        await self.engine.start()
        device = self.engine.manager.devices["desk"]
        with pause_before_first_lock(device) as waiting:
            read = asyncio.create_task(self.engine.snapshot())
            self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
            read.cancel()
            stop = asyncio.create_task(self.engine.stop())
            await asyncio.sleep(0)
            self.assertFalse(self.engine.running)
            stop.cancel()
            await asyncio.sleep(0)
            self.assertFalse(read.done())
            self.assertFalse(stop.done())
            self.assertFalse(device._closed)
        for task in (read, stop):
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(device._closed)
        self.assertFalse(self.engine._pending)

    async def test_snapshot_during_group_command_and_member_removal(self):
        async with self.engine as engine:
            manager = engine.manager
            manager.add_virtual_device({"device_id": "shelf", "pixel_count": 12})
            room = await engine.create_group(name="Room", member_ids=["desk", "shelf"])
            desk = manager.devices["desk"]
            entered, release, removing = threading.Event(), threading.Event(), threading.Event()
            apply = desk.apply_member_command

            def blocked(payload):
                entered.set()
                self.assertTrue(release.wait(3))
                return apply(payload)

            def remove():
                removing.set()
                manager.remove_device("shelf")

            with patch.object(desk, "apply_member_command", blocked):
                command = asyncio.create_task(room.command({"on": True}))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    # Pause after the inventory lock is held, before copying any devices.
                    with pause_before_first_lock(desk) as waiting:
                        read = asyncio.create_task(engine.snapshot())
                        self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                        removal = asyncio.create_task(asyncio.to_thread(remove))
                        self.assertTrue(await asyncio.to_thread(removing.wait, 2))
                        self.assertFalse(removal.done())
                finally:
                    release.set()
                async with asyncio.timeout(4):
                    _, before, _ = await asyncio.gather(command, read, removal)
            for state, ids in ((before, ["desk", "shelf"]), (await engine.snapshot(), ["desk"])):
                self.assertEqual([d["id"] for d in state["devices"]], ids)
                self.assertEqual(state["groups"][0]["member_ids"], ids)

    async def test_member_removed_while_waiting_for_registration_cannot_create_partial_group(self):
        async with self.engine as engine:
            manager = engine.manager
            manager.add_virtual_device({"device_id": "shelf", "pixel_count": 12})
            with pause_before_first_lock(manager) as waiting:
                create = asyncio.create_task(engine.create_group(name="Room", member_ids=["desk", "shelf"]))
                self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                await asyncio.to_thread(manager.remove_device, "shelf")
            with self.assertRaisesRegex(KeyError, "shelf"):
                await create
            self.assertFalse(engine.groups)
            self.assertFalse((self.config.data_dir / "groups.json").exists())

    async def test_pending_edits_cannot_reach_a_reused_id(self):
        async with self.engine as engine:
            for group in (False, True):
                for delete in (False, True):
                    with self.subTest(group=group, delete=delete):
                        stale = (await engine.create_group(name="Room", member_ids=["desk"])
                                 if group else engine.devices["desk"])
                        with pause_before_first_lock(engine.manager) as waiting:
                            op = stale.remove() if delete else stale.update_config({"name": "Wrong"})
                            task = asyncio.create_task(op)
                            self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                            await stale.remove()
                            replacement = (await engine.create_group(name="Room", member_ids=["desk"])
                                           if group else await engine.add_device(self.config.devices[0]))
                        with self.assertRaises(KeyError):
                            await task
                        self.assertEqual(stale.id, replacement.id)
                        self.assertNotEqual((await replacement.snapshot())["name"], "Wrong")
                        if group:
                            await replacement.remove()

    async def test_group_is_resolvable_at_publication_and_locked_until_handle_binding(self):
        async with self.engine as engine:
            manager = engine.manager
            save, create = manager._save_groups, manager.create_group
            published, saved, binding, resume = (threading.Event() for _ in range(4))

            def after_save(*args, **kwargs):
                save(*args, **kwargs)
                published.set()
                saved.wait(3)

            def after_create(**kwargs):
                row = create(**kwargs)
                binding.set()
                resume.wait(3)
                return row

            with patch.object(manager, "_save_groups", after_save), patch.object(manager, "create_group", after_create):
                task = asyncio.create_task(engine.create_group(name="Room", member_ids=["desk"]))
                try:
                    self.assertTrue(await asyncio.to_thread(published.wait, 2))
                    handle = engine.groups["grp_room"]
                    self.assertEqual((await handle.snapshot())["member_ids"], ["desk"])
                    saved.set()
                    self.assertTrue(await asyncio.to_thread(binding.wait, 2))
                    if manager._state_lock.acquire(blocking=False):
                        manager._state_lock.release()
                        self.fail("Registration lock released before handle binding")
                finally:
                    saved.set()
                    resume.set()
                created = await task
            self.assertEqual(created.id, handle.id)

    async def test_unpublished_group_is_closed_on_storage_failure(self):
        async with self.engine as engine:
            closed = []
            close = StrandGroup.close

            def record(group):
                close(group)
                closed.append(group.id)

            with (
                patch.object(StrandGroup, "close", record),
                patch("govee_h6870.engine.device_manager.atomic_write_json", side_effect=OSError("full")),
                self.assertRaisesRegex(OSError, "full"),
            ):
                await engine.create_group(name="Room", member_ids=["desk"])
            self.assertEqual(closed, ["grp_room"])
            self.assertFalse(engine.groups)
            self.assertFalse(engine.manager.groups)

    async def test_waiting_device_operations_recheck_identity_after_removal(self):
        async with self.engine as engine:
            manager = engine.manager
            for operation in ("command", "virtual_frame", "snapshot", "map_info", "export_xmodel"):
                with self.subTest(operation=operation):
                    handle = engine.devices["desk"]
                    device = manager.devices["desk"]
                    with pause_before_first_lock(device) as waiting:
                        call = handle.command({"on": True}) if operation == "command" else getattr(handle, operation)()
                        task = asyncio.create_task(call)
                        self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                        await asyncio.to_thread(manager.remove_device, "desk")
                        await asyncio.to_thread(manager.add_virtual_device, self.config.devices[0])
                    with self.assertRaisesRegex(KeyError, "desk"):
                        await task
                    self.assertFalse((await engine.devices["desk"].snapshot())["on"])

    async def test_group_reads_waiting_for_lock_reject_replacement(self):
        async with self.engine as engine:
            replacement = await engine.create_group(name="Room", member_ids=["desk"])
            for operation in ("snapshot", "map_info", "export_xmodel"):
                stale = replacement
                group = engine.manager.groups[stale.id]
                with pause_before_first_lock(group) as waiting:
                    read = asyncio.create_task(getattr(stale, operation)())
                    self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                    await asyncio.to_thread(engine.manager.remove_group, stale.id)
                    replacement = await engine.create_group(name="Room", member_ids=["desk"])
                self.assertEqual(replacement.id, stale.id)
                with self.assertRaises(KeyError):
                    await read
            with self.assertRaises(KeyError):
                await stale.command({"on": True})
            with self.assertRaises(KeyError):
                await stale.virtual_frame()
            self.assertFalse((await replacement.snapshot())["on"])

    async def test_old_handle_cannot_command_a_replacement_with_the_same_id(self):
        async with self.engine:
            stale = self.engine.devices["desk"]
            manager = self.engine.manager
            await asyncio.to_thread(manager.remove_device, "desk")
            await asyncio.to_thread(manager.add_virtual_device, self.config.devices[0])
            with self.assertRaises(KeyError):
                await stale.command({"on": True})
            self.assertFalse((await self.engine.devices["desk"].snapshot())["on"])

    async def test_inflight_error_reaches_command_caller_while_stop_drains(self):
        await self.engine.start()
        device = self.engine.manager.devices["desk"]
        entered, release = threading.Event(), threading.Event()

        def fail(command):
            entered.set()
            release.wait(3)
            raise OSError("offline")

        with patch.object(device, "apply_command", fail):
            command = asyncio.create_task(self.engine.devices["desk"].command({"on": True}))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                stop = asyncio.create_task(self.engine.stop())
                async with asyncio.timeout(2):
                    while self.engine.running:
                        await asyncio.sleep(0)
                self.assertFalse(stop.done())
            finally:
                release.set()
            with self.assertRaisesRegex(OSError, "offline"):
                await command
            await stop
        self.assertTrue(device._closed)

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
