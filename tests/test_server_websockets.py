"""WebSocket sessions belong to the application that accepted them."""

import asyncio
from pathlib import Path
import tempfile
import unittest

from aiohttp import WSCloseCode, WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from govee_h6870.bridges import BridgeServices
from govee_h6870.engine import EngineConfig, EngineRuntime
from govee_h6870.server.websockets import attach_websockets


class TestSocketHost(unittest.IsolatedAsyncioTestCase):
    async def test_closing_one_host_leaves_the_runtime_and_other_host_active(self):
        config = EngineConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())),
            auto_discover=False, ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 2}],
        )
        async with EngineRuntime(config) as runtime, asyncio.timeout(5):
            bridges = BridgeServices(runtime, config)

            def host():
                app = web.Application()
                attach_websockets(app, runtime, bridges)
                return TestClient(TestServer(app))

            async with host() as first, host() as second:
                async with first.ws_connect("/ws") as left, second.ws_connect("/ws") as right:
                    initial = await left.receive_json()
                    self.assertEqual(initial["type"], "snapshot")
                    self.assertEqual(initial["devices"][0]["id"], "desk")
                    self.assertEqual((await right.receive_json())["all_scenes"], initial["all_scenes"])
                    _, closed = await asyncio.gather(first.server.close(), left.receive())
                    self.assertEqual((closed.type, closed.data), (WSMsgType.CLOSE, WSCloseCode.GOING_AWAY))
                    self.assertTrue(runtime.running)
                    await right.send_json({"type": "ping"})
                    self.assertEqual(await right.receive_json(), {"type": "pong"})
                    runtime.publish_bridge_status("music", {"playing": True})
                    self.assertEqual(await right.receive_json(), {"type": "music_status", "music": {"playing": True}})
            self.assertTrue(runtime.running)
