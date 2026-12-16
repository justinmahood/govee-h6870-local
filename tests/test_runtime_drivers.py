"""Embedded applications supply drivers through the public engine API."""

import asyncio
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from wavefront.engine.inventory import read_inventory
from wavefront.devices import DeviceCapabilities, DeviceDriver
from wavefront.engine.registration import validate_device_entry
from wavefront.engine import live_display
from wavefront.engine import DriverConfig, DriverRegistry, EngineConfig, EngineRuntime
from wavefront.outputs import VirtualDriver


class TestRuntimeDrivers(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.folder / "devices.json"
        self.config = EngineConfig(data_dir=self.folder, auto_discover=False)
        self.registry = DriverRegistry()
        self.entry = {"driver": "panel", "device_id": "wall", "options": {"sizes": [7, 5]}}
        self.outputs = []

        def validate(config: DriverConfig):
            if not config.options.get("sizes"):
                raise ValueError("Expected sizes")

        def create(config: DriverConfig):
            driver = VirtualDriver(sum(config.options.pop("sizes")))
            self.outputs.append(driver)
            return driver

        self.registry.register("panel", create, validate=validate)

    async def test_start_and_restart_preserve_nested_options_outside_public_state(self):
        self.config.devices = [self.entry]
        runtime = EngineRuntime(self.config, drivers=self.registry)
        self.entry["options"]["sizes"][0] = 50
        with patch("socket.socket", side_effect=AssertionError("Unexpected network I/O")):
            async with runtime:
                wall = runtime.devices["wall"]
                self.assertFalse(wall.is_virtual)
                with self.assertRaises(ValueError):
                    await wall.virtual_frame()
                state = await wall.command({"rgb": [20, 40, 60], "brightness": 50})
                self.assertEqual(state["driver"], "panel")
                self.assertNotIn("options", state)
                self.assertEqual(self.outputs[0].last_frame, ((10, 20, 30),) * 12)
            with self.assertRaises(OSError):
                self.outputs[0].set_power(True)
            saved, = read_inventory(self.folder).devices
            self.assertEqual((saved["driver"], saved["options"]), ("panel", {"sizes": [7, 5]}))
            self.assertNotIn("ip", saved)
            self.config.devices = []
            async with EngineRuntime(self.config, drivers=self.registry) as restored:
                state = await restored.devices["wall"].snapshot()
                self.assertEqual(state["capabilities"]["pixel_count"], 12)
                self.assertFalse(state["on"])
            self.assertIsNot(self.outputs[0], self.outputs[1])

    async def test_dynamic_registration_and_mixed_display(self):
        engine = EngineRuntime(self.config, drivers=self.registry)
        with self.assertRaises(RuntimeError):
            await engine.add_device(self.entry)
        async with engine, asyncio.timeout(4):
            desk = await engine.add_device({"driver": "virtual", "device_id": "desk", "pixel_count": 3})
            async with engine.events() as events:
                await anext(events)
                wall = await engine.add_device(self.entry)
                self.entry["options"]["sizes"].clear()
                self.assertEqual(await anext(events), {"type": "live_display_update", "display": live_display(await wall.snapshot())})
            with self.assertRaisesRegex(ValueError, "Duplicate device ID"):
                await engine.add_device({**self.entry, "device_id": desk.id})
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, engine.add_device({}))
            room = await engine.assemble_display(name="Pair", member_ids=[desk.id, wall.id])
            state = await room.command({"rgb": [10, 20, 30], "brightness": 100})
            self.assertEqual(state["capabilities"]["pixel_count"], 15)
            self.assertEqual(self.outputs[0].last_frame, ((10, 20, 30),) * 12)
            self.assertEqual(await desk.virtual_frame(), ((10, 20, 30),) * 3)
            await engine.add_device({"driver": "virtual", "device_id": "lamp", "pixel_count": 1})
            self.assertEqual(read_inventory(self.folder).devices[1]["options"], {"sizes": [7, 5]})
        with self.assertRaises(RuntimeError):
            await engine.add_device(self.entry)

    async def test_validation_fails_before_any_factory_or_storage_write(self):
        invalid = [
            {"driver": "pkg.Class"}, {"name": ""}, {"device_id": "../wall"}, {"device_id": "wall_"},
            {"ip": "192.0.2.1"}, {"pixel_count": 2}, {"options": []}, {"options": {"sizes": []}},
            {"options": {"sizes": [float("nan")]}}, {"options": {"sizes": (3, 2)}},
            {"options": {"sizes": [1], 2: "value"}},
        ]
        with patch("wavefront.engine.builtin_drivers.GoveeLanClient") as client:
            for fields in invalid:
                self.config.devices = [
                    {"ip": "192.0.2.1"}, {**self.entry, "device_id": "valid"}, {**self.entry, **fields},
                ]
                with self.subTest(fields=fields), self.assertRaises(ValueError):
                    await EngineRuntime(self.config, drivers=self.registry).start()
            client.assert_not_called()
        self.assertFalse(self.outputs)
        self.assertFalse((self.folder / "inventory.sqlite3").exists())

    async def test_runtime_freezes_registrations_and_requires_factory_on_restart(self):
        registry = DriverRegistry()
        engine = EngineRuntime(self.config, drivers=registry)
        create = Mock()
        registry.register("panel", create)
        async with engine:
            with self.assertRaisesRegex(ValueError, "Unknown device driver"):
                await engine.add_device(self.entry)
        create.assert_not_called()
        async with EngineRuntime(self.config, drivers=self.registry) as engine:
            await engine.add_device(self.entry)
        saved = read_inventory(self.folder)
        with self.assertRaisesRegex(ValueError, "Unknown device driver"):
            await EngineRuntime(self.config).start()
        self.assertEqual(read_inventory(self.folder), saved)

    def test_registry_names_and_option_validation(self):
        for name in ("panel", "virtual", "h6870"):
            self.assertIn(name, self.registry)
        for name in ([], {}, None, "other"):
            self.assertNotIn(name, self.registry)
        with self.assertRaisesRegex(TypeError, "DriverRegistry"):
            EngineRuntime(self.config, drivers={})
        for row in ({"ip": "192.0.2.1", "options": {}},
                    {"driver": "virtual", "device_id": "desk", "pixel_count": 3, "options": {}},
                    {**self.entry, "options": None}, {**self.entry, "options": {"x": float("inf")}}):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "options"):
                validate_device_entry(row, drivers=self.registry)

    async def test_bad_entries_have_consistent_errors(self):
        nested = []
        for _ in range(1500):
            nested = [nested]
        async with EngineRuntime(self.config, drivers=self.registry) as engine:
            with self.assertRaises(ValueError):
                await engine.add_device(None)
            for value in (None, float("inf"), nested, threading.Lock()):
                entry = {**self.entry, "options": {"sizes": [value]} if value is not None else None}
                with self.assertRaises(ValueError):
                    await engine.add_device(entry)
                self.config.devices = [entry]
                with self.assertRaises(ValueError):
                    await EngineRuntime(self.config, drivers=self.registry).start()
        self.assertEqual(read_inventory(self.folder).devices, [])
        self.assertFalse(self.outputs)

    async def test_saved_options_checked_before_seed_override_and_preserved_on_edit(self):
        self.config.devices = [{**self.entry, "options": {"sizes": [4, 6]}}]
        self.file.write_text(json.dumps([{**self.entry, "options": None}]))
        before = self.file.read_bytes()
        with self.assertRaisesRegex(ValueError, "options"):
            await EngineRuntime(self.config, drivers=self.registry).start()
        self.assertEqual(self.file.read_bytes(), before)
        self.file.write_text(json.dumps([self.entry]))
        async with EngineRuntime(self.config, drivers=self.registry) as engine:
            state = await engine.devices["wall"].snapshot()
            self.assertEqual(state["capabilities"]["pixel_count"], 10)
            with self.assertRaisesRegex(ValueError, "options"):
                await asyncio.to_thread(engine.manager.update_device, "wall", {"options": {}})
            changes = {"name": "Updated", "reverse": True, "turns": 3.0, "top_down": True}
            await asyncio.to_thread(engine.manager.update_device, "wall", changes)
        row, = read_inventory(self.folder).devices
        self.assertEqual(row["options"], {"sizes": [4, 6]})
        self.assertEqual({key: row[key] for key in changes}, changes)
        self.config.devices = [{"device_id": "wall", "driver": "virtual", "pixel_count": 10}]
        with self.assertRaisesRegex(ValueError, "Duplicate device ID"):
            await EngineRuntime(self.config, drivers=self.registry).start()

    async def test_failed_registration_never_publishes_or_leaks(self):
        broken = Mock(spec=DeviceDriver)
        broken.capabilities, broken.pixel_count = DeviceCapabilities(3), 4
        self.registry.register("broken", lambda cfg: broken)
        async with EngineRuntime(self.config, drivers=self.registry) as engine:
            with patch.object(engine.manager, "broadcast") as broadcast:
                with self.assertRaisesRegex(ValueError, "frame size"):
                    await engine.add_device({**self.entry, "driver": "broken"})
                broken.close.assert_called_once()
                for failure in (patch("wavefront.engine.device_manager.ManagedDevice", side_effect=OSError("init")),
                                patch.object(engine.manager, "_save_inventory", side_effect=OSError("storage"))):
                    with failure, self.assertRaises(OSError):
                        await engine.add_device(self.entry)
                    with self.assertRaisesRegex(OSError, "closed"):
                        self.outputs[-1].set_power(True)
                broadcast.assert_not_called()
                self.assertFalse(engine.devices)
                self.assertEqual(read_inventory(self.folder).devices, [])

    async def test_explicit_lan_identity_cannot_rebind_or_move_an_existing_strand(self):
        entry = {"ip": "192.0.2.1", "hardware_id": "aa", "device_id": "tree"}
        with patch("wavefront.engine.builtin_drivers.GoveeLanClient") as lan:
            lan.return_value.get_status.return_value = {"onOff": 1}
            async with EngineRuntime(self.config) as engine:
                await engine.add_device(entry)
                saved = read_inventory(self.folder)
                for fields in ({}, {"device_id": "other"}, {"device_id": "other", "ip": "192.0.2.2"}):
                    with self.assertRaises(ValueError):
                        await engine.add_device({**entry, **fields})
                self.assertEqual((await engine.add_device({"ip": entry["ip"]})).id, "tree")
                self.assertEqual(read_inventory(self.folder), saved)
                lan.assert_called_once_with(entry["ip"])

    async def test_optional_capabilities_and_expired_handle(self):
        driver = Mock(spec=DeviceDriver)
        driver.reverse, driver.pixel_count = False, 2
        driver.capabilities = DeviceCapabilities(2, status_readback=True, kelvin_range=(2500, 5000))
        driver.read_status.return_value = {"on": True, "brightness": 41}
        self.registry.register("white", lambda config: driver)
        async with EngineRuntime(self.config, drivers=self.registry) as engine:
            old = await engine.add_device({"driver": "white", "device_id": "wall"})
            self.assertEqual((await old.snapshot())["brightness"], 41)
            await old.command({"kelvin": 3000})
            driver.set_white.assert_called_once()
            await asyncio.to_thread(engine.manager.remove_device, "wall")
            driver.close.assert_called_once()
            new = await engine.add_device(self.entry)
            with self.assertRaises(KeyError):
                await old.command({"on": True})
            self.assertFalse((await new.snapshot())["on"])

    async def test_failure_during_startup_closes_prior_outputs(self):
        def fail(config):
            raise OSError("adapter offline")

        self.registry.register("broken", fail)
        self.config.devices = [self.entry, {"driver": "broken", "device_id": "other"}]
        with self.assertRaisesRegex(OSError, "adapter offline"):
            await EngineRuntime(self.config, drivers=self.registry).start()
        with self.assertRaises(OSError):
            self.outputs[0].set_power(True)
        self.assertEqual(read_inventory(self.folder).devices, [])

    async def test_shutdown_drains_cancelled_registration_and_closes_output(self):
        entered, release = threading.Event(), threading.Event()
        driver = VirtualDriver(2)

        def slow(config):
            entered.set()
            self.assertTrue(release.wait(4))
            return driver

        self.registry.register("slow", slow)
        async with EngineRuntime(self.config, drivers=self.registry) as engine:
            adding = asyncio.create_task(engine.add_device({"driver": "slow", "device_id": "strip"}))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                # Driver construction must not hold the lock used by inventory readers.
                self.assertEqual(await asyncio.wait_for(engine.snapshot(), 2),
                                 {"live_displays": [], "active_runs": [], "external_controls": []})
                adding.cancel()
                stopping = asyncio.create_task(engine.stop())
                await asyncio.sleep(0)
                self.assertFalse(engine.running)
                self.assertFalse(stopping.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await adding
            await stopping
        with self.assertRaises(OSError):
            driver.set_power(True)
        self.assertEqual(read_inventory(self.folder).devices[0]["device_id"], "strip")
