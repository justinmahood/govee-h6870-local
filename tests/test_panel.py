"""Run the Home Assistant web panel against a controlled upstream."""

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

from apps.panel.panel import check_connection, create_panel


class TestPanelStaging(TestCase):
    def test_non_root_panel_can_read_assets_staged_with_private_umask(self):
        script = Path(__file__).resolve().parents[1] / "apps/panel/stage.sh"
        with TemporaryDirectory() as folder:
            dest = Path(folder)
            subprocess.run(["bash", str(script), str(dest)], umask=0o077, check=True)
            static = dest / "static"
            self.assertTrue((static / "home_layout.js").is_file())
            for path in (dest / "panel.py", dest / "ui.py", dest / "icon.png", static, *static.rglob("*")):
                required = 0o005 if path.is_dir() else 0o004
                self.assertEqual(path.stat().st_mode & required, required, path.name)


class TestPanel(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []

        async def api(req):
            self.calls.append((req.method, req.path_qs, req.headers, await req.read()))
            if req.path == "/api/info":
                return web.json_response({"live_displays": []})
            if req.path.endswith("preview"):
                return web.Response(body=b"\x00\xff\x03", headers={"Content-Disposition": "inline"})
            return web.json_response({"error": "Changed"}, status=409)

        async def websocket(req):
            ws = web.WebSocketResponse()
            await ws.prepare(req)
            await ws.send_json({"type": "snapshot", "path": req.path})
            async for msg in ws:
                await ws.send_bytes(msg.data.encode())
            return ws

        engine = web.Application()
        engine.router.add_route("*", "/api/{path:.*}", api)
        engine.router.add_get("/ws", websocket)
        engine.router.add_get("/ws/{path}", websocket)
        self.engine = TestServer(engine)
        await self.engine.start_server()
        self.addAsyncCleanup(self.engine.close)
        self.origin = str(self.engine.make_url("/")).rstrip("/")
        self.panel = TestClient(TestServer(create_panel(self.origin, "127.0.0.1")))
        await self.panel.start_server()
        self.addAsyncCleanup(self.panel.close)

    async def test_startup_diagnostic_is_read_only(self):
        async with ClientSession() as client:
            self.assertTrue(await check_connection(client, self.origin))
            self.assertFalse(await check_connection(client, self.origin + "/unavailable"))
        self.assertEqual([(m, path) for m, path, _, _ in self.calls], [("GET", "/api/info")])

    async def test_supervisor_peer_only(self):
        async with TestClient(TestServer(create_panel(self.origin))) as panel:
            for path in ("/", "/api/info", "/ws", "/static/current.js"):
                response = await panel.get(path, headers={"X-Forwarded-For": "172.30.32.2"})
                self.assertEqual(response.status, 403)
            self.assertEqual(self.calls, [])

    async def test_workspace_documents_and_assets_do_not_need_an_engine(self):
        for path in ("/", "/next?tab=library", "/next?tab=maps", "/next?target=display%3Atree"):
            page = await (await self.panel.get(path)).text()
            self.assertIn('id="maps"', page)
            self.assertIn('id="studio"', page)
            self.assertNotIn('href="./advanced', page)
        for tool in ("mapper", "devices", "inputs", "speech", "designer", "displays", "stream",
                     "spaces", "new-space", "destinations", "playback", "scenes"):
            page = await (await self.panel.get("/next?tool=" + tool)).text()
            self.assertIn("./static/workspace_nav.js", page)
        for name in ("workspace.css", "workspace_nav.js", "workspace_library.js", "workspace_maps.js",
                     "layout_dialogs.css", "workspace_nav.css"):
            self.assertEqual((await self.panel.get("/static/" + name)).status, 200)
        for path in ("/advanced", "/home", "/static/index.html", "/config", "/ws/unknown"):
            self.assertEqual((await self.panel.get(path)).status, 404)
        self.assertEqual(self.calls, [])

    async def test_guarded_write_preserves_failure_and_never_forwards_session_headers(self):
        response = await self.panel.patch("/api/playback", data=b'{"session_id":"original"}', headers={
            "Content-Type": "application/json", "Cookie": "session=private", "Authorization": "Bearer test",
            "X-Ingress-Path": "/private", "X-Remote-User-Name": "name"})
        self.assertEqual(response.status, 409)
        self.assertEqual((await response.json())["error"], "Changed")
        self.assertEqual(len(self.calls), 1)
        method, url, headers, body = self.calls[0]
        self.assertEqual((method, url, body), ("PATCH", "/api/playback", b'{"session_id":"original"}'))
        for name in ("Cookie", "Authorization", "X-Ingress-Path", "X-Remote-User-Name"):
            self.assertNotIn(name, headers)

    async def test_preview_and_websockets(self):
        response = await self.panel.post("/api/spaces/preview?revision=1", json={"space_id": "room"})
        self.assertEqual(await response.read(), b"\x00\xff\x03")
        self.assertIn("revision=1", self.calls[0][1])
        self.assertEqual(response.headers["Content-Disposition"], "inline")
        for path in ("/ws", "/ws/designer", "/ws/mapper"):
            async with self.panel.ws_connect(path) as ws:
                self.assertEqual((await ws.receive_json(timeout=2))["path"], path)
                await ws.send_str("frame")
                self.assertEqual(await ws.receive_bytes(timeout=2), b"frame")
