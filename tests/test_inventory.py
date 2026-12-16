"""Manage a saved inventory without the web application."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.engine import live_display
from govee_h6870.engine import EngineConfig, EngineRuntime


class TestInventory(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.config = EngineConfig(auto_discover=False, data_dir=Path(tmp))
        self.engine = await self.enterAsyncContext(EngineRuntime(self.config))
        for key in ("desk", "shelf", "door"):
            await self.engine.add_device({"driver": "virtual", "device_id": key, "pixel_count": 4})
        self.desk = self.engine.devices["desk"]
        self.room = await self.engine.assemble_display(name="Room", local_id="My Room", member_ids=["desk"])

    async def test_edits_reorder_and_removal_survive_restart(self):
        engine = self.engine
        self.assertEqual(self.room.id, "my_room")
        async with engine.events() as events:
            await anext(events)
            device = await self.desk.update_config({"name": "Desk", "reverse": True, "top_down": True, "turns": 7})
            self.assertEqual((await asyncio.wait_for(anext(events), 2))["display"], live_display(device))
            self.assertEqual((await asyncio.wait_for(anext(events), 2))["display"]["member_names"], ["Desk"])
            display = await self.room.update_config({
                "member_ids": ["door", "desk"], "arrangement": "side_by_side",
                "offsets": {"door": [2, 0, 1], "shelf": [2, 4, 0]}, "name": "Pair",
            })
            self.assertEqual((await asyncio.wait_for(anext(events), 2))["display"], live_display(display))
            self.assertNotIn("shelf", display["offsets"])
            display["offsets"]["door"][0] = 99
            rows = await engine.reorder_devices(["door", "door", "missing"])
            self.assertEqual([r["id"] for r in rows], ["door", "desk", "shelf"])
            self.assertEqual((await asyncio.wait_for(anext(events), 2))["live_displays"], [live_display(row) for row in rows])
        await engine.stop()
        async with EngineRuntime(self.config) as second:
            self.assertEqual(list(second.devices), ["door", "desk", "shelf"])
            desk = await second.devices["desk"].snapshot()
            self.assertEqual((desk["name"], desk["reverse"], desk["top_down"], desk["turns"]), ("Desk", True, True, 7))
            pair = second.live_displays["display:my_room"]
            state = await pair.snapshot()
            self.assertEqual((state["name"], state["arrangement"]), ("Pair", "side_by_side"))
            self.assertEqual(state["offsets"]["door"], [2, 0, 1])
            other = await second.assemble_display(name="Other", member_ids=["shelf"])
            remaining = await other.remove()
            remaining[0]["offsets"]["door"][0] = 99
            self.assertEqual((await pair.snapshot())["offsets"]["door"], [2, 0, 1])
            self.assertEqual(len(await second.devices["door"].remove()), 2)
            self.assertEqual((await pair.snapshot())["member_ids"], ["desk"])
            await second.devices["desk"].remove()
            with self.assertRaises(KeyError):
                await pair.remove()
        async with EngineRuntime(self.config) as third:
            self.assertEqual(list(third.devices), ["shelf"])
            self.assertEqual(set(third.live_displays), {"device:" + key for key in third.devices})

    async def test_display_stream_keeps_ownership_during_member_geometry_edit(self):
        await self.room.command({"effect": "3D: Double Helix"})
        device = self.engine.manager.devices["desk"]
        async with asyncio.timeout(3):
            while device._owner is None:
                await asyncio.sleep(0.01)
        owner = device._owner
        with patch.object(device, "_start_stream", side_effect=AssertionError("local stream")):
            updated = await self.desk.update_config({"name": "Revised", "turns": 7, "top_down": True})
            self.assertEqual((updated["name"], updated["turns"], updated["top_down"]), ("Revised", 7, True))
            self.assertEqual(device._owner, owner)
        await self.room.command({"stop_effect": True})

    async def test_disk_errors_do_not_publish_or_mutate_inventory(self):
        manager = self.engine.manager
        device = manager.devices["desk"]
        await self.room.update_config({"member_ids": ["desk", "shelf"]})
        await self.engine.assemble_display(name="Solo", member_ids=["desk"])
        points = device.points_3d
        before = await self.engine.snapshot()
        files = [manager._devices_file(), manager.display_file.path]
        contents = [p.read_bytes() for p in files]
        for method, op in (
            ("_save_inventory", self.desk.update_config({"name": "New", "reverse": True, "turns": 7})),
            ("_save_displays", self.room.update_config({"member_ids": ["door"], "name": "Changed"})),
            ("_save_inventory", self.engine.reorder_devices(["door"])),
            ("_save_inventory", self.desk.remove()),
            ("_save_displays", self.desk.remove()),
            ("_save_displays", self.room.remove()),
        ):
            with (self.subTest(method=method), patch.object(manager, method, side_effect=OSError("disk full")),
                  patch.object(manager, "broadcast") as publish):
                with self.assertRaisesRegex(OSError, "disk full"):
                    await op
                publish.assert_not_called()
                self.assertEqual(await self.engine.snapshot(), before)
                self.assertEqual([p.read_bytes() for p in files], contents)
                self.assertIs(device.points_3d, points)
                self.assertFalse(device._output.reverse)
                self.assertFalse(device._closed)

    async def test_close_error_does_not_skip_display_cleanup_or_events(self):
        manager = self.engine.manager
        device = manager.devices["desk"]
        original = manager.displays[self.room.display_id]
        async with self.engine.events() as events, asyncio.timeout(3):
            await anext(events)
            with (patch.object(device._output, "close", side_effect=OSError("offline")),
                  self.assertLogs("govee_h6870.engine.device_manager", level="WARNING")):
                remaining = await self.desk.remove()
            self.assertTrue(original._closed)
            self.assertEqual(original.member_ids, ["desk"])
            self.assertEqual(await anext(events), {"type": "live_displays_update", "scope": "assembly", "live_displays": []})
            self.assertEqual(await anext(events), {"type": "live_displays_update", "scope": "device", "live_displays": [live_display(row) for row in remaining]})

    async def test_display_id_allocation_and_restart(self):
        async def create(key):
            return await self.engine.assemble_display(local_id=key, name="Room", member_ids=["desk"])
        for key in ("", "!!!", "İ", "a" * 81, "ab\n", 5):
            with self.subTest(key=key), self.assertRaises(ValueError):
                await create(key)
        self.assertEqual((await create("desk")).id, self.desk.id)
        self.assertEqual((await create("My Room")).id, "my_room_2")
        self.assertEqual((await create("a" * 80)).id, "a" * 80)
        self.assertEqual((await create("a" * 80)).id, "a" * 78 + "_2")
        auto = await self.engine.assemble_display(name="İ" * 100, member_ids=["desk"])
        self.assertTrue(auto.id.isascii())
        keys = list(self.engine.live_displays)
        await self.engine.stop()
        async with EngineRuntime(self.config) as restored:
            self.assertEqual(list(restored.live_displays), keys)

    async def test_validation_before_mutation(self):
        before = await self.engine.snapshot()
        for bad in (None, [], "text", {"name": None}, {"name": "   "}):
            for target in (self.desk, self.room):
                with self.assertRaises(ValueError):
                    await target.update_config(bad)
        with self.assertRaises(ValueError):
            await self.engine.reorder_devices("desk")
        for values in ({"turns": None}, {"turns": float("nan")}, {"turns": False}, {"reverse": 1},
                       {"top_down": "yes"}, {"driver": "virtual"}, {"options": {}}, {"pixel_count": 2}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                await self.desk.update_config({"name": "Changed", **values})
        for values in ({"member_ids": ["desk", "missing"]}, {"member_ids": []}, {"arrangement": "other"},
                       {"offsets": {"desk": [1, 2]}}, {"offsets": {"desk": [0, 0, float("inf")]}}, {"id": "new"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                await self.room.update_config({"name": "Changed", **values})
        with self.assertRaises(ValueError):
            await self.engine.reorder_devices(["door", None])
        self.assertEqual(await self.engine.snapshot(), before)

    async def test_edits_require_the_running_engine_loop(self):
        for call in (self.desk.remove, lambda: self.room.update_config({}), lambda: self.engine.reorder_devices([])):
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, call())
        await self.engine.stop()
        for call in (self.desk.remove, lambda: self.room.update_config(None), lambda: self.engine.reorder_devices(None)):
            with self.assertRaises(RuntimeError):
                await call()
