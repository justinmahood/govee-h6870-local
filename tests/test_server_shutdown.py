"""Runtime-backed HTTP and WebSocket endpoints during shutdown."""

import asyncio
from pathlib import Path
import tempfile
import threading
from unittest.mock import patch

from aiohttp import WSCloseCode, WSMsgType, web
from aiohttp.test_utils import AioHTTPTestCase

from govee_h6870.engine import EngineConfig, RuntimeTarget
from govee_h6870.server import KEY_RUNTIME, create_app, runtime_errors

if __package__:
    from .lock_helpers import pause_before_first_lock
else:
    from lock_helpers import pause_before_first_lock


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
        room = await engine.assemble_display(name="Room", member_ids=["desk"])
        paths = [
            ("/api/devices/desk", desk, "desk_3d.xmodel"),
            ("/api/displays/device%3Adesk/live", desk, "desk_3d.xmodel"),
            (f"/api/displays/{room.display_id}/live", room, f"{room.id}_unified_3d.xmodel"),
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
        for path in ("/api/devices/missing/map", "/api/displays/display:missing/live/xmodel"):
            await self.assert_unavailable(await self.client.get(path))

    async def test_missing_and_expired_layouts_keep_json_and_download_errors(self):
        engine = self.app[KEY_RUNTIME]

        async def missing(response, kind, resource):
            self.assertEqual(response.status, 404)
            if resource == "map":
                self.assertEqual(await response.json(), {"error": f"{kind} not found"})
            else:
                self.assertEqual(response.content_type, "text/plain")
                self.assertEqual(await response.text(), f"{kind} not found")

        for kind, key in (("Device", "desk"), ("Display", "room")):
            base = f"/api/{kind.lower()}s"
            assembled = kind == "Display"
            if assembled:
                await engine.assemble_display(name="Room", local_id=key, member_ids=["desk"])
            for resource in ("map", "xmodel"):
                await missing(await self.client.get(f"{base}/display:missing/live/{resource}" if assembled else f"{base}/missing/{resource}"), kind, resource)
                target = (engine.manager.displays["display:" + key] if assembled else engine.manager.devices[key])
                handle = engine.display_target(("display:" if assembled else "device:") + key)
                path = f"{base}/display:{key}/live/{resource}" if assembled else f"{base}/{key}/{resource}"
                with pause_before_first_lock(target) as waiting:
                    request = asyncio.create_task(self.client.get(path))
                    self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                    await handle.remove()
                    if assembled:
                        await engine.assemble_display(name="New room", local_id=key, member_ids=["desk"])
                    else:
                        await engine.add_device({"driver": "virtual", "device_id": key, "pixel_count": 3})
                await missing(await request, kind, resource)
                async with self.client.get(path) as fresh:
                    self.assertEqual(fresh.status, 200)
                    await fresh.read()

    async def test_mapper_routes_share_runtime_errors_and_lifetime(self):
        engine = self.app[KEY_RUNTIME]
        await engine.assemble_display(name="Room", member_ids=["desk"], local_id="room")
        paths = ["/api/devices/desk/mapper/",
                 "/api/displays/device:desk/live/mapper/", "/api/displays/display:room/live/mapper/"]
        for path in paths:
            for operation, body, status in (
                ("pattern", [], 400), ("pattern", {"arm": True}, 409),
                ("pattern", {"mode": "bogus"}, 400), ("pattern", {"arm": "false"}, 400),
                ("pattern", {"session": ""}, 400), ("pattern", {"k": "0"}, 400),
                ("capture", {}, 400), ("capture", {"angle_deg": 0, "points": [None]}, 400),
                ("reset", {"clear_saved": "false"}, 400), ("solve", {}, 400),
            ):
                response = await self.client.post(path + operation, json=body)
                self.assertEqual(response.status, status)
                self.assertIn("error", await response.json())
            capture = await self.client.post(path + "capture", json={"angle_deg": 15})
            self.assertEqual(await capture.json(), {"ok": True, "captures": 1})
            self.assertEqual(await (await self.client.post(path + "reset")).json(), {"ok": True})
            empty = await self.client.post(path + "reset", data=b"", chunked=True)
            self.assertEqual(await empty.json(), {"ok": True})
            for data, mime in ((b"{", "application/json"), (b"{}", "application/json; charset=invalid")):
                invalid = await self.client.post(path + "reset", data=data, headers={"Content-Type": mime})
                self.assertEqual(invalid.status, 400)
                self.assertEqual(await invalid.json(), {"error": "Invalid JSON body"})
            with patch.object(RuntimeTarget, "solve_calibration", side_effect=OSError("disk full")):
                failed = await self.client.post(path + "solve")
                self.assertEqual(failed.status, 502)
                self.assertEqual(await failed.json(), {"error": "Calibration solve failed"})
        await engine.stop()
        for path in (*paths, "/api/devices/missing/mapper/", "/api/displays/display:missing/live/mapper/"):
            for operation in ("pattern", "capture", "reset", "solve"):
                await self.assert_unavailable(await self.client.post(path + operation))

    async def test_mapper_on_capable_device_and_display(self):
        engine = self.app[KEY_RUNTIME]
        client = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        client.return_value.get_status.return_value = {"onOff": 0}
        strand = await engine.add_lan_address("192.0.2.1")
        display = await engine.assemble_display(name="Room", member_ids=[strand.id])
        for target in (strand, display):
            path = f"/api/displays/{target.display_id}/live/mapper/"
            for session, status in (("a", 200), ("b", 409)):
                response = await self.client.post(path + "pattern", json={"arm": True, "session": session})
                self.assertEqual(response.status, status)
            released = await self.client.post(path + "pattern", json={"mode": "release", "session": "a"})
            self.assertEqual(released.status, 200)
            bad = await self.client.post(path + "pattern", json={"mode": "single", "k": 250})
            self.assertEqual(bad.status, 400)
            capture = await self.client.post(path + "capture", json={
                "angle_deg": 0, "points": [{"index": 0, "u": 0.5, "v": 0.5}],
            })
            self.assertEqual(await capture.json(), {"ok": True, "captures": 1})
            solved = await self.client.post(path + "solve")
            self.assertEqual(solved.status, 200)
            self.assertEqual((await solved.json())["led_count"], 250)
            for operation, method in (("pattern", "mapper_show_pattern"), ("reset", "mapper_clear_saved")):
                with patch.object(target._target, method, side_effect=OSError("private detail")):
                    failed = await self.client.post(path + operation, json={"clear_saved": True})
                    self.assertEqual(failed.status, 502)
                    self.assertEqual(await failed.json(), {"error": f"Calibration {operation} failed"})
            self.assertTrue(target._target.map_file.exists())
            reset = await self.client.post(path + "reset", json={"clear_saved": True})
            self.assertEqual(await reset.json(), {"ok": True})
            self.assertFalse(target._target.map_file.exists())

    async def test_replacement_and_shutdown_during_mapper_body_read(self):
        engine = self.app[KEY_RUNTIME]
        read = web.Request.json
        for stopping in (False, True):
            reading, resume = asyncio.Event(), asyncio.Event()

            async def blocked(request):
                reading.set()
                await resume.wait()
                return await read(request)

            with patch.object(web.Request, "json", blocked):
                request = asyncio.create_task(self.client.post("/api/devices/desk/mapper/capture", json={"angle_deg": 0}))
                try:
                    await asyncio.wait_for(reading.wait(), 2)
                    if stopping:
                        await engine.stop()
                    else:
                        await engine.devices["desk"].remove()
                        await engine.add_device({"driver": "virtual", "device_id": "desk", "pixel_count": 5})
                finally:
                    resume.set()
                if stopping:
                    await self.assert_unavailable(await request)
                else:
                    self.assertEqual((await request).status, 404)
                    self.assertFalse((await engine.devices["desk"].map_info())["pending_captures"])

    async def test_queued_mapper_capture_cannot_reach_a_replacement(self):
        engine = self.app[KEY_RUNTIME]
        await engine.assemble_display(name="Room", member_ids=["desk"], local_id="room")
        for kind, key in (("Display", "room"), ("Device", "desk")):
            assembled = kind == "Display"
            base = f"/api/{kind.lower()}s"
            for operation in ("pattern", "capture", "reset", "solve"):
                response = await self.client.post(f"{base}/display:missing/live/mapper/{operation}" if assembled else f"{base}/missing/mapper/{operation}")
                self.assertEqual(response.status, 404)
                self.assertEqual(await response.json(), {"error": f"{kind} not found"})
            owner = (engine.manager.displays["display:" + key] if assembled else engine.manager.devices[key])
            with pause_before_first_lock(owner) as waiting:
                pending = asyncio.create_task(self.client.post(
                    f"{base}/display:{key}/live/mapper/capture" if assembled else f"{base}/{key}/mapper/capture", json={"angle_deg": 45},
                ))
                self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                if assembled:
                    await engine.live_displays["display:" + key].remove()
                    fresh = await engine.assemble_display(name="New room", local_id=key, member_ids=["desk"])
                else:
                    await engine.devices[key].remove()
                    fresh = await engine.add_device({"driver": "virtual", "device_id": key, "pixel_count": 3})
            self.assertEqual((await pending).status, 404)
            self.assertEqual((await fresh.map_info())["pending_captures"], [])

    async def test_device_capture_and_reset_can_wait_for_the_lock_off_the_http_loop(self):
        device = self.app[KEY_RUNTIME].manager.devices["desk"]
        path = "/api/devices/desk"
        for operation, count in (("capture", 1), ("reset", 0)):
            with pause_before_first_lock(device) as waiting:
                request = asyncio.create_task(self.client.post(
                    f"{path}/mapper/{operation}", json={"angle_deg": 15, "points": [{"index": 1}]},
                ))
                self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                response = await asyncio.wait_for(self.client.get(path + "/map"), 1)
                self.assertEqual(len((await response.json())["pending_captures"]), 1 - count)
            self.assertTrue((await (await request).json())["ok"])
            updated = await (await self.client.get(path + "/map")).json()
            self.assertEqual(len(updated["pending_captures"]), count)

    async def test_shutdown_drains_an_accepted_download_without_blocking_http(self):
        await self._drain_download(assembled=False)

    async def test_shutdown_drains_an_accepted_display_download(self):
        await self._drain_download(assembled=True)

    async def _drain_download(self, *, assembled):
        engine = self.app[KEY_RUNTIME]
        device = engine.manager.devices["desk"]
        if assembled:
            room = await engine.assemble_display(name="Room", member_ids=["desk"])
            path, filename = f"/api/displays/{room.display_id}/live", f"{room.id}_unified_3d.xmodel"
        else:
            path, filename = "/api/devices/desk", "desk_3d.xmodel"
        entered, release = threading.Event(), threading.Event()

        def export(points, name):
            entered.set()
            self.assertTrue(release.wait(5))
            return "<custommodel/>"

        with patch("govee_h6870.engine.runtime.export_xlights_xml", export):
            request = asyncio.create_task(self.client.get(path + "/xmodel"))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                # XML generation no longer holds the device or display lock.
                layout = await asyncio.wait_for(self.client.get(path + "/map"), 1)
                self.assertEqual((await layout.json())["led_count"], 2)
                stopping = asyncio.create_task(engine.stop())
                async with asyncio.timeout(2):
                    while engine.running:
                        await asyncio.sleep(0)
                    await self.assert_unavailable(await self.client.get("/api/devices/desk/map"))
                    self.assertFalse(stopping.done())
                    self.assertFalse(device._closed)
            finally:
                release.set()
            response = await request
            await stopping
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "application/xml")
        self.assertEqual(response.headers["Content-Disposition"], f'attachment; filename="{filename}"')
        self.assertEqual(await response.text(), "<custommodel/>")
        self.assertTrue(device._closed)

    async def test_commands_in_body_read_and_requests_after_stop(self):
        engine = self.app[KEY_RUNTIME]
        room = await engine.assemble_display(name="Room", member_ids=["desk"])
        paths = ["/api/devices/desk/command", f"/api/displays/{room.display_id}/live/command"]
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
        for path in ("/api/info", "/api/devices", "/api/displays", "/api/devices/desk/frame", "/ws"):
            await self.assert_unavailable(await self.client.get(path))

    async def test_discover_uses_runtime_and_keeps_the_full_inventory(self):
        engine = self.app[KEY_RUNTIME]
        with patch("govee_h6870.engine.builtin_drivers.discover", return_value=[]) as scan:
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
            ("/api/displays", {}),
            ("/api/devices", {"driver": "virtual", "pixel_count": 2}),
            ("/api/devices", {"ip": "192.0.2.1"}),
            ("/api/devices/reorder", {"device_ids": ["desk"]}),
            ("/api/displays", {"name": "Room", "member_ids": ["desk"]}),
        ):
            await self.assert_unavailable(await self.client.post(path, json=row))
        for path, update in (("/api/devices/desk", self.client.patch), ("/api/displays/display:room", self.client.put)):
            await self.assert_unavailable(await update(path, json={"name": "New"}))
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
        room = await engine.assemble_display(name="Room", member_ids=["desk"])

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
        for path in ("/api/devices", "/api/devices/reorder", "/api/devices/desk/command", "/api/displays"):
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
        room = await engine.assemble_display(name="Room", member_ids=["desk"])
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
                    await second.send_json({"type": "display_command", "display_id": room.display_id, "data": {"on": True}})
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
        room = await engine.assemble_display(name="Room", member_ids=["desk"])
        for depth in (600, 1500):
            body = '{"rgb":' + "[" * depth + "0" + "]" * depth + "}"
            for path in ("/api/devices/desk/command", f"/api/displays/{room.display_id}/live/command"):
                response = await self.client.post(path, data=body, headers={"Content-Type": "application/json"})
                self.assertEqual(response.status, 400)
                self.assertIn("error", await response.json())
        self.assertFalse((await engine.devices["desk"].snapshot())["on"])

        async def broken_handler(request):
            raise RuntimeError("unrelated failure")

        with self.assertRaisesRegex(RuntimeError, "unrelated failure"):
            await runtime_errors(None, broken_handler)
