"""Runtime-backed HTTP and WebSocket endpoints during shutdown."""

import asyncio
from pathlib import Path
import tempfile
import threading
from unittest.mock import patch

from aiohttp import WSCloseCode, WSMsgType, web
from aiohttp.test_utils import AioHTTPTestCase

from govee_h6870.engine import EngineConfig, RuntimeTarget
from govee_h6870.engine.server import KEY_RUNTIME, create_app, runtime_errors


class TestServerShutdown(AioHTTPTestCase):
    async def get_application(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        return create_app(EngineConfig(
            data_dir=Path(tmp), auto_discover=False, ddp_port=0, artnet_port=0,
            sendspin_enabled=False, wled_enabled=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 2}],
        ))

    async def assert_unavailable(self, response):
        self.assertEqual(response.status, 503)
        self.assertEqual(await response.json(), {"error": "The engine is not running"})

    async def test_layout_routes_share_runtime_results_and_stop_with_the_engine(self):
        engine = self.app[KEY_RUNTIME]
        desk = engine.devices["desk"]
        room = await engine.create_group(name="Room", member_ids=["desk"])
        paths = [
            ("/api/devices/desk", desk, "desk_3d.xmodel"),
            (f"/api/groups/{room.id}", room, f"{room.id}_unified_3d.xmodel"),
        ]
        for path, target, filename in paths:
            layout = await self.client.get(path + "/map")
            self.assertEqual(layout.status, 200)
            self.assertEqual(await layout.json(), await target.map_info())
            download = await self.client.get(path + "/xmodel")
            self.assertEqual(download.status, 200)
            self.assertEqual(download.content_type, "application/xml")
            self.assertEqual(download.headers["Content-Disposition"], f'attachment; filename="{filename}"')
            self.assertEqual(await download.text(), await target.export_xmodel())
        await engine.stop()
        for path, _, _ in paths:
            for suffix in ("/map", "/xmodel"):
                await self.assert_unavailable(await self.client.get(path + suffix))

    async def test_missing_and_expired_layouts_keep_json_and_download_errors(self):
        engine = self.app[KEY_RUNTIME]
        room = await engine.create_group(name="Room", member_ids=["desk"])

        async def missing(path, kind):
            layout = await self.client.get(path + "/map")
            self.assertEqual(layout.status, 404)
            self.assertEqual(await layout.json(), {"error": f"{kind} not found"})
            download = await self.client.get(path + "/xmodel")
            self.assertEqual(download.status, 404)
            self.assertEqual(download.content_type, "text/plain")
            self.assertEqual(await download.text(), f"{kind} not found")

        await missing("/api/devices/missing", "Device")
        await missing("/api/groups/missing", "Group")
        with (
            patch.object(RuntimeTarget, "map_info", side_effect=KeyError("removed")) as layout,
            patch.object(RuntimeTarget, "export_xmodel", side_effect=KeyError("removed")) as export,
        ):
            await missing("/api/devices/desk", "Device")
            await missing(f"/api/groups/{room.id}", "Group")
            self.assertEqual((layout.await_count, export.await_count), (2, 2))

    async def test_shutdown_drains_an_accepted_download_without_blocking_http(self):
        engine = self.app[KEY_RUNTIME]
        device = engine.manager.devices["desk"]
        entered, release = threading.Event(), threading.Event()

        def export():
            entered.set()
            self.assertTrue(release.wait(5))
            return "<custommodel/>"

        with patch.object(device, "export_xmodel", export):
            request = asyncio.create_task(self.client.get("/api/devices/desk/xmodel"))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                stopping = asyncio.create_task(engine.stop())
                async with asyncio.timeout(2):
                    while engine.running:
                        await asyncio.sleep(0)
                    await self.assert_unavailable(await self.client.get("/api/devices/desk/map"))
                    self.assertFalse(stopping.done())
            finally:
                release.set()
            response = await request
            await stopping
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.text(), "<custommodel/>")

    async def test_commands_in_body_read_and_requests_after_stop(self):
        engine = self.app[KEY_RUNTIME]
        room = await engine.create_group(name="Room", member_ids=["desk"])
        paths = ["/api/devices/desk/command", f"/api/groups/{room.id}/command"]
        reading, resume = asyncio.Queue(), asyncio.Event()
        read = web.Request.json

        async def blocked(request):
            reading.put_nowait(request.path)
            await resume.wait()
            return await read(request)

        with patch.object(web.Request, "json", blocked):
            requests = [asyncio.create_task(self.client.post(path, json={"on": True})) for path in paths]
            try:
                async with asyncio.timeout(3):
                    self.assertCountEqual([await reading.get(), await reading.get()], paths)
                    await engine.stop()
            finally:
                resume.set()
            for response in await asyncio.gather(*requests):
                await self.assert_unavailable(response)
        for path in paths:
            await self.assert_unavailable(await self.client.post(path, json={"on": True}))
        for path in ("/api/info", "/api/devices", "/api/groups", "/api/devices/desk/frame", "/ws"):
            await self.assert_unavailable(await self.client.get(path))

    async def test_discover_uses_runtime_and_keeps_the_full_inventory(self):
        engine = self.app[KEY_RUNTIME]
        with patch("govee_h6870.engine.device_manager.discover", return_value=[]) as scan:
            response = await self.client.post("/api/discover")
            self.assertEqual(await response.json(), {"devices": await engine.list_devices()})
            scan.assert_called_once_with(timeout=2.5)
            await engine.stop()
            await self.assert_unavailable(await self.client.post("/api/discover"))
            scan.assert_called_once()

    async def test_inventory_writes_after_stop(self):
        await self.app[KEY_RUNTIME].stop()
        for path, row in (
            ("/api/devices", {"ip": "bad"}),
            ("/api/devices/reorder", {}),
            ("/api/groups", {}),
            ("/api/devices", {"driver": "virtual", "pixel_count": 2}),
            ("/api/devices", {"ip": "192.0.2.1"}),
            ("/api/devices/reorder", {"device_ids": ["desk"]}),
            ("/api/groups", {"name": "Room", "member_ids": ["desk"]}),
        ):
            await self.assert_unavailable(await self.client.post(path, json=row))
        for path in ("/api/devices/desk", "/api/groups/room"):
            await self.assert_unavailable(await self.client.patch(path, json={"name": "New"}))
            await self.assert_unavailable(await self.client.delete(path))

    async def test_preset_validation_and_runtime_shutdown(self):
        path = "/api/presets"
        for body in ("{", "null", "[]", '{"name":"Bad","layers":[{"opacity":null}]}'):
            response = await self.client.post(path, data=body)
            self.assertEqual(response.status, 400)
            self.assertIn("error", await response.json())
        self.assertEqual((await self.client.delete(path + "/missing")).status, 404)
        self.assertEqual((await self.client.delete(path + "/%20")).status, 400)
        draft = {"name": "Wave", "layers": [{"generator": "wave"}]}
        engine = self.app[KEY_RUNTIME]
        saved = await engine.save_preset(draft)
        self.assertEqual((await (await self.client.get(path)).json())["presets"], saved["presets"])
        response = await self.client.delete(path + "/wave")
        self.assertEqual(await response.json(), {"deleted": "wave", "presets": []})
        self.assertEqual(await engine.list_presets(), [])
        await engine.stop()
        await self.assert_unavailable(await self.client.get(path))
        await self.assert_unavailable(await self.client.post(path, json=draft))
        await self.assert_unavailable(await self.client.delete(path + "/wave"))

    async def test_http_preset_edits_update_runtime_and_live_selections(self):
        engine = self.app[KEY_RUNTIME]
        room = await engine.create_group(name="Room", member_ids=["desk"])

        async def save(values):
            response = await self.client.post("/api/presets", json=values)
            self.assertEqual(response.status, 200)
            change = await response.json()
            self.assertEqual(change["presets"], (await engine.preset_catalog())["presets"])
            return change["preset"]

        draft = {"name": "Glow", "layers": [{"generator": "wave"}]}
        preset = await save(draft)
        await engine.devices["desk"].command({"music_visualizer": "Glow"})
        await room.command({"effect": "Glow"})
        await save({**preset, "category": "music"})
        self.assertNotEqual((await room.snapshot())["mode"], "stream")
        self.assertEqual((await engine.devices["desk"].snapshot())["music_visualizer"], "Glow")
        await save({**preset, "name": "New Glow"})
        self.assertNotEqual((await engine.devices["desk"].snapshot())["music_visualizer"], "Glow")
        self.assertNotEqual((await save(draft))["id"], preset["id"])

    async def test_scene_catalog_feeds_rest_and_both_websocket_snapshots(self):
        engine = self.app[KEY_RUNTIME]
        catalog = await engine.scene_catalog()
        rows = catalog["scenes"][:2]
        labels = [row["label"] for row in rows]
        subset = {"scenes": rows, "favorite_scenes": labels[1:]}
        with patch.object(engine, "scene_catalog", return_value=subset):
            scenes = await self.client.get("/api/scenes")
            self.assertEqual(await scenes.json(), {"scenes": rows})
            info = await (await self.client.get("/api/info")).json()
            self.assertEqual((info["scene_count"], info["favorite_scenes"]), (2, labels[1:]))
            async with self.client.ws_connect("/ws") as ws, asyncio.timeout(3):
                self.assertEqual((await ws.receive_json())["all_scenes"], labels)
                for i in range(100):
                    engine.manager.broadcast("counter", {"value": i})
                while (message := await ws.receive_json())["type"] != "snapshot":
                    pass
                self.assertEqual(message["all_scenes"], labels)
        await engine.stop()
        await self.assert_unavailable(await self.client.get("/api/scenes"))

    async def test_stop_during_websocket_catalog_read(self):
        await self._stop_during_catalog_read("preset_catalog", recovery=False)

    async def test_stop_during_recovery_catalog_read(self):
        await self._stop_during_catalog_read("preset_catalog", recovery=True)

    async def test_stop_during_initial_scene_catalog_read(self):
        await self._stop_during_catalog_read("scene_catalog", recovery=False)

    async def test_stop_during_recovery_scene_catalog_read(self):
        await self._stop_during_catalog_read("scene_catalog", recovery=True)

    async def _stop_during_catalog_read(self, method, *, recovery):
        engine = self.app[KEY_RUNTIME]
        entered, release = asyncio.Event(), asyncio.Event()
        catalog = getattr(engine, method)
        block = not recovery

        async def blocked():
            result = await catalog()
            if not block:
                return result
            entered.set()
            await release.wait()
            return result

        with self.assertNoLogs("aiohttp.server", level="ERROR"), patch.object(engine, method, blocked):
            async with self.client.ws_connect("/ws") as ws, asyncio.timeout(3):
                if recovery:
                    self.assertEqual((await ws.receive_json())["type"], "snapshot")
                    block = True
                    # Overflow the subscriber in one event loop turn.
                    for i in range(100):
                        engine.manager.broadcast("counter", {"value": i})
                try:
                    await entered.wait()
                    await engine.stop()
                finally:
                    release.set()
                message = await ws.receive()
                self.assertEqual((message.type, message.data), (WSMsgType.CLOSE, WSCloseCode.GOING_AWAY))
        self.assertFalse(engine.manager._streams)

    async def test_inventory_and_command_body_errors(self):
        for path in ("/api/devices", "/api/devices/reorder", "/api/devices/desk/command", "/api/groups"):
            response = await self.client.post(path, data=b"{}", headers={"Content-Type": "application/json; charset=invalid"})
            self.assertEqual(response.status, 400)
            self.assertIn("error", await response.json())
        for body in ("{}", '{"device_ids":' + "[" * 1500 + "]" * 1500 + "}"):
            response = await self.client.post("/api/devices/reorder", data=body)
            self.assertEqual(response.status, 400)

    async def test_shutdown_during_inventory_request_body(self):
        entered, release = asyncio.Queue(), asyncio.Event()
        read = web.Request.json

        async def blocked(request):
            entered.put_nowait(request.path)
            await release.wait()
            return await read(request)

        with patch.object(web.Request, "json", blocked):
            requests = [
                asyncio.create_task(self.client.patch("/api/devices/desk", json={"name": "Changed"})),
                asyncio.create_task(self.client.post("/api/devices", json={"ip": "bad"})),
            ]
            try:
                async with asyncio.timeout(3):
                    for _ in requests:
                        await entered.get()
                    await self.app[KEY_RUNTIME].stop()
            finally:
                release.set()
            for response in await asyncio.gather(*requests):
                await self.assert_unavailable(response)

    async def test_shutdown_after_committed_inventory_write(self):
        engine = self.app[KEY_RUNTIME]
        inventory = RuntimeTarget.inventory

        async def stopped(target):
            await engine.stop()
            return await inventory(target)

        with patch.object(RuntimeTarget, "inventory", stopped):
            response = await self.client.patch("/api/devices/desk", json={"name": "Changed"})
            self.assertEqual(response.status, 503)
            self.assertIn("saved before shutdown", (await response.json())["error"])
        self.assertEqual(engine.manager.devices["desk"].name, "Changed")

    async def test_stop_during_upgrade_closes_without_sending_a_snapshot(self):
        engine = self.app[KEY_RUNTIME]
        resume = asyncio.Event()
        prepare = web.WebSocketResponse.prepare

        async def blocked(ws, request):
            result = await prepare(ws, request)
            await resume.wait()
            return result

        with patch.object(web.WebSocketResponse, "prepare", blocked):
            async with self.client.ws_connect("/ws") as ws:
                try:
                    await engine.stop()
                finally:
                    resume.set()
                self.assertIn((await ws.receive(timeout=2)).type, (WSMsgType.CLOSE, WSMsgType.CLOSED))
        self.assertFalse(engine.manager._subscribers)

    async def test_server_shutdown_closes_persistent_clients_before_runtime_cleanup(self):
        engine = self.app[KEY_RUNTIME]

        async def receive_close(ws):
            # Designer or mapper can send preview frames before the close.
            while True:
                msg = await ws.receive()
                if msg.type not in (WSMsgType.TEXT, WSMsgType.BINARY):
                    self.assertEqual(msg.type, WSMsgType.CLOSE)
                    self.assertEqual(msg.data, WSCloseCode.GOING_AWAY)
                    return

        async with asyncio.timeout(4):
            clients = [await self.client.ws_connect(path) for path in ("/ws", "/ws/designer", "/ws/mapper")]
            await clients[0].receive_json()
            await asyncio.gather(self.client.server.close(), *(receive_close(ws) for ws in clients))
        self.assertFalse(engine.running)
        self.assertFalse(engine.manager._streams)

    async def test_stop_during_initial_snapshot_ends_upgraded_connection(self):
        engine = self.app[KEY_RUNTIME]
        entered, resume = asyncio.Event(), asyncio.Event()
        snapshot = engine.snapshot

        async def blocked():
            initial = await snapshot()
            entered.set()
            await resume.wait()
            return initial

        with self.assertNoLogs("aiohttp.server", level="ERROR"), patch.object(engine, "snapshot", blocked):
            async with self.client.ws_connect("/ws") as ws, asyncio.timeout(3):
                try:
                    await entered.wait()
                    await engine.stop()
                finally:
                    resume.set()
                self.assertIn((await ws.receive()).type, (WSMsgType.CLOSE, WSMsgType.CLOSED))
        self.assertFalse(engine.manager._streams)

    async def test_command_during_drain_reports_error_then_closes(self):
        engine = self.app[KEY_RUNTIME]
        room = await engine.create_group(name="Room", member_ids=["desk"])
        device = engine.manager.devices["desk"]
        entered, release = threading.Event(), threading.Event()
        close_device = device.close
        close_socket = web.WebSocketResponse.close
        allow_close = asyncio.Event()

        def blocked_close():
            entered.set()
            release.wait(5)
            close_device()

        async def delayed_close(ws, **kwargs):
            # Model commands already on the wire before the server close arrives.
            await allow_close.wait()
            return await close_socket(ws, **kwargs)

        async with self.client.ws_connect("/ws") as first, self.client.ws_connect("/ws") as second:
            await first.receive_json(timeout=2)
            await second.receive_json(timeout=2)
            with patch.object(device, "close", blocked_close), patch.object(web.WebSocketResponse, "close", delayed_close):
                stopping = asyncio.create_task(engine.stop())
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    await self.assert_unavailable(await self.client.get("/api/devices/desk/frame"))
                    await first.send_json({"type": "command", "device_id": "desk", "data": {"on": True}})
                    await second.send_json({"type": "group_command", "group_id": room.id, "data": {"on": True}})
                    for ws in (first, second):
                        self.assertEqual(await ws.receive_json(timeout=2),
                                         {"type": "error", "message": "The engine is not running"})
                    self.assertFalse(stopping.done())
                finally:
                    allow_close.set()
                    release.set()
                    await stopping
                for ws in (first, second):
                    self.assertIn((await ws.receive(timeout=2)).type, (WSMsgType.CLOSE, WSMsgType.CLOSED))

    async def test_nested_input_is_a_client_error_and_other_runtime_errors_propagate(self):
        engine = self.app[KEY_RUNTIME]
        room = await engine.create_group(name="Room", member_ids=["desk"])
        for depth in (600, 1500):
            body = '{"rgb":' + "[" * depth + "0" + "]" * depth + "}"
            for path in ("/api/devices/desk/command", f"/api/groups/{room.id}/command"):
                response = await self.client.post(path, data=body, headers={"Content-Type": "application/json"})
                self.assertEqual(response.status, 400)
                self.assertIn("error", await response.json())
        self.assertFalse((await engine.devices["desk"].snapshot())["on"])

        async def broken_handler(request):
            raise RuntimeError("unrelated failure")

        with self.assertRaisesRegex(RuntimeError, "unrelated failure"):
            await runtime_errors(None, broken_handler)
