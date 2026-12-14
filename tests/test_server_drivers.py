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
