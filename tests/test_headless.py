"""Public API contracts for a base installation with no server extras."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig, EngineRuntime, GroupCommandError


class TestHeadless(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.config = EngineConfig(
            data_dir=Path(tmp), auto_discover=False,
            devices=[
                {"driver": "virtual", "device_id": "desk", "pixel_count": 37},
                {"driver": "virtual", "device_id": "shelf", "pixel_count": 12},
            ],
        )

    async def test_no_network_and_no_aliases_into_engine_state(self):
        with patch("socket.socket", side_effect=AssertionError("Unexpected network access")) as socket:
            async with EngineRuntime(self.config) as engine:
                self.assertEqual(list(engine.devices), ["desk", "shelf"])
                with self.assertRaises(TypeError):
                    engine.devices["alias"] = engine.devices["desk"]
                desk = engine.devices["desk"]
                colors = [[1, 2, 3]]
                state = await desk.command({"rgb": [20, 40, 60], "custom_colors": colors, "brightness": 50})
                self.assertEqual(await desk.virtual_frame(), ((10, 20, 30),) * 37)
                colors[0][0] = 100
                state["rgb"][0] = 200
                state["custom_colors"][0][1] = 200
                current = await desk.snapshot()
                self.assertEqual(current["rgb"], [20, 40, 60])
                self.assertEqual(current["custom_colors"], [[1, 2, 3]])
                with self.assertRaises(ValueError):
                    await desk.command({"kelvin": 3000, "brightness": 1})
                self.assertEqual(await desk.snapshot(), current)
                with self.assertRaises(KeyError):
                    engine.devices["unknown"]
            socket.assert_not_called()

    async def test_snapshot_copies_both_inventories_in_order(self):
        engine = EngineRuntime(self.config)
        with self.assertRaises(RuntimeError):
            await engine.snapshot()
        async with engine:
            room = await engine.create_group(
                name="Room", member_ids=["shelf", "desk"], offsets={"desk": [1.0, 0.0, 0.0]},
            )
            await room.command({"rgb": [20, 40, 60]})
            state = await engine.snapshot()
            self.assertEqual([device["id"] for device in state["devices"]], ["desk", "shelf"])
            self.assertEqual(state["groups"], [await room.snapshot()])
            self.assertEqual(state["devices"][0], await engine.devices["desk"].snapshot())
            state["devices"][0]["rgb"][0] = 200
            state["groups"][0]["offsets"]["desk"][0] = 10.0
            state["groups"].clear()
            fresh = await engine.snapshot()
            self.assertEqual(fresh["devices"][0]["rgb"], [20, 40, 60])
            self.assertEqual(fresh["groups"][0]["offsets"]["desk"][0], 1.0)
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, engine.snapshot())
        with self.assertRaises(RuntimeError):
            await engine.snapshot()

    async def test_variable_length_group_and_persistence_across_lifetimes(self):
        async with EngineRuntime(self.config) as engine:
            group = await engine.create_group(
                name="Room", member_ids=["desk", "shelf"], arrangement="interleaved",
            )
            state = await group.command({"rgb": [80, 160, 240], "brightness": 100})
            self.assertEqual(state["capabilities"]["pixel_count"], 49)
            for name, count in (("desk", 37), ("shelf", 12)):
                self.assertEqual(await engine.devices[name].virtual_frame(), ((80, 160, 240),) * count)
            with self.assertRaises(ValueError):
                await group.virtual_frame()

        async with EngineRuntime(self.config) as replacement:
            restored = replacement.groups[group.id]
            self.assertEqual((await restored.snapshot())["member_ids"], ["desk", "shelf"])
            with self.assertRaises(RuntimeError):
                await group.command({"on": False})
            self.assertEqual(await replacement.devices["desk"].virtual_frame(), ((0, 0, 0),) * 37)
            await restored.command({"on": True})
            self.assertEqual(await replacement.devices["desk"].virtual_frame(), ((80, 160, 240),) * 37)
            await restored.command({"on": False})
            self.assertEqual(await replacement.devices["desk"].virtual_frame(), ((0, 0, 0),) * 37)

    async def test_invalid_group_does_not_save_a_partial_selection(self):
        async with EngineRuntime(self.config) as engine:
            with self.assertRaisesRegex(KeyError, "unknown"):
                await engine.create_group(name="Room", member_ids=["desk", "unknown"])
            with self.assertRaises(ValueError):
                await engine.create_group(name="Room", member_ids=["desk"], arrangement="typo")
            for invalid in ([], "desk"):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    await engine.create_group(name="Room", member_ids=invalid)
            self.assertFalse(engine.groups)
            self.assertFalse((self.config.data_dir / "groups.json").exists())

    async def test_group_error_reports_member_outcomes(self):
        async with EngineRuntime(self.config) as engine:
            room = await engine.create_group(name="Room", member_ids=["desk", "shelf"])
            with (
                patch.object(engine.manager.devices["shelf"], "apply_member_command", side_effect=OSError("offline")),
                self.assertLogs("govee_h6870.engine.groups", level="WARNING"),
                self.assertRaises(GroupCommandError) as caught,
            ):
                await room.command({"rgb": [20, 40, 60]})
            self.assertIsInstance(caught.exception, OSError)
            self.assertEqual(caught.exception.members, {
                "succeeded": ["desk"], "failed": ["shelf"], "skipped": [],
            })

    async def test_group_stream_offsets_and_read_only_inventory(self):
        async with EngineRuntime(self.config) as engine:
            offsets = {"shelf": [0.5, 0.0, -1.0]}
            original = engine.groups
            room = await engine.create_group(
                name="Room", member_ids=["desk", "shelf"], arrangement="interleaved", offsets=offsets,
            )
            offsets["shelf"][0] = 10.0
            self.assertFalse(original)
            with self.assertRaises(TypeError):
                engine.groups["alias"] = room
            self.assertEqual((await engine.groups[room.id].snapshot())["offsets"]["shelf"][0], 0.5)
            state = await room.command({"effect": "3D: Double Helix", "brightness": 75})
            self.assertEqual(state["mode"], "stream")
            async with asyncio.timeout(3):
                for device in engine.devices.values():
                    while not any(pixel != (0, 0, 0) for pixel in await device.virtual_frame()):
                        await asyncio.sleep(0.01)
            await room.command({"on": False})
            self.assertEqual(await engine.devices["shelf"].virtual_frame(), ((0, 0, 0),) * 12)

    async def test_stream_and_stop_without_a_bridge(self):
        async with EngineRuntime(self.config) as engine:
            device = engine.devices["desk"]
            state = await device.command({"effect": "3D: Double Helix", "brightness": 75})
            self.assertEqual(state["mode"], "stream")
            async with asyncio.timeout(2):
                while not any(pixel != (0, 0, 0) for pixel in await device.virtual_frame()):
                    await asyncio.sleep(0.01)
            await device.command({"on": False})
            self.assertEqual(await device.virtual_frame(), ((0, 0, 0),) * 37)

    async def test_handles_are_scoped_to_the_running_engine(self):
        engine = EngineRuntime(self.config)
        with self.assertRaises(RuntimeError):
            _ = engine.devices
        with self.assertRaises(RuntimeError):
            _ = engine.groups
        with self.assertRaises(RuntimeError):
            await engine.create_group(name="Room", member_ids=[], arrangement="typo")
        async with engine:
            device = engine.devices["desk"]
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, device.snapshot())
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, device.command("bad"))
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, engine.create_group(name="Room", member_ids="bad"))
        for method in (device.snapshot, device.virtual_frame):
            with self.assertRaises(RuntimeError):
                await method()
        with self.assertRaises(RuntimeError):
            await device.command({"on": True})
        with self.assertRaises(RuntimeError):
            await device.command("bad")
        with self.assertRaises(RuntimeError):
            _ = engine.groups
        with self.assertRaises(RuntimeError):
            await engine.create_group(name="Room", member_ids=["desk"])
