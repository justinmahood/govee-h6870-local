"""A paired host upgrades to individual lights without touching unrelated fixtures."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.engine import DeviceManager, EngineConfig
from govee_h6870.engine.inventory import read_inventory
from govee_h6870.server import hue_upgrade


class TestAreaUpgrade(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = EngineConfig(data_dir=self.root, auto_discover=False)
        self.tree = {"device_id": "tree", "ip": "192.0.2.1", "reverse": True}
        self.hue = {"device_id": "hue_123", "driver": "hue_area", "name": "Music area"}
        self.other = {"device_id": "another", "driver": "virtual", "pixel_count": 3}
        self.original = {
            "devices.json": [self.tree, self.hue, self.other],
            "displays.json": {"version": 2, "displays": [], "assemblies": [
                {"id": "tree_display", "device_ids": ["tree"]},
                {"id": "hue_only", "device_ids": ["hue_123"]},
                {"id": "mixed", "device_ids": ["tree", "hue_123"], "offsets": {"hue_123": [1, 0, 0]}},
            ]},
            "spaces.json": {"version": 1, "spaces": [
                {"name": "Test", "display_ids": ["xmas", "device:hue_123"]},
                {"name": "Patio", "display_ids": ["xmas", "display:tree_display"]},
                {"name": "Show", "display_ids": ["xmas", "device:another", "display:hue_only"],
                 "placements": {"xmas": {"size": 2}, "display:hue_only": {"size": 1}}},
            ]},
        }
        self.fixed = {"id": "a" * 32, "name": "Saved", "kind": "point",
                      "points": [[0, 0, 0]], "outputs": ["b" * 64]}
        self.original["displays.json"]["displays"] = [self.fixed]
        for row in self.original["displays.json"]["assemblies"]:
            row.update(name=row["id"], arrangement="stacked", state={})
            row.setdefault("offsets", {})
        for i, row in enumerate(self.original["spaces.json"]["spaces"]):
            row["id"] = str(i) * 32
            if "placements" in row:
                row["placements"] = {k: {"position": [0, 1, 2]} for k in row["placements"]}
        for filename, value in self.original.items():
            (self.root / filename).write_text(json.dumps(value))
        (self.root / "tree_map.json").write_text("untouched")

    def read(self, filename):
        return json.loads((self.root / filename).read_text())

    def start(self):
        importer = hue_upgrade.paired_importer(self.config)
        manager = DeviceManager(self.config.to_dict(), self.root)
        manager.import_inventory = importer
        with patch("govee_h6870.engine.builtin_drivers.GoveeLanClient") as client:
            client.return_value.get_status.return_value = {"onOff": 1}
            manager.initialize_devices()
            manager.close_all()
        return read_inventory(self.root)

    def test_retire_area_and_dependencies_only_during_first_import(self):
        self.config.devices = [self.hue, self.tree]
        saved = self.start()
        self.assertEqual([d["device_id"] for d in saved.devices], ["tree", "another"])
        self.assertEqual(self.config.devices, [self.tree])
        tree, mixed, fixed = saved.displays
        self.assertEqual(tree, self.original["displays.json"]["assemblies"][0])
        self.assertEqual(mixed["device_ids"], ["tree"])
        self.assertEqual(mixed["offsets"], {})
        self.assertEqual(fixed, {**self.fixed, "state": {}})
        patio, show = saved.spaces
        self.assertEqual(patio["name"], "Patio")
        self.assertEqual(show["display_ids"], ["xmas", "device:another"])
        self.assertEqual(list(show["placements"]), ["xmas"])
        self.assertEqual((self.root / "tree_map.json").read_text(), "untouched")
        for name, value in self.original.items():
            self.assertEqual(self.read(name), value)
        self.config.devices = [self.hue]
        with patch.object(hue_upgrade, "read_json_inventory", side_effect=AssertionError("Second import")):
            self.assertEqual(self.start(), saved)
        self.assertEqual(self.config.devices, [])

    def test_interrupted_upgrade_can_resume(self):
        with patch("govee_h6870.engine.inventory.os.link", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.start()
        self.assertFalse((self.root / "inventory.sqlite3").exists())
        for name, value in self.original.items():
            self.assertEqual(self.read(name), value)
        self.assertEqual([d["device_id"] for d in self.start().devices], ["tree", "another"])

    def test_null_offsets_and_placements_do_not_abort_upgrade(self):
        catalog = self.original["displays.json"]
        catalog["assemblies"][-1]["offsets"] = None
        spaces = {"version": 1, "spaces": [
            dict(s, placements=None) if s["name"] == "Show" else s for s in self.original["spaces.json"]["spaces"]
        ]}
        (self.root / "displays.json").write_text(json.dumps(catalog))
        (self.root / "spaces.json").write_text(json.dumps(spaces))
        saved = self.start()
        self.assertEqual(saved.displays[1]["offsets"], {})
        self.assertEqual(saved.spaces[1]["placements"], {})

    def test_rejects_malformed_v2_or_unknown_displays_version_without_fallback(self):
        for bad in (
            {"version": 1, "displays": []},
            {"version": 2, "assemblies": []},
            {"version": 2, "displays": []},
            {"version": 2, "displays": [], "assemblies": {}},
            {"version": 2, "displays": [], "assemblies": [{}]},
            {"version": 3, "displays": [], "assemblies": []},
        ):
            with self.subTest(bad=bad):
                (self.root / "displays.json").write_text(json.dumps(bad))
                with self.assertRaisesRegex(ValueError, r"Cannot upgrade this version of displays\.json"):
                    self.start()
                for name, value in self.original.items():
                    self.assertEqual(self.read(name), bad if name == "displays.json" else value)
                self.assertFalse((self.root / "inventory.sqlite3").exists())

        (self.root / "displays.json").write_text("{not json")
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual((self.root / "displays.json").read_text(), "{not json")
        for name, value in self.original.items():
            if name != "displays.json":
                self.assertEqual(self.read(name), value)
        self.assertFalse((self.root / "inventory.sqlite3").exists())

    def test_rejects_malformed_hue_area_seed_and_boolean_spaces_version(self):
        for bad in (
            {"driver": "hue_area"},
            {"driver": "hue_area", "device_id": ""},
            {"driver": "hue_area", "device_id": 123},
            {"driver": "hue_area", "device_id": None},
        ):
            with self.subTest(bad=bad):
                self.config.devices = [bad, self.tree]
                with self.assertRaisesRegex(ValueError, "Missing retired Hue device ID"):
                    hue_upgrade.paired_importer(self.config)
                self.assertEqual(self.config.devices, [bad, self.tree])
                self.assertFalse((self.root / "inventory.sqlite3").exists())

        self.config.devices = []
        bad_spaces = {"version": True, "spaces": []}
        (self.root / "spaces.json").write_text(json.dumps(bad_spaces))
        with self.assertRaisesRegex(ValueError, r"Cannot upgrade this version of spaces\.json"):
            self.start()
        self.assertEqual(self.read("spaces.json"), bad_spaces)
        self.assertFalse((self.root / "inventory.sqlite3").exists())
