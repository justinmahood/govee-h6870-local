"""A paired host upgrades to individual lights without touching unrelated fixtures."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig
from govee_h6870.server import hue_upgrade


class TestAreaUpgrade(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = EngineConfig(data_dir=self.root)
        self.tree = {"device_id": "tree", "ip": "192.0.2.1", "reverse": True}
        self.hue = {"device_id": "hue_123", "driver": "hue_area", "name": "Music area"}
        self.other = {"device_id": "another", "driver": "virtual", "pixel_count": 3}
        self.original = {
            "devices.json": [self.tree, self.hue, self.other],
            "displays.json": {"version": 2, "displays": [{"id": "fixed"}], "assemblies": [
                {"id": "tree_display", "device_ids": ["tree"]},
                {"id": "hue_only", "device_ids": ["hue_123"]},
                {"id": "mixed", "device_ids": ["tree", "hue_123"], "offsets": {"hue_123": [1, 0, 0]}},
            ]},
            "spaces.json": {"version": 1, "spaces": [
                {"name": "Test", "display_ids": ["xmas", "device:hue_123"]},
                {"name": "Patio", "display_ids": ["xmas", "assembly:tree_display"]},
                {"name": "Show", "display_ids": ["xmas", "device:another", "assembly:hue_only"],
                 "placements": {"xmas": {"size": 2}, "assembly:hue_only": {"size": 1}}},
            ]},
        }
        for filename, value in self.original.items():
            (self.root / filename).write_text(json.dumps(value))
        (self.root / "tree_map.json").write_text("untouched")

    def read(self, filename):
        return json.loads((self.root / filename).read_text())

    def test_archive_before_retiring_area_and_its_dependencies(self):
        self.config.devices = [self.hue, self.tree]
        hue_upgrade.retire_area_devices(self.config)
        self.assertEqual(self.read("hue-area-backup.json"), self.original)
        self.assertEqual(self.read("devices.json"), [self.tree, self.other])
        self.assertEqual(self.config.devices, [self.tree])
        self.assertEqual(self.read("displays.json")["assemblies"], [self.original["displays.json"]["assemblies"][0],
                         {"id": "mixed", "device_ids": ["tree"], "offsets": {}}])
        self.assertEqual(self.read("spaces.json")["spaces"], [self.original["spaces.json"]["spaces"][1],
                         {"name": "Show", "display_ids": ["xmas", "device:another"],
                          "placements": {"xmas": {"size": 2}}}])
        self.assertEqual((self.root / "tree_map.json").read_text(), "untouched")
        self.assertEqual(self.read("displays.json")["displays"], [{"id": "fixed"}])
        with patch.object(hue_upgrade, "atomic_write_json", side_effect=AssertionError):
            hue_upgrade.retire_area_devices(self.config)

    def test_failed_archive_leaves_original_inventory(self):
        with patch.object(hue_upgrade, "atomic_write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                hue_upgrade.retire_area_devices(self.config)
        for name, value in self.original.items():
            self.assertEqual(self.read(name), value)

    def test_interrupted_upgrade_can_resume(self):
        write = hue_upgrade.atomic_write_json

        def fail_displays(path, *args, **kwargs):
            if path.name == "displays.json":
                raise OSError("interrupted")
            return write(path, *args, **kwargs)

        with patch.object(hue_upgrade, "atomic_write_json", side_effect=fail_displays):
            with self.assertRaises(OSError):
                hue_upgrade.retire_area_devices(self.config)
        self.assertEqual(self.read("devices.json"), self.original["devices.json"])
        hue_upgrade.retire_area_devices(self.config)
        self.assertEqual(self.read("devices.json"), [self.tree, self.other])
        self.assertEqual(self.read("hue-area-backup.json"), self.original)

    def test_null_offsets_and_placements_do_not_abort_upgrade(self):
        catalog = self.original["displays.json"]
        catalog["assemblies"][-1]["offsets"] = None
        spaces = {"version": 1, "spaces": [
            dict(s, placements=None) if s["name"] == "Show" else s for s in self.original["spaces.json"]["spaces"]
        ]}
        (self.root / "displays.json").write_text(json.dumps(catalog))
        (self.root / "spaces.json").write_text(json.dumps(spaces))
        hue_upgrade.retire_area_devices(self.config)
        self.assertEqual(self.read("displays.json")["assemblies"][1]["offsets"], {})
        self.assertEqual(self.read("spaces.json")["spaces"][1]["placements"], {})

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
                    hue_upgrade.retire_area_devices(self.config)
                for name, value in self.original.items():
                    self.assertEqual(self.read(name), bad if name == "displays.json" else value)
                self.assertFalse((self.root / "hue-area-backup.json").exists())

        (self.root / "displays.json").write_text("{not json")
        with self.assertRaises(ValueError):
            hue_upgrade.retire_area_devices(self.config)
        self.assertEqual((self.root / "displays.json").read_text(), "{not json")
        for name, value in self.original.items():
            if name != "displays.json":
                self.assertEqual(self.read(name), value)
        self.assertFalse((self.root / "hue-area-backup.json").exists())
