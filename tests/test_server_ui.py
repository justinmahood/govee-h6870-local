"""The browser UI can be hosted without starting an engine or any bridges."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from wavefront.server.ui import STATIC_DIR, attach_ui


class TestServerUI(AioHTTPTestCase):
    async def get_application(self):
        app = web.Application()
        attach_ui(app)
        return app

    async def test_packaged_files_and_ingress_relative_urls(self):
        from wavefront.engine import server as legacy

        self.assertIs(legacy.STATIC_DIR, STATIC_DIR)
        index = await self.client.get("/advanced")
        self.assertEqual(index.status, 200)
        self.assertEqual(index.content_type, "text/html")
        self.assertEqual(index.headers["Cache-Control"], "no-cache")
        html = await index.text()
        self.assertEqual(html, (STATIC_DIR / "index.html").read_text(encoding="utf-8"))
        for name in ("styles.css", "light_commands.js", "driver_setup.js", "position_editor.js", "displays.js", "music_targets.js", "spaces.js", "app.js", "mapper_live.js"):
            with self.subTest(name=name):
                self.assertIn(f"./static/{name}", html)
                response = await self.client.get(f"/static/{name}")
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-cache")
                expected = "text/css" if name.endswith(".css") else "application/javascript"
                self.assertEqual(response.content_type, expected)
                self.assertEqual(await response.read(), (STATIC_DIR / name).read_bytes())

    async def test_home_uses_ingress_relative_assets_and_links(self):
        page = await self.client.get("/")
        self.assertEqual(page.content_type, "text/html")
        html = await page.text()
        self.assertEqual(html, await (await self.client.get("/home")).text())
        self.assertIn('href="./advanced#playback"', html)
        self.assertIn('href="#setup"', html)
        self.assertIn('href="#music"', html)
        self.assertNotIn('id="devSelect"', html)
        advanced = await (await self.client.get("/?target=display%3Atree")).text()
        self.assertEqual(advanced, await (await self.client.get("/advanced")).text())
        self.assertIn('href="./home"', advanced)
        for name in ("home.css", "home.js", "home_stage.js", "home_library.js", "position_editor.js",
                     "mapper_live.js", "home_scan.js", "home_survey.js", "home_layout.js",
                     "home_navigation.js", "home_looks.js", "home_lights.js", "home_display.js"):
            self.assertIn(f"./static/{name}", html)
            response = await self.client.get("/static/" + name)
            self.assertEqual(await response.read(), (STATIC_DIR / name).read_bytes())
        self.assertEqual((await self.client.get("/static/home.html")).status, 404)

    async def test_current_state_is_an_opt_in_page_with_relative_assets(self):
        page = await self.client.get("/next?target=space%3Aholiday")
        self.assertEqual(page.content_type, "text/html")
        self.assertEqual(page.headers["Cache-Control"], "no-cache")
        html = await page.text()
        self.assertEqual(html, (STATIC_DIR / "current.html").read_text(encoding="utf-8"))
        self.assertNotIn("./static/home.js", html)
        self.assertNotIn("./static/app.js", html)
        for name in ("current.css", "control.js", "home_stage.js", "current_state.js",
                     "current_connection.js", "current_stage.js", "home_library.js", "current_commands.js",
                     "current_music.js", "current_editor.js", "current.js"):
            with self.subTest(asset=name):
                self.assertIn(f"./static/{name}", html)
                response = await self.client.get(f"/static/{name}")
                self.assertEqual(response.status, 200)
                self.assertEqual(await response.read(), (STATIC_DIR / name).read_bytes())

    async def test_ui_does_not_install_engine_routes(self):
        for path in ("/api/info", "/ws", "/json", "/static/missing.js", "/static/index.html"):
            with self.subTest(path=path):
                self.assertEqual((await self.client.get(path)).status, 404)

    async def test_invalid_filenames_return_not_found(self):
        for filename in ("app.js%00", "app%00.js", "a" * 300 + ".js"):
            with self.subTest(filename=filename):
                response = await self.client.get(f"/static/{filename}")
                self.assertEqual(response.status, 404)

    async def test_only_regular_files_in_the_asset_directory_are_served(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        assets = root / "static"
        (assets / "nested").mkdir(parents=True)
        (assets / "nested" / "child.js").write_text("nested")
        (root / "outside.js").write_text("outside")
        (assets / "link.js").symlink_to(root / "outside.js")
        (assets / "ok.js").write_text("local")
        with patch("wavefront.server.ui.STATIC_DIR", assets):
            self.assertEqual(await (await self.client.get("/static/ok.js")).text(), "local")
            for filename in ("..%2Foutside.js", "..%5Coutside.js", "link.js", "nested%2Fchild.js"):
                with self.subTest(filename=filename):
                    self.assertEqual((await self.client.get(f"/static/{filename}")).status, 404)


if __name__ == "__main__":
    unittest.main()
