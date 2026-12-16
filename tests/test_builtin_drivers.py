"""Lifecycle, identity and inventory locking for the built-in factories."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from govee_h6870.devices import DeviceCapabilities, DeviceDriver
from govee_h6870.engine import DeviceManager, EngineConfig, EngineRuntime, H6870Device
from govee_h6870.engine.registration import DriverConfig
from govee_h6870.outputs import VirtualDriver
from govee_h6870.protocol import SceneCatalog
from govee_h6870.protocol.lan import GoveeDevice


class TestBuiltins(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manager = DeviceManager({"auto_discover": False}, self.folder)
        self.addCleanup(self.manager.close_all)
        self.lan = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        self.client = self.lan.return_value
        self.client.get_status.return_value = {"onOff": 0}

    def test_builtin_validation_precedes_io_and_address_matching(self):
        demo = self.manager.add_virtual_device({"device_id": "demo", "pixel_count": 6})
        before = (self.folder / "devices.json").read_bytes()
        for cfg in (DriverConfig("h6870", "one", "One", "H6870", hardware_id="mac"),
                    DriverConfig("h6870", "one", "One", "H6870", ip="bad"),
                    DriverConfig("virtual", "two", "Two", "RGB"),
                    DriverConfig("virtual", "two", "Two", "RGB", options={"pixel_count": 0})):
            with self.assertRaises(ValueError):
                self.manager._drivers._create(cfg)
            with self.assertRaises(ValueError):
                self.manager._register_device(cfg, persist=True)
        with self.assertRaises(ValueError):
            self.manager._add_device("bad")
        self.lan.assert_not_called()
        self.assertIsNone(demo.hardware_id)
        self.assertEqual((self.folder / "devices.json").read_bytes(), before)

    def test_discovery_ignores_invalid_replies_and_conflicting_identity(self):
        original = self.manager._add_device("192.0.2.7", hardware_id="AA:01")
        replies = [GoveeDevice(ip=ip, sku="H6870", device_id=hw) for ip, hw in
                   (("bad", "XX"), ("192.0.2.7", "BB:02"), ("192.0.2.8", ""))]
        with (patch("govee_h6870.engine.builtin_drivers.discover", return_value=replies),
              self.assertLogs("govee_h6870.engine.device_manager", level="WARNING")):
            self.manager.run_discovery()
        self.assertEqual(original.hardware_id, "AA:01")
        other = self.manager.ordered_devices()[1]
        self.assertIsNone(other.hardware_id)
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            self.manager._add_device(other.ip, hardware_id=original.hardware_id)
        self.assertEqual(self.lan.call_count, 2)
        rows = json.loads((self.folder / "devices.json").read_text())
        self.assertEqual([(row["ip"], row["hardware_id"]) for row in rows],
                         [("192.0.2.7", "AA:01"), ("192.0.2.8", None)])

    def test_discovery_adopts_identity_only_after_persistence_and_preserves_the_handle(self):
        original = self.manager.add_device({"ip": "192.0.2.7", "device_id": "mine", "reverse": True})
        reply = {"sku": "H6870", "device_id": "AA:01", "ip": original.ip}
        with (patch.object(self.manager, "_save_inventory", side_effect=OSError("full")),
              self.assertRaisesRegex(OSError, "full")):
            self.manager._accept_discovery("h6870", reply)
        self.assertIsNone(original.hardware_id)
        self.manager._accept_discovery("h6870", reply)
        self.manager._accept_discovery("h6870", {**reply, "ip": "192.0.2.8"})
        self.assertIs(self.manager.devices["mine"], original)
        self.assertEqual((original.hardware_id, original.ip, original.reverse), ("AA:01", "192.0.2.8", True))
        saved, = json.loads((self.folder / "devices.json").read_text())
        self.assertNotIn("driver", saved)
        self.assertEqual((saved["device_id"], saved["ip"], saved["hardware_id"]), ("mine", "192.0.2.8", "AA:01"))
        self.lan.assert_called_once()

    def test_discovering_hardware_identity_revalidates_saved_output_bindings(self):
        from govee_h6870.engine.displays import DisplayStore

        device = self.manager._add_device("192.0.2.7")
        store = DisplayStore(self.manager)
        catalog = store.catalog()
        row, = catalog["devices"]
        fields = {key: row[key] for key in ("name", "outputs", "kind", "points")}
        key = store.edit(catalog["revision"], None, fields)["display_id"]
        target = self.manager.displays[key]
        self.assertTrue(target.live)
        self.manager._accept_discovery("h6870", {"ip": device.ip, "sku": "H6870", "device_id": "AA:01"})
        self.assertFalse(target.live)
        with self.assertRaises(ValueError):
            target.apply_command({"on": True})
        original, = store.catalog()["displays"]
        self.assertEqual(original["outputs"], row["outputs"])
        self.assertEqual(len(original["missing"]), len(row["outputs"]))
        self.client.set_power.assert_not_called()

    def test_failed_dhcp_save_preserves_address_in_memory_on_disk_and_on_driver(self):
        old_ip, new_ip = "192.0.2.7", "192.0.2.8"
        original = self.manager._add_device(old_ip, hardware_id="AA:01")
        before = (self.folder / "devices.json").read_bytes()
        reply = {"sku": "H6870", "device_id": "AA:01", "ip": new_ip}
        with (patch.object(self.manager, "_save_inventory", side_effect=OSError("full")),
              patch.object(original._output, "update_address") as update,
              patch.object(original, "poll_status_once") as poll):
            with self.assertRaisesRegex(OSError, "full"):
                self.manager._accept_discovery("h6870", reply)
            update.assert_not_called()
            poll.assert_not_called()
        self.assertEqual(original.ip, old_ip)
        self.assertEqual((self.folder / "devices.json").read_bytes(), before)
        self.manager._accept_discovery("h6870", reply)
        self.assertEqual((original.ip, self.client.ip), (new_ip, new_ip))
        self.lan.assert_called_once()

    def test_preflight_checks_every_row_before_creation(self):
        self.manager.options["devices"] = [{"ip": "192.0.2.1"}, {"ip": "192.0.2.2"}]
        with (patch.object(self.manager._drivers, "_validate", side_effect=[None, ValueError("bad second")]),
              self.assertRaisesRegex(ValueError, "bad second")):
            self.manager.initialize_devices()
        self.lan.assert_not_called()

    def test_direct_and_runtime_startup_close_previous_drivers_on_failure(self):
        for embedded in (False, True):
            first = Mock()
            first.get_status.return_value = {"onOff": 1}
            self.lan.side_effect = [first, OSError("factory failed")]
            rows = [{"ip": "192.0.2.1"}, {"ip": "192.0.2.2"}]
            with self.subTest(embedded=embedded), self.assertRaisesRegex(OSError, "factory failed"):
                if embedded:
                    config = EngineConfig(data_dir=self.folder, auto_discover=False, devices=rows)
                    asyncio.run(EngineRuntime(config).start())
                else:
                    self.manager.options["devices"] = rows
                    self.manager.initialize_devices()
            first.close.assert_called_once()
            self.assertFalse((self.folder / "devices.json").exists())

    def test_cleanup_does_not_mask_construction_or_storage_errors(self):
        self.client.close.side_effect = OSError("close failed")
        for fail in (patch("govee_h6870.engine.device_manager.ManagedDevice", side_effect=ValueError("primary")),
                     patch.object(self.manager, "_save_inventory", side_effect=ValueError("primary"))):
            with (fail, self.assertLogs("govee_h6870.engine.driver_registry", level="WARNING"),
                  self.assertRaisesRegex(ValueError, "primary") as caught):
                self.manager._add_device("192.0.2.7")
            self.assertIn("close failed", caught.exception.__notes__[0])
            self.assertFalse(self.manager.devices)
        self.assertEqual(self.client.close.call_count, 2)

    def test_initial_probe_does_not_block_inventory_edits(self):
        demo = self.manager.add_virtual_device({"device_id": "demo", "pixel_count": 6})
        entered, release = threading.Event(), threading.Event()

        def slow(**kwargs):
            entered.set()
            self.assertTrue(release.wait(4))
            return {"onOff": 1}

        self.client.get_status.side_effect = slow
        with ThreadPoolExecutor(2) as pool:
            opening = pool.submit(self.manager._add_device, "192.0.2.1")
            try:
                self.assertTrue(entered.wait(2))
                change = pool.submit(self.manager.update_device, demo.id, {"name": "Changed"})
                self.assertEqual(change.result(timeout=2)["name"], "Changed")
                self.assertEqual(self.manager.ordered_devices(), [demo])
            finally:
                release.set()
            self.assertEqual(self.manager.ordered_devices()[:1], [demo])
            new = opening.result(timeout=2)
        self.assertEqual(self.manager.ordered_devices(), [demo, new])

    def test_direct_construction_keeps_legacy_types_and_requires_explicit_driver_for_config(self):
        args = ("strip", "192.0.2.7", "Strip", SceneCatalog(), self.folder, Mock())
        config = DriverConfig("panel", "strip", "Strip", "RGB")
        with self.assertRaisesRegex(ValueError, "explicit driver"):
            H6870Device(*args, driver_config=config)
        self.lan.assert_not_called()
        custom = Mock(spec=DeviceDriver, pixel_count=5, capabilities=DeviceCapabilities(5))
        for driver, cfg, expected in ((None, None, "h6870"), (custom, None, "custom"),
                                      (VirtualDriver(5), None, "virtual"), (VirtualDriver(5), config, "panel")):
            dev = H6870Device(*args, driver=driver, driver_config=cfg)
            self.addCleanup(dev.close)
            self.assertEqual(dev.driver_type, expected)
