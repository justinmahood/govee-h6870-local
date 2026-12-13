"""Embedded applications supply drivers through the public engine API."""

import asyncio
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from govee_h6870.engine import DriverConfig, DriverRegistry, EngineConfig, EngineRuntime
from govee_h6870.outputs import VirtualDriver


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
            saved, = json.loads(self.file.read_text())
            self.assertEqual((saved["driver"], saved["options"]), ("panel", {"sizes": [7, 5]}))
            self.assertNotIn("ip", saved)
            self.config.devices = []
            async with EngineRuntime(self.config, drivers=self.registry) as restored:
                state = await restored.devices["wall"].snapshot()
                self.assertEqual(state["capabilities"]["pixel_count"], 12)
                self.assertFalse(state["on"])
            self.assertIsNot(self.outputs[0], self.outputs[1])

    async def test_dynamic_registration_and_mixed_group(self):
        engine = EngineRuntime(self.config, drivers=self.registry)
        with self.assertRaises(RuntimeError):
            await engine.add_device(self.entry)
        async with engine, asyncio.timeout(4):
            desk = await engine.add_device({"driver": "virtual", "device_id": "desk", "pixel_count": 3})
            async with engine.events() as events:
                await anext(events)
                wall = await engine.add_device(self.entry)
                self.entry["options"]["sizes"].clear()
                self.assertEqual(await anext(events), {"type": "device_update", "device": await wall.snapshot()})
            with self.assertRaisesRegex(ValueError, "Duplicate device ID"):
                await engine.add_device({**self.entry, "device_id": desk.id})
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, engine.add_device({}))
            room = await engine.create_group(name="Pair", member_ids=[desk.id, wall.id])
            state = await room.command({"rgb": [10, 20, 30], "brightness": 100})
            self.assertEqual(state["capabilities"]["pixel_count"], 15)
            self.assertEqual(self.outputs[0].last_frame, ((10, 20, 30),) * 12)
            self.assertEqual(await desk.virtual_frame(), ((10, 20, 30),) * 3)
            await engine.add_device({"driver": "virtual", "device_id": "lamp", "pixel_count": 1})
            self.assertEqual(json.loads(self.file.read_text())[1]["options"], {"sizes": [7, 5]})
        with self.assertRaises(RuntimeError):
            await engine.add_device(self.entry)

    async def test_validation_fails_before_any_factory_or_storage_write(self):
        invalid = [
            {"driver": "pkg.Class"}, {"name": ""}, {"device_id": "../wall"}, {"device_id": "group_wall"},
            {"ip": "192.0.2.1"}, {"pixel_count": 2}, {"options": []}, {"options": {"sizes": []}},
            {"options": {"sizes": [float("nan")]}}, {"options": {"sizes": (3, 2)}},
            {"options": {"sizes": [1], 2: "value"}},
        ]
        with patch("govee_h6870.engine.device_manager.GoveeLanClient") as client:
            for fields in invalid:
                self.config.devices = [
                    {"ip": "192.0.2.1"}, {**self.entry, "device_id": "valid"}, {**self.entry, **fields},
                ]
                with self.subTest(fields=fields), self.assertRaises(ValueError):
                    await EngineRuntime(self.config, drivers=self.registry).start()
            client.assert_not_called()
        self.assertFalse(self.outputs)
        self.assertFalse(self.file.exists())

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
        saved = self.file.read_bytes()
        with self.assertRaisesRegex(ValueError, "Unknown device driver"):
            await EngineRuntime(self.config).start()
        self.assertEqual(self.file.read_bytes(), saved)

    async def test_failure_during_startup_closes_prior_outputs(self):
        def fail(config):
            raise OSError("adapter offline")

        self.registry.register("broken", fail)
        self.config.devices = [self.entry, {"driver": "broken", "device_id": "other"}]
        with self.assertRaisesRegex(OSError, "adapter offline"):
            await EngineRuntime(self.config, drivers=self.registry).start()
        with self.assertRaises(OSError):
            self.outputs[0].set_power(True)
        self.assertFalse(self.file.exists())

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
        self.assertEqual(json.loads(self.file.read_text())[0]["device_id"], "strip")
