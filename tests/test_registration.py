"""Registration validation runs before controller construction."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.engine import DeviceManager, registration
from govee_h6870.engine.device_manager import slugify_id, validate_device_entry
from govee_h6870.engine.registration import DriverConfig, physical_config, plan_inventory, virtual_config


class TestRegistration(unittest.TestCase):
    def test_import_needs_no_extras_or_sockets(self):
        script = """
import socket
from unittest.mock import patch
with patch.object(socket, "socket", side_effect=AssertionError("Unexpected socket")):
    from govee_h6870.engine.registration import validate_device_entry
    assert validate_device_entry({"ip": "192.0.2.1"}) == ("h6870", "192.0.2.1")
"""
        subprocess.run([sys.executable, "-B", "-S", "-c", script], check=True,
                       cwd=Path(__file__).resolve().parents[1])

    def test_direct_validation_and_aliases(self):
        self.assertIs(validate_device_entry, registration.validate_device_entry)
        self.assertIs(slugify_id, registration.slugify_id)
        for bad in (None, [], "device"):
            with self.assertRaisesRegex(ValueError, "device object"):
                virtual_config(bad)
        for bad_id in ("a\x00b", "abc\n", "\tname"):
            with self.assertRaisesRegex(ValueError, "device_id"):
                validate_device_entry({"ip": "192.0.2.1", "device_id": bad_id})
        opts = {"values": [1]}
        cfg = DriverConfig("demo", "id", "Name", "RGB", options=opts)
        opts["values"].clear()
        self.assertEqual(cfg.options, {"values": [1]})

    def test_physical_suffix_and_name(self):
        for raw, expected in ((None, "2021"), ("AA:BB:CC", "bbcc"), ("a/b", "a_b"),
                              ("tree-1", "ee_1"), ("a    b", "b")):
            cfg = physical_config("192.0.2.1", raw, None, "H6870", set(), reverse=False,
                                  turns=11, top_down=False, hardware_id=None)
            self.assertEqual(cfg.name, f"Govee H6870 ({expected.upper()})")

    def test_collision_ids_persist_and_null_seeds_preserve_identity(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        lan = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        lan.return_value.get_status.return_value = {"onOff": 0}
        manager = DeviceManager({"auto_discover": False}, folder)
        self.addCleanup(manager.close_all)
        for i, raw in enumerate(("tree_1", "tree-1", "a_b", "a/b", "a b"), 1):
            device = manager._add_device(f"192.0.2.{i}", raw, name="  " + "X" * 85, hardware_id=f"hw{i}")
            self.assertEqual(device.id, slugify_id(device.id))
        ids = list(manager.devices)
        self.assertEqual(len(ids), 5)
        manager.create_group(name="All", member_ids=ids)
        manager.close_all()
        seed = {"ip": "192.0.2.1", "hardware_id": None, "name": None, "device_id": None}
        restarted = DeviceManager({"auto_discover": False, "devices": [seed]}, folder)
        self.addCleanup(restarted.close_all)
        restarted.initialize_devices()
        self.assertEqual(list(restarted.devices), ids)
        self.assertEqual(restarted.ordered_groups()[0].member_ids, ids)
        first = restarted.devices[ids[0]]
        self.assertEqual((first.hardware_id, first.name), ("hw1", "X" * 80))

    def test_duplicate_addresses_and_hardware_fail_preflight(self):
        row = {"ip": "192.0.2.1", "hardware_id": "hw"}
        for second, message in (({"ip": " 192.0.2.1 "}, "physical IP"),
                                ({"ip": "192.0.2.2", "hardware_id": "hw"}, "hardware ID")):
            for seeds, saved in (((row, second), ()), ((), (row, second))):
                with self.subTest(seeds=seeds, saved=saved), self.assertRaisesRegex(ValueError, message):
                    plan_inventory(iter(seeds), saved, ())
        with self.assertRaisesRegex(ValueError, "device object"):
            plan_inventory((), (row, None), ())
