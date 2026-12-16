"""Launch and compatibility contracts for the bundled server."""

from pathlib import Path
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from govee_h6870 import server
from govee_h6870.engine import EngineConfig, server as legacy

ROOT = Path(__file__).resolve().parent.parent


class TestServerImports(unittest.TestCase):
    def test_public_factory_and_app_keys_have_one_identity(self):
        self.assertEqual(server.__all__, legacy.__all__)
        for name in (
            "KEY_CONFIG", "KEY_DDP_RX", "KEY_HA_SPEECH", "KEY_MANAGER", "KEY_OPTIONS", "KEY_RUNTIME",
            "KEY_SENDSPIN", "KEY_WLED", "STATIC_DIR", "VERSION", "create_app", "load_options", "main", "runtime_errors",
        ):
            with self.subTest(name=name):
                self.assertIs(getattr(server, name), getattr(legacy, name))

    def test_ui_import_is_independent_of_the_application(self):
        check = dedent("""
            import sys
            from govee_h6870.server.ui import STATIC_DIR
            from govee_h6870 import server
            assert server.STATIC_DIR is STATIC_DIR
            for name in ("engine", "bridges", "server.app"):
                assert f"govee_h6870.{name}" not in sys.modules, name
        """)
        subprocess.run([sys.executable, "-B", "-c", check], cwd=ROOT, check=True)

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
            import govee_h6870.engine.server
            assert (root.level, root.handlers) == before
        """)
        subprocess.run([sys.executable, "-B", "-c", check], cwd=ROOT, check=True)

    def test_main_logs_config_warnings_and_runs_the_configured_app(self):
        check = dedent("""
            import logging
            import os
            import tempfile
            from unittest.mock import patch
            from govee_h6870 import server

            root = logging.getLogger()
            with tempfile.TemporaryDirectory() as tmp, patch("aiohttp.web.run_app") as run:
                args = ["--config", tmp + "/options.json", "--data-dir", tmp,
                        "--host", "127.0.0.1", "--port", "8765", "--no-discover",
                        "--no-sendspin", "--no-wled", "--ddp-port", "0", "--artnet-port", "0"]
                with patch.dict(os.environ, {"H6870_API_PORT": "invalid"}, clear=True):
                    server.main(args)
                    assert root.level == logging.INFO
                    run.assert_called_once()
                    app, = run.call_args.args
                    assert app[server.KEY_CONFIG].api_port == 8765
                    assert app[server.KEY_OPTIONS] == app[server.KEY_CONFIG].to_dict()
                    assert app[server.KEY_MANAGER].options == app[server.KEY_CONFIG].runtime_config().to_dict()
                    assert "api_port" not in app[server.KEY_MANAGER].options
                    assert run.call_args.kwargs == {"host": "127.0.0.1", "port": 8765, "print": None}

                    handler = logging.NullHandler()
                    root.handlers[:] = [handler]
                    root.setLevel(logging.ERROR)
                    server.main(args)
                    assert root.handlers == [handler] and root.level == logging.ERROR
        """)
        result = subprocess.run(
            [sys.executable, "-B", "-c", check], cwd=ROOT, check=True, text=True, stderr=subprocess.PIPE,
        )
        self.assertIn("[WARNING] govee_h6870.engine.config: Ignoring invalid H6870_API_PORT", result.stderr)

    def test_old_and_new_module_launchers_accept_the_same_options(self):
        def help_text(module):
            return subprocess.check_output(
                [sys.executable, "-B", "-W", "error", "-m", module, "--help"], cwd=ROOT, text=True,
            )

        current = help_text("govee_h6870.server")
        self.assertIn("govee-h6870-server", current)
        self.assertIn("--no-discover", current)
        self.assertEqual(current, help_text("govee_h6870.engine.server"))


class TestLegacyApplication(unittest.IsolatedAsyncioTestCase):
    def test_data_directory_override_and_nested_settings_are_independent(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for kind in ("mapping", "config", "sources"):
            with self.subTest(kind=kind):
                pins = [4]
                row = {"driver": "panel", "device_id": "wall", "options": {"pins": pins}}
                original = EngineConfig(data_dir=root / "old", devices=[row])
                options = {"mapping": {"devices": [row]}, "config": original, "sources": None}[kind]
                override = root / kind
                with patch.object(EngineConfig, "from_sources", return_value=original):
                    app = server.create_app(options, data_dir=override)
                cfg, full, manager = app[server.KEY_CONFIG], app[server.KEY_OPTIONS], app[server.KEY_MANAGER]
                self.assertEqual(cfg.data_dir, override)
                self.assertEqual(full["data_dir"], str(override))
                self.assertEqual(manager.data_dir, override)
                self.assertEqual(manager.options["data_dir"], str(override))
                self.assertEqual(original.data_dir, root / "old")
                copies = [pins, cfg.devices[0]["options"]["pins"], full["devices"][0]["options"]["pins"],
                          manager.options["devices"][0]["options"]["pins"]]
                for index, values in enumerate(copies):
                    values.append(index)
                self.assertEqual(copies, [[4, 0], [4, 1], [4, 2], [4, 3]])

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
            self.assertEqual(info["live_displays"][0]["local_id"], "desk")
            async with client.ws_connect("/ws") as ws:
                self.assertEqual((await ws.receive_json())["live_displays"], info["live_displays"])
                response = await client.post("/api/devices/desk/command", json={"on": True, "rgb": [4, 8, 12]})
                self.assertEqual(response.status, 200)
                event = await ws.receive_json(timeout=3)
                self.assertEqual(event["type"], "live_display_update")
                self.assertEqual(event["display"]["local_id"], "desk")
                self.assertEqual(event["display"]["rgb"], [4, 8, 12])
        self.assertFalse(runtime.running)


if __name__ == "__main__":
    unittest.main()
