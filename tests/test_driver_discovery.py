"""Discovery providers feed the same registration and persistence path as manual adds."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from govee_h6870.engine.inventory import read_inventory
from govee_h6870.engine import live_display
from govee_h6870.engine import DriverRegistry, EngineConfig, EngineRuntime
from govee_h6870.engine.builtin_drivers import _reply_lock
from govee_h6870.outputs import VirtualDriver
from govee_h6870.protocol.lan import GoveeDevice


class TestDriverDiscovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = EngineConfig(data_dir=self.folder, auto_discover=False)
        self.registry = DriverRegistry()
        self.lan = self.enterContext(patch("govee_h6870.engine.builtin_drivers.discover", return_value=[]))
        self.entry = {"device_id": "wall", "options": {"size": 4}}
        self.create = Mock(side_effect=lambda cfg: VirtualDriver(cfg.options["size"]))

    def runtime(self, scan):
        def validate(cfg):
            if not cfg.options.get("size"):
                raise ValueError("Missing size")

        self.registry.register("panel", self.create, discover=scan, validate=validate)
        return EngineRuntime(self.config, drivers=self.registry)

    async def test_selected_service_is_offline_and_repeated_results_keep_settings(self):
        scan = Mock(return_value=[self.entry, self.entry])
        async with self.runtime(scan) as engine:
            async with engine.events() as events:
                await anext(events)
                row, = await engine.discover(driver="panel", timeout=0.25)
                scan.assert_called_once_with(0.25)
                self.assertEqual((await asyncio.wait_for(anext(events), 2))["display"], live_display(row))
            self.assertNotIn("options", row)
            row["capabilities"]["pixel_count"] = 1
            await engine.devices["wall"].update_config({"name": "Custom"})
            self.entry["options"]["size"] = 9
            row, = await engine.discover(driver="panel")
            self.assertEqual((row["name"], row["capabilities"]["pixel_count"]), ("Custom", 4))
            self.create.assert_called_once()
        saved, = read_inventory(self.folder).devices
        self.assertEqual((saved["driver"], saved["options"]), ("panel", {"size": 4}))
        async with EngineRuntime(self.config, drivers=self.registry) as restored:
            self.assertEqual(list(restored.devices), ["wall"])
        self.lan.assert_not_called()

    async def test_virtual_only_host_can_enable_automatic_custom_discovery(self):
        self.registry = DriverRegistry(builtins=["virtual"])
        self.config.auto_discover = True
        self.config.devices = [{"driver": "virtual", "device_id": "desk", "pixel_count": 3}]
        with patch("govee_h6870.engine.builtin_drivers.GoveeLanClient") as client:
            async with self.runtime(lambda _: [self.entry]) as engine:
                self.assertEqual(list(engine.devices), ["desk", "wall"])
                display = await engine.assemble_display(name="Pair", member_ids=["wall", "desk"])
                self.assertEqual((await display.snapshot())["led_count"], 7)
                with self.assertRaisesRegex(ValueError, "Unknown device driver"):
                    await engine.add_device({"driver": "h6870", "ip": "192.0.2.1"})
            client.assert_not_called()
        self.lan.assert_not_called()

    async def test_lan_only_registry_rejects_virtual_before_validating_fields(self):
        self.config.auto_discover = True
        async with EngineRuntime(self.config, drivers=DriverRegistry(builtins=("h6870",))) as runtime:
            self.lan.assert_called_once_with(timeout=2.5)
            for entry in ({"device_id": "desk"}, {"device_id": "desk", "pixel_count": 5}):
                with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, "Unknown device driver.*virtual"):
                    runtime.manager.add_virtual_device(entry)
            self.assertFalse(runtime.devices)
        self.assertEqual(read_inventory(self.folder).devices, [])

    async def test_startup_isolates_provider_io_errors_and_copies_registry(self):
        self.config.auto_discover = True
        self.lan.side_effect = OSError("offline")

        def scan(timeout):
            yield self.entry
            raise OSError("lost controller")

        runtime = self.runtime(scan)
        late = Mock(return_value=[])
        self.registry.register("late", self.create, discover=late)
        with self.assertLogs("govee_h6870.engine.driver_registry", "WARNING") as logs:
            async with runtime:
                self.assertEqual(list(runtime.devices), ["wall"])
                with self.assertRaises(ValueError):
                    await runtime.discover(driver="late")
        self.assertEqual(len(logs.output), 2)
        late.assert_not_called()
        self.lan.assert_called_once_with(timeout=2.5)

    async def test_invalid_replies_and_id_collisions_cannot_replace_devices(self):
        replies = [None, {"driver": "h6870", "ip": "192.0.2.1"}, {"device_id": "bad-id"},
                   {"device_id": "missing_size"}, {**self.entry, "device_id": "desk"}, self.entry]
        async with self.runtime(lambda timeout: replies) as engine:
            desk = await engine.add_device({"driver": "virtual", "device_id": "desk", "pixel_count": 1})
            with self.assertLogs("govee_h6870.engine.device_manager", "WARNING"):
                rows = await engine.discover(driver="panel")
            self.assertEqual([row["driver"] for row in rows], ["virtual", "panel"])
            self.assertEqual((await desk.snapshot())["driver"], "virtual")
            self.create.assert_called_once()
        self.lan.assert_not_called()

    async def test_bad_requests_and_storage_failure(self):
        with self.assertRaises(TypeError):
            self.registry.register("broken", self.create, discover=42)
        scan = Mock(return_value=[self.entry])
        async with self.runtime(scan) as engine:
            for bad in (0, -1, True, float("nan"), float("inf"), "10"):
                with self.assertRaises(ValueError):
                    await engine.discover(timeout=bad)
            for name in ("virtual", "unknown"):
                with self.assertRaises(ValueError):
                    await engine.discover(driver=name)
            scan.assert_not_called()
            self.lan.assert_not_called()
            with (patch("govee_h6870.engine.inventory.InventoryStore.save", side_effect=OSError("full")),
                  self.assertRaisesRegex(OSError, "full")):
                await engine.discover(driver="panel")
            self.assertFalse(engine.devices)

    async def test_lan_then_custom_provider_and_address_change(self):
        order = []

        def scan_lan(timeout):
            self.assertTrue(_reply_lock.locked())
            order.append("lan")
            return [GoveeDevice(ip=f"192.0.2.{len(order)}", sku="H6870", device_id="AA:01")]

        def scan_panel(timeout):
            order.append("panel")
            return [self.entry]

        self.lan.side_effect = scan_lan
        with patch("govee_h6870.engine.builtin_drivers.GoveeLanClient") as client:
            client.return_value.get_status.return_value = {"onOff": 1, "brightness": 55}
            async with self.runtime(scan_panel) as engine:
                first, = await engine.discover(driver="h6870")
                self.assertEqual(first["ip"], "192.0.2.1")
                moved, panel = await engine.discover()
                self.assertEqual(order, ["lan", "lan", "panel"])
                self.assertEqual((moved["id"], moved["ip"]), (first["id"], "192.0.2.2"))
                self.assertEqual(panel["id"], "wall")
                self.assertEqual(client.return_value.get_status.call_count, 2)

    async def test_overlapping_scans_and_no_side_effects_on_repeat(self):
        barrier = threading.Barrier(2, timeout=3)

        def scan(timeout):
            barrier.wait()
            return [self.entry]

        async with self.runtime(scan) as engine:
            async def both():
                return await asyncio.gather(engine.discover(driver="panel"), engine.discover(driver="panel"))

            first, second = await both()
            self.assertEqual(first, second)
            with (patch.object(engine.manager, "broadcast") as publish,
                  patch.object(engine.manager, "_save_inventory") as write):
                await both()
                write.assert_not_called()
                publish.assert_not_called()
            self.create.assert_called_once()

    async def test_provider_shape_and_deterministic_generator_close(self):
        scan = Mock()
        async with self.runtime(scan) as engine:
            for invalid in (self.entry, "wall", b"wall", bytearray(b"wall"), None):
                scan.return_value = invalid
                with self.subTest(invalid=invalid), self.assertRaises(TypeError):
                    await engine.discover(driver="panel")

            closed = threading.Event()

            def lazy():
                try:
                    yield self.entry
                finally:
                    closed.set()

            scan.return_value = lazy()  # Keep a reference to exclude garbage collection.
            with (patch.object(engine.manager, "_save_inventory", side_effect=OSError("full")),
                  self.assertRaises(OSError)):
                await engine.discover(driver="panel")
            self.assertTrue(closed.is_set())

    async def test_lifecycle_and_missing_service_reject_before_dispatch(self):
        self.registry.register("fixed", self.create)
        scan = Mock(return_value=[])
        engine = self.runtime(scan)
        with self.assertRaises(RuntimeError):
            await engine.discover()
        async with engine:
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, engine.discover())
            with patch.object(engine, "_call", side_effect=AssertionError("worker scheduled")):
                with self.assertRaises(ValueError):
                    await engine.discover(driver="fixed")
                with self.assertRaises(ValueError):
                    await engine.discover(timeout=0)
            self.assertEqual(await engine.discover(), [])
            scan.assert_called_once()
            self.create.assert_not_called()

    async def test_scan_allows_inventory_reads_and_drains_before_close(self):
        entered, resume = threading.Event(), threading.Event()

        def scan(timeout):
            entered.set()
            if not resume.wait(4):
                raise TimeoutError("blocked scan")
            return [self.entry]

        async with self.runtime(scan) as engine:
            task = asyncio.create_task(engine.discover(driver="panel"))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                self.assertEqual(await asyncio.wait_for(engine.list_devices(), 1), [])
                task.cancel()
                stop = asyncio.create_task(engine.stop())
                await asyncio.sleep(0)
                self.assertFalse(stop.done())
                self.assertFalse(task.done())
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await stop
            self.assertTrue(engine.manager.devices["wall"]._closed)
        with self.assertRaises(RuntimeError):
            await engine.discover()
