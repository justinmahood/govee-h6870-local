"""The browser UI can be hosted without starting an engine or any bridges."""

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from govee_h6870.server.ui import STATIC_DIR, attach_ui


class TestServerUI(AioHTTPTestCase):
    async def get_application(self):
        app = web.Application()
        attach_ui(app)
        return app

    async def test_packaged_files_and_ingress_relative_urls(self):
        index = await self.client.get("/")
        self.assertEqual(index.content_type, "text/html")
        self.assertEqual(index.headers["Cache-Control"], "no-cache")
        html = await index.text()
        self.assertEqual(html, (STATIC_DIR / "index.html").read_text(encoding="utf-8"))
        for name in ("styles.css", "light_commands.js", "app.js", "mapper_live.js"):
            with self.subTest(name=name):
                self.assertIn(f"./static/{name}", html)
                response = await self.client.get(f"/static/{name}")
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-cache")
                expected = "text/css" if name.endswith(".css") else "application/javascript"
                self.assertEqual(response.content_type, expected)
                self.assertEqual(await response.read(), (STATIC_DIR / name).read_bytes())

    async def test_ui_does_not_install_engine_routes(self):
        for path in ("/api/info", "/ws", "/json", "/static/missing.js", "/static/..%2Fui.py"):
            with self.subTest(path=path):
                self.assertEqual((await self.client.get(path)).status, 404)
