"""WebSocket sessions belong to the application that accepted them."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import WSCloseCode, WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from govee_h6870.bridges import BridgeServices
from govee_h6870.engine import EngineConfig, EngineRuntime
from govee_h6870.server.websockets import attach_websockets


class TestSocketHost(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config = EngineConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())),
            auto_discover=False, ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 2}],
        )
        self.runtime = await self.enterAsyncContext(EngineRuntime(config))
        self.bridges = BridgeServices(self.runtime, config)

    def host(self):
        app = web.Application()
        attach_websockets(app, self.runtime, self.bridges)
        return TestClient(TestServer(app))

    async def assert_unavailable(self, client, message):
        for path in ("/ws", "/ws/designer", "/ws/mapper"):
            with self.subTest(path=path):
                response = await client.get(path)
                self.assertEqual(response.status, 503)
                self.assertEqual(await response.json(), {"error": message})

    async def test_stopped_engine_rejects_all_routes_without_middleware(self):
        async with self.host() as client:
            await self.runtime.stop()
            await self.assert_unavailable(client, "The engine is not running")

    async def test_host_shutdown_rejects_all_routes_while_engine_runs(self):
        async with self.host() as client:
            await client.server.app.shutdown()
            self.assertTrue(self.runtime.running)
            await self.assert_unavailable(client, "The server is shutting down")

    async def test_host_shutdown_during_upgrade_closes_before_initial_snapshot(self):
        resume = asyncio.Event()
        prepare = web.WebSocketResponse.prepare

        async def blocked(ws, request):
            result = await prepare(ws, request)
            await resume.wait()
            return result

        async with self.host() as client, asyncio.timeout(5):
            with patch.object(web.WebSocketResponse, "prepare", blocked):
                async with client.ws_connect("/ws") as ws:
                    try:
                        await client.server.app.shutdown()
                    finally:
                        resume.set()
                    message = await ws.receive()
                    self.assertEqual((message.type, message.data), (WSMsgType.CLOSE, WSCloseCode.GOING_AWAY))
            self.assertTrue(self.runtime.running)

    async def test_one_close_error_does_not_abort_other_closes_or_shutdown_handlers(self):
        client = self.host()
        completed = asyncio.Event()

        async def after_sockets(_app):
            completed.set()

        client.server.app.on_shutdown.append(after_sockets)
        close = web.WebSocketResponse.close
        failed = False

        async def fail_once(ws, **kwargs):
            nonlocal failed
            result = await close(ws, **kwargs)
            if not failed and kwargs.get("code") == WSCloseCode.GOING_AWAY:
                failed = True
                raise OSError("Close failed")
            return result

        async with client, asyncio.timeout(5):
            async with client.ws_connect("/ws") as left, client.ws_connect("/ws") as right:
                await asyncio.gather(left.receive_json(), right.receive_json())
                with patch.object(web.WebSocketResponse, "close", fail_once), self.assertLogs("wavefront.server", "WARNING"):
                    _, first, second = await asyncio.gather(client.server.app.shutdown(), left.receive(), right.receive())
                self.assertTrue(failed and completed.is_set())
                self.assertEqual((first.type, second.type), (WSMsgType.CLOSE, WSMsgType.CLOSE))

    async def test_closing_one_host_leaves_the_runtime_and_other_host_active(self):
        async def close_preview(ws):
            while True:
                message = await ws.receive()
                if message.type not in (WSMsgType.BINARY, WSMsgType.TEXT):
                    self.assertEqual((message.type, message.data), (WSMsgType.CLOSE, WSCloseCode.GOING_AWAY))
                    return

        async with self.host() as first, self.host() as second, asyncio.timeout(5):
            async with (
                first.ws_connect("/ws") as left,
                first.ws_connect("/ws/designer") as preview,
                second.ws_connect("/ws") as right,
            ):
                initial = await left.receive_json()
                self.assertEqual(initial["type"], "snapshot")
                self.assertEqual(initial["live_displays"][0]["local_id"], "desk")
                self.assertEqual((await right.receive_json())["all_scenes"], initial["all_scenes"])
                self.assertEqual(len(await preview.receive_bytes()), 6)
                _, closed, _ = await asyncio.gather(first.server.close(), left.receive(), close_preview(preview))
                self.assertEqual((closed.type, closed.data), (WSMsgType.CLOSE, WSCloseCode.GOING_AWAY))
                self.assertTrue(self.runtime.running)
                await right.send_json({"type": "ping"})
                self.assertEqual(await right.receive_json(), {"type": "pong"})
                self.runtime.publish_bridge_status("music", {"playing": True})
                self.assertEqual(await right.receive_json(), {"type": "music_status", "music": {"playing": True}})
        self.assertTrue(self.runtime.running)
