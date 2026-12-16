"""Protect saved display definitions, camera maps and independent preferences."""

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from govee_h6870.devices import CalibrationLayout, DeviceCapabilities
from govee_h6870.engine import DriverRegistry, EngineConfig, EngineRuntime
from govee_h6870.engine.display_storage import DisplayRecords
from govee_h6870.engine.inventory import read_inventory
from govee_h6870.engine.inventory_json import read_json_inventory
from govee_h6870.outputs import VirtualDriver


class TestDisplayStorage(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = EngineConfig(
            data_dir=self.root, auto_discover=False, sendspin_enabled=False, wled_enabled=False,
            ddp_port=0, artnet_port=0, devices=[
                {"driver": "virtual", "device_id": key, "pixel_count": 3} for key in ("upper", "lower")
            ],
        )
        self.path = self.root / "displays.json"
        self.pine = {"id": "pine", "name": "Pine", "device_ids": ["lower", "upper"],
                     "arrangement": "side_by_side", "offsets": {"upper": [1.25, 0, 0]},
                     "state": {"brightness": 41, "front_yaw_deg": 20}}
        self.fixed = {"id": "a" * 32, "name": "Copy", "kind": "point",
                      "outputs": ["b" * 64], "points": [[0, 0, 0.5]]}
        self.original = json.dumps({"version": 2, "assemblies": [self.pine], "displays": [self.fixed]})
        self.path.write_text(self.original)

    async def test_restart_preserves_state_and_does_not_recreate_deleted_display(self):
        async with EngineRuntime(self.config) as rt:
            target = rt.display_target("display:pine")
            self.assertEqual((await target.snapshot())["brightness"], 41)
            self.assertEqual((await rt.display_catalog())["displays"][0]["assembly"]["offsets"],
                             self.pine["offsets"])
            await target.remove()
        async with EngineRuntime(self.config) as rt:
            self.assertNotIn("display:pine", rt.live_displays)
            self.assertEqual([d["name"] for d in (await rt.display_catalog())["displays"]], ["Copy"])
        self.assertEqual(self.path.read_text(), self.original)
        fixed, = read_inventory(self.root).displays
        self.assertEqual(fixed.pop("state")["sync_source"], "off")
        self.assertEqual(fixed, self.fixed)

    async def test_ids_are_unique_across_sources_even_when_a_saved_layout_is_missing_outputs(self):
        fixed_id = "display:" + self.fixed["id"]
        async with EngineRuntime(self.config) as rt:
            tree = await rt.assemble_display(name="Copy", member_ids=["upper"], local_id=self.fixed["id"])
            self.assertEqual(tree.display_id, fixed_id + "_2")
            with self.assertRaises(KeyError):
                rt.display_target(fixed_id)
            catalog = await rt.display_catalog()
            self.assertEqual([d["id"] for d in catalog["displays"]],
                             ["display:pine", tree.display_id, fixed_id])
            await rt.delete_display(fixed_id, revision=catalog["revision"])
        async with EngineRuntime(self.config) as rt:
            self.assertEqual(rt.display_target(tree.display_id).id, tree.id)
            self.assertNotIn(fixed_id, [d["id"] for d in (await rt.display_catalog())["displays"]])

    def test_cross_source_id_collision_cannot_overwrite_either_record(self):
        duplicate = {**self.pine, "id": self.fixed["id"]}
        with self.assertRaisesRegex(ValueError, "Duplicate display ID"):
            DisplayRecords([duplicate, {**self.fixed, "state": {}}]).to_json()
        self.assertEqual(self.path.read_text(), self.original)
        self.path.write_text(json.dumps({"version": 2, "assemblies": [duplicate], "displays": [self.fixed]}))
        with self.assertRaisesRegex(ValueError, "Duplicate display ID"):
            read_json_inventory(self.root)

    async def test_recreating_a_display_by_name_does_not_reuse_its_identity(self):
        async with EngineRuntime(self.config) as rt:
            first = await rt.assemble_display(name="Pine", member_ids=["upper"])
            await first.remove()
            second = await rt.assemble_display(name="Pine", member_ids=["upper"])
            self.assertNotEqual(first.display_id, second.display_id)
            with self.assertRaises(KeyError):
                rt.display_target(first.display_id)

    async def test_fixed_edits_and_display_settings_share_one_writer(self):
        async with EngineRuntime(self.config) as rt:
            tree = rt.display_target("display:pine")
            catalog = await rt.display_catalog()
            output = catalog["devices"][0]["outputs"][0]
            _, updated = await asyncio.gather(
                tree.command({"brightness": 62}),
                rt.save_display({"name": "First", "kind": "point", "outputs": [output],
                                 "points": [[1, 0, 0.5]]}, revision=catalog["revision"]),
            )
            self.assertEqual(len(updated["displays"]), 3)
        async with EngineRuntime(self.config) as rt:
            self.assertEqual((await rt.display_target("display:pine").snapshot())["brightness"], 62)
            self.assertEqual([d["name"] for d in (await rt.display_catalog())["displays"]], ["Pine", "Copy", "First"])

    async def test_live_map_rebinds_only_when_all_original_outputs_return(self):
        async with EngineRuntime(self.config) as rt:
            catalog = await rt.display_catalog()
            upper, lower = catalog["devices"]
            order = [(upper, 1), (lower, 0), (upper, 2), (lower, 1), (lower, 2), (upper, 0)]
            fields = dict(name="Shelf", kind="cloud", outputs=[d["outputs"][i] for d, i in order],
                          points=[[i / 6, 0, 0] for i in range(6)])
            saved = await rt.save_display(fields, revision=catalog["revision"])
            key = saved["display_id"]
            target = rt.display_target(key)
            await target.command({"on": True, "brightness": 40, "rgb": [9, 8, 7]})
            self.assertEqual((await rt.display_catalog())["revision"], saved["revision"])
            for reverse in (False, True):
                await rt.devices["upper"].update_config({"reverse": reverse})
                plan = await rt.compile_displays([key])
                layout = rt.manager.displays[key].layout_snapshot()
                frame = [(i, 2, 3) for i in range(6)]
                buffers = {k: [None] * 3 for k in rt.devices}
                plan.scatter(frame, buffers)
                self.assertEqual(layout.to_physical_frame(frame), buffers["upper"] + buffers["lower"])
                self.assertEqual(layout.base_render_points(), list(plan.points))
            await rt.devices["upper"].remove()
            self.assertNotIn(key, rt.live_displays)
            row = next(d for d in (await rt.display_catalog())["displays"] if d["id"] == key)
            self.assertEqual(row["missing"], [0, 2, 5])
            self.assertEqual(row["outputs"], fields["outputs"])
            with self.assertRaises(KeyError):
                await target.command({"on": False})
            self.assertTrue((await rt.devices["lower"].snapshot())["on"])
            wrong = await rt.add_device({"driver": "virtual", "device_id": "upper", "pixel_count": 4})
            self.assertNotIn(key, rt.live_displays)
            await wrong.remove()
            await rt.add_device({"driver": "virtual", "device_id": "upper", "pixel_count": 3})
            self.assertIn(key, rt.live_displays)
            with self.assertRaises(KeyError):
                await target.command({"on": False})
            await rt.display_target(key).command({"brightness": 57})
        async with EngineRuntime(self.config) as rt:
            target = rt.display_target(key)
            self.assertEqual((await target.snapshot())["brightness"], 57)
            self.assertEqual((await target.snapshot())["sync_source"], "off")
            self.assertEqual([d["id"] for d in (await rt.display_catalog())["displays"]].count(key), 1)

    async def test_invalid_or_unsupported_catalog_is_never_overwritten(self):
        payloads = (
            json.dumps({"version": 1, "displays": [], "assemblies": []}).encode(),
            json.dumps({"version": 2, "displays": [], "assemblies": [{}]}).encode(),
            json.dumps({"version": 2, "displays": [], "assemblies": [{**self.pine, "name": "x" * 81}]}).encode(),
            json.dumps({"version": 2, "displays": [], "assemblies": [{**self.pine, "outputs": ["b" * 64]}]}).encode(),
            json.dumps({"version": 2, "displays": [], "assemblies": [{**self.pine, "unexpected": True}]}).encode(),
            json.dumps({"version": 3, "displays": [], "assemblies": []}).encode(),
            b"{not json",
            b"\xff\xfe",
            b"\x80\xff",
        )
        for raw in payloads:
            with self.subTest(raw=raw):
                self.path.write_bytes(raw)
                with self.assertRaisesRegex(ValueError, "displays.json"):
                    await EngineRuntime(self.config).start()
                self.assertFalse((self.root / "inventory.sqlite3").exists())
                self.assertEqual(self.path.read_bytes(), raw)

    async def test_legacy_groups_file_is_ignored_and_untouched(self):
        self.path.unlink()
        legacy = self.root / "groups.json"
        legacy_content = json.dumps({"pine": {"name": "Pine", "member_ids": ["lower", "upper"]}})
        legacy.write_text(legacy_content)
        async with EngineRuntime(self.config) as rt:
            self.assertEqual(set(rt.live_displays), {"device:" + key for key in rt.devices})
            self.assertEqual((await rt.display_catalog())["displays"], [])
        self.assertFalse(self.path.exists())
        self.assertEqual(legacy.read_text(), legacy_content)

    def test_write_rejects_invalid_v2_assembly_without_touching_files(self):
        valid = {"id": "pine", "name": "Pine", "device_ids": ["upper"],
                 "arrangement": "stacked", "offsets": {}, "state": {}}
        for bad in (
            {**valid, "name": "   "},
            {**valid, "name": "x" * 81},
            {**valid, "device_ids": ["upper", ""]},
            {**valid, "extra": True},
            dict(self.fixed),
        ):
            with self.assertRaises(ValueError):
                DisplayRecords([bad]).to_json()
            self.assertEqual(self.path.read_text(), self.original)

    async def test_invalid_saved_sync_source_on_output_map_falls_back_to_off(self):
        self.path.write_text(json.dumps({
            "version": 2,
            "assemblies": [],
            "displays": [self.fixed],
            "settings": {self.fixed["id"]: {"sync_source": "invalid_policy"}},
        }))
        async with EngineRuntime(self.config) as rt:
            display = rt.manager.displays["display:" + self.fixed["id"]]
            self.assertEqual(display.sync_source, "off")

    async def test_camera_map_requires_the_correct_display_id(self):
        class CalibratableVirtualDriver(VirtualDriver):
            def __init__(self, pixel_count: int) -> None:
                super().__init__(pixel_count)
                self._capabilities = DeviceCapabilities(
                    pixel_count, calibration_layout=CalibrationLayout.one_to_one(pixel_count),
                )

        registry = DriverRegistry()
        registry.register("cal_virtual", lambda cfg: CalibratableVirtualDriver(cfg.options["pixel_count"]))
        config = EngineConfig(
            data_dir=self.root, auto_discover=False, sendspin_enabled=False, wled_enabled=False,
            ddp_port=0, artnet_port=0, devices=[
                {"driver": "cal_virtual", "device_id": key, "options": {"pixel_count": 3}}
                for key in ("upper", "lower")
            ],
        )
        payload = {
            "member_ids": ["lower", "upper"],
            "leds": [{"x": 0.0, "y": 0.0, "z": i / 6} for i in range(6)],
        }
        async with EngineRuntime(config, drivers=registry) as rt:
            display = rt.manager.displays["display:pine"]
            with self.assertRaises(ValueError):
                display.mapper_save_result({**payload, "display_id": "display:other"})
            with self.assertRaises(ValueError):
                display.mapper_save_result({**payload, "device_id": "pine"})
            self.assertFalse(display.map_file.exists())

            saved = display.mapper_save_result({**payload, "display_id": display.display_id})
            self.assertEqual(saved["display_id"], "display:pine")
            map_file = display.map_file
            on_disk = json.loads(map_file.read_text())
            self.assertEqual(on_disk["display_id"], "display:pine")

        async with EngineRuntime(config, drivers=registry) as rt:
            self.assertTrue(rt.manager.displays["display:pine"].has_joint_camera_map)

        legacy_map = {k: v for k, v in on_disk.items() if k != "display_id"}
        legacy_map["group_id"] = "pine"
        map_file.write_text(json.dumps(legacy_map))
        async with EngineRuntime(config, drivers=registry) as rt:
            reloaded = rt.manager.displays["display:pine"]
            self.assertFalse(reloaded.has_joint_camera_map)
            self.assertEqual(reloaded.arrangement, "stacked")
