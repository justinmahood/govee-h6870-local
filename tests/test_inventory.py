"""Manage a saved inventory without the web application."""

import asyncio
from pathlib import Path
import tempfile
import unittest

from govee_h6870.engine import EngineConfig, EngineRuntime


class TestInventory(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.config = EngineConfig(auto_discover=False, data_dir=Path(tmp))
        self.engine = await self.enterAsyncContext(EngineRuntime(self.config))
        for key in ("desk", "shelf", "door"):
            await self.engine.add_device({"driver": "virtual", "device_id": key, "pixel_count": 4})
        self.desk = self.engine.devices["desk"]
        self.room = await self.engine.create_group(name="Room", group_id="My Room", member_ids=["desk"])

    async def test_edits_reorder_and_removal_survive_restart(self):
        engine = self.engine
        self.assertEqual(self.room.id, "my_room")
        async with engine.events() as events:
            await anext(events)
            device = await self.desk.update_config({"name": "Desk", "reverse": True, "top_down": True, "turns": 7})
            self.assertEqual((await asyncio.wait_for(anext(events), 2))["device"], device)
            group = await self.room.update_config({
                "member_ids": ["door", "desk"], "arrangement": "side_by_side",
                "offsets": {"door": [2, 0, 1]}, "name": "Pair",
            })
            self.assertEqual((await asyncio.wait_for(anext(events), 2))["group"], group)
            group["offsets"]["door"][0] = 99
            rows = await engine.reorder_devices(["door", "door", "missing"])
            self.assertEqual([r["id"] for r in rows], ["door", "desk", "shelf"])
            self.assertEqual((await asyncio.wait_for(anext(events), 2))["devices"], rows)
        await engine.stop()
        async with EngineRuntime(self.config) as second:
            self.assertEqual(list(second.devices), ["door", "desk", "shelf"])
            desk = await second.devices["desk"].snapshot()
            self.assertEqual((desk["name"], desk["reverse"], desk["top_down"], desk["turns"]), ("Desk", True, True, 7))
            pair = second.groups["my_room"]
            state = await pair.snapshot()
            self.assertEqual((state["name"], state["arrangement"]), ("Pair", "side_by_side"))
            self.assertEqual(state["offsets"]["door"], [2, 0, 1])
            other = await second.create_group(name="Other", member_ids=["shelf"])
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
            self.assertFalse(third.groups)

    async def test_validation_before_mutation(self):
        before = await self.engine.snapshot()
        for values in ({"turns": float("nan")}, {"turns": False}, {"reverse": 1},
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
