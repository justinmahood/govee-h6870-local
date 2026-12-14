"""Exercise bridge ordering and partial startup with mocks and loopback HTTP."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from govee_h6870.bridges import BridgeConfig, BridgeServices, DdpArtnetReceiver, WledBridge
from govee_h6870.engine import AudioInput, DeviceManager, EngineConfig, EngineNotRunningError, EngineRuntime
from govee_h6870.server import KEY_DDP_RX, KEY_MANAGER, KEY_RUNTIME, KEY_SENDSPIN, KEY_WLED, create_app
from govee_h6870.rendering.audio_features import AudioState


class TestReceiver(unittest.TestCase):
    def test_bind_and_partial_startup_failures_close_sockets(self):
        receiver = DdpArtnetReceiver(Mock(spec=DeviceManager))
        first, second = Mock(), Mock()
        second.bind.side_effect = OverflowError("port out of range")
        with patch("govee_h6870.bridges.ddp.socket.socket", side_effect=[first, second]):
            with self.assertRaises(OverflowError):
                receiver.start()
        first.close.assert_called_once()
        second.close.assert_called_once()

        sock = Mock()
        receiver.artnet_port = 0
        with patch("govee_h6870.bridges.ddp.socket.socket", return_value=sock):
            sock.bind.side_effect = OSError("busy")
            with self.assertLogs("govee_h6870.bridges.ddp", level="WARNING"):
                receiver.start()
            sock.close.assert_called_once()
            sock.reset_mock()
            sock.bind.side_effect = None
            with patch.object(threading.Thread, "start", side_effect=RuntimeError("cannot start")):
                with self.assertRaisesRegex(RuntimeError, "cannot start"):
                    receiver.start()
            sock.close.assert_called_once()

    def test_continuously_readable_socket_observes_stop(self):
        receiver = DdpArtnetReceiver(Mock(spec=DeviceManager), artnet_port=0)
        sock = Mock()
        entered = threading.Event()
        packet = (b"packet", ("192.0.2.1", 4048))
        # Bound the simulated flood so a missing stop check fails without hanging.
        sock.recvfrom.side_effect = [packet] * 10 + [BlockingIOError()]

        def process(*args):
            entered.set()
            receiver._stop.wait(2)

        receiver._handle_ddp = process
        with patch("govee_h6870.bridges.ddp._make_udp_socket", return_value=sock), \
                patch("govee_h6870.bridges.ddp.select.select", return_value=([sock], [], [])):
            receiver.start()
            try:
                self.assertTrue(entered.wait(2))
            finally:
                receiver.stop()
        self.assertFalse(receiver._thread.is_alive())
        sock.recvfrom.assert_called_once()
        sock.close.assert_called_once()


class TestBridgeServices(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.config = EngineConfig(
            data_dir=Path(tmp), auto_discover=False, ddp_port=0, artnet_port=0,
            wled_port=0, wled_audiosync_port=0, wled_mdns=False, sendspin_enabled=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 37}],
        )

    def test_bridge_config_validates_before_reserving_inputs(self):
        for name in ("ddp_port", "artnet_port", "wled_port", "wled_fallback_port", "wled_audiosync_port"):
            for value, error in ((True, TypeError), ("80", TypeError), (-1, ValueError), (65536, ValueError)):
                with self.subTest(name=name, value=value), self.assertRaisesRegex(error, name):
                    BridgeConfig(**{name: value})
            self.assertEqual(getattr(BridgeConfig(**{name: 65535}), name), 65535)
        for name, value in (("sendspin_enabled", 1), ("wled_enabled", "false"), ("wled_mdns", 0),
                            ("sendspin_latency_ms", False), ("sendspin_data_dir", "/tmp"),
                            ("sendspin_name", 7), ("sendspin_url", None)):
            with self.subTest(name=name), self.assertRaisesRegex(TypeError, name):
                BridgeConfig(**{name: value})

    def test_manager_defaults_and_explicit_sendspin_directory(self):
        manager = DeviceManager({}, self.config.data_dir)
        self.addCleanup(manager.close_all)
        self.assertEqual(BridgeServices(manager, BridgeConfig()).sendspin.data_dir, manager.data_dir)
        chosen = manager.data_dir / "pairing"
        services = BridgeServices(manager, BridgeConfig(sendspin_data_dir=chosen))
        self.assertEqual(services.sendspin.data_dir, chosen)
        for ddp, audio in ((4048, 0), (0, 11988)):
            cfg = BridgeConfig(wled_enabled=True, ddp_port=ddp, wled_audiosync_port=audio)
            view = BridgeServices(manager, cfg).wled.build_cfg()
            self.assertIs(view["if"]["live"]["en"], bool(ddp))
            self.assertIs(view["um"]["AudioReactive"]["enabled"], bool(audio))

    def test_flat_host_options_are_preserved_when_constructing_bridges(self):
        cfg = EngineConfig(
            data_dir=self.config.data_dir, api_port=8899, ddp_port=4011, artnet_port=6012,
            sendspin_enabled=True, sendspin_url="ws://localhost:9900", sendspin_name="Test",
            sendspin_latency_ms=-100, wled_enabled=True, wled_port=8001, wled_mdns=True,
            wled_audiosync_port=12000,
        )
        expected = BridgeConfig(
            ddp_port=4011, artnet_port=6012, sendspin_enabled=True, sendspin_url="ws://localhost:9900",
            sendspin_name="Test", sendspin_latency_ms=-100, sendspin_data_dir=cfg.data_dir,
            wled_enabled=True, wled_port=8001, wled_fallback_port=8899, wled_audiosync_port=12000, wled_mdns=True,
        )
        self.assertEqual(BridgeConfig.from_engine_config(cfg), expected)
        app = create_app(cfg)
        cfg.api_port = 9000
        self.assertEqual(app[KEY_DDP_RX].artnet_port, 6012)
        self.assertEqual(app[KEY_WLED].ddp_port, 4011)
        self.assertEqual(app[KEY_WLED].active_port, 8899)
        self.assertTrue(app[KEY_WLED].mdns_enabled)
        self.assertTrue(app[KEY_SENDSPIN].enabled)
        self.assertEqual(app[KEY_SENDSPIN].latency_ms, -100)
        self.assertEqual(app[KEY_SENDSPIN].data_dir, cfg.data_dir)

    async def test_embedded_defaults_reserve_no_inputs_or_listeners(self):
        async with EngineRuntime(self.config.runtime_config()) as runtime:
            services = BridgeServices(runtime, BridgeConfig())
            self.assertEqual(services.sendspin.data_dir, runtime.data_dir)
            app = web.Application()
            services.attach_routes(app)
            self.assertEqual(len(app.router.routes()), 0)
            with patch("socket.socket", side_effect=AssertionError("unexpected listener")):
                async with services.running(), runtime.audio_input(), runtime.audio_input("wled_audiosync"):
                    async with runtime.pixel_input() as pixels:
                        self.assertEqual(pixels.targets()[0].pixel_count, 37)
            self.assertFalse((runtime.data_dir / "wled_identity.json").exists())

    async def test_embedded_wled_routes_keep_host_root_and_skip_mdns_without_a_port(self):
        async def root(_request):
            return web.Response(text="custom host")

        async with EngineRuntime(self.config.runtime_config()) as runtime:
            app = web.Application()
            app.router.add_get("/", root)
            services = BridgeServices(runtime, BridgeConfig(wled_enabled=True, wled_mdns=True))
            services.attach_routes(app)
            services.wled._start_mdns = AsyncMock()
            async with services.running(), TestClient(TestServer(app)) as client:
                services.wled._start_mdns.assert_not_awaited()
                self.assertEqual(await (await client.get("/")).text(), "custom host")
                state = await (await client.get("/json/state")).json()
                self.assertEqual(state["seg"][0]["len"], 37)
                cfg = await (await client.get("/json/cfg")).json()
                self.assertFalse(cfg["if"]["live"]["en"])
                self.assertFalse(cfg["um"]["AudioReactive"]["enabled"])

    async def test_mdns_uses_host_port_without_binding_it_twice(self):
        async with EngineRuntime(self.config) as runtime:
            for port in (0, 8099):
                cfg = BridgeConfig(wled_enabled=True, wled_mdns=True, wled_port=port, wled_fallback_port=8099)
                services = BridgeServices(runtime, cfg)
                wled = services.wled
                with self.subTest(port=port), patch("aiohttp.web.AppRunner") as bind, patch.object(
                    wled, "_start_mdns", new_callable=AsyncMock,
                ) as advertise:
                    async with services.running():
                        self.assertEqual(wled.active_port, 8099)
                        advertise.assert_awaited_once()
                        bind.assert_not_called()

    async def test_dedicated_bind_failure_only_advertises_an_available_fallback(self):
        async with EngineRuntime(self.config) as runtime:
            for fallback in (0, 8099):
                cfg = BridgeConfig(wled_enabled=True, wled_mdns=True, wled_port=80, wled_fallback_port=fallback)
                services = BridgeServices(runtime, cfg)
                wled = services.wled
                site = AsyncMock()
                site.start.side_effect = OSError("busy")
                with (
                    self.subTest(fallback=fallback),
                    patch("aiohttp.web.AppRunner", return_value=AsyncMock()),
                    patch("aiohttp.web.TCPSite", return_value=site),
                    patch.object(wled, "_start_mdns", new_callable=AsyncMock) as advertise,
                    self.assertLogs("govee_h6870.bridges.wled", level="INFO") as logs,
                ):
                    async with services.running():
                        self.assertEqual(wled.active_port, fallback)
                        if fallback:
                            advertise.assert_awaited_once()
                            self.assertIn("using host port 8099", " ".join(logs.output))
                        else:
                            advertise.assert_not_awaited()
                            self.assertIn("Skipping WLED mDNS", " ".join(logs.output))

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

    async def test_status_notifications_for_runtime_and_standalone_hosts(self):
        async with EngineRuntime(self.config) as engine, asyncio.timeout(4):
            for host in (engine, engine.manager):
                with self.subTest(host=type(host).__name__):
                    services = BridgeServices(host, self.config)
                    primary, wled = services.sendspin, services.wled
                    primary.pairing_token = "private"
                    async with engine.events() as events:
                        await anext(events)
                        await asyncio.to_thread(primary._on_metadata, SimpleNamespace(
                            metadata=SimpleNamespace(title="Music", artist="Band"),
                        ))
                        event = await anext(events)
                        self.assertEqual(event, {"type": "sendspin_status", "sendspin": primary.status_dict()})
                        self.assertNotIn("pairing_token", event["sendspin"])
                        self.assertEqual(event["sendspin"]["title"], "Music")
                        wled._on_audiosync_packet({"fft": [.5] * 16, "sample_smth": 80, "sample_peak": 0})
                        self.assertEqual(await anext(events), {"type": "wled_status", "wled": wled.status_dict()})
                        status = services.status()
                        status["sendspin"]["visualizers"].clear()
                        self.assertTrue(services.status()["sendspin"]["visualizers"])
                        self.assertNotIn("pairing_token", services.status()["sendspin"])

    async def test_sendspin_publishes_stream_transitions_once_per_stream(self):
        async with EngineRuntime(self.config) as engine, engine.events() as events, asyncio.timeout(3):
            await anext(events)
            primary = BridgeServices(engine, self.config).sendspin
            primary._client = SimpleNamespace(is_time_synchronized=lambda: False, now_us=lambda: 15)
            primary._on_visualizer_frames([])
            self.assertFalse(primary.streaming)
            for _ in range(10):
                primary._on_visualizer_frames([object()])
            self.assertTrue((await anext(events))["sendspin"]["streaming"])
            for state in ("paused", "stopped"):
                primary._on_group_update(SimpleNamespace(playback_state=state))
                primary._on_stream_end(None)
                self.assertTrue(primary._release_pending)
                primary._on_visualizer_frames([object()])
                self.assertFalse(primary._release_pending)
                self.assertFalse((await anext(events))["sendspin"]["streaming"])
                self.assertTrue((await anext(events))["sendspin"]["streaming"])

    async def test_sendspin_disconnect_ignores_queued_frames_and_publishes_once(self):
        async with EngineRuntime(self.config) as engine, engine.events() as events, asyncio.timeout(3):
            await anext(events)
            primary = BridgeServices(engine, self.config).sendspin

            async def disconnect():
                await asyncio.sleep(0)
                primary._on_visualizer_frames([object()])
                primary._on_stream_end(None)

            client = primary._client = SimpleNamespace(
                is_time_synchronized=lambda: False, now_us=lambda: 15, disconnect=disconnect,
            )
            primary.connected = True
            primary._on_visualizer_frames([object()])
            primary.audio.playing = True
            self.assertTrue((await anext(events))["sendspin"]["streaming"])
            await primary._disconnect(client)
            self.assertFalse(primary._frame_heap)
            self.assertFalse(primary.audio.playing)
            self.assertTrue(primary._release_pending)
            update = (await anext(events))["sendspin"]
            self.assertFalse(update["streaming"] or update["connected"])
            engine.publish_bridge_status("next", {})
            self.assertEqual((await anext(events))["type"], "next_status")

    async def test_idle_timeouts_publish_both_stream_end_events(self):
        async with EngineRuntime(self.config) as engine, engine.events() as events, asyncio.timeout(3):
            await anext(events)
            services = self.audio_services(engine)
            primary, wled = services.sendspin, services.wled
            async with services.running():
                primary._client = SimpleNamespace(
                    is_time_synchronized=lambda: False, now_us=lambda: 15, disconnect=AsyncMock(),
                )
                primary._on_visualizer_frames([object()])
                primary._on_stream_clear(None)
                wled._on_audiosync_packet({"fft": [.5] * 16, "sample_smth": 80, "sample_peak": 0})
                self.assertTrue((await anext(events))["sendspin"]["streaming"])
                self.assertTrue((await anext(events))["wled"]["audiosync_streaming"])
                primary._last_frame_rx_t = wled._audiosync_last_rx = time.monotonic() - 3
                primary._render_task = asyncio.create_task(primary._render_loop())
                wled._render_task = asyncio.create_task(wled._audiosync_render_loop())
                ended = {event["type"]: event for event in (await anext(events), await anext(events))}
                self.assertFalse(ended["sendspin_status"]["sendspin"]["streaming"])
                self.assertFalse(ended["wled_status"]["wled"]["audiosync_streaming"])

    async def test_wled_listener_status_follows_start_and_shutdown(self):
        self.config.wled_port = 8080
        self.config.wled_mdns = True
        async with EngineRuntime(self.config) as engine, engine.events() as events, asyncio.timeout(3):
            await anext(events)
            services = BridgeServices(engine, self.config)
            wled = services.wled

            async def register():
                wled._mdns_active = True

            wled._start_mdns = register
            with patch("aiohttp.web.AppRunner", return_value=AsyncMock()), patch(
                "aiohttp.web.TCPSite", return_value=AsyncMock(),
            ):
                async with services.running():
                    started = (await anext(events))["wled"]
                    self.assertTrue(started["dedicated_port_bound"] and started["mdns_active"])
                    self.assertEqual(started["http_port"], 8080)
                    wled._on_audiosync_packet({"fft": [.5] * 16, "sample_smth": 80, "sample_peak": 0})
                    self.assertTrue((await anext(events))["wled"]["audiosync_streaming"])
            stopped = (await anext(events))["wled"]
            self.assertFalse(stopped["dedicated_port_bound"] or stopped["mdns_active"])
            self.assertFalse(stopped["audiosync_streaming"])
            await wled.stop()
            engine.publish_bridge_status("next", {})
            self.assertEqual((await anext(events))["type"], "next_status")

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
        runtime = EngineRuntime(self.config)
        bridges = BridgeServices(runtime.manager, self.config)
        bridges.ddp.stop = Mock()
        bridges.sendspin.stop = AsyncMock()
        bridges.wled.stop = AsyncMock(side_effect=OSError("stop failed"))
        with self.assertRaisesRegex(OSError, "stop failed"):
            async with runtime, bridges.running():
                pass
        bridges.ddp.stop.assert_called_once_with()
        bridges.sendspin.stop.assert_awaited_once_with()
        self.assertTrue(runtime.manager.devices["desk"]._closed)
        with self.assertRaises(RuntimeError):
            async with bridges.running():
                self.fail("Bridge services started twice")

    async def test_cancelled_wled_start_unwinds_all_services(self):
        runtime = EngineRuntime(self.config)
        bridges = BridgeServices(runtime.manager, self.config)
        entered = asyncio.Event()

        async def start():
            entered.set()
            await asyncio.Future()

        bridges.wled.start = start
        bridges.wled.stop = AsyncMock()
        bridges.sendspin.stop = AsyncMock()
        bridges.ddp.stop = Mock()

        async def run():
            async with runtime, bridges.running():
                self.fail("Cancelled start reached the body")

        owner = asyncio.create_task(run())
        await asyncio.wait_for(entered.wait(), 2)
        owner.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await owner
        bridges.wled.stop.assert_awaited_once()
        bridges.sendspin.stop.assert_awaited_once()
        bridges.ddp.stop.assert_called_once()
        self.assertTrue(runtime.manager.devices["desk"]._closed)

    async def test_cancelled_teardown_waits_for_ddp_before_closing_devices(self):
        runtime = EngineRuntime(self.config)
        bridges = BridgeServices(runtime.manager, self.config)
        entered, release = threading.Event(), threading.Event()

        def blocked_stop():
            entered.set()
            release.wait(3)

        bridges.ddp.stop = blocked_stop

        async def run():
            async with runtime, bridges.running():
                pass

        owner = asyncio.create_task(run())
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            for _ in range(2):
                owner.cancel()
                await asyncio.sleep(0)
                self.assertTrue(runtime.running)
                self.assertFalse(owner.done())
        finally:
            release.set()
        with self.assertRaises(asyncio.CancelledError):
            await owner
        self.assertTrue(runtime.manager.devices["desk"]._closed)

    async def test_wled_cancelled_stop_waits_for_render_before_release(self):
        async with EngineRuntime(self.config) as runtime:
            wled = BridgeServices(runtime.manager, self.config).wled
            await wled.audio_input.push(AudioState(playing=True))
            entered, release = threading.Event(), threading.Event()
            events = []

            def render():
                entered.set()
                release.wait(3)
                events.append("render")

            wled._render_task = asyncio.create_task(asyncio.to_thread(render))
            with patch.object(runtime.manager, "release_source", side_effect=events.append):
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                stop = asyncio.create_task(wled.stop())
                try:
                    await asyncio.sleep(0)
                    stop.cancel()
                    await asyncio.sleep(0)
                    self.assertFalse(stop.done())
                finally:
                    release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await stop
            self.assertEqual(events, ["render", "wled_audiosync"])
            self.assertIsNone(wled._render_task)

    async def test_failed_wled_registration_closes_mdns_and_unbound_runner(self):
        self.config.wled_port = 80
        self.config.wled_mdns = True
        async with EngineRuntime(self.config) as runtime:
            wled = BridgeServices(runtime.manager, self.config).wled
            runner, site, azc = AsyncMock(), AsyncMock(), AsyncMock()
            site.start.side_effect = OSError("busy")
            azc.async_register_service.side_effect = OSError("name in use")
            modules = {"zeroconf": Mock(), "zeroconf.asyncio": Mock(AsyncZeroconf=Mock(return_value=azc))}
            with (
                patch.dict(sys.modules, modules),
                patch("govee_h6870.bridges.wled.primary_lan_ip", return_value="192.0.2.1"),
                patch("aiohttp.web.AppRunner", return_value=runner),
                patch("aiohttp.web.TCPSite", return_value=site),
                self.assertLogs("govee_h6870.bridges.wled", level="WARNING"),
            ):
                await wled.start()
            runner.cleanup.assert_awaited_once()
            azc.async_close.assert_awaited_once()
            self.assertIsNone(wled._runner)
            self.assertIsNone(wled._azc)
            self.assertIsNone(wled._svc_info)
            self.assertFalse(wled._mdns_active)
            await wled.stop()
            azc.async_unregister_service.assert_not_awaited()
            azc.async_close.assert_awaited_once()

    async def test_sendspin_render_failure_still_disconnects_and_releases_once(self):
        async with EngineRuntime(self.config) as runtime:
            bridge = BridgeServices(runtime.manager, self.config).sendspin
            await bridge.audio_input.push(AudioState(playing=True))
            client = bridge._client = AsyncMock()
            bridge.streaming = bridge.connected = True
            bridge._task = asyncio.create_task(asyncio.sleep(10))
            bridge._render_task = asyncio.create_task(AsyncMock(side_effect=OSError("render failed"))())
            with patch.object(runtime.manager, "release_source") as release:
                with self.assertRaisesRegex(OSError, "render failed"):
                    await bridge.stop()
                await bridge.stop()
            client.disconnect.assert_awaited_once()
            release.assert_called_once_with("sendspin")
            self.assertFalse(bridge.streaming or bridge.connected)
            self.assertIsNone(bridge._client)
            self.assertIsNone(bridge._task)
            self.assertIsNone(bridge._render_task)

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
            await wled.audio_input.push(AudioState(playing=True))
            wled._render_task = asyncio.create_task(asyncio.sleep(0))
            with patch.object(runtime.manager, "release_source", side_effect=OSError("release failed")):
                with self.assertRaisesRegex(OSError, "release failed"):
                    await wled.stop()
            zeroconf.async_close.assert_awaited_once()
            runner.cleanup.assert_awaited_once()

    async def test_pixel_conflict_preserves_embedded_producer_for_either_port(self):
        async with EngineRuntime(self.config) as runtime, runtime.pixel_input() as host:
            await runtime.devices["desk"].command({"on": True})
            desk, = host.targets()
            await host.push(desk, [(11, 22, 33)] * desk.pixel_count)
            for ddp, artnet in ((4048, 0), (0, 6454), (4048, 6454)):
                with self.subTest(ddp=ddp, artnet=artnet):
                    self.config.ddp_port, self.config.artnet_port = ddp, artnet
                    services = BridgeServices(runtime, self.config)
                    services.ddp.start = Mock()
                    with self.assertRaisesRegex(RuntimeError, "producer"):
                        async with services.running():
                            self.fail("channel already owned")
                    services.ddp.start.assert_not_called()
                    self.assertEqual((await runtime.devices["desk"].snapshot())["mode"], "ddp")

    async def test_standalone_receiver_stop_releases_lease_immediately(self):
        async with EngineRuntime(self.config) as runtime:
            desk = runtime.devices["desk"]
            await desk.command({"rgb": [1, 2, 3]})
            rx = DdpArtnetReceiver(runtime.manager)
            packet = struct.pack("!BBBBIH", 0x41, 0, 1, 1, 0, 3) + bytes([40, 50, 60])
            await asyncio.to_thread(rx._handle_ddp, packet, ("127.0.0.1", 4048), Mock())
            self.assertEqual((await desk.virtual_frame())[0], (40, 50, 60))
            await asyncio.to_thread(rx.stop)
            self.assertEqual((await desk.virtual_frame())[0], (1, 2, 3))

    async def test_pixel_bridge_reserves_one_input_for_both_protocols_and_drains(self):
        self.config.ddp_port = 4048
        self.config.artnet_port = 6454
        async with EngineRuntime(self.config) as runtime:
            desk = runtime.devices["desk"]
            await desk.command({"rgb": [1, 2, 3]})
            services = BridgeServices(runtime, self.config)
            rx = services.ddp
            rx.start = Mock()
            async with services.running():
                with self.assertRaisesRegex(RuntimeError, "producer"):
                    async with runtime.pixel_input():
                        self.fail("reserved pixel input")
                packet = struct.pack("!BBBBIH", 0x40, 0, 1, 1, 0, 3) + bytes([40, 50, 60])
                await asyncio.to_thread(rx._handle_ddp, packet, ("127.0.0.1", 4048), Mock())
                self.assertEqual((await desk.virtual_frame())[0], (1, 2, 3))
                await asyncio.to_thread(rx._handle_artnet, b"Art-Net\0\0R\0\x0e\0\0")
                self.assertEqual((await desk.virtual_frame())[0], (40, 50, 60))
            self.assertEqual((await desk.virtual_frame())[0], (1, 2, 3))
            async with runtime.pixel_input():
                with self.assertRaisesRegex(RuntimeError, "closed"):
                    rx.pixel_input.targets()

    async def test_audio_bridges_reserve_channels_and_restore_after_real_render_loops(self):
        self.config.sendspin_enabled = True
        self.config.wled_audiosync_port = 11988
        async with EngineRuntime(self.config) as runtime:
            desk = runtime.devices["desk"]
            await desk.command({"rgb": [9, 18, 27]})
            bridges = BridgeServices(runtime, self.config)
            primary, wled = bridges.sendspin, bridges.wled
            primary.start = Mock()
            wled.start = AsyncMock()

            async def wait_for_effect(prefix):
                async with asyncio.timeout(2):
                    while not (await desk.snapshot())["effect"].startswith(prefix):
                        await asyncio.sleep(.01)

            async with bridges.running():
                for source in ("sendspin", "wled_audiosync"):
                    with self.assertRaisesRegex(RuntimeError, "producer"):
                        async with runtime.audio_input(source):
                            self.fail("bridge lost its channel")
                wled._on_audiosync_packet({"fft": [0.5] * 16, "sample_smth": 100, "sample_peak": 1})
                wled._render_task = asyncio.create_task(wled._audiosync_render_loop())
                await wait_for_effect("WLED Sync:")
                await desk.arm_speech("santa")
                primary._on_color(SimpleNamespace(color=SimpleNamespace(primary=[1, 2, 3], accent=[-1, 0, 0])))
                self.assertEqual(primary.audio.album_colors, [(1, 2, 3)])
                primary._last_frame_rx_t = time.monotonic()
                primary.streaming = True
                primary._render_task = asyncio.create_task(primary._render_loop())
                await wait_for_effect("Speaking: santa")
                primary._on_stream_end(None)
                await wait_for_effect("WLED Sync:")
                self.assertFalse((await desk.snapshot())["speech_active"])
                wled._audiosync_last_rx = time.monotonic() - 3
                async with asyncio.timeout(2):
                    while (await desk.snapshot())["mode"] != "color":
                        await asyncio.sleep(.01)
                self.assertEqual((await desk.virtual_frame())[0], (9, 18, 27))

            async with runtime.audio_input(), runtime.audio_input("wled_audiosync"):
                for bridge in (primary, wled):
                    with self.assertRaisesRegex(RuntimeError, "closed"):
                        await bridge.audio_input.push(AudioState())

    async def test_audio_conflict_unwinds_without_releasing_existing_producer(self):
        self.config.sendspin_enabled = True
        self.config.wled_audiosync_port = 11988
        async with EngineRuntime(self.config) as runtime, runtime.audio_input("wled_audiosync") as producer:
            await runtime.devices["desk"].command({"on": True})
            await producer.push(AudioState(playing=True))
            bridges = BridgeServices(runtime, self.config)
            bridges.sendspin.start = Mock()
            bridges.wled.start = AsyncMock()
            with self.assertRaisesRegex(RuntimeError, "producer"):
                async with bridges.running():
                    self.fail("input already owned")
            bridges.wled.start.assert_not_awaited()
            async with runtime.audio_input():
                self.assertEqual((await runtime.devices["desk"].snapshot())["mode"], "music")

    async def test_disabled_bridges_leave_channels_available_to_host(self):
        async with EngineRuntime(self.config) as runtime:
            services = BridgeServices(runtime, self.config)
            async with runtime.audio_input(), runtime.audio_input("wled_audiosync"), runtime.pixel_input():
                async with services.running():
                    self.assertIsNone(services.ddp.pixel_input)
                    self.assertIsNone(services.sendspin.audio_input)
                    self.assertIsNone(services.wled.audio_input)

    async def test_runtime_bridges_use_public_host_without_a_manager_attribute(self):
        self.config.ddp_port = 4048
        self.config.sendspin_enabled = True
        self.config.wled_audiosync_port = 11988
        async with EngineRuntime(self.config) as engine:
            # Expose only the public operations the live bridges need.
            host = Mock(spec_set=EngineRuntime)
            host.data_dir = engine.data_dir
            host.running = engine.running
            host.require_running = engine.require_running
            host.control_snapshot = engine.control_snapshot
            host.audio_input = engine.audio_input
            host.pixel_input = engine.pixel_input
            host.publish_bridge_status = engine.publish_bridge_status
            services = BridgeServices(host, self.config)
            self.assertIsNone(services.ddp.pixel_input)
            self.assertIsNone(services.sendspin.audio_input)
            self.assertIsNone(services.wled.audio_input)
            services.ddp.start = Mock()
            services.sendspin.start = Mock()
            services.wled._start_listeners = AsyncMock()
            async with services.running():
                self.assertEqual(len(services.ddp.pixel_input.targets()), 1)
                services.sendspin.publish_status()
                app = web.Application()
                services.wled.attach_routes(app)
                with patch("govee_h6870.bridges.wled.primary_lan_ip", return_value="127.0.0.1"):
                    async with TestClient(TestServer(app)) as client:
                        response = await client.post("/json/state", json={"on": True, "bri": 255})
                        self.assertEqual(await response.json(), {"success": True})
                        state = await (await client.get("/json/state")).json()
                        self.assertTrue(state["on"])
                        self.assertEqual(state["bri"], 255)
                        info = await (await client.get("/json/info")).json()
                        identity = json.loads((engine.data_dir / "wled_identity.json").read_text())
                        self.assertEqual(identity["mac"], info["mac"])
                        host.running = False
                        response = await client.post("/json/state", json={"on": False})
                        self.assertEqual(response.status, 503)
                        self.assertTrue((await engine.devices["desk"].snapshot())["on"])

    async def test_direct_wled_reserves_before_binding_and_releases_on_stop(self):
        async with EngineRuntime(self.config) as engine:
            bridge = WledBridge(engine, http_port=0, mdns_enabled=False)
            transport = Mock()
            loop = asyncio.get_running_loop()
            with patch("govee_h6870.bridges.wled.socket.socket") as sock, patch.object(
                loop, "create_datagram_endpoint", return_value=(transport, Mock()),
            ):
                async with engine.audio_input("wled_audiosync"):
                    with self.assertRaisesRegex(RuntimeError, "producer"):
                        await bridge.start()
                    sock.assert_not_called()
                await bridge.start()
                with self.assertRaisesRegex(RuntimeError, "already running"):
                    await bridge.start()
                sock.assert_called_once()
            try:
                self.assertIsNotNone(bridge._render_task)
                with self.assertRaisesRegex(RuntimeError, "producer"):
                    async with engine.audio_input("wled_audiosync"):
                        self.fail("expected AudioSync reservation")
            finally:
                await bridge.stop()
            transport.close.assert_called_once_with()
            async with engine.audio_input("wled_audiosync"):
                self.assertIsNone(bridge.audio_input)

    async def test_direct_wled_loop_ownership_restart_and_early_runtime_stop(self):
        engine = EngineRuntime(self.config)
        bridge = WledBridge(engine, http_port=0, mdns_enabled=False)
        with self.assertRaises(EngineNotRunningError):
            await bridge.start()
        async with engine:
            with self.assertRaisesRegex(RuntimeError, "loop that started it"):
                await asyncio.to_thread(asyncio.run, bridge.start())
            first, second = Mock(), Mock()
            with patch("govee_h6870.bridges.wled.socket.socket"), patch.object(
                asyncio.get_running_loop(), "create_datagram_endpoint", side_effect=[(first, None), (second, None)],
            ):
                await bridge.start()
                await bridge.stop()
                await bridge.stop()
                first.close.assert_called_once_with()
                await bridge.start()
                await engine.stop()
                await bridge.stop()
                second.close.assert_called_once_with()
                self.assertIsNone(bridge.audio_input)
                self.assertIsNone(bridge._render_task)
            with self.assertRaises(EngineNotRunningError):
                await bridge.start()

    async def test_wled_http_rollback_without_an_audio_reservation(self):
        async with EngineRuntime(self.config) as engine:
            for host in (engine, engine.manager):
                for error in (ValueError, asyncio.CancelledError):
                    bridge = WledBridge(host, http_port=8080, audiosync_port=0)
                    bridge._start_mdns = AsyncMock(side_effect=error)
                    runner, site = AsyncMock(), AsyncMock()
                    with (
                        self.subTest(host=type(host).__name__, error=error),
                        patch("aiohttp.web.AppRunner", return_value=runner),
                        patch("aiohttp.web.TCPSite", return_value=site),
                    ):
                        with self.assertRaises(error):
                            await bridge.start()
                        site.start.assert_awaited_once()
                        runner.cleanup.assert_awaited_once()
                        self.assertFalse(bridge.status_dict()["dedicated_port_bound"])
                        await bridge.stop()
                        runner.cleanup.assert_awaited_once()

    async def test_wled_cancelled_after_udp_bind_drains_before_returning_channel(self):
        async with EngineRuntime(self.config) as engine, asyncio.timeout(3):
            bridge = WledBridge(engine, http_port=0)
            transport = Mock()
            registering = asyncio.Event()
            reserve = engine.audio_input

            @asynccontextmanager
            async def monitored(source):
                async with reserve(source) as channel:
                    try:
                        yield channel
                    finally:
                        transport.close.assert_called_once_with()
                        self.assertTrue(render.done())

            async def register():
                registering.set()
                await asyncio.Event().wait()

            with (
                patch.object(engine, "audio_input", monitored),
                patch("govee_h6870.bridges.wled.socket.socket") as sock,
                patch.object(asyncio.get_running_loop(), "create_datagram_endpoint", return_value=(transport, None)),
                patch.object(bridge, "_start_mdns", register),
            ):
                startup = asyncio.create_task(bridge.start())
                await registering.wait()
                render = bridge._render_task
                self.assertFalse(render.done())
                with self.assertRaisesRegex(RuntimeError, "already running"):
                    await bridge.start()
                sock.assert_called_once()
                startup.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await startup
            async with engine.audio_input("wled_audiosync"):
                self.assertIsNone(bridge.audio_input)
                self.assertIsNone(bridge._render_task)

    async def test_direct_wled_start_failure_releases_reservation(self):
        async with EngineRuntime(self.config) as engine:
            bridge = WledBridge(engine)
            for error in (ValueError, asyncio.CancelledError):
                with self.subTest(error=error):
                    bridge._start_listeners = AsyncMock(side_effect=error)
                    with self.assertRaises(error):
                        await bridge.start()
                    async with engine.audio_input("wled_audiosync"):
                        self.assertIsNone(bridge.audio_input)

    async def test_enabled_receivers_reject_missing_runtime_inputs_before_start(self):
        self.config.artnet_port = 6454
        self.config.sendspin_enabled = True
        async with EngineRuntime(self.config) as engine:
            services = BridgeServices(engine, self.config)
            with patch("govee_h6870.bridges.ddp._make_udp_socket") as bind:
                with self.assertRaisesRegex(RuntimeError, "pixel input"):
                    services.ddp.start()
                bind.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "audio input"):
                services.sendspin.start()

    async def test_designer_prefers_sendspin_then_wled_then_idle(self):
        async with EngineRuntime(self.config) as runtime:
            bridges = BridgeServices(runtime.manager, self.config)
            self.assertEqual(bridges.live_audio()[0], "idle")
            bridges.wled._on_audiosync_packet({"fft": [0.5] * 16, "sample_smth": 100, "sample_peak": 0})
            source, sample = bridges.live_audio()
            self.assertEqual((source, sample.bass), ("wled", 0.5))
            bridges.sendspin.streaming = True
            self.assertEqual(bridges.live_audio(), ("sendspin", bridges.sendspin.audio))

    def audio_services(self, runtime):
        self.config.sendspin_enabled = True
        self.config.wled_audiosync_port = 11988
        services = BridgeServices(runtime, self.config)
        services.sendspin.start = Mock()
        services.wled.start = AsyncMock()
        return services

    async def start_rendering(self, services):
        primary, wled = services.sendspin, services.wled
        primary.streaming = True
        primary._last_frame_rx_t = time.monotonic()
        wled._on_audiosync_packet({"fft": [0.5] * 16, "sample_smth": 100, "sample_peak": 0})
        primary._render_task = asyncio.create_task(primary._render_loop())
        wled._render_task = asyncio.create_task(wled._audiosync_render_loop())
        async with asyncio.timeout(2):
            while not (primary.audio_input._active and wled.audio_input._active):
                await asyncio.sleep(.01)
        return primary._render_task, wled._render_task

    async def test_wrong_loop_rejected_before_any_listeners_start(self):
        async with EngineRuntime(self.config) as engine:
            services = BridgeServices(engine, self.config)
            services.ddp.start = Mock()

            async def start():
                async with services.running():
                    self.fail("used a different loop")

            with self.assertRaisesRegex(RuntimeError, "loop that started it"):
                await asyncio.to_thread(asyncio.run, start())
            services.ddp.start.assert_not_called()
            async with services.running():
                services.ddp.start.assert_called_once_with()

    async def test_invalid_runtime_rejected_before_any_listeners_start(self):
        runtime = EngineRuntime(self.config)
        services = BridgeServices(runtime, self.config)
        services.ddp.start = Mock()
        services.wled.start = AsyncMock()
        for state in ("unstarted", "stopped"):
            if state == "stopped":
                await runtime.start()
                await runtime.stop()
            with self.assertRaises(EngineNotRunningError):
                async with services.running():
                    self.fail(state)
            services.ddp.start.assert_not_called()
            services.wled.start.assert_not_awaited()

    async def test_runtime_stop_during_streams_ends_both_render_loops_cleanly(self):
        async with EngineRuntime(self.config) as runtime:
            services = self.audio_services(runtime)
            async with services.running():
                tasks = await self.start_rendering(services)
                await runtime.stop()
                async with asyncio.timeout(2):
                    await asyncio.gather(*tasks)
            self.assertIsNone(services.sendspin._render_task)
            self.assertIsNone(services.wled._render_task)

    async def test_idle_restore_error_allows_next_stream_on_both_inputs(self):
        async with EngineRuntime(self.config) as runtime:
            services = self.audio_services(runtime)
            primary, wled = services.sendspin, services.wled
            async with services.running():
                tasks = await self.start_rendering(services)
                with patch.object(runtime.manager, "release_source", side_effect=OSError("offline")) as release, \
                        self.assertLogs("govee_h6870.bridges", level="WARNING") as logs:
                    primary._on_stream_end(None)
                    wled._audiosync_last_rx = time.monotonic() - 3
                    async with asyncio.timeout(2):
                        while release.call_count < 2 or len(logs.output) < 2:
                            await asyncio.sleep(.01)
                self.assertTrue(all("offline" in line for line in logs.output))
                primary._last_frame_rx_t = time.monotonic()
                primary.streaming = True
                wled._on_audiosync_packet({"fft": [0.5] * 16, "sample_smth": 100, "sample_peak": 0})
                async with asyncio.timeout(2):
                    while not (primary.audio_input._active and wled.audio_input._active):
                        await asyncio.sleep(.01)
                self.assertTrue(all(not task.done() for task in tasks))
            self.assertTrue(all(task.done() for task in tasks))

    async def test_cancelling_active_bridge_exit_still_drains_and_releases(self):
        async with EngineRuntime(self.config) as runtime:
            desk = runtime.devices["desk"]
            await desk.command({"rgb": [1, 2, 3]})
            services = self.audio_services(runtime)
            entered, resume = asyncio.Event(), asyncio.Event()
            stop = services.wled.stop

            async def delayed_stop():
                entered.set()
                await resume.wait()
                await stop()

            async def run():
                async with services.running():
                    await self.start_rendering(services)

            services.wled.stop = delayed_stop
            owner = asyncio.create_task(run())
            try:
                await asyncio.wait_for(entered.wait(), 3)
                owner.cancel()
                await asyncio.sleep(0)
                self.assertFalse(owner.done())
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await owner
            async with runtime.audio_input(), runtime.audio_input("wled_audiosync"):
                self.assertEqual((await desk.virtual_frame())[0], (1, 2, 3))

    async def test_server_reserves_enabled_audio_channels_until_cleanup(self):
        self.config.sendspin_enabled = True
        self.config.wled_audiosync_port = 11988
        app = create_app(self.config)
        runtime = app[KEY_RUNTIME]
        app[KEY_SENDSPIN].start = Mock()
        app[KEY_WLED].start = AsyncMock()
        app.freeze()
        await app.startup()
        try:
            for source in ("sendspin", "wled_audiosync"):
                with self.assertRaisesRegex(RuntimeError, "producer"):
                    async with runtime.audio_input(source):
                        self.fail("channel not reserved")
        finally:
            await app.cleanup()
        self.assertTrue(app[KEY_SENDSPIN].audio_input._closed)
        self.assertTrue(app[KEY_WLED].audio_input._closed)
        self.assertFalse(runtime._audio_inputs)

    async def test_sendspin_conflict_unwinds_receiver_and_preserves_host_audio(self):
        async with EngineRuntime(self.config) as runtime, runtime.audio_input() as host:
            await runtime.devices["desk"].command({"on": True})
            await host.push(AudioState(playing=True))
            services = self.audio_services(runtime)
            services.ddp.stop = Mock()
            with self.assertRaisesRegex(RuntimeError, "producer"):
                async with services.running():
                    self.fail("channel already owned")
            services.ddp.stop.assert_called_once()
            services.sendspin.start.assert_not_called()
            self.config.sendspin_url = ""
            self.config.wled_enabled = False
            async with BridgeServices(runtime, self.config).running():
                async with runtime.audio_input("wled_audiosync"):
                    pass
            self.assertEqual((await runtime.devices["desk"].snapshot())["mode"], "music")

    def test_invalid_sources_and_album_colors(self):
        for source in ("ddp", None, []):
            with self.assertRaises(ValueError):
                AudioInput(Mock(), source)
        primary = BridgeServices(Mock(spec=DeviceManager), self.config).sendspin
        for color in ([True, 0, 0], [256, 0, 0], [-1, 0, 0], [1.0, 2.0, 3.0], (1, 2), (1, 2, 3, 4), None):
            primary._on_color(SimpleNamespace(color=SimpleNamespace(primary=color)))
            self.assertEqual(primary.audio.album_colors, [])
