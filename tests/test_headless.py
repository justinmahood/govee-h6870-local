"""Public API contracts for a base installation with no server extras."""

import asyncio
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from govee_h6870.engine import live_display
from govee_h6870.engine import (
    DriverRegistry, EngineConfig, EngineNotRunningError, EngineRuntime, DisplayCommandError, SceneCatalogSnapshot,
)
from govee_h6870.outputs import H6870Driver
from govee_h6870.rendering.spatial import export_xlights_xml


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

    async def test_storage_path_and_running_loop_contract(self):
        engine = EngineRuntime(self.config)

        async def check_loop():
            engine.require_running()

        self.assertEqual(engine.data_dir, self.config.data_dir)
        with self.assertRaises(EngineNotRunningError):
            engine.require_running()
        async with engine:
            engine.require_running()
            with self.assertRaisesRegex(RuntimeError, "loop that started it"):
                await asyncio.to_thread(asyncio.run, check_loop())
        self.assertEqual(engine.data_dir, self.config.data_dir)
        with self.assertRaises(EngineNotRunningError):
            engine.require_running()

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
            room = await engine.assemble_display(
                name="Room", member_ids=["shelf", "desk"], offsets={"desk": [1.0, 0.0, 0.0]},
            )
            await room.command({"rgb": [20, 40, 60]})
            state = await engine.snapshot()
            self.assertEqual([d["local_id"] for d in state["live_displays"] if d["kind"] == "device"], ["desk", "shelf"])
            self.assertEqual(state["live_displays"][-1], live_display(await room.snapshot()))
            self.assertEqual(state["live_displays"][0], live_display(await engine.devices["desk"].snapshot()))
            state["live_displays"][0]["rgb"][0] = 200
            state["live_displays"][-1]["offsets"]["desk"][0] = 10.0
            state["live_displays"].clear()
            fresh = await engine.snapshot()
            self.assertEqual(fresh["live_displays"][0]["rgb"], [20, 40, 60])
            self.assertEqual(fresh["live_displays"][-1]["offsets"]["desk"][0], 1.0)
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, engine.snapshot())
        with self.assertRaises(RuntimeError):
            await engine.snapshot()

    async def test_scene_catalog_is_detached_and_independent_of_target_capabilities(self):
        engine = EngineRuntime(self.config)
        with self.assertRaises(RuntimeError):
            await engine.scene_catalog()
        async with engine:
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, engine.scene_catalog())
            catalog: SceneCatalogSnapshot = await engine.scene_catalog()
            labels = [row["label"] for row in catalog["scenes"]]
            favorites = catalog["favorite_scenes"].copy()
            self.assertTrue(favorites)
            self.assertTrue(set(favorites).issubset(labels))
            keys = {"name", "label", "category", "code", "type", "customizable"}
            for row in catalog["scenes"]:
                self.assertEqual(set(row), keys)
            catalog["scenes"][0]["label"] = "Edited"
            catalog["scenes"].clear()
            catalog["favorite_scenes"].clear()
            fresh = await engine.scene_catalog()
            self.assertEqual([row["label"] for row in fresh["scenes"]], labels)
            self.assertEqual(fresh["favorite_scenes"], favorites)
            with self.assertRaisesRegex(ValueError, "onboard scenes"):
                await engine.devices["desk"].command({"scene": favorites[0]})
        with self.assertRaises(RuntimeError):
            await engine.scene_catalog()

    async def test_map_metadata_is_detached_and_export_uses_original_coordinates(self):
        # Just below a voxel boundary. Rounding the map to four decimal
        # places before exporting would move these LEDs one cell.
        points = [(-0.00001, 0.0, i / 11) for i in range(12)]
        saved = {
            "leds": [dict(x=x, y=y, z=z, observed_views=3) for x, y, z in points],
            "cameras": [{"position": [1, 2, 3]}], "stats": {"views": [3]},
        }
        (self.config.data_dir / "map_shelf.json").write_text(json.dumps(saved), encoding="utf-8")
        async with EngineRuntime(self.config) as engine:
            shelf = engine.devices["shelf"]
            await shelf.update_config({"name": 'Shelf & "plants"'})
            info = await shelf.map_info()
            self.assertEqual((info["source"], info["led_count"]), ("camera", 12))
            self.assertEqual((info["leds"][0]["x"], info["leds"][0]["observed_views"]), (0.0, 3))
            info["cameras"][0]["position"].clear()
            info["stats"]["views"].append(5)
            latest = await shelf.map_info()
            for key in ("cameras", "stats"):
                self.assertEqual(latest[key], saved[key])
            name = 'Shelf & "plants" 3D'
            xml = await shelf.export_xmodel()
            self.assertEqual(xml, export_xlights_xml(points, name=name))
            self.assertEqual(ElementTree.fromstring(xml).get("name"), name)

    async def test_group_map_and_xmodel_follow_current_member_order_and_sizes(self):
        async with EngineRuntime(self.config) as engine:
            group = await engine.assemble_display(
                name="Room", member_ids=["desk", "shelf"], arrangement="interleaved",
                offsets={"desk": [0.5, 0, 0]},
            )
            info = await group.map_info()
            self.assertEqual([led["strand_index"] for led in info["leds"]], [0] * 37 + [1] * 12)
            info["offsets"]["desk"][0] = 99
            info["member_ids"].clear()
            latest = await group.map_info()
            self.assertEqual(latest["member_ids"], ["desk", "shelf"])
            self.assertEqual(latest["offsets"]["desk"][0], 0.5)
            await group.update_config({"member_ids": ["shelf", "desk"]})
            reordered = await group.map_info()
            self.assertEqual([led["strand_index"] for led in reordered["leds"]], [0] * 12 + [1] * 37)
            root = ElementTree.fromstring(await group.export_xmodel())
            self.assertEqual(root.get("name"), "Room Unified 3D")
            indices = re.findall(r"\d+", root.attrib["CustomModel"])
            self.assertEqual(sorted(map(int, indices)), list(range(1, 50)))

    async def test_saved_joint_map_metadata_and_export_follow_member_order(self):
        def create_driver(config):
            client = Mock()
            client.get_status.return_value = {"onOff": 0}
            return H6870Driver(client)

        registry = DriverRegistry()
        registry.register("memory", create_driver)
        ids = ["left", "right"]
        self.config.devices = [{"driver": "memory", "device_id": key} for key in ids]
        points = [(x, (i % 10) / 10, (i // 10) / 25) for x in (-0.00001, 0.5) for i in range(250)]
        saved = {
            "member_ids": ids, "stats": {"views": [3, 4]}, "cameras": [{"position": [1, 2, 3]}],
            "leds": [dict(x=x, y=y, z=z, observed_views=3 + i // 250) for i, (x, y, z) in enumerate(points)],
        }
        old = self.config.data_dir / "map_group_pair.json"
        old.write_text(json.dumps({**saved, "group_id": "pair"}), encoding="utf-8")
        (self.config.data_dir / "scan_map_group_pair.json").write_text("fixture replay")
        (self.config.data_dir / "groups.json").write_text(json.dumps([
            {"id": "pair", "name": "Pair", "member_ids": ids, "arrangement": "joint_camera_map"},
        ]))
        async with EngineRuntime(self.config, drivers=registry) as engine:
            pair = engine.display_target("assembly:pair")
            self.assertFalse(old.exists())
            self.assertEqual((self.config.data_dir / "display_maps" / "scan_map_pair.json").read_text(), "fixture replay")
            info = await pair.map_info()
            self.assertEqual((info["source"], info["led_count"]), ("joint_camera", 500))
            info["stats"]["views"].clear()
            info["cameras"][0]["position"].clear()
            fresh = await pair.map_info()
            for key in ("stats", "cameras"):
                self.assertEqual(fresh[key], saved[key])
            self.assertEqual(await pair.export_xmodel(), export_xlights_xml(points, "Pair Unified 3D"))
            await pair.update_config({"member_ids": ids[::-1]})
            reordered = await pair.map_info()
            self.assertEqual([p["observed_views"] for p in reordered["leds"]], [4] * 250 + [3] * 250)
            expected = export_xlights_xml(points[250:] + points[:250], "Pair Unified 3D")
            self.assertEqual(await pair.export_xmodel(), expected)

    async def test_layout_handles_do_not_follow_reused_ids(self):
        async with EngineRuntime(self.config) as engine:
            desk = engine.devices["desk"]
            group = await engine.assemble_display(name="Room", local_id="room", member_ids=["desk"])
            await group.remove()
            await desk.remove()
            await engine.add_device({"driver": "virtual", "device_id": "desk", "pixel_count": 3})
            replacement = await engine.assemble_display(name="Room", local_id="room", member_ids=["desk"])
            self.assertEqual(replacement.id, group.id)
            self.assertEqual((await replacement.map_info())["led_count"], 3)
            for old in (desk, group):
                for read in (old.map_info, old.export_xmodel):
                    with self.assertRaises(KeyError):
                        await read()

    async def test_variable_length_group_and_persistence_across_lifetimes(self):
        async with EngineRuntime(self.config) as engine:
            group = await engine.assemble_display(
                name="Room", member_ids=["desk", "shelf"], arrangement="interleaved",
            )
            state = await group.command({"rgb": [80, 160, 240], "brightness": 100})
            self.assertEqual(state["capabilities"]["pixel_count"], 49)
            for name, count in (("desk", 37), ("shelf", 12)):
                self.assertEqual(await engine.devices[name].virtual_frame(), ((80, 160, 240),) * count)
            with self.assertRaises(ValueError):
                await group.virtual_frame()

        async with EngineRuntime(self.config) as replacement:
            restored = replacement.live_displays[group.display_id]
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
                await engine.assemble_display(name="Room", member_ids=["desk", "unknown"])
            with self.assertRaises(ValueError):
                await engine.assemble_display(name="Room", member_ids=["desk"], arrangement="typo")
            for invalid in ([], "desk"):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    await engine.assemble_display(name="Room", member_ids=invalid)
            self.assertEqual(set(engine.live_displays), {"device:" + key for key in engine.devices})
            self.assertFalse((self.config.data_dir / "groups.json").exists())

    async def test_group_error_reports_member_outcomes(self):
        async with EngineRuntime(self.config) as engine:
            room = await engine.assemble_display(name="Room", member_ids=["desk", "shelf"])
            with (
                patch.object(engine.manager.devices["shelf"], "apply_member_command", side_effect=OSError("offline")),
                self.assertLogs("govee_h6870.engine.display_runtime", level="WARNING"),
                self.assertRaises(DisplayCommandError) as caught,
            ):
                await room.command({"rgb": [20, 40, 60]})
            self.assertIsInstance(caught.exception, OSError)
            self.assertEqual(caught.exception.members, {
                "succeeded": ["desk"], "failed": ["shelf"], "skipped": [],
            })

    async def test_group_stream_offsets_and_read_only_inventory(self):
        async with EngineRuntime(self.config) as engine:
            offsets = {"shelf": [0.5, 0.0, -1.0]}
            original = engine.live_displays
            room = await engine.assemble_display(
                name="Room", member_ids=["desk", "shelf"], arrangement="interleaved", offsets=offsets,
            )
            offsets["shelf"][0] = 10.0
            self.assertNotIn(room.display_id, original)
            with self.assertRaises(TypeError):
                engine.live_displays["alias"] = room
            self.assertEqual((await engine.live_displays[room.display_id].snapshot())["offsets"]["shelf"][0], 0.5)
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
            _ = engine.live_displays
        with self.assertRaises(RuntimeError):
            await engine.assemble_display(name="Room", member_ids=[], arrangement="typo")
        async with engine:
            device = engine.devices["desk"]
            room = await engine.assemble_display(name="Room", member_ids=["desk"])
            layout_reads = (device.map_info, device.export_xmodel, room.map_info, room.export_xmodel)
            for read in layout_reads:
                with self.assertRaisesRegex(RuntimeError, "loop"):
                    await asyncio.to_thread(asyncio.run, read())
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, device.snapshot())
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, device.command("bad"))
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, engine.assemble_display(name="Room", member_ids="bad"))
        for method in (device.snapshot, device.virtual_frame, *layout_reads):
            with self.assertRaises(RuntimeError):
                await method()
        with self.assertRaises(RuntimeError):
            await device.command({"on": True})
        with self.assertRaises(RuntimeError):
            await device.command("bad")
        with self.assertRaises(RuntimeError):
            _ = engine.live_displays
        with self.assertRaises(RuntimeError):
            await engine.assemble_display(name="Room", member_ids=["desk"])
