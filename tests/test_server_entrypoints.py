"""Launch and compatibility contracts for the bundled server."""

from pathlib import Path
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest

from aiohttp.test_utils import TestClient, TestServer

from govee_h6870 import server
from govee_h6870.engine import EngineConfig, server as legacy

ROOT = Path(__file__).resolve().parent.parent


class TestServerImports(unittest.TestCase):
    def test_public_factory_and_app_keys_have_one_identity(self):
        for name in (
            "KEY_CONFIG", "KEY_DDP_RX", "KEY_HA_SPEECH", "KEY_MANAGER", "KEY_OPTIONS", "KEY_RUNTIME",
            "KEY_SENDSPIN", "KEY_WLED", "STATIC_DIR", "VERSION", "create_app", "load_options", "main", "runtime_errors",
        ):
            with self.subTest(name=name):
                self.assertIs(getattr(server, name), getattr(legacy, name))

    def test_importing_the_server_does_not_configure_the_host_or_load_the_legacy_entrypoint(self):
        check = dedent("""
            import logging
            import sys
            root = logging.getLogger()
            before = (root.level, list(root.handlers))
            from govee_h6870.server import create_app
            assert (root.level, root.handlers) == before
            assert "govee_h6870.engine.server" not in sys.modules
            assert "homeassistant" not in sys.modules
        """)
        subprocess.run([sys.executable, "-B", "-c", check], cwd=ROOT, check=True)

    def test_old_and_new_module_launchers_accept_the_same_options(self):
        def help_text(module):
            return subprocess.check_output(
                [sys.executable, "-B", "-m", module, "--help"], cwd=ROOT, text=True,
            )

        current = help_text("govee_h6870.server")
        self.assertIn("govee-h6870-server", current)
        self.assertIn("--no-discover", current)
        self.assertEqual(current, help_text("govee_h6870.engine.server"))


class TestLegacyApplication(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_factory_serves_the_new_ui_and_owns_one_runtime(self):
        config = EngineConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())),
            auto_discover=False, ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 4}],
        )
        app = legacy.create_app(config)
        runtime = app[server.KEY_RUNTIME]
        self.assertIs(app[legacy.KEY_MANAGER], runtime.manager)
        self.assertFalse(runtime.running)
        async with TestClient(TestServer(app)) as client:
            self.assertTrue(runtime.running)
            self.assertEqual((await client.get("/")).status, 200)
            info = await (await client.get("/api/info")).json()
            self.assertEqual(info["devices"][0]["id"], "desk")
            async with client.ws_connect("/ws") as ws:
                self.assertEqual((await ws.receive_json())["devices"], info["devices"])
        self.assertFalse(runtime.running)
