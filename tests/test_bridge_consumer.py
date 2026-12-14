"""Offline bridge contracts for both installed namespaces."""

import asyncio
from importlib.util import find_spec
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

if find_spec("govee_h6870") is None:
    import govee_h6870_bridges as bridges
    from govee_h6870_bridges import BridgeConfig, BridgeServices
    from govee_h6870_engine import AudioState, DriverRegistry, EngineRuntime, RuntimeConfig
    from govee_h6870_rendering import PALETTES
else:
    from govee_h6870 import bridges
    from govee_h6870.bridges import BridgeConfig, BridgeServices
    from govee_h6870.engine import AudioState, DriverRegistry, EngineRuntime, RuntimeConfig
    from govee_h6870.rendering import PALETTES


class TestBridgeConsumer(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = RuntimeConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 2}],
        )

    def test_direct_constructors_require_a_matching_host(self):
        for constructor, args in (
            (bridges.WledBridge, ()),
            (bridges.DdpArtnetReceiver, ()),
            (bridges.SendspinVisualizerBridge, ("", "Test", self.config.data_dir)),
            (BridgeServices, (BridgeConfig(),)),
        ):
            with self.subTest(bridge=constructor.__name__), self.assertRaisesRegex(TypeError, "same installation"):
                constructor(object(), *args)

    async def test_empty_wled_inventory_has_only_rendered_effects_without_h6870(self):
        config = RuntimeConfig(data_dir=self.config.data_dir, auto_discover=False)
        async with EngineRuntime(config, drivers=DriverRegistry(builtins=())) as engine:
            wled = bridges.WledBridge(engine)
            expected = ["Solid", *(await engine.preset_catalog())["stream_effects"]]
            self.assertEqual((await wled._view()).effects, expected)
            self.assertEqual(wled.build_effects([]), expected)

    async def test_ddp_and_wled_follow_inventory_including_empty_transitions(self):
        self.enterContext(patch.object(bridges.wled, "primary_lan_ip", return_value=None))
        cfg = RuntimeConfig(data_dir=self.config.data_dir, auto_discover=False)
        async with EngineRuntime(cfg, drivers=DriverRegistry(builtins=("virtual",))) as engine:
            services = BridgeServices(engine, BridgeConfig(ddp_port=4048, wled_enabled=True))
            rx, wled = services.ddp, services.wled
            rx.start = Mock()
            self.assertIs(bridges._bindings.PALETTES, PALETTES)
            self.assertEqual(wled.build_palettes(), list(PALETTES))

            async def check_sizes(*sizes):
                sock = Mock()
                query = struct.pack("!BBBBIH", 0x42, 0, 0, 250, 0, 0)
                await asyncio.to_thread(rx._handle_ddp, query, ("127.0.0.1", 4048), sock)
                status = json.loads(sock.sendto.call_args.args[0][10:])["status"]
                view = await wled._view()
                self.assertEqual(status["num_leds"], sum(sizes))
                self.assertEqual(wled._info(view)["leds"]["count"], sum(sizes))
                self.assertEqual(wled._cfg(view)["hw"]["led"]["total"], sum(sizes))
                self.assertEqual([s["len"] for s in wled._state(view)["seg"]], list(sizes))

            async with services.running():
                await check_sizes(250)
                desk = await engine.add_device(self.config.devices[0])
                panel = await engine.add_device({"driver": "virtual", "device_id": "panel", "pixel_count": 37})
                await check_sizes(2, 37)
                await desk.remove()
                await check_sizes(37)
                await panel.remove()
                await check_sizes(250)

    async def test_pixel_delivery_and_wled_control(self):
        drivers = DriverRegistry(builtins=("virtual",))
        async with EngineRuntime(self.config, drivers=drivers) as engine:
            self.assertEqual((await engine.scene_catalog())["scenes"], [])
            desk = engine.devices["desk"]
            config = BridgeConfig(ddp_port=4048, artnet_port=6454, wled_enabled=True)
            services = BridgeServices(engine, config)
            receiver = services.ddp
            receiver.start = Mock()  # Feed packet bytes without opening a listener.
            async with services.running():
                self.assertEqual(services.status()["wled"]["ddp_port"], 4048)
                result = await services.wled._apply({"on": True, "bri": 255, "seg": {"col": [[9, 8, 7]]}})
                self.assertEqual(result, {"success": True})
                self.assertEqual(await desk.virtual_frame(), ((9, 8, 7),) * 2)
                packet = struct.pack("!BBBBIH", 0x40, 1, 1, 1, 0, 6) + bytes(range(6))
                await asyncio.to_thread(receiver._handle_ddp, packet, ("127.0.0.1", 4048), Mock())
                await asyncio.to_thread(receiver._handle_artnet, b"Art-Net\0\0R\0\x0e\0\0")
                self.assertEqual(await desk.virtual_frame(), ((0, 1, 2), (3, 4, 5)))
            self.assertEqual(await desk.virtual_frame(), ((9, 8, 7),) * 2)
            async with engine.pixel_input() as channel:
                self.assertEqual(channel.targets()[0].pixel_count, 2)

    async def test_audio_types_reservations_and_release(self):
        async with EngineRuntime(self.config) as engine:
            desk = engine.devices["desk"]
            await desk.command({"rgb": [10, 20, 30]})
            config = BridgeConfig(sendspin_enabled=True, wled_enabled=True, wled_audiosync_port=11988)
            services = BridgeServices(engine, config)
            services.sendspin.start = Mock()
            services.wled._start_listeners = AsyncMock()
            async with services.running():
                self.assertIsInstance(services.live_audio()[1], AudioState)
                for bridge in (services.wled, services.sendspin):
                    await bridge.audio_input.push(AudioState(playing=True, loudness=0.4))
                    self.assertEqual((await desk.snapshot())["mode"], "music")
                    await bridge.audio_input.release()
                    self.assertEqual((await desk.snapshot())["mode"], "color")
            async with engine.audio_input(), engine.audio_input("wled_audiosync"):
                self.assertTrue(engine.running)
