"""Controller announcements in the bundled and standalone bridges."""

import asyncio
from dataclasses import FrozenInstanceError
from importlib.util import find_spec
import json
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch

if find_spec("govee_h6870") is None:
    import govee_h6870_bridges as bridges
    from govee_h6870_engine import EngineRuntime, RuntimeConfig
else:
    from govee_h6870 import bridges
    from govee_h6870.engine import EngineRuntime, RuntimeConfig


class TestBridgeIdentity(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = RuntimeConfig(data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False)
        self.fields = dict(name="Desk lights", manufacturer="Example", model="Panel", mdns_prefix="desk-leds")
        self.identity = bridges.BridgeIdentity(**self.fields)

    def test_identity_validates_display_fields_and_leaves_room_for_mac_suffix(self):
        with self.assertRaises(TypeError):
            bridges.BridgeConfig(identity=self.fields)
        with self.assertRaises(FrozenInstanceError):
            self.identity.name = "Changed"
        with self.assertRaises(TypeError):
            bridges.BridgeIdentity(*self.fields.values())
        for key in self.fields:
            with self.subTest(field=key), self.assertRaises(TypeError):
                bridges.BridgeIdentity(**{**self.fields, key: 12})
            for value in ("", " ", " x", "x ", "a\nb", "a\x00b", "a\rb", "a\tb", "\ud800", "é" * 64 + "a"):
                with self.subTest(field=key, value=value), self.assertRaises(ValueError):
                    bridges.BridgeIdentity(**{**self.fields, key: value})
            if key != "mdns_prefix":
                bridges.BridgeIdentity(**{**self.fields, key: "é" * 64})
        for prefix in ("-bar", "bar-", "a.b", "a_b", "too long", "ü", "٣", "x" * 57):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                bridges.BridgeIdentity(**{**self.fields, "mdns_prefix": prefix})
        for prefix in ("a", "A1", "ABC", "x" * 56):
            bridges.BridgeIdentity(**{**self.fields, "mdns_prefix": prefix})

    async def test_direct_bridge_identity_arguments(self):
        async with EngineRuntime(self.cfg) as engine:
            for factory, args in (
                (bridges.DdpArtnetReceiver, ()),
                (bridges.WledBridge, ()),
                (bridges.SendspinVisualizerBridge, ("", "Test", engine.data_dir)),
            ):
                with self.subTest(bridge=factory.__name__):
                    factory(engine, *args, identity=self.identity)
                    with self.assertRaisesRegex(TypeError, "BridgeIdentity"):
                        factory(engine, *args, identity=self.fields)
            config = bridges.BridgeConfig(identity=self.identity)
            self.assertEqual(bridges.BridgeServices(engine, config).sendspin.client_name, "Christmas Tree Lights")

    def test_ipv4_route_selection_skips_internal_networks_and_unavailable_routes(self):
        probe = MagicMock()
        probe.__enter__.return_value = probe
        with patch.object(bridges.wled.socket, "socket", return_value=probe):
            probe.getsockname.side_effect = [("127.0.0.1", 0), ("172.30.1.2", 0), ("192.0.2.6", 0)]
            self.assertEqual(bridges.wled.primary_lan_ip(), "192.0.2.6")
            self.assertEqual(probe.connect.call_args_list, [
                call(("192.168.1.1", 80)), call(("10.0.0.1", 80)), call(("8.8.8.8", 80)),
            ])
            probe.connect.side_effect = [OSError(), None, None]
            probe.getsockname.side_effect = [("0.0.0.0", 0), ("192.0.2.7", 0)]
            self.assertEqual(bridges.wled.primary_lan_ip(), "192.0.2.7")
            probe.connect.side_effect = OSError()
            self.assertIsNone(bridges.wled.primary_lan_ip())
            self.assertEqual(probe.__exit__.call_count, 9)

    async def test_offline_wled_uses_loopback_and_skips_advertising(self):
        self.enterContext(patch.object(bridges.wled, "primary_lan_ip", return_value=None))
        azc = Mock()
        self.enterContext(patch.dict(sys.modules, {
            "zeroconf": Mock(), "zeroconf.asyncio": Mock(AsyncZeroconf=azc),
        }))
        async with EngineRuntime(self.cfg) as engine:
            wled = bridges.WledBridge(engine)
            self.assertEqual(wled.build_info()["ip"], "127.0.0.1")
            with patch.object(wled, "_view", new_callable=AsyncMock) as snapshot:
                await wled._start_mdns()
                snapshot.assert_not_awaited()
            azc.assert_not_called()
            self.assertFalse(wled.status_dict()["mdns_active"])

    async def test_wled_metadata_and_mdns_preserve_mac_and_segment_names(self):
        self.enterContext(patch.object(bridges.wled, "primary_lan_ip", return_value="192.0.2.6"))
        azc, service = AsyncMock(), Mock()
        self.enterContext(patch.dict(sys.modules, {
            "zeroconf": Mock(ServiceInfo=service),
            "zeroconf.asyncio": Mock(AsyncZeroconf=Mock(return_value=azc)),
        }))
        async with EngineRuntime(self.cfg) as engine:
            original = bridges.WledBridge(engine)
            info = original.build_info()
            self.assertEqual((info["name"], info["product"]), ("Wavefront Engine", "Wavefront Engine"))
            self.assertEqual(original.build_cfg()["id"]["mdns"], "govee-h6870")
            self.assertEqual(original.build_state()["seg"][0]["n"], "Christmas Tree")
            config = bridges.BridgeConfig(identity=self.identity, wled_enabled=True, wled_mdns=True,
                                          wled_fallback_port=8099)
            services = bridges.BridgeServices(engine, config)
            wled = services.wled
            snapshot = self.enterContext(patch.object(engine, "control_snapshot", wraps=engine.control_snapshot))
            async with services.running():
                snapshot.assert_not_awaited()
                self.assertEqual(wled.build_state()["seg"][0]["n"], self.identity.name)
                await engine.add_device(dict(driver="virtual", device_id="left", name="Left", pixel_count=3))
                view = await wled._view()
                current = wled._info(view)
                self.assertEqual(current["mac"], info["mac"])
                self.assertEqual((current["name"], current["product"]), ("Desk lights", "Panel"))
                self.assertEqual(wled._state(view)["seg"][0]["n"], "Left")
                self.assertEqual(original.build_info()["name"], "Left")
                self.assertEqual(wled._cfg(view)["id"], {"name": "Desk lights", "mdns": "desk-leds", "inv": "Light"})
                self.assertEqual(service.call_args.kwargs["properties"], {"mac": info["mac"], "name": "Desk lights"})
                self.assertEqual(service.call_args.kwargs["server"], f"desk-leds-{info['mac'][-6:]}.local.")
            azc.async_unregister_service.assert_awaited_once()

    async def test_ddp_status_query_uses_host_manufacturer_and_model(self):
        async with EngineRuntime(self.cfg) as engine:
            await engine.add_device(dict(driver="virtual", device_id="left", pixel_count=3))
            for identity, manufacturer, model in ((None, "Wavefront", "Wavefront Engine"), (self.identity, "Example", "Panel")):
                config = bridges.BridgeConfig(identity=identity, ddp_port=4048)
                services = bridges.BridgeServices(engine, config)
                services.ddp.start = Mock()
                async with services.running():
                    query = struct.pack("!BBBBIH", 0x42, 0, 0, bridges.ddp.DDP_ID_STATUS, 0, 0)
                    sock = Mock()
                    await asyncio.to_thread(services.ddp._handle_ddp, query, ("127.0.0.1", 4048), sock)
                    packet = sock.sendto.call_args.args[0]
                    self.assertEqual(json.loads(packet[10:])["status"], {
                        "man": manufacturer, "mod": model, "ver": bridges.ddp.VERSION, "push": True, "num_leds": 3,
                    })

    async def test_sendspin_product_changes_leave_the_pairing_identity_and_client_name_alone(self):
        # Stop at the client constructor, before any connection or pairing writes.
        client = Mock(side_effect=asyncio.CancelledError)
        store = Mock(list_records=AsyncMock(return_value=[]), pairing_psk=AsyncMock(return_value=Mock()),
                     get_pairing_config=AsyncMock(return_value=Mock(unpaired_access_enabled=True)))
        self.enterContext(patch.dict(sys.modules, {
            "aiosendspin": Mock(), "aiosendspin.client": Mock(SendspinClient=client),
            "aiosendspin.models": Mock(), "aiosendspin.models.core": Mock(DeviceInfo=dict),
            "aiosendspin.models.visualizer": Mock(),
            "aiosendspin.noise": Mock(FileClientPairingStore=Mock(open=AsyncMock(return_value=store))),
        }))
        peer = Mock()
        async with EngineRuntime(self.cfg) as engine:
            for identity, manufacturer, model in (
                (None, "Wavefront", "Wavefront Engine"), (self.identity, "Example", "Panel"),
            ):
                config = bridges.BridgeConfig(identity=identity, sendspin_name="Visualizer")
                bridge = bridges.BridgeServices(engine, config).sendspin
                bridge._load_or_create_identity = Mock(return_value=peer)
                client.reset_mock()
                await asyncio.wait_for(bridge._connection_loop(), timeout=1)
                client.assert_called_once()
                args = client.call_args.kwargs
                self.assertIs(args["identity"], peer)
                self.assertEqual(args["client_name"], "Visualizer")
                self.assertEqual(args["device_info"], dict(
                    manufacturer=manufacturer, product_name=model, software_version=bridges.sendspin.VERSION,
                ))
