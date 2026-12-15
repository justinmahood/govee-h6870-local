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

    async def test_independent_sendspin_destinations_in_installed_package(self):
        async with EngineRuntime(self.config) as runtime:
            services = BridgeServices(runtime, BridgeConfig(sendspin_enabled=True), publish_targets=True)
            with patch.object(bridges.SendspinVisualizerBridge, "start"):
                async with services.running():
                    catalog = await services.targets.catalog()
                    self.assertEqual([r["id"] for r in catalog["targets"]], ["device:desk"])
                    self.assertTrue(catalog["targets"][0]["enabled"])
                    self.assertEqual(catalog["targets"][0]["playback"]["state"], "idle")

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

    async def test_default_wled_catalog_follows_installed_drivers(self):
        config = RuntimeConfig(data_dir=self.config.data_dir, auto_discover=False)
        async with EngineRuntime(config) as engine:
            wled = bridges.WledBridge(engine)
            favorites = (await engine.scene_catalog())["favorite_scenes"]
            self.assertEqual(bool(favorites), "h6870" in DriverRegistry())
            expected = ["Solid", *(await engine.preset_catalog())["stream_effects"], *favorites]
            self.assertEqual((await wled._view()).effects, expected)
            self.assertEqual(wled.build_effects(), expected)

    async def test_ddp_and_wled_follow_inventory_including_empty_transitions(self):
        self.enterContext(patch.object(bridges.wled, "primary_lan_ip", return_value=None))
        cfg = RuntimeConfig(data_dir=self.config.data_dir, auto_discover=False)
        async with EngineRuntime(cfg, drivers=DriverRegistry(builtins=("virtual",))) as engine:
            services = BridgeServices(engine, BridgeConfig(ddp_port=4048, wled_enabled=True))
            rx, wled = services.ddp, services.wled
            rx.start = Mock()
            self.assertIs(bridges._bindings.PALETTES, PALETTES)
            self.assertEqual(wled.build_palettes(), list(PALETTES))

            async def check_inventory(*sizes):
                total = sum(sizes) or 250
                for dest, key in ((250, "config"), (251, "status")):
                    sock = Mock()
                    query = struct.pack("!BBBBIH", 0x42, 0, 0, dest, 0, 0)
                    await asyncio.to_thread(rx._handle_ddp, query, ("127.0.0.1", 4048), sock)
                    packet = sock.sendto.call_args.args[0]
                    self.assertEqual(packet[3], dest)
                    self.assertEqual(json.loads(packet[10:])[key]["num_leds"], total)
                view = await wled._view()
                leds = wled._info(view)["leds"]
                self.assertEqual((leds["count"], leds["maxseg"]), (total, max(1, len(sizes))))
                self.assertEqual(leds["seglc"], [1] * len(sizes) or [5])
                self.assertEqual(leds["cct"], not sizes)
                self.assertEqual(wled._cfg(view)["hw"]["led"]["total"], total)
                segments = wled._state(view)["seg"]
                self.assertEqual(
                    [(s["id"], s["start"], s["stop"], s["len"]) for s in segments],
                    [(i, sum(sizes[:i]), sum(sizes[:i]) + n, n) for i, n in enumerate(sizes or (250,))],
                )

            async with services.running():
                await check_inventory()
                desk = await engine.add_device(self.config.devices[0])
                panel = await engine.add_device({"driver": "virtual", "device_id": "panel", "pixel_count": 37})
                await check_inventory(2, 37)
                palette = list(PALETTES).index("Aurora")
                await wled._apply({"seg": {"id": 1, "pal": palette}})
                self.assertEqual((await panel.snapshot())["palette"], "Aurora")
                self.assertEqual(wled._state(await wled._view())["seg"][1]["pal"], palette)
                await desk.remove()
                await check_inventory(37)
                await panel.remove()
                await check_inventory()

    async def test_manager_pixel_updates_across_empty_inventory(self):
        cfg = RuntimeConfig(data_dir=self.config.data_dir, auto_discover=False)
        async with EngineRuntime(cfg) as engine:
            rx = bridges.DdpArtnetReceiver(engine.manager)
            wled = bridges.WledBridge(engine.manager)
            addr, sock = ("127.0.0.1", 4048), Mock()

            def deliver(protocol, data):
                if protocol == "ddp":
                    header = struct.pack("!BBBBIH", 0x41, 0, 1, 1, 0, len(data))
                    rx._handle_ddp(header + data, addr, sock)
                else:
                    header = b"Art-Net\0\0P\0\x0e\0\0\0\0" + struct.pack("!H", len(data))
                    rx._handle_artnet(header + data)
                    rx._handle_artnet(b"Art-Net\0\0R\0\x0e\0\0")

            for protocol in ("ddp", "artnet"):
                with self.subTest(protocol=protocol):
                    await asyncio.to_thread(deliver, protocol, b"\xff" * 18)
                    desk = await engine.add_device(self.config.devices[0])
                    bar = await engine.add_device({"driver": "virtual", "device_id": "bar", "pixel_count": 4})
                    await desk.command({"on": True, "brightness": 100})
                    await bar.command({"on": True, "brightness": 100})
                    self.assertEqual([s["len"] for s in wled.build_state()["seg"]], [2, 4])
                    await asyncio.to_thread(deliver, protocol, bytes(range(12)))
                    self.assertEqual(await desk.virtual_frame(), ((0, 1, 2), (3, 4, 5)))
                    self.assertEqual(await bar.virtual_frame(), ((6, 7, 8), (9, 10, 11), (0, 0, 0), (0, 0, 0)))
                    await desk.remove()
                    await bar.remove()
                    with patch.object(rx.pixel_input, "push_from_thread") as write:
                        await asyncio.to_thread(deliver, protocol, b"")
                        write.assert_not_called()
                    self.assertEqual(wled.build_state()["seg"][0]["len"], 250)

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
