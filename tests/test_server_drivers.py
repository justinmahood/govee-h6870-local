"""Application driver boundaries through the real HTTP and WebSocket handlers."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from aiohttp.test_utils import TestClient, TestServer

from govee_h6870.engine import DriverRegistry, EngineConfig
from govee_h6870.outputs import VirtualDriver
from govee_h6870.server import KEY_RUNTIME, create_app


class TestServerDrivers(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = EngineConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())),
            auto_discover=False, ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
        )
        self.registry = DriverRegistry(builtins=())
        self.scan = self.enterContext(patch("govee_h6870.engine.builtin_drivers.discover", return_value=[]))
        self.lan = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))

    async def test_configured_driver_uses_one_runtime_through_shutdown(self):
        output = VirtualDriver(7)
        factory = Mock(return_value=output)
        self.registry.register("panel", factory)
        self.config.devices = [{"driver": "panel", "device_id": "wall", "options": {"pins": [4]}}]
        self.config.auto_discover = True
        app = create_app(self.config, drivers=self.registry)
        late = Mock(return_value=[])
        self.registry.register("late", factory, discover=late)
        factory.assert_not_called()
        with patch.object(output, "close", wraps=output.close) as close:
            async with TestClient(TestServer(app)) as client:
                factory.assert_called_once()
                self.assertEqual(factory.call_args.args[0].options, {"pins": [4]})
                info = await (await client.get("/api/info")).json()
                device, = info["devices"]
                self.assertEqual((device["driver"], device["capabilities"]["pixel_count"]), ("panel", 7))
                self.assertNotIn("options", device)
                self.assertEqual(info["scene_count"], 0)
                async with client.ws_connect("/ws") as ws:
                    self.assertEqual((await ws.receive_json())["devices"], [device])
                    response = await client.post("/api/devices/wall/command", json={
                        "on": True, "rgb": [10, 20, 30], "brightness": 100,
                    })
                    self.assertEqual(response.status, 200)
                    self.assertEqual((await ws.receive_json(timeout=3))["device"]["rgb"], [10, 20, 30])
                    self.assertEqual(output.last_frame, ((10, 20, 30),) * 7)
                close.assert_not_called()
            close.assert_called_once()
        self.assertFalse(app[KEY_RUNTIME].running)
        late.assert_not_called()
        self.scan.assert_not_called()
        self.lan.assert_not_called()

    async def test_disabled_inventory_fails_before_opening_any_driver(self):
        factory = Mock()
        self.registry.register("panel", factory)
        self.config.devices = [{"driver": "panel", "device_id": "wall"}, {"ip": "192.0.2.1"}]
        app = create_app(self.config.to_dict(), self.config.data_dir, drivers=self.registry)
        with self.assertRaisesRegex(ValueError, "Unknown device driver"):
            await app[KEY_RUNTIME].start()
        factory.assert_not_called()
        self.lan.assert_not_called()
        self.assertFalse((self.config.data_dir / "devices.json").exists())

    def client(self):
        return TestClient(TestServer(create_app(self.config, drivers=self.registry)))

    async def test_custom_add_validates_persists_and_reopens_without_exposing_options(self):
        def validate(config):
            if config.options.get("pins") != [4]:
                raise ValueError("Expected a pin assignment")

        factory = Mock(side_effect=lambda cfg: VirtualDriver(5, reverse=cfg.reverse))
        self.registry.register("panel", factory, validate=validate)
        entry = {"driver": "panel", "device_id": "wall", "name": "Wall", "reverse": True}
        async with self.client() as client:
            for row in (entry, {**entry, "pins": [4]}, {**entry, "options": []},
                        {"driver": "panel"}, {"driver": "unknown"}, {"driver": None},
                        {"ip": "192.0.2.1"}, {"driver": "virtual", "pixel_count": 3}):
                with self.subTest(row=row):
                    response = await client.post("/api/devices", json=row)
                    self.assertEqual(response.status, 400)
            factory.assert_not_called()
            self.lan.assert_not_called()
            row = {**entry, "options": {"pins": [4]}}
            response = await client.post("/api/devices", json=row)
            self.assertEqual(response.status, 200)
            data = await response.json()
            self.assertEqual(data["devices"], [data["device"]])
            self.assertEqual(data["device"]["id"], "wall")
            self.assertNotIn("options", data["device"])
            self.assertEqual((await client.post("/api/devices", json=row)).status, 400)
            factory.assert_called_once()
        async with self.client() as client:
            device, = (await (await client.get("/api/devices")).json())["devices"]
            self.assertEqual((device["driver"], device["id"], device["reverse"]), ("panel", "wall", True))
            self.assertNotIn("options", device)
            self.assertEqual(factory.call_count, 2)
            self.assertEqual(factory.call_args.args[0].options, {"pins": [4]})

    async def test_selective_discovery_never_falls_back_to_other_providers(self):
        scan = Mock(return_value=[{"device_id": "one", "options": {"pins": [4]}}])
        other = Mock(return_value=[{"device_id": "two"}])
        self.registry.register("panel", lambda cfg: VirtualDriver(5), discover=scan)
        self.registry.register("strip", lambda cfg: VirtualDriver(2), discover=other)
        self.registry.register("local", lambda cfg: VirtualDriver(1))
        async with self.client() as client:
            for bad in (None, [], "virtual", "local", "h6870", "missing", ""):
                response = await client.post("/api/discover", json={"driver": bad})
                self.assertEqual(response.status, 400)
            for bad in ('{"provider":"strip"}', '[]', '{'):
                self.assertEqual((await client.post("/api/discover", data=bad)).status, 400)
            scan.assert_not_called()
            response = await client.post("/api/discover", json={"driver": "panel"})
            device, = (await response.json())["devices"]
            self.assertEqual(device["id"], "one")
            self.assertNotIn("options", device)
            scan.assert_called_once_with(2.5)
            other.assert_not_called()
            for kwargs in ({}, {"json": {}}, {"json": {"driver": "strip"}}):
                response = await client.post("/api/discover", **kwargs)
                self.assertEqual([d["id"] for d in (await response.json())["devices"]], ["one", "two"])
            self.assertEqual((scan.call_count, other.call_count), (3, 3))
        self.scan.assert_not_called()

    async def test_device_open_errors_are_sanitized(self):
        self.registry.register("panel", Mock(side_effect=OSError("private path")),
                               discover=lambda timeout: [{"device_id": "desk"}])
        async with self.client() as client:
            for path, body in (("discover", {}), ("devices", {"driver": "panel", "device_id": "desk"})):
                response = await client.post("/api/" + path, json=body)
                self.assertEqual(response.status, 502)
                self.assertNotIn("private", await response.text())
            self.assertEqual(await (await client.get("/api/devices")).json(), {"devices": []})
