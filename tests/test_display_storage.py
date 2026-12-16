"""Upgrade an older installation without reassigning outputs, maps or settings."""

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.devices import CalibrationLayout, DeviceCapabilities
from govee_h6870.engine import DriverRegistry, EngineConfig, EngineRuntime
from govee_h6870.engine import camera_map
from govee_h6870.engine.display_storage import DisplayFile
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
        self.backup = self.root / "displays.v1.json"
        self.old = self.root / "groups.json"
        self.raw = [{"id": "pine", "name": "Pine", "member_ids": ["lower", "upper"],
                     "arrangement": "side_by_side", "offsets": {"upper": [1.25, 0, 0]},
                     "state": {"brightness": 41, "front_yaw_deg": 20}}]
        self.old.write_text(json.dumps(self.raw))
        self.fixed = {"id": "a" * 32, "name": "Copy", "kind": "point",
                      "outputs": ["b" * 64], "points": [[0, 0, 0.5]]}
        self.original = json.dumps({"version": 1, "displays": [self.fixed]}, indent=4)
        self.path.write_text(self.original)

    async def test_assembly_import_leaves_a_device_map_with_the_former_prefix_alone(self):
        self.config.devices.append({"driver": "virtual", "device_id": "group_pine", "pixel_count": 3})
        path = self.root / "map_group_pine.json"
        path.write_text('{"device_id":"group_pine"}')
        async with EngineRuntime(self.config) as rt:
            self.assertIn("device:group_pine", rt.live_displays)
            self.assertIn("assembly:pine", rt.live_displays)
            self.assertEqual(path.read_text(), '{"device_id":"group_pine"}')
            self.assertFalse((self.root / "display_maps" / "map_pine.json").exists())

    async def test_import_space_members_and_placements_together(self):
        path = self.root / "spaces.json"
        row = {"id": "c" * 32, "name": "Yard", "display_ids": ["group:pine", self.fixed["id"]],
               "placements": {"group:pine": {"position": [1, 2, 3]}}}
        path.write_text(json.dumps({"version": 1, "spaces": [row]}))
        async with EngineRuntime(self.config) as rt:
            self.assertNotIn("groups", await rt.display_catalog())
            space, = (await rt.space_catalog())["spaces"]
            self.assertEqual(space["display_ids"], ["assembly:pine", self.fixed["id"]])
            self.assertEqual(list(space["placements"]["assembly:pine"]["position"]), [1, 2, 3])
            self.assertNotIn("group:pine", path.read_text())
            with patch("govee_h6870.engine.spaces.atomic_write_json", side_effect=AssertionError):
                await rt.space_catalog()
            row["display_ids"][1] = "assembly:pine"
            original = json.dumps({"version": 1, "spaces": [row]})
            path.write_text(original)
            with self.assertRaises(OSError):
                await rt.space_catalog()
            self.assertEqual(path.read_text(), original)

    async def test_migrate_both_formats_once_and_never_reimport_a_deleted_display(self):
        async with EngineRuntime(self.config) as rt:
            current = await rt.display_catalog()
            target = rt.display_target("assembly:pine")
            self.assertEqual((await target.snapshot())["brightness"], 41)
            self.assertEqual(current["displays"][0]["assembly"]["device_ids"], ["lower", "upper"])
            self.assertEqual(current["displays"][1]["missing"], [0])
            saved = json.loads(self.path.read_text())
            self.assertEqual(saved["version"], 2)
            self.assertEqual(saved["displays"], [self.fixed])
            self.assertEqual(saved["assemblies"][0]["offsets"], self.raw[0]["offsets"])
            self.assertEqual(saved["assemblies"][0]["state"]["front_yaw_deg"], 20)
            self.assertEqual(self.backup.read_text(), self.original)
            await rt.delete_display(target.display_id, revision=current["revision"])
        before = self.path.read_bytes()
        async with EngineRuntime(self.config) as rt:
            self.assertEqual([d["id"] for d in (await rt.display_catalog())["displays"]], [self.fixed["id"]])
            self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.old.read_text(), json.dumps(self.raw))
        self.assertEqual(self.backup.read_text(), self.original)

    async def test_failed_commit_can_retry_with_untouched_source_files(self):
        with patch("govee_h6870.engine.display_storage.atomic_write_json", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                async with EngineRuntime(self.config):
                    self.fail("Startup reported a partial migration")
        self.assertEqual(self.path.read_text(), self.original)
        self.assertEqual(self.backup.read_text(), self.original)
        self.assertEqual(self.old.read_text(), json.dumps(self.raw))
        async with EngineRuntime(self.config) as rt:
            self.assertEqual(rt.display_target("assembly:pine").id, "pine")
            self.assertEqual(len(json.loads(self.path.read_text())["assemblies"]), 1)

    async def test_fixed_edits_and_display_settings_share_one_writer(self):
        async with EngineRuntime(self.config) as rt:
            tree = rt.display_target("assembly:pine")
            catalog = await rt.display_catalog()
            output = catalog["devices"][0]["outputs"][0]
            _, updated = await asyncio.gather(
                tree.command({"brightness": 62}),
                rt.save_display({"name": "First", "kind": "point", "outputs": [output],
                                 "points": [[1, 0, 0.5]]}, revision=catalog["revision"]),
            )
            self.assertEqual(len(updated["displays"]), 3)
        async with EngineRuntime(self.config) as rt:
            self.assertEqual((await rt.display_target("assembly:pine").snapshot())["brightness"], 62)
            self.assertEqual([d["name"] for d in (await rt.display_catalog())["displays"]], ["Pine", "Copy", "First"])

    async def test_damaged_catalog_cannot_fall_back_to_legacy_or_be_overwritten(self):
        for version, rows in ((2, [{}]), (3, [])):
            content = json.dumps({"version": version, "displays": [], "assemblies": rows})
            self.path.write_text(content)
            async with EngineRuntime(self.config) as rt:
                self.assertEqual(set(rt.live_displays), {"device:" + key for key in rt.devices})
                self.assertEqual(len(rt.devices), 2)
                with self.assertRaises(OSError):
                    await rt.assemble_display(name="Replacement", member_ids=["upper"])
            self.assertEqual(self.path.read_text(), content)

    async def test_legacy_migration_normalizes_whitespace_names_duplicates_and_unicode_ids(self):
        self.old.write_text(json.dumps([
            {"id": "pine", "name": "   ", "member_ids": ["upper", "upper", ""]},
            {"id": "\u0130", "name": "   ", "member_ids": ["lower", "lower"]},
        ]))
        expected = [("assembly:pine", "pine", ["upper"]), ("assembly:i", "i", ["lower"])]
        async with EngineRuntime(self.config) as rt:
            catalog = await rt.display_catalog()
            self.assertEqual(
                [(g["id"], g["name"], g["assembly"]["device_ids"])
                 for g in catalog["displays"] if "assembly" in g],
                expected,
            )
        async with EngineRuntime(self.config) as rt:
            catalog = await rt.display_catalog()
            self.assertEqual(
                [(g["id"], g["name"], g["assembly"]["device_ids"])
                 for g in catalog["displays"] if "assembly" in g],
                expected,
            )

    def test_write_rejects_invalid_v2_assembly_without_touching_files(self):
        store = DisplayFile(self.root)
        valid = {"id": "pine", "name": "Pine", "device_ids": ["upper"],
                 "arrangement": "stacked", "offsets": {}, "state": {}}
        for bad in ({**valid, "name": "   "}, {**valid, "device_ids": ["upper", ""]}):
            with self.assertRaises(ValueError):
                store.write(assemblies=[bad])
            self.assertEqual(self.path.read_text(), self.original)
            self.assertFalse(self.backup.exists())

    def test_corrupt_legacy_groups_reports_groups_filename(self):
        self.old.write_text("{not json")
        with self.assertRaisesRegex(OSError, r"Cannot read groups\.json"):
            DisplayFile(self.root).read()

    def test_mismatched_v1_backup_blocks_upgrade(self):
        self.backup.write_bytes(b"different backup")
        with self.assertRaisesRegex(OSError, r"displays\.v1\.json"):
            DisplayFile(self.root).write(assemblies=[])
        self.assertEqual(self.path.read_text(), self.original)
        self.assertEqual(self.backup.read_bytes(), b"different backup")

    def test_v1_backup_preserves_non_utf8_bytes_verbatim(self):
        raw_v1 = self.original.encode("utf-16")
        self.path.write_bytes(raw_v1)
        DisplayFile(self.root).write(assemblies=[])
        self.assertEqual(self.backup.read_bytes(), raw_v1)

    async def test_failed_legacy_commit_rolls_back_staged_maps_and_allows_retry(self):
        old_map = self.root / "map_group_pine.json"
        old_replay = self.root / "scan_map_group_pine.json"
        map_text = json.dumps({"group_id": "pine", "member_ids": ["lower", "upper"]})
        old_map.write_text(map_text)
        old_replay.write_text("fixture replay")
        new_map = self.root / "display_maps" / "map_pine.json"
        new_replay = self.root / "display_maps" / "scan_map_pine.json"

        with patch("govee_h6870.engine.display_storage.atomic_write_json", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                async with EngineRuntime(self.config):
                    self.fail("Startup reported a partial migration")

        self.assertEqual(old_map.read_text(), map_text)
        self.assertEqual(old_replay.read_text(), "fixture replay")
        self.assertFalse(new_map.exists())
        self.assertFalse(new_replay.exists())

        async with EngineRuntime(self.config) as rt:
            self.assertEqual(rt.display_target("assembly:pine").id, "pine")
        self.assertFalse(old_map.exists())
        self.assertFalse(old_replay.exists())
        self.assertEqual(new_map.read_text(), map_text)
        self.assertEqual(new_replay.read_text(), "fixture replay")

    async def test_unmovable_legacy_map_logs_warning_without_aborting_startup(self):
        old_map = self.root / "map_group_pine.json"
        map_text = json.dumps({"group_id": "pine", "member_ids": ["lower", "upper"]})
        old_map.write_text(map_text)
        (self.root / "display_maps").write_text("blocking file")

        with self.assertLogs(camera_map._LOGGER, level="WARNING") as logs:
            async with EngineRuntime(self.config) as rt:
                self.assertEqual(rt.display_target("assembly:pine").id, "pine")
                self.assertEqual(len(rt.devices), 2)
        self.assertTrue(any("Cannot import camera map" in msg for msg in logs.output))
        self.assertEqual(old_map.read_text(), map_text)

    async def test_removed_single_device_map_and_replay_not_migrated_to_assembly(self):
        old_map = self.root / "map_group_pine.json"
        old_replay = self.root / "scan_map_group_pine.json"
        map_text = json.dumps({"device_id": "group_pine", "leds": []})
        replay_text = json.dumps({"member_ids": ["group_pine"], "frames": []})
        old_map.write_text(map_text)
        old_replay.write_text(replay_text)

        async with EngineRuntime(self.config) as rt:
            self.assertEqual(rt.display_target("assembly:pine").id, "pine")
        self.assertEqual(old_map.read_text(), map_text)
        self.assertEqual(old_replay.read_text(), replay_text)
        self.assertFalse((self.root / "display_maps" / "map_pine.json").exists())
        self.assertFalse((self.root / "display_maps" / "scan_map_pine.json").exists())

    async def test_mapper_save_result_validates_and_strips_group_id(self):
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
            display = rt.manager.displays["assembly:pine"]
            with self.assertRaises(ValueError):
                display.mapper_save_result({**payload, "group_id": "other"})
            self.assertFalse(display.map_file.exists())

            saved = display.mapper_save_result({**payload, "group_id": "pine"})
            self.assertNotIn("group_id", saved)
            self.assertEqual(saved["display_id"], "assembly:pine")
            on_disk = json.loads(display.map_file.read_text())
            self.assertNotIn("group_id", on_disk)
            self.assertEqual(on_disk["display_id"], "assembly:pine")
