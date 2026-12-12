"""Exercise bridge ordering and partial startup without opening listeners."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

from govee_h6870.bridges import BridgeServices
from govee_h6870.engine import EngineConfig, EngineRuntime
from govee_h6870.engine.server import KEY_DDP_RX, KEY_MANAGER, KEY_RUNTIME, KEY_SENDSPIN, KEY_WLED, create_app


class TestBridgeServices(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.config = EngineConfig(
            data_dir=Path(tmp), auto_discover=False, ddp_port=0, artnet_port=0,
            wled_port=0, wled_audiosync_port=0, wled_mdns=False, sendspin_enabled=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 37}],
        )

    async def test_http_host_owns_runtime_outside_the_bridge_lifetime(self):
        app = create_app(self.config)
        runtime = app[KEY_RUNTIME]
        manager = app[KEY_MANAGER]
        self.assertIs(manager, runtime.manager)
        receiver, sendspin, wled = app[KEY_DDP_RX], app[KEY_SENDSPIN], app[KEY_WLED]
        order = []
        loop_thread = threading.get_ident()

        def record(step):
            self.assertTrue(runtime.running)
            self.assertIn("desk", manager.devices)
            self.assertFalse(manager.devices["desk"]._closed)
            order.append(step)

        def stop_receiver():
            self.assertNotEqual(threading.get_ident(), loop_thread)
            record("ddp stop")

        receiver.start = lambda: record("ddp start")
        receiver.stop = stop_receiver
        sendspin.start = lambda: record("sendspin start")
        sendspin.stop = AsyncMock(side_effect=lambda: record("sendspin stop"))
        wled.start = AsyncMock(side_effect=lambda: record("wled start"))
        wled.stop = AsyncMock(side_effect=lambda: record("wled stop"))
        app.freeze()
        await app.startup()
        await app.cleanup()
        self.assertFalse(runtime.running)
        self.assertTrue(manager.devices["desk"]._closed)
        self.assertEqual(order, ["ddp start", "sendspin start", "wled start",
                                 "wled stop", "sendspin stop", "ddp stop"])

    async def test_partial_startup_unwinds_started_services_and_devices(self):
        app = create_app(self.config)
        receiver, sendspin, wled = app[KEY_DDP_RX], app[KEY_SENDSPIN], app[KEY_WLED]
        receiver.stop = Mock()
        sendspin.start = Mock(side_effect=OSError("sendspin failed"))
        sendspin.stop = AsyncMock()
        wled.start = AsyncMock()
        wled.stop = AsyncMock()
        app.freeze()
        with self.assertRaisesRegex(OSError, "sendspin failed"):
            await app.startup()
        await app.cleanup()
        receiver.stop.assert_called_once_with()
        sendspin.stop.assert_awaited_once_with()
        wled.start.assert_not_awaited()
        wled.stop.assert_not_awaited()
        self.assertTrue(app[KEY_MANAGER].devices["desk"]._closed)
        self.assertFalse(app[KEY_RUNTIME].running)

    async def test_shutdown_error_does_not_skip_other_bridges(self):
        async with EngineRuntime(self.config) as runtime:
            bridges = BridgeServices(runtime.manager, self.config)
            bridges.ddp.stop = Mock()
            bridges.sendspin.stop = AsyncMock()
            bridges.wled.stop = AsyncMock(side_effect=OSError("stop failed"))
            with self.assertRaisesRegex(OSError, "stop failed"):
                async with bridges.running():
                    pass
            bridges.ddp.stop.assert_called_once_with()
            bridges.sendspin.stop.assert_awaited_once_with()
            with self.assertRaises(RuntimeError):
                async with bridges.running():
                    self.fail("Bridge services started twice")

    async def test_wled_releases_resources_on_partial_bind_and_release_failure(self):
        self.config.wled_audiosync_port = 11988
        async with EngineRuntime(self.config) as runtime:
            wled = BridgeServices(runtime.manager, self.config).wled
            with patch("govee_h6870.bridges.wled.socket.socket") as sock:
                sock.return_value.bind.side_effect = OSError("busy")
                with self.assertLogs("govee_h6870.bridges.wled", level="WARNING"):
                    await wled.start()
                sock.return_value.close.assert_called_once_with()
            runner = wled._runner = AsyncMock()
            zeroconf = wled._azc = AsyncMock()
            wled._svc_info = Mock()
            zeroconf.async_unregister_service.side_effect = OSError("offline")
            wled._render_task = asyncio.create_task(asyncio.sleep(0))
            with patch.object(runtime.manager, "release_source", side_effect=OSError("release failed")):
                with self.assertRaisesRegex(OSError, "release failed"):
                    await wled.stop()
            zeroconf.async_close.assert_awaited_once()
            runner.cleanup.assert_awaited_once()

    async def test_designer_prefers_sendspin_then_wled_then_idle(self):
        async with EngineRuntime(self.config) as runtime:
            bridges = BridgeServices(runtime.manager, self.config)
            self.assertEqual(bridges.live_audio()[0], "idle")
            bridges.wled._on_audiosync_packet({"fft": [0.5] * 16, "sample_smth": 100, "sample_peak": 0})
            source, sample = bridges.live_audio()
            self.assertEqual((source, sample.bass), ("wled", 0.5))
            bridges.sendspin.streaming = True
            self.assertEqual(bridges.live_audio(), ("sendspin", bridges.sendspin.audio))
