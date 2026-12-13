"""One persistent Virtual WLED address per engine data directory."""

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from govee_h6870.bridges import BridgeServices, WledBridge
from govee_h6870.bridges.wled import _load_mac
from govee_h6870.engine import EngineConfig, EngineRuntime, atomic_write_json


class TestWledIdentity(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.root / "wled_identity.json"
        self.cfg = EngineConfig(
            data_dir=self.root, auto_discover=False, sendspin_enabled=False, ddp_port=0,
            artnet_port=0, wled_mdns=False, wled_port=0, wled_audiosync_port=0,
        )
        self.enterContext(patch("govee_h6870.bridges.wled.primary_lan_ip", return_value="192.0.2.1"))

    async def test_empty_start_first_device_removal_and_restart_match_mdns(self):
        self.cfg.wled_mdns = True
        azc, service = AsyncMock(), Mock()
        modules = {"zeroconf": Mock(ServiceInfo=service), "zeroconf.asyncio": Mock(AsyncZeroconf=Mock(return_value=azc))}
        with patch.dict(sys.modules, modules):
            async with EngineRuntime(self.cfg) as engine:
                services = BridgeServices(engine, self.cfg)
                self.assertFalse(self.file.exists())
                async with services.running():
                    mac = services.wled.build_info()["mac"]
                    self.assertRegex(mac, r"^02[0-9a-f]{10}$")
                    self.assertEqual(json.loads(self.file.read_text()), {"mac": mac})
                    first = await engine.add_device({"driver": "virtual", "pixel_count": 7, "device_id": "one"})
                    await engine.add_device({"driver": "virtual", "pixel_count": 7, "device_id": "two"})
                    await engine.reorder_devices(["two"])
                    await first.remove()
                    self.assertEqual(services.wled.build_info()["mac"], mac)
                azc.async_unregister_service.assert_awaited_once()
            async with EngineRuntime(self.cfg) as engine, BridgeServices(engine, self.cfg).running():
                self.assertEqual(list(engine.devices), ["two"])
                self.assertEqual(WledBridge(engine.manager).build_info()["mac"], mac)
        self.assertEqual(service.call_count, 2)
        for call in service.call_args_list:
            self.assertEqual(call.kwargs["properties"]["mac"], mac)
            self.assertEqual(call.kwargs["name"], f"wled-{mac[-6:]}._wled._tcp.local.")
            self.assertEqual(call.kwargs["server"], f"govee-h6870-{mac[-6:]}.local.")

    async def test_synchronous_builders_share_identity_but_directories_do_not(self):
        engine = EngineRuntime(self.cfg)
        other = EngineRuntime(EngineConfig(data_dir=self.root / "second", auto_discover=False))
        choices = ["aa01020304", "bb01020304"]
        with patch("govee_h6870.bridges.wled.secrets.token_hex", side_effect=choices):
            results = await asyncio.gather(*(asyncio.to_thread(WledBridge(engine.manager).build_info) for _ in range(4)))
            self.assertEqual({info["mac"] for info in results}, {"02aa01020304"})
            self.assertEqual(WledBridge(other.manager).build_info()["mac"], "02bb01020304")

    async def test_disabled_leaves_storage_alone_and_existing_mac_is_preserved(self):
        self.cfg.wled_enabled = False
        async with EngineRuntime(self.cfg) as engine, BridgeServices(engine, self.cfg).running():
            disabled = WledBridge(engine.manager, enabled=False)
            self.assertEqual(disabled.build_info()["mac"], disabled.build_info()["mac"])
            self.assertFalse(self.file.exists())
        self.cfg.wled_enabled = True
        self.file.write_text('{"mac":"a80102030405"}')
        async with EngineRuntime(self.cfg) as engine:
            services = BridgeServices(engine, self.cfg)
            with patch("govee_h6870.bridges.wled.atomic_write_json", side_effect=AssertionError("rewrote identity")):
                async with services.running():
                    self.assertEqual(services.wled.build_full()["info"]["mac"], "a80102030405")

    async def test_migration_accepts_common_formats_without_touching_the_file(self):
        engine = EngineRuntime(self.cfg)
        with patch("govee_h6870.bridges.wled.atomic_write_json", side_effect=AssertionError("identity changed")):
            for text in ("A80102030405", " a80102030405\n", "A8:01:02:03:04:05", "  a8-01-02-03-04-05 "):
                with self.subTest(text=text):
                    self.file.write_text(json.dumps({"mac": text}))
                    self.assertEqual(WledBridge(engine.manager).build_info()["mac"], "a80102030405")

    async def test_simultaneous_first_writers_use_the_same_published_mac(self):
        # Bypass the in-process bridge lock and force both readers to see a missing file.
        ready = threading.Barrier(2, timeout=3)

        def publish(*args, **kwargs):
            ready.wait()
            atomic_write_json(*args, **kwargs)

        with patch("govee_h6870.bridges.wled.atomic_write_json", side_effect=publish):
            first, second = await asyncio.gather(*(asyncio.to_thread(_load_mac, self.file) for _ in range(2)))
        self.assertEqual(first, second)
        self.assertEqual(json.loads(self.file.read_text())["mac"], first)
        self.assertEqual(list(self.root.iterdir()), [self.file])

    async def test_read_error_does_not_write_and_fallback_matches_mdns_and_http(self):
        self.file.mkdir()
        self.cfg.wled_mdns = True
        azc, service = AsyncMock(), Mock()
        modules = {"zeroconf": Mock(ServiceInfo=service), "zeroconf.asyncio": Mock(AsyncZeroconf=Mock(return_value=azc))}
        async with EngineRuntime(self.cfg) as engine:
            services = BridgeServices(engine, self.cfg)
            app = web.Application()
            services.wled.attach_routes(app)
            with (patch.dict(sys.modules, modules), patch("govee_h6870.bridges.wled.atomic_write_json") as save,
                  self.assertLogs("govee_h6870.bridges.wled", level="WARNING") as log):
                async with services.running(), TestClient(TestServer(app)) as client:
                    async with client.get("/json/info") as reply:
                        mac = (await reply.json())["mac"]
                    self.assertEqual(mac, service.call_args.kwargs["properties"]["mac"])
                    self.assertEqual(mac, services.wled.build_full()["info"]["mac"])
                save.assert_not_called()
            self.assertIn("load", log.output[0])

    async def test_bad_identity_is_repaired_and_storage_failure_keeps_session_stable(self):
        engine = EngineRuntime(self.cfg)
        for invalid in (b"{", b"null", b"[]", b"\xff\xfe", b'{"mac":12}', b'{"mac":"000000000000"}',
                        b'{"mac":"ffffffffffff"}', b'{"mac":"010203040506"}', b'{"mac":"020304"}',
                        b'{"mac":"02-03:04-05-06-07"}', b'{"mac":"a:80102030405"}'):
            self.file.write_bytes(invalid)
            with self.subTest(invalid=invalid), self.assertLogs("govee_h6870.bridges.wled", level="WARNING"):
                mac = WledBridge(engine.manager).build_info()["mac"]
            self.assertRegex(mac, r"^02[0-9a-f]{10}$")
            self.assertEqual(json.loads(self.file.read_text())["mac"], mac)
        self.file.unlink()
        with patch("govee_h6870.bridges.wled.atomic_write_json", side_effect=OSError("read-only")) as save:
            bridge = WledBridge(engine.manager)
            with self.assertLogs("govee_h6870.bridges.wled", level="WARNING"):
                mac = bridge.build_info()["mac"]
            self.assertEqual(bridge.build_info()["mac"], mac)
            save.assert_called_once()
