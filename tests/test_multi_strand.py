"""Multi-strand Phase 1 tests: DDP dirty slicing, WLED partial segments, device CRUD & reorder."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp import WSMsgType, web
from aiohttp.test_utils import AioHTTPTestCase
from wavefront.engine.inventory import read_inventory
from wavefront import __version__ as VERSION
from wavefront.bridges.ddp import (
    DDP_FLAG_PUSH, DDP_FLAG_QUERY, DDP_FLAG_VER1, DDP_ID_CONFIG, DDP_ID_STATUS, DdpArtnetReceiver,
)
from wavefront.bridges.wled import WledBridge
from wavefront.devices import DeviceCapabilities
from wavefront.engine import DeviceManager, RuntimeTarget
from wavefront.server import KEY_RUNTIME, KEY_SENDSPIN, KEY_WLED, create_app
from wavefront.outputs import H6870_CAPABILITIES


class _FakeSock:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def sendto(self, data: bytes, _addr: tuple[str, int]) -> int:
        self.sent.append(data)
        return len(data)


class _FakeStrand:
    def __init__(self, dev_id: str, *, on: bool = True, brightness: int = 100, ddp_enabled: bool = True):
        self.id = dev_id
        self._state_lock = threading.RLock()
        self._closed = False
        self.capabilities = H6870_CAPABILITIES
        self.name = f"Strand {dev_id}"
        self.on = on
        self.brightness = brightness
        self.ddp_enabled = ddp_enabled
        self.ddp_fps = 0.0
        self.stream_fps = 30
        self.mode = "color"
        self.effect = ""
        self.speed = 50
        self.rgb = (255, 255, 255)
        self.kelvin = 0
        self.reverse = False
        self.palette = "Default"
        self.ddp_frames: list[list[tuple[int, int, int]]] = []
        self.commands: list[dict] = []

    def push_external_ddp_frame(self, leds: list[tuple[int, int, int]]) -> None:
        self.ddp_frames.append(list(leds))

    def apply_command(self, cmd: dict) -> None:
        self.commands.append(dict(cmd))
        if "on" in cmd:
            self.on = bool(cmd["on"])
        if "brightness" in cmd:
            self.brightness = int(cmd["brightness"])


class _FakeManager(DeviceManager):
    def __init__(self, strands: list[_FakeStrand], data_dir: Path):
        super().__init__({"auto_discover": False}, data_dir)
        self.devices = {s.id: s for s in strands}
        for strand in strands:
            strand.catalog = self.catalog
            strand.preset_store = self.preset_store
            strand.sync_source = "sendspin"
            strand.frame_source = None
        self.sent_commands: list[tuple[str, dict]] = []

    def ordered_devices(self) -> list[_FakeStrand]:
        return list(self.devices.values())

    def send_command(self, dev_id: str, cmd: dict) -> None:
        self.sent_commands.append((dev_id, dict(cmd)))
        self.devices[dev_id].apply_command(cmd)


class TestMultiStrandDdp(unittest.TestCase):
    def _make_ddp_packet(self, offset_bytes: int, rgb_bytes: bytes, *, push: bool = True) -> bytes:
        flags = DDP_FLAG_VER1 | (DDP_FLAG_PUSH if push else 0)
        header = struct.pack("!BBBBIH", flags, 0, 1, 1, offset_bytes, len(rgb_bytes))
        return header + rgb_bytes

    def test_ddp_crosses_unequal_strands_and_preserves_pending_writes_on_reorder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            short, long = _FakeStrand("short"), _FakeStrand("long")
            short.capabilities = DeviceCapabilities(37)
            mgr = _FakeManager([short, long], Path(tmp))
            rx = DdpArtnetReceiver(mgr)
            addr, sock = ("192.0.2.5", 4048), _FakeSock()
            for destination, key in ((DDP_ID_STATUS, "status"), (DDP_ID_CONFIG, "config")):
                query = struct.pack("!BBBBIH", DDP_FLAG_VER1 | DDP_FLAG_QUERY, 0, 0, destination, 0, 0)
                rx._handle_ddp(query, addr, sock)
                self.assertEqual(json.loads(sock.sent[-1][10:])[key]["num_leds"], 287)
            rx._handle_ddp(self._make_ddp_packet(36 * 3, bytes(range(6))), addr, sock)
            self.assertEqual([len(s.ddp_frames[0]) for s in (short, long)], [37, 250])
            self.assertEqual(short.ddp_frames[0][-1], (0, 1, 2))
            self.assertEqual(long.ddp_frames[0][0], (3, 4, 5))

            rx._handle_ddp(self._make_ddp_packet(0, b"\x09\x08\x07", push=False), addr, sock)
            mgr.devices = {long.id: long, short.id: short}
            rx._handle_ddp(self._make_ddp_packet(0, b""), addr, sock)
            self.assertEqual(len(long.ddp_frames), 1)
            self.assertEqual(short.ddp_frames[1][0], (9, 8, 7))
            self.assertEqual(short.ddp_frames[1][-1], (0, 1, 2))

    def test_artnet_sync_flushes_both_sides_of_short_strand_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            short, long = _FakeStrand("short"), _FakeStrand("long")
            short.capabilities = DeviceCapabilities(37)
            rx = DdpArtnetReceiver(_FakeManager([short, long], Path(tmp)))
            header = b"Art-Net\x00"
            dmx = header + struct.pack("<H", 0x5000) + b"\0\x0e\0\0\0\0" + struct.pack("!H", 114)
            rx._handle_artnet(dmx + bytes(108) + bytes(range(6)))
            self.assertFalse(short.ddp_frames)
            rx._handle_artnet(header + struct.pack("<H", 0x5200) + b"\0\x0e\0\0")
            self.assertEqual(short.ddp_frames[0][-1], (0, 1, 2))
            self.assertEqual(long.ddp_frames[0][0], (3, 4, 5))

    def test_dirty_removal_and_independent_delivery_after_io_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second, third = [_FakeStrand(str(i)) for i in range(3)]
            mgr = _FakeManager([first, second, third], Path(tmp))
            rx = DdpArtnetReceiver(mgr)
            addr, sock = ("192.0.2.5", 4048), _FakeSock()
            data = bytes([1, 2, 3] * 250 + [4, 5, 6] * 250 + [7, 8, 9] * 250)
            rx._handle_ddp(self._make_ddp_packet(0, data, push=False), addr, sock)
            replacement = _FakeStrand(first.id)
            mgr.devices[first.id] = replacement
            with patch.object(second, "push_external_ddp_frame", side_effect=OSError("offline")) as send:
                rx._handle_ddp(self._make_ddp_packet(0, b""), addr, sock)
            send.assert_called_once_with([(4, 5, 6)] * 250)
            self.assertEqual(third.ddp_frames, [[(7, 8, 9)] * 250])
            self.assertEqual(first.ddp_frames + replacement.ddp_frames, [])
            rx._handle_ddp(self._make_ddp_packet(0, b"\x07"), addr, sock)
            self.assertEqual(replacement.ddp_frames[0][0], (7, 0, 0))

    def test_artnet_automatic_flush_and_short_packets(self):
        def packet(universe, payload):
            header = b"Art-Net\0" + struct.pack("<H", 0x5000) + b"\0\x0e\0\0"
            return header + struct.pack("<H", universe) + struct.pack("!H", len(payload)) + payload

        with tempfile.TemporaryDirectory() as tmp:
            short, long = _FakeStrand("short"), _FakeStrand("long")
            short.capabilities = DeviceCapabilities(37)
            mgr = _FakeManager([short, long], Path(tmp))
            rx = DdpArtnetReceiver(mgr)
            first = packet(0, bytes([1, 2, 3] * 170))
            for length in (13, 14, 17):
                rx._handle_artnet(first[:length])
            rx._handle_ddp(bytes(9), ("192.0.2.5", 4048), _FakeSock())
            self.assertFalse(rx._dirty_strands)
            rx._handle_artnet(first)
            self.assertEqual(short.ddp_frames + long.ddp_frames, [])
            rx._handle_artnet(packet(1, bytes([4, 5, 6] * 117)))
            self.assertEqual(short.ddp_frames, [[(1, 2, 3)] * 37])
            self.assertEqual(long.ddp_frames, [[(1, 2, 3)] * 133 + [(4, 5, 6)] * 117])
            del mgr.devices[long.id]
            rx._handle_artnet(packet(0, bytes([7, 8, 9] * 37)))
            self.assertEqual(short.ddp_frames[1], [(7, 8, 9)] * 37)

    def test_ddp_only_flushes_dirty_strand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s0 = _FakeStrand("s0")
            s1 = _FakeStrand("s1")
            mgr = _FakeManager([s0, s1], Path(tmp))
            rx = DdpArtnetReceiver(mgr)
            sock = _FakeSock()

            # Write only to Strand 0 (bytes 0..750)
            pkt0 = self._make_ddp_packet(0, bytes([255, 0, 0] * 250), push=True)
            rx._handle_ddp(pkt0, ("192.0.2.5", 4048), sock)  # type: ignore[arg-type]
            self.assertEqual(len(s0.ddp_frames), 1)
            self.assertEqual(s0.ddp_frames[0][0], (255, 0, 0))
            self.assertEqual(len(s1.ddp_frames), 0)

            # Now write only to Strand 1 (bytes 750..1500)
            pkt1 = self._make_ddp_packet(750, bytes([0, 0, 255] * 250), push=True)
            rx._handle_ddp(pkt1, ("192.0.2.5", 4048), sock)  # type: ignore[arg-type]
            self.assertEqual(len(s0.ddp_frames), 1)  # unchanged
            self.assertEqual(len(s1.ddp_frames), 1)
            self.assertEqual(s1.ddp_frames[0][0], (0, 0, 255))

    def test_framebuffer_resize_preserves_existing_pixels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s0 = _FakeStrand("s0")
            mgr = _FakeManager([s0], Path(tmp))
            rx = DdpArtnetReceiver(mgr)
            sock = _FakeSock()

            rx._handle_ddp(
                self._make_ddp_packet(0, bytes([12, 34, 56] * 250), push=False),
                ("192.0.2.5", 4048),
                sock,  # type: ignore[arg-type]
            )
            # Dynamically add a second strand and ensure resize keeps strand 0 intact
            s1 = _FakeStrand("s1")
            mgr.devices["s1"] = s1
            rx._ensure_fb_size()
            self.assertEqual(len(rx._fb), 1500)
            self.assertEqual(bytes(rx._fb[:3]), bytes([12, 34, 56]))
            self.assertEqual(bytes(rx._fb[750:753]), bytes([0, 0, 0]))

    def test_ddp_query_ids_and_reply_headers_match_on_cli_and_engine(self) -> None:
        from cli.ddp_bridge import H6870Bridge, StrandOutput

        self.assertEqual((DDP_ID_CONFIG, DDP_ID_STATUS), (250, 251))
        with tempfile.TemporaryDirectory() as tmp:
            strand = _FakeStrand("s0")
            rx = DdpArtnetReceiver(_FakeManager([strand], Path(tmp)))
            cli = H6870Bridge([StrandOutput("192.0.2.6", Mock(), 0)])
            addr = ("192.0.2.5", 4048)
            for handle, version in ((rx._handle_ddp, VERSION), (cli.handle_ddp, "1.0")):
                for dest, key in ((250, "config"), (251, "status")):
                    with self.subTest(handler=handle.__qualname__, dest=dest):
                        sock = _FakeSock()
                        handle(struct.pack("!BBBBIH", 0x42, 0, 0, dest, 0, 0), addr, sock)
                        reply, = sock.sent
                        self.assertEqual(struct.unpack("!BBBBIH", reply[:10]), (0x45, 0, 0, dest, 0, len(reply) - 10))
                        payload = json.loads(reply[10:])
                        self.assertEqual(set(payload), {key})
                        if key == "status":
                            self.assertEqual(payload[key]["ver"], version)
                        else:
                            self.assertEqual(payload[key]["ports"], [{"port": 0, "ts": 0, "l": 250}])
                        # A discovery reply must never be displayed as RGB data.
                        handle(reply, addr, sock)
                        handle(bytes([0x41]) + reply[1:], addr, sock)
                        self.assertEqual(len(sock.sent), 1)
            self.assertFalse(strand.ddp_frames)
            self.assertEqual(cli.frames_tx, 0)


class TestMultiStrandWled(unittest.TestCase):
    def test_wled_mixed_segments_share_only_supported_controls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch("wavefront.bridges.wled.primary_lan_ip", return_value=None):
            short, long = _FakeStrand("short"), _FakeStrand("long")
            short.capabilities = DeviceCapabilities(37)
            mgr = _FakeManager([short, long], Path(tmp))
            bridge = WledBridge(mgr)
            segments = bridge.build_state()["seg"]
            self.assertEqual([(s["start"], s["stop"], s["len"]) for s in segments], [(0, 37, 37), (37, 287, 250)])
            self.assertNotIn("cct", segments[0])
            self.assertIn("cct", segments[1])
            self.assertFalse(bridge.build_info()["leds"]["cct"])
            self.assertEqual(bridge.build_info()["leds"]["count"], 287)
            self.assertEqual(bridge.build_cfg()["hw"]["led"]["total"], 287)
            self.assertTrue(mgr.catalog.favorite_labels())
            self.assertTrue(set(mgr.catalog.favorite_labels()).isdisjoint(bridge.build_effects()))
            with self.assertRaisesRegex(ValueError, "white temperature"):
                bridge.apply_wled_state({"seg": [{"id": 1, "on": False}, {"id": 0, "cct": 10}]})
            self.assertEqual(short.commands + long.commands, [])
            bridge.apply_wled_state({"seg": [{"id": 1, "cct": 255}]})
            self.assertEqual(long.commands, [{"kelvin": 9000}])

    def test_wled_response_uses_one_inventory_and_per_segment_light_masks(self):
        with tempfile.TemporaryDirectory() as tmp, patch("wavefront.bridges.wled.primary_lan_ip", return_value=None):
            short, long = _FakeStrand("short"), _FakeStrand("long")
            short.capabilities = DeviceCapabilities(37)
            long.capabilities = DeviceCapabilities(250, kelvin_range=(2700, 6500))
            mgr = _FakeManager([short, long], Path(tmp))
            bridge = WledBridge(mgr)
            for build in (bridge.build_full, bridge.build_si):
                with patch.object(mgr, "ordered_devices", side_effect=[[short, long], [short]]) as inventory:
                    data = build()
                inventory.assert_called_once()
                leds = data["info"]["leds"]
                self.assertEqual((leds["lc"], leds["seglc"]), (5, [1, 5]))
                self.assertEqual(leds["count"], sum(s["len"] for s in data["state"]["seg"]))
                if "effects" in data:
                    self.assertEqual(data["info"]["fxcount"], len(data["effects"]))
            for cct, kelvin in ((0, 2700), (255, 6500)):
                bridge.apply_wled_state({"seg": [{"id": 1, "cct": cct}]})
                self.assertEqual(long.commands[-1]["kelvin"], kelvin)
                long.kelvin = kelvin
                self.assertEqual(bridge.build_state()["seg"][1]["cct"], cct)
            del mgr.devices[long.id]
            self.assertEqual(bridge.build_info()["leds"]["lc"], 1)

    def test_empty_inventory_preserves_wled_and_ddp_fallback(self):
        with tempfile.TemporaryDirectory() as tmp, patch("wavefront.bridges.wled.primary_lan_ip", return_value=None):
            mgr = _FakeManager([], Path(tmp))
            data = WledBridge(mgr).build_full()
            leds = data["info"]["leds"]
            self.assertEqual((leds["count"], leds["seglc"], leds["lc"]), (250, [5], 5))
            self.assertEqual(data["state"]["seg"][0]["stop"], 250)
            rx = DdpArtnetReceiver(mgr)
            self.assertEqual(rx._ensure_fb_size(), 250)
            rx._handle_ddp(struct.pack("!BBBBIH", DDP_FLAG_VER1 | DDP_FLAG_PUSH, 0, 1, 1, 0, 3)
                           + bytes([1, 2, 3]), ("192.0.2.5", 4048), _FakeSock())
            self.assertFalse(rx._dirty_strands)

    def test_wled_partial_segment_applies_global_to_untouched_strands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s0 = _FakeStrand("s0", on=True, brightness=100)
            s1 = _FakeStrand("s1", on=True, brightness=80)
            mgr = _FakeManager([s0, s1], Path(tmp))
            bridge = WledBridge(mgr)

            # Global on=False with seg only targeting segment 0 should also turn off segment 1
            bridge.apply_wled_state({"on": False, "seg": [{"id": 0, "bri": 128}]})
            self.assertFalse(s0.on)
            self.assertFalse(s1.on)

    def test_wled_out_of_range_segment_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s0 = _FakeStrand("s0", on=True, brightness=100)
            mgr = _FakeManager([s0], Path(tmp))
            bridge = WledBridge(mgr)
            bridge.apply_wled_state({"seg": [{"id": 99, "bri": 50}]})
            self.assertEqual(s0.commands, [])

    def test_wled_effects_include_custom_presets_and_state_aggregates_bri(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s0 = _FakeStrand("s0", on=False, brightness=100, ddp_enabled=False)
            s1 = _FakeStrand("s1", on=True, brightness=50, ddp_enabled=True)
            mgr = _FakeManager([s0, s1], Path(tmp))
            mgr.preset_store.save(
                {
                    "name": "Custom Spiral Test",
                    "category": "stream",
                    "layers": [{"generator": "helix", "blend": "add", "opacity": 1.0, "params": {}}],
                }
            )
            mgr.preset_store.save(
                {
                    "name": "Music Only Test",
                    "category": "music",
                    "layers": [{"generator": "vu_meter", "blend": "add", "opacity": 1.0, "params": {}}],
                }
            )
            bridge = WledBridge(mgr)
            effs = bridge.build_effects()
            self.assertIn("Custom Spiral Test", effs)
            self.assertNotIn("Music Only Test", effs)

            state = bridge.build_state()
            self.assertTrue(state["on"])
            # Average brightness across lit strands only (s1=50% -> ~127)
            self.assertAlmostEqual(state["bri"], 127, delta=1)
            # lor=0 when ANY strand accepts DDP live override
            self.assertEqual(state["lor"], 0)


class TestMultiStrandServer(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._data_dir = Path(self._tmp.name)
        self._patcher = patch("wavefront.engine.builtin_drivers.GoveeLanClient")
        mock_cls = self._patcher.start()
        self.controller = mock_cls.return_value
        self.controller.get_status.return_value = {
            "onOff": 1,
            "brightness": 80,
            "color": {"r": 255, "g": 120, "b": 40},
            "colorTemInKelvin": 0,
        }
        opts = {
            "api_port": 0,
            "ddp_port": 0,
            "artnet_port": 0,
            "auto_discover": False,
            "sendspin_enabled": False,
            "wled_enabled": True,  # JSON routes only, no dedicated listeners
            "wled_port": 0,
            "wled_mdns": False,
            "wled_audiosync_port": 0,
            "devices": [],
        }
        return create_app(options=opts, data_dir=self._data_dir)

    async def tearDownAsync(self) -> None:
        await super().tearDownAsync()
        self._patcher.stop()
        self._tmp.cleanup()

    async def test_inventory_snapshot_matches_info_and_websocket(self):
        engine = self.app[KEY_RUNTIME]
        await asyncio.to_thread(engine.manager.add_virtual_device, {"device_id": "desk", "pixel_count": 2})
        room = await engine.assemble_display(name="Room", member_ids=["desk"])
        await room.command({"rgb": [10, 20, 30]})
        self.app[KEY_SENDSPIN].pairing_token = "private-token"
        expected = await engine.snapshot()
        response = await self.client.get("/api/devices")
        self.assertEqual(await response.json(), {
            "devices": await engine.list_devices(),
            "active_runs": expected["active_runs"],
            "display_states": {room.display_id: (await room.snapshot())["light_state"]},
        })
        info = await (await self.client.get("/api/info")).json()
        async with self.client.ws_connect("/ws") as ws:
            snapshot = await ws.receive_json(timeout=2)
        for response in (info, snapshot):
            self.assertEqual(response["live_displays"], expected["live_displays"])
            self.assertEqual(response["active_runs"], expected["active_runs"])
            self.assertTrue(response["sendspin"]["pairing_available"])
            self.assertNotIn("pairing_token", response["sendspin"])
            self.assertIn("wled", response)
        self.assertEqual(snapshot["type"], "snapshot")
        self.assertNotIn("type", info)
        for name in ("version", "palettes", "custom_presets", "stream_effects", "music_visualizers"):
            self.assertEqual(snapshot[name], info[name])
        self.assertEqual(len(snapshot["all_scenes"]), info["scene_count"])
        self.assertNotIn("all_scenes", info)
        self.assertNotIn("scene_count", snapshot)

    async def test_bridge_events_match_http_status_without_exposing_the_pairing_token(self):
        engine = self.app[KEY_RUNTIME]
        primary, wled = self.app[KEY_SENDSPIN], self.app[KEY_WLED]
        primary.pairing_token = "private-token"
        pairing = await (await self.client.get("/api/sendspin")).json()
        self.assertEqual(pairing["sendspin"]["pairing_token"], "private-token")
        async with self.client.ws_connect("/ws") as ws, asyncio.timeout(3):
            self.assertEqual((await ws.receive_json())["type"], "snapshot")
            with patch.object(engine, "publish_bridge_status", wraps=engine.publish_bridge_status) as publish:
                response = await self.client.post("/api/sendspin", json={"latency_ms": 123})
                edited = await response.json()
                self.assertEqual(edited["sendspin"]["latency_ms"], 123)
                self.assertNotIn("pairing_token", edited["sendspin"])
                self.assertEqual(await ws.receive_json(), {"type": "sendspin_status", **edited})
                packet = {"fft": [.5] * 16, "sample_smth": 128, "sample_peak": 1}
                for _ in range(10):
                    wled._on_audiosync_packet(packet)
                update = await ws.receive_json()
                self.assertEqual(update, {"type": "wled_status", "wled": wled.status_dict()})
                self.assertTrue(update["wled"]["audiosync_streaming"])
                self.assertEqual([args.args[0] for args in publish.call_args_list], ["sendspin", "wled"])
            info = await (await self.client.get("/api/info")).json()
            self.assertEqual(info["sendspin"], edited["sendspin"])
            self.assertEqual(info["wled"], update["wled"])

    async def test_sendspin_rejects_invalid_edits_before_side_effects(self):
        primary = self.app[KEY_SENDSPIN]
        previous = primary.status_dict()
        with patch.object(primary, "reconnect") as reconnect, patch.object(primary, "publish_status") as publish:
            for body in (
                "{", "[]", "null", '{"latency_ms": true}', '{"latency_ms": null}',
                '{"latency_ms": 1.5}', '{"latency_ms": "25"}', '{"latency_ms": []}',
                '{"latency_ms": 125, "reconnect": "false"}',
            ):
                with self.subTest(body=body):
                    response = await self.client.post(
                        "/api/sendspin", data=body, headers={"Content-Type": "application/json"},
                    )
                    self.assertEqual(response.status, 400)
                    self.assertIn("error", await response.json())
            await self.app[KEY_RUNTIME].stop()
            response = await self.client.post("/api/sendspin", json={"latency_ms": 123, "reconnect": True})
            self.assertEqual(response.status, 503)
            reconnect.assert_not_awaited()
            publish.assert_not_called()
            self.assertEqual(primary.status_dict(), previous)

    async def test_slow_websocket_recovers_full_current_state_and_continues(self):
        engine = self.app[KEY_RUNTIME]
        await asyncio.to_thread(engine.manager.add_virtual_device, {"device_id": "desk", "pixel_count": 2})
        desk = engine.devices["desk"]
        layers = [{"generator": "helix", "blend": "add", "opacity": 1.0, "params": {}}]
        old = await engine.save_preset({"name": "Before", "category": "both", "layers": layers})
        entered, resume = asyncio.Event(), asyncio.Event()
        send = web.WebSocketResponse.send_json

        async def delay_first_update(socket, message):
            if message["type"] == "live_display_update" and not entered.is_set():
                entered.set()
                await resume.wait()
            await send(socket, message)

        with patch.object(web.WebSocketResponse, "send_json", delay_first_update):
            async with self.client.ws_connect("/ws") as ws, asyncio.timeout(4):
                initial = await ws.receive_json()
                self.assertEqual(initial["type"], "snapshot")
                try:
                    await desk.command({"brightness": 55})
                    await entered.wait()
                    for i in range(100):
                        engine.publish_bridge_status("counter", {"value": i})
                    self.app[KEY_SENDSPIN].set_latency_ms(135)
                    self.app[KEY_SENDSPIN].publish_status()
                    room = await engine.assemble_display(name="Room", member_ids=["desk"])
                    await desk.command({"brightness": 26})
                    self.app[KEY_SENDSPIN].pairing_token = "sensitive"
                    await engine.delete_preset(old["preset"]["id"])
                    await engine.save_preset({"name": "After", "category": "both", "layers": layers})
                finally:
                    resume.set()

                self.assertEqual((await ws.receive_json())["display"]["brightness"], 55)
                recovered = await ws.receive_json()
                self.assertEqual(recovered["type"], "snapshot")
                self.assertEqual(set(recovered), set(initial))
                for frame, present, absent in ((initial, "Before", "After"), (recovered, "After", "Before")):
                    self.assertEqual([p["name"] for p in frame["custom_presets"]], [present])
                    for key in ("stream_effects", "music_visualizers"):
                        self.assertIn(present, frame[key])
                        self.assertNotIn(absent, frame[key])
                self.assertEqual(recovered["live_displays"][0]["brightness"], 26)
                self.assertEqual(recovered["live_displays"][-1]["id"], room.display_id)
                self.assertTrue(recovered["sendspin"]["pairing_available"])
                self.assertEqual(recovered["sendspin"]["latency_ms"], 135)
                self.assertNotIn("pairing_token", recovered["sendspin"])
                await desk.command({"brightness": 32})
                self.assertEqual((await ws.receive_json())["display"]["brightness"], 32)

    async def test_ping_waits_for_compressed_recovery_snapshot(self):
        manager = self.app[KEY_RUNTIME].manager
        entered, resume, ping = asyncio.Event(), asyncio.Event(), asyncio.Event()
        send, receive = web.WebSocketResponse.send_json, web.WebSocketResponse.receive
        writes = []

        async def pause_snapshot(socket, message):
            writes.append(message["type"])
            if message["type"] == "snapshot":
                entered.set()
                await resume.wait()
            await send(socket, message)

        async def observe_ping(socket, *args, **kwargs):
            msg = await receive(socket, *args, **kwargs)
            if msg.type == WSMsgType.TEXT:
                ping.set()
            return msg

        with patch.object(web.WebSocketResponse, "receive", observe_ping):
            async with self.client.ws_connect("/ws", compress=15) as ws, asyncio.timeout(4):
                self.assertTrue(ws.compress)
                await ws.receive_json()
                with patch.object(web.WebSocketResponse, "send_json", pause_snapshot):
                    try:
                        for i in range(65):
                            manager.broadcast("counter", {"value": i})
                        await entered.wait()
                        await ws.send_json({"type": "ping"})
                        await ping.wait()
                        self.assertEqual(writes, ["snapshot"])
                    finally:
                        resume.set()
                    self.assertEqual((await ws.receive_json())["type"], "snapshot")
                    self.assertEqual(await ws.receive_json(), {"type": "pong"})
                    self.assertEqual(writes, ["snapshot", "pong"])

    async def test_failed_command_reply_after_sender_disconnect(self):
        manager = self.app[KEY_RUNTIME].manager
        await asyncio.to_thread(manager.add_virtual_device, {"device_id": "desk", "pixel_count": 2})
        entered, resume, replied = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def fail_command(data):
            entered.set()
            await resume.wait()
            raise OSError("strand offline")

        async def disconnect(socket, message):
            if message["type"] == "error":
                replied.set()
            raise ConnectionResetError("peer disconnected")

        with (
            self.assertNoLogs("aiohttp.server", level="ERROR"),
            patch.object(RuntimeTarget, "command", side_effect=fail_command),
        ):
            async with self.client.ws_connect("/ws") as ws, asyncio.timeout(4):
                await ws.receive_json()
                with patch.object(web.WebSocketResponse, "send_json", disconnect):
                    try:
                        await ws.send_json({"type": "command", "device_id": "desk", "data": {"on": True}})
                        await entered.wait()
                        manager.broadcast("change", {})
                        self.assertIn((await ws.receive()).type, (WSMsgType.CLOSE, WSMsgType.CLOSED))
                    finally:
                        resume.set()
                    await replied.wait()
                    while manager._streams:
                        await asyncio.sleep(0)

    async def test_websocket_rejects_non_object_command_data_and_keeps_listening(self):
        engine = self.app[KEY_RUNTIME]
        await asyncio.to_thread(engine.manager.add_virtual_device, {"device_id": "desk", "pixel_count": 2})
        display = await engine.assemble_display(name="Room", member_ids=["desk"])
        async with self.client.ws_connect("/ws") as ws, asyncio.timeout(3):
            await ws.receive_json()
            for kind, key, target in (("command", "device_id", "desk"), ("display_command", "display_id", display.display_id)):
                await ws.send_json({"type": kind, key: target, "data": "bad"})
                self.assertEqual(
                    await ws.receive_json(), {"type": "error", "message": "A light command must be a JSON object"},
                )
            await ws.send_json({"type": "ping"})
            self.assertEqual(await ws.receive_json(), {"type": "pong"})

    async def test_websocket_disconnect_drains_blocked_writer_and_unsubscribes(self):
        manager = self.app[KEY_RUNTIME].manager
        entered, finished = asyncio.Event(), asyncio.Event()
        send = web.WebSocketResponse.send_json

        async def block_change(socket, message):
            if message["type"] == "change":
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    finished.set()
            else:
                await send(socket, message)

        with patch.object(web.WebSocketResponse, "send_json", block_change):
            async with asyncio.timeout(3):
                async with self.client.ws_connect("/ws") as ws:
                    await ws.receive_json()
                    manager.broadcast("change", {})
                    await entered.wait()
                await finished.wait()
                while manager._streams:
                    await asyncio.sleep(0)
        self.assertFalse(manager._subscribers)

    async def test_websocket_finishes_when_runtime_stops(self):
        engine = self.app[KEY_RUNTIME]
        async with self.client.ws_connect("/ws") as ws, asyncio.timeout(3):
            await ws.receive_json()
            await engine.stop()
            self.assertIn((await ws.receive()).type, (WSMsgType.CLOSE, WSMsgType.CLOSED))
        self.assertFalse(engine.manager._streams)

    async def test_failed_websocket_write_ends_idle_receiver(self):
        manager = self.app[KEY_RUNTIME].manager
        async with self.client.ws_connect("/ws") as ws, asyncio.timeout(3):
            await ws.receive_json()
            with patch.object(web.WebSocketResponse, "send_json", side_effect=ConnectionResetError):
                manager.broadcast("change", {})
                self.assertIn((await ws.receive()).type, (WSMsgType.CLOSE, WSMsgType.CLOSED))
            while manager._streams:
                await asyncio.sleep(0)
        self.assertFalse(manager._subscribers)

    async def test_replacement_during_command_body_returns_not_found(self):
        await self._replace_during_read(patch_config=False)

    async def test_replacement_during_patch_body_returns_not_found(self):
        await self._replace_during_read(patch_config=True)

    async def _replace_during_read(self, patch_config):
        engine = self.app[KEY_RUNTIME]
        manager = engine.manager
        config = {"driver": "virtual", "device_id": "desk", "pixel_count": 2}
        await asyncio.to_thread(manager.add_virtual_device, config)
        read_body = web.Request.json
        for kind in (("device",) if patch_config else ("device", "display")):
            with self.subTest(kind=kind):
                started, resume = asyncio.Event(), asyncio.Event()

                async def slow_read(request):
                    started.set()
                    await resume.wait()
                    return await read_body(request)

                if kind == "device":
                    target_id = "desk"
                else:
                    target_id = (await engine.assemble_display(name="Room", member_ids=["desk"])).id
                resource = "display:" + target_id if kind == "display" else target_id
                path = f"/api/displays/{resource}/live" if kind == "display" else f"/api/devices/{resource}"
                with patch.object(web.Request, "json", slow_read):
                    request = (self.client.patch(path, json={"name": "Wrong"}) if patch_config
                               else self.client.post(path + "/command", json={"on": True}))
                    command = asyncio.create_task(request)
                    try:
                        await asyncio.wait_for(started.wait(), 2)
                        if kind == "device":
                            await asyncio.to_thread(manager.remove_device, target_id)
                            await asyncio.to_thread(manager.add_virtual_device, config)
                        else:
                            await asyncio.to_thread(manager.remove_display, "display:" + target_id)
                            replacement = await engine.assemble_display(name="Room", member_ids=["desk"], local_id=target_id)
                            self.assertEqual(replacement.id, target_id)
                    finally:
                        resume.set()
                    response = await command
                self.assertEqual(response.status, 404)
                self.assertEqual(await response.json(), {"error": f"Unknown {kind} {resource}"})
                replacement = engine.display_target(("device:" if kind == "device" else "display:") + target_id)
                self.assertNotEqual((await replacement.snapshot())["name"], "Wrong")
                self.assertFalse((await engine.devices["desk"].snapshot())["on"])
                if kind == "display":
                    self.assertFalse((await engine.live_displays["display:" + target_id].snapshot())["on"])

    async def test_websocket_reports_expired_handle_and_keeps_listening(self):
        engine = self.app[KEY_RUNTIME]
        await asyncio.to_thread(engine.manager.add_virtual_device, {"device_id": "desk", "pixel_count": 2})
        display = await engine.assemble_display(name="Room", member_ids=["desk"])
        async with self.client.ws_connect("/ws") as ws:
            await ws.receive_json()
            with patch.object(RuntimeTarget, "command", side_effect=KeyError("removed")) as command:
                for kind, key, target in (("command", "device_id", "desk"), ("display_command", "display_id", display.display_id)):
                    await ws.send_json({"type": kind, key: target, "data": {"brightness": 35}})
                    self.assertEqual(await ws.receive_json(timeout=2),
                                     {"type": "error", "message": "Unknown command target"})
                self.assertEqual(command.await_count, 2)
            await ws.send_json({"type": "command", "device_id": "desk", "data": {"brightness": 42}})
            update = await ws.receive_json(timeout=2)
            self.assertEqual(update["display"]["brightness"], 42)
            await ws.send_json({"type": "display_command", "display_id": display.display_id, "data": {"brightness": 64}})
            self.assertEqual((await ws.receive_json(timeout=2))["display"]["brightness"], 64)
            self.assertEqual((await ws.receive_json(timeout=2))["display"]["brightness"], 64)

    async def test_virtual_frame_of_expired_handle_returns_not_found(self):
        engine = self.app[KEY_RUNTIME]
        await asyncio.to_thread(engine.manager.add_virtual_device, {"device_id": "desk", "pixel_count": 2})
        with patch.object(RuntimeTarget, "virtual_frame", side_effect=KeyError("removed")) as frame:
            response = await self.client.get("/api/devices/desk/frame")
            self.assertEqual(response.status, 404)
            self.assertEqual(await response.json(), {"error": "Virtual device not found"})
            frame.assert_awaited_once()

    async def test_wled_http_virtual_segment(self):
        registered = await self.client.post("/api/devices", json={"driver": "virtual", "pixel_count": 37})
        strand = (await registered.json())["device"]
        state = await (await self.client.get("/json/state")).json()
        self.assertEqual(state["seg"][0]["stop"], 37)
        self.assertNotIn("cct", state["seg"][0])
        for path in ("/json", "/json/state"):
            rejected = await self.client.post(path, json={"seg": [{"id": 0, "cct": 100}]})
            self.assertEqual(rejected.status, 400)
            self.assertIn("white temperature", (await rejected.json())["error"])
        accepted = await self.client.post("/json/state", json={"seg": [{"id": 0, "col": [[20, 30, 40]]}]})
        self.assertEqual(accepted.status, 200)
        frame = await self.client.get(f"/api/devices/{strand['id']}/frame")
        self.assertEqual((await frame.json())["pixels"], [[20, 30, 40]] * 37)
        self.controller.get_status.assert_not_called()

    async def test_virtual_registration_commands_frame_and_removal(self):
        url = "/api/devices"
        body = {"driver": "virtual", "pixel_count": 37, "device_id": "desk"}
        for invalid in ({"driver": "other"}, {"ip": "192.0.2.1"}, {"pixel_count": 0},
                        {"pixel_count": 4097}, {"pixel_count": 1.5}, {"device_id": "../escape"}):
            self.assertEqual((await self.client.post(url, json={**body, **invalid})).status, 400)
        resp = await self.client.post(url, json=body)
        self.assertEqual(resp.status, 200)
        device = (await resp.json())["device"]
        self.assertEqual((device["driver"], device["capabilities"]["pixel_count"]), ("virtual", 37))
        self.assertTrue(device["reachable"])
        self.assertEqual((await self.client.post(url, json=body)).status, 400)
        self.assertEqual((await self.client.patch(url + "/desk", json={"pixel_count": 2})).status, 400)
        response = await self.client.post(url + "/desk/command", json={"rgb": [34, 46, 52], "brightness": 50})
        self.assertEqual(response.status, 200)
        frame = await self.client.get(url + "/desk/frame")
        self.assertEqual((await frame.json())["pixels"], [[17, 23, 26]] * 37)
        self.assertEqual((await self.client.post(url + "/desk/command", json={"kelvin": 3100})).status, 400)
        self.assertEqual((await self.client.delete(url + "/desk")).status, 200)
        self.assertEqual((await self.client.get(url + "/desk/frame")).status, 404)
        self.controller.get_status.assert_not_called()

    async def test_generated_id_and_frame_inspection(self):
        from wavefront.server import KEY_MANAGER

        base = "/api/devices"
        for row in ({"driver": "h6870", "ip": "192.0.2.1", "pixel_count": 37},
                    {"driver": "virtual", "pixel_count": 2, "device_id": "_tree"},
                    {"driver": "virtual", "pixel_count": 2, "device_id": "тест"},
                    {"driver": "virtual", "pixel_count": 2, "name": ""}):
            self.assertEqual((await self.client.post(base, json=row)).status, 400)
        created = await self.client.post(base, json={"driver": "virtual", "pixel_count": 2})
        device = (await created.json())["device"]
        self.assertRegex(device["id"], r"^virtual_[0-9a-f]{32}$")
        path = f"{base}/{device['id']}"
        frame = await self.client.get(path + "/frame")
        self.assertEqual(frame.headers["Cache-Control"], "no-store")
        self.assertEqual((await frame.json())["pixels"], [[0, 0, 0]] * 2)
        self.assertEqual((await self.client.patch(path, json={"driver": "h6870"})).status, 400)
        strand = self.app[KEY_MANAGER].devices[device["id"]]
        strand.apply_command({"on": True})
        strand.push_external_ddp_frame([(1, 2, 3), (4, 5, 6)])
        updated = await self.client.patch(path, json={"reverse": True, "name": "Preview"})
        self.assertEqual((await updated.json())["device"]["name"], "Preview")
        frame = await self.client.get(path + "/frame")
        self.assertEqual((await frame.json())["pixels"], [[4, 5, 6], [1, 2, 3]])
        physical = await self.client.post(base, json={"ip": "192.0.2.1"})
        real_id = (await physical.json())["device"]["id"]
        with patch.object(RuntimeTarget, "virtual_frame") as frame_read:
            self.assertEqual((await self.client.get(f"{base}/{real_id}/frame")).status, 404)
            frame_read.assert_not_awaited()

    async def test_default_server_rejects_custom_drivers_and_custom_options(self):
        for entry in ({"driver": "panel", "device_id": "wall", "options": {"size": 7}},
                      {"driver": "virtual", "device_id": "desk", "pixel_count": 5, "options": {}},
                      {"ip": "192.0.2.1", "options": {}}):
            response = await self.client.post("/api/devices", json=entry)
            self.assertEqual(response.status, 400)
            self.assertIn("error", await response.json())
        self.assertFalse(self.app[KEY_RUNTIME].devices)

    async def test_inventory_payloads_require_complete_valid_membership(self):
        engine = self.app[KEY_RUNTIME]
        desk = await engine.add_device({"driver": "virtual", "device_id": "desk", "pixel_count": 2})
        values = {"device_ids": ["desk"]}
        revision = (await engine.display_catalog())["revision"]
        for change in ({"device_ids": ["desk", "gone"]}, {"device_ids": "desk"}, {"arrangement": "bad"},
                       {"offsets": {"desk": [1, 2]}}, {"id": 42}):
            response = await self.client.post("/api/displays", json={
                "name": "Pair", "revision": revision, "assembly": {**values, **change},
            })
            self.assertEqual(response.status, 400)
        self.assertEqual(set(engine.live_displays), {"device:desk"})
        created = await self.client.post("/api/displays", json={"name": "Pair", "revision": revision, "assembly": values})
        obj = await created.json()
        self.assertEqual(obj["displays"][0]["id"], obj["display_id"])
        for key, status in ((obj["display_id"], 400), ("unknown", 404)):
            response = await self.client.put("/api/displays/" + key, json={
                "name": "Pair", "revision": obj["revision"], "assembly": {"device_ids": ["gone"]},
            })
            self.assertEqual(response.status, status)
        for raw in ("[", "[]", '{"name":42}'):
            self.assertEqual((await self.client.patch("/api/devices/desk", data=raw)).status, 400)
            self.assertEqual((await self.client.put("/api/displays/" + obj["display_id"], data=raw)).status, 400)
        for path in ("/api/devices", "/api/displays", "/api/devices/reorder"):
            self.assertEqual((await self.client.post(path, data="[")).status, 400)
        self.assertEqual((await self.client.post("/api/devices/reorder", json={"device_ids": [1]})).status, 400)
        await desk.remove()
        with self.assertRaises(KeyError):
            await desk.inventory()

    async def test_lan_address_and_http_registration_reuse_the_same_device(self):
        engine = self.app[KEY_RUNTIME]
        address = "192.0.2.1"
        first = await engine.add_lan_address(address, suggested_id="desk", name="Desk")
        again = await engine.add_lan_address(address, suggested_id="other")
        self.assertEqual(first.id, again.id)
        for _ in range(2):
            resp = await self.client.post("/api/devices", json={"ip": address, "device_id": "second"})
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
            self.assertEqual(payload["device"]["id"], first.id)
            self.assertEqual(payload["devices"], [await first.snapshot()])

    async def test_removal_between_commit_and_response(self):
        engine = self.app[KEY_RUNTIME]
        await engine.add_device({"driver": "virtual", "device_id": "desk", "pixel_count": 2})
        inventory = RuntimeTarget.inventory

        async def removed(target):
            await target.remove()
            return await inventory(target)

        for kind, body in (
            ("device", {"driver": "virtual", "device_id": "other", "pixel_count": 2}),
        ):
            path = f"/api/{kind}s"
            with patch.object(RuntimeTarget, "inventory", removed):
                response = await self.client.post(path, json=body)
                self.assertEqual(response.status, 404)
                self.assertIn("removed during registration", (await response.json())["error"])
            created = await (await self.client.post(path, json=body)).json()
            with patch.object(RuntimeTarget, "inventory", removed):
                response = await self.client.patch(path + "/" + created[kind]["id"], json={"name": "Updated"})
                self.assertEqual(response.status, 404)
                self.assertIn("removed after update", (await response.json())["error"])

    async def test_physical_id_collision_stays_addressable(self):
        for i, raw_id in enumerate(("a_b", "a/b", "a\x00b"), 1):
            response = await self.client.post("/api/devices", json={"ip": f"192.0.2.{i}", "device_id": raw_id})
            if i == 3:
                self.assertEqual(response.status, 400)
                continue
            self.assertEqual(response.status, 200)
            device_id = (await response.json())["device"]["id"]
            self.assertRegex(device_id, r"^[a-z0-9_]+$")
            result = await self.client.patch(f"/api/devices/{device_id}", json={"name": f"Tree {i}"})
            self.assertEqual(result.status, 200)
        self.assertEqual(len(self.app[KEY_RUNTIME].devices), 2)

    async def test_add_validates_ip_patch_reorder_and_delete(self) -> None:
        # Reject invalid / multicast / unspecified IPs
        for bad_ip in ("", "not-an-ip", "239.255.0.1", "0.0.0.0", "255.255.255.255"):
            resp = await self.client.post("/api/devices", json={"ip": bad_ip, "name": "Bad"})
            self.assertEqual(resp.status, 400, f"Expected 400 for ip={bad_ip!r}")

        # Add two valid strands (RFC 5737 TEST-NET-1 documentation IPs)
        r1 = await self.client.post("/api/devices", json={"ip": "192.0.2.10", "name": "Tree Left"})
        self.assertEqual(r1.status, 200)
        dev1 = (await r1.json())["device"]

        r2 = await self.client.post("/api/devices", json={"ip": "192.0.2.20", "name": "Tree Right"})
        self.assertEqual(r2.status, 200)
        dev2 = (await r2.json())["device"]

        # PATCH rename + geometry settings
        rp = await self.client.patch(
            f"/api/devices/{dev1['id']}",
            json={"name": "Front Tree", "reverse": True, "turns": 12.5, "top_down": True},
        )
        self.assertEqual(rp.status, 200)
        patched = (await rp.json())["device"]
        self.assertEqual(patched["name"], "Front Tree")
        self.assertTrue(patched["reverse"])
        self.assertAlmostEqual(patched["turns"], 12.5)
        self.assertTrue(patched["top_down"])

        # Verify WS receives live_displays_update on reorder & delete
        ws = await self.client.ws_connect("/ws")
        snap = await ws.receive_json()
        self.assertEqual(snap["type"], "snapshot")
        self.assertEqual([d["local_id"] for d in snap["live_displays"]], [dev1["id"], dev2["id"]])

        # Reject invalid reorder payload
        bad_ro = await self.client.post("/api/devices/reorder", json={"device_ids": "not-a-list"})
        self.assertEqual(bad_ro.status, 400)

        # Reorder [dev2, dev1]
        ro = await self.client.post("/api/devices/reorder", json={"device_ids": [dev2["id"], dev1["id"]]})
        self.assertEqual(ro.status, 200)
        ro_body = await ro.json()
        self.assertEqual([d["id"] for d in ro_body["devices"]], [dev2["id"], dev1["id"]])

        ws_msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
        self.assertEqual(ws_msg["type"], "live_displays_update")
        self.assertEqual([d["local_id"] for d in ws_msg["live_displays"]], [dev2["id"], dev1["id"]])

        # Check saved order and patched fields
        persisted = read_inventory(self._data_dir).devices
        self.assertEqual([d["ip"] for d in persisted], ["192.0.2.20", "192.0.2.10"])
        self.assertEqual(persisted[1]["name"], "Front Tree")
        self.assertTrue(persisted[1]["reverse"])
        self.assertAlmostEqual(persisted[1]["turns"], 12.5)
        self.assertTrue(persisted[1]["top_down"])

        # DELETE dev2 while holding a reference (simulating in-flight Sendspin/WLED/poll callers)
        from wavefront.server import KEY_MANAGER
        mgr = self.app[KEY_MANAGER]
        stale_dev2 = mgr.devices[dev2["id"]]
        self.controller.razer_colors.side_effect = OSError(9, "Bad file descriptor")
        self.controller.set_power.side_effect = OSError(9, "Bad file descriptor")

        rd = await self.client.delete(f"/api/devices/{dev2['id']}")
        self.assertEqual(rd.status, 200)
        rd_body = await rd.json()
        self.assertEqual([d["id"] for d in rd_body["devices"]], [dev1["id"]])

        ws_del = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
        self.assertEqual(ws_del["type"], "live_displays_update")
        self.assertEqual([d["local_id"] for d in ws_del["live_displays"]], [dev1["id"]])

        # Post-close operations on stale reference must be safe no-ops and never broadcast a zombie
        self.assertFalse(stale_dev2.can_accept_source("sendspin"))
        stale_dev2.push_music_frame([(255, 0, 0)] * 250, source="sendspin")
        stale_dev2.apply_command({"on": True})
        stale_dev2.release_realtime_source("sendspin")
        stale_dev2.poll_status_once(address_changed=True)
        mgr._broadcast_device(stale_dev2)
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(ws.receive_json(), timeout=0.15)

        # Deleting missing strand returns 404
        rd_404 = await self.client.delete("/api/devices/nonexistent")
        self.assertEqual(rd_404.status, 404)

        await ws.close()


if __name__ == "__main__":
    unittest.main()
