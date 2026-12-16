"""Registration validation runs before controller construction."""

from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from govee_h6870.engine import DeviceManager, h6870_identity, registration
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

    def test_lan_registration_rejects_other_valid_driver_rows(self):
        for row in ({"driver": "virtual", "device_id": "desk", "pixel_count": 5},
                    {"driver": "panel", "device_id": "wall"}):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "Expected an H6870"):
                registration.lan_registration(row, set(), drivers={"panel"})

    def test_lan_discovery_filters_skus_against_inventory(self):
        row = {"ip": "192.0.2.1", "device_id": "AA:01"}
        existing = {"desk": SimpleNamespace(driver_type="virtual")}
        for sku, devices in ((None, {}), (6870, existing), ("H1234", existing)):
            with self.subTest(sku=sku):
                self.assertIsNone(registration.discovery_registration(
                    "h6870", {**row, "sku": sku}, devices, drivers=(),
                ))
        # Preserve the legacy first-device fallback for an unfamiliar SKU.
        for sku, devices in (("H1234", {}), ("h6870", existing), ("H6871", existing)):
            with self.subTest(sku=sku):
                cfg = registration.discovery_registration("h6870", {**row, "sku": sku}, devices, drivers=())
                self.assertEqual((cfg.sku, cfg.ip, cfg.hardware_id), (sku, row["ip"], row["device_id"]))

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
        manager.register_display(name="All", member_ids=ids)
        manager.close_all()
        seed = {"ip": "192.0.2.1", "hardware_id": None, "name": None, "device_id": None}
        restarted = DeviceManager({"auto_discover": False, "devices": [seed]}, folder)
        self.addCleanup(restarted.close_all)
        restarted.initialize_devices()
        self.assertEqual(list(restarted.devices), ids)
        self.assertEqual(restarted.ordered_displays()[0].member_ids, ids)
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


class TestLanIdentity(unittest.TestCase):
    def test_address_normalization_and_invalid_fields(self):
        row = {"ip": " 192.0.2.1 "}
        self.assertEqual(h6870_identity.validate_address(row), "192.0.2.1")
        for ip in (None, "", "bad", "::1", "0.0.0.0", "224.0.0.1", "240.0.0.1"):
            with self.subTest(ip=ip), self.assertRaises(ValueError):
                h6870_identity.validate_address({"ip": ip})
        # An old assembly prefix no longer reserves part of the device namespace.
        self.assertEqual(h6870_identity.validate_address({**row, "device_id": "Group-Tree"}), "192.0.2.1")
        self.assertEqual(h6870_identity.resolve_identity("192.0.2.1", "Group-Tree", set())[0], "group_tree")
        for fields in ({"device_id": "Tree\n"}, {"device_id": "___"}, {"sku": None}, {"hardware_id": " "}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                h6870_identity.validate_address({**row, **fields})
        with self.assertRaisesRegex(ValueError, "Duplicate physical IP"):
            h6870_identity.validate_identities([row, {"driver": "h6870", "ip": "192.0.2.1"}])

    def test_collision_suffixes_are_stable(self):
        used = {"aa_bb_cc", "aa_bb_cc_bbcc", "aa_bb_cc_bbcc_2"}
        self.assertEqual(h6870_identity.resolve_identity("192.0.2.1", "AA:BB:CC", used),
                         ("aa_bb_cc_bbcc_3", "bbcc"))
        self.assertEqual(h6870_identity.resolve_identity("192.0.2.1", None, {"h6870_2021"}),
                         ("h6870_2021_2021", "2021"))

    def test_match_uses_only_lan_identity_and_never_reassigns_an_occupied_address(self):
        tree = SimpleNamespace(driver_type="h6870", id="tree", hardware_id="A", ip="192.0.2.1")
        other = SimpleNamespace(driver_type="h6870", id="other", hardware_id=None, ip="192.0.2.2")
        panel = SimpleNamespace(driver_type="panel", id="panel", hardware_id="A", ip="192.0.2.3")
        cfg = DriverConfig("h6870", "new", "New", "H6870", ip=panel.ip, hardware_id="A")
        match = h6870_identity.match_lan_device
        self.assertIsNone(match(cfg, [panel], require_new=False))
        self.assertIs(match(cfg, [panel, tree], require_new=False), tree)
        with self.assertRaisesRegex(ValueError, "already registered as tree"):
            match(cfg, [tree], require_new=True)
        at_other = DriverConfig("h6870", "new", "New", "H6870", ip=other.ip, hardware_id="A")
        self.assertIs(match(at_other, [other], require_new=False), other)
        self.assertIsNone(other.hardware_id)
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            match(at_other, [tree, other], require_new=False)
