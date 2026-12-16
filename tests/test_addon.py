"""Automated unit & HTTP/WebSocket tests for the Wavefront app & HA manifests."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import py_compile
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp.test_utils import AioHTTPTestCase
from wavefront.bridges.sendspin import (
    decode_sendspin_loudness,
    decode_sendspin_peak,
    decode_sendspin_spectrum,
)
from wavefront.bridges.wled import WLED_AUDIOSYNC_V2_FMT, parse_wled_audiosync_v2
from wavefront.effects.audio import MUSIC_VISUALIZERS, AudioState, MusicEffectEngine
from wavefront.effects.spatial import STREAM_EFFECTS, export_xlights_xml, generate_cone_spiral
from wavefront.server import create_app
from wavefront.protocol.lan import map_250_to_243


class TestStaticAndCatalog(unittest.TestCase):
    def test_all_python_files_compile(self) -> None:
        py_files = [
            ROOT / "setup.py",
            *ROOT.glob("wavefront/**/*.py"),
            *ROOT.glob("apps/**/*.py"),
            *ROOT.glob("packages/*/src/**/*.py"),
            *ROOT.glob("custom_components/wavefront/*.py"),
            *ROOT.glob("cli/**/*.py"),
        ]
        py_files = [f for f in py_files if "__pycache__" not in f.parts]
        self.assertGreaterEqual(len(py_files), 24)
        for f in py_files:
            py_compile.compile(str(f), doraise=True)

    def test_all_json_manifests_valid(self) -> None:
        json_files = [
            ROOT / "hacs.json",
            ROOT / "custom_components/wavefront/manifest.json",
            ROOT / "custom_components/wavefront/strings.json",
            ROOT / "custom_components/wavefront/translations/en.json",
        ]
        parsed: dict[str, dict] = {}
        for f in json_files:
            data = json.loads(f.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)
            parsed[f.name] = data

        # strings.json and translations/en.json must stay identical
        self.assertEqual(parsed["strings.json"], parsed["en.json"])

        # Every entity translation_key across HA platforms must exist in strings.json
        strings_entity = parsed["strings.json"].get("entity", {})
        expected_keys = {
            "sensor": ("active_mode", "live_sync_status", "ddp_fps", "geometry_map"),
            "select": ("palette", "all_scenes", "sync_source", "music_visualizer"),
            "number": ("effect_speed", "stream_fps", "sensitivity", "smoothing", "sendspin_sync_offset"),
            "button": ("stop_effect", "discover_lan", "reconnect_sendspin"),
        }
        for platform, keys in expected_keys.items():
            self.assertIn(platform, strings_entity)
            for k in keys:
                self.assertIn(k, strings_entity[platform], f"Missing translation for {platform}.{k}")

        # Required service translations and reconfigure flow strings
        self.assertIn("reconfigure", parsed["strings.json"]["config"]["step"])
        for svc in ("play_scene", "play_custom_scene", "stop_effect", "discover"):
            self.assertIn(svc, parsed["strings.json"]["services"])

    def test_all_stream_effects_and_mapping(self) -> None:
        pts = generate_cone_spiral(250)
        for name, builder in STREAM_EFFECTS.items():
            render = builder(pts, lambda: 50.0, lambda: [(255, 0, 0), (0, 255, 0)])
            leds = render(1.25)
            self.assertEqual(len(leds), 250, f"{name} returned wrong LED count")
            mapped = map_250_to_243(leds)
            self.assertEqual(len(mapped), 243)

    def test_music_visualizers_render_250_leds(self) -> None:
        pts = generate_cone_spiral(250)
        engine = MusicEffectEngine()
        audio = AudioState(
            loudness=0.8,
            bass=0.9,
            mids=0.6,
            highs=0.7,
            spectrum=[0.5] * 16,
            peak_flash=0.8,
            downbeat_flash=0.9,
            album_colors=[(255, 40, 80), (40, 200, 255)],
            playing=True,
        )
        self.assertGreaterEqual(len(MUSIC_VISUALIZERS), 12)
        for vis_name in MUSIC_VISUALIZERS:
            for sens, smooth in ((0.5, 0.1), (2.0, 0.7)):
                leds = engine.render(
                    vis_name, audio, pts, [], 1.5, sensitivity=sens, smoothing=smooth, speed=65.0
                )
                self.assertEqual(len(leds), 250, f"Music visualizer {vis_name} failed")
                self.assertEqual(len(map_250_to_243(leds)), 243)

    def test_xlights_xml_valid(self) -> None:
        pts = generate_cone_spiral(250)
        xml_str = export_xlights_xml(pts)
        root = ET.fromstring(xml_str)
        self.assertEqual(root.tag, "custommodel")
        self.assertEqual(root.attrib["parm1"], "40")
        self.assertEqual(root.attrib["parm2"], "60")

    def test_wled_audiosync_v2_parser(self) -> None:
        pkt = struct.pack(
            WLED_AUDIOSYNC_V2_FMT,
            b"00002\x00",
            0,
            0,
            180.0,
            127.5,
            2,
            0,
            *([255] * 4 + [128] * 6 + [64] * 6),
            0,
            95.0,
            440.0,
        )
        self.assertEqual(len(pkt), 44)
        parsed = parse_wled_audiosync_v2(pkt)
        assert parsed is not None
        self.assertAlmostEqual(parsed["sample_smth"], 127.5, places=2)
        self.assertEqual(parsed["sample_peak"], 2)
        self.assertEqual(len(parsed["fft"]), 16)
        self.assertAlmostEqual(parsed["fft"][0], 1.0)
        self.assertIsNone(parse_wled_audiosync_v2(b"bad"))

    def test_sendspin_dbu16_and_peak_decoding(self) -> None:
        # Silence & noise gate
        self.assertEqual(decode_sendspin_loudness(0), 0.0)
        self.assertEqual(decode_sendspin_loudness(1000), 0.0)
        # Typical program level (~-15 dB => ~49151) produces strong perceptual energy
        mid_loud = decode_sendspin_loudness(49151)
        self.assertGreater(mid_loud, 0.4)
        self.assertLessEqual(mid_loud, 1.0)
        # Pink-noise EQ boosts high bins relative to bass bins at equal dB input
        spec = decode_sendspin_spectrum([32768] * 16)
        self.assertEqual(len(spec), 16)
        self.assertGreater(spec[15], spec[0])
        # Peak strength is uint8 (0..255): below gate is 0, strong hit reaches ~1.0
        self.assertEqual(decode_sendspin_peak(0), 0.0)
        self.assertEqual(decode_sendspin_peak(50), 0.0)
        self.assertGreater(decode_sendspin_peak(160), 0.65)
        self.assertEqual(decode_sendspin_peak(255), 1.0)


class TestServerMaintenance(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_saved_driver_fails_before_opening_sockets(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "devices.json"
        path.write_text(json.dumps([{"ip": "192.0.2.1"}, {"driver": "panel", "device_id": "wall"}]))
        before = path.read_bytes()
        app = create_app(data_dir=folder)
        app.freeze()
        with patch("socket.socket", side_effect=AssertionError("Unexpected socket")):
            with self.assertRaisesRegex(ValueError, "Unknown device driver"):
                await app.startup()
            await app.cleanup()
        self.assertEqual(path.read_bytes(), before)

    async def test_cleanup_drains_readbacks_before_closing_devices(self):
        from wavefront.server import KEY_MANAGER

        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("wavefront.engine.builtin_drivers.GoveeLanClient"))
        app = create_app({
            "auto_discover": False, "ddp_port": 0, "artnet_port": 0,
            "sendspin_enabled": False, "wled_enabled": False,
            "devices": [{"ip": "192.0.2.1"}],
        }, data_dir=Path(tmp))
        app.freeze()
        await app.startup()
        manager = app[KEY_MANAGER]
        device = manager.ordered_devices()[0]
        entered, release = threading.Event(), threading.Event()
        events = []

        def poll(*, after_command, final_attempt, expected_generation):
            self.assertEqual(expected_generation, device._readback_generation)
            entered.set()
            release.wait(3)
            events.append("read")

        close = device.close

        def record_close():
            events.append("close")
            self.assertIsNone(manager.request_readback)
            close()

        with patch.object(device, "poll_status_once", poll), patch.object(device, "close", record_close):
            manager.request_readback(device)
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            await app.shutdown()
            cleanup = asyncio.create_task(app.cleanup())
            try:
                await asyncio.sleep(0)
                self.assertFalse(cleanup.done())
            finally:
                release.set()
                await cleanup
        self.assertEqual(events, ["read", "close"])


class TestAddonServerAPI(AioHTTPTestCase):
    async def get_application(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._patcher = patch("wavefront.engine.builtin_drivers.GoveeLanClient")
        mock_cls = self._patcher.start()
        mock_inst = mock_cls.return_value
        mock_inst.get_status.return_value = {
            "onOff": 1,
            "brightness": 80,
            "color": {"r": 255, "g": 120, "b": 40},
            "colorTemInKelvin": 0,
        }
        self._mock_client = mock_inst
        opts = {
            "api_port": 0,
            "ddp_port": 0,
            "artnet_port": 0,
            "auto_discover": False,
            "sendspin_enabled": False,
            "wled_enabled": True,
            "wled_port": 0,
            "wled_mdns": False,
            "wled_audiosync_port": 0,
            "devices": [{"ip": "127.0.0.1", "name": "Test Tree"}],
        }
        return create_app(options=opts, data_dir=Path(self._tmpdir.name))

    async def tearDownAsync(self):
        await super().tearDownAsync()
        self._patcher.stop()
        self._tmpdir.cleanup()

    async def test_sendspin_pairing_token_scoped_to_unpaired_endpoint(self) -> None:
        from wavefront.server import KEY_SENDSPIN

        sendspin = self.app[KEY_SENDSPIN]
        sendspin.pairing_token = "SP:TESTTOKEN123"
        sendspin.paired = False

        # /api/info and /ws snapshots must not leak pairing_token
        info = await (await self.client.get("/api/info")).json()
        self.assertTrue(info["sendspin"]["pairing_available"])
        self.assertNotIn("pairing_token", info["sendspin"])

        async with self.client.ws_connect("/ws") as ws:
            snap = await ws.receive_json()
            self.assertTrue(snap["sendspin"]["pairing_available"])
            self.assertNotIn("pairing_token", snap["sendspin"])

        # GET /api/sendspin exposes the token only while unpaired; POST does not
        sp_get = await (await self.client.get("/api/sendspin")).json()
        self.assertEqual(sp_get["sendspin"]["pairing_token"], "SP:TESTTOKEN123")
        sp_post = await (await self.client.post("/api/sendspin", json={"latency_ms": 25})).json()
        self.assertNotIn("pairing_token", sp_post["sendspin"])

        # Once paired, GET /api/sendspin omits the token as well
        sendspin.paired = True
        sp_paired = await (await self.client.get("/api/sendspin")).json()
        self.assertFalse(sp_paired["sendspin"]["pairing_available"])
        self.assertNotIn("pairing_token", sp_paired["sendspin"])

    async def test_command_burst_triggers_one_verified_websocket_update(self):
        async with self.client.ws_connect("/ws") as ws:
            snapshot = await ws.receive_json()
            dev = snapshot["live_displays"][0]
            self._mock_client.get_status.return_value = {"onOff": 1, "brightness": 75}
            self._mock_client.get_status.reset_mock()
            for brightness in (69, 75):
                response = await self.client.post(
                    f"/api/devices/{dev['local_id']}/command", json={"brightness": brightness}
                )
                self.assertEqual(response.status, 200)
            async with asyncio.timeout(3):
                while True:
                    event = await ws.receive_json()
                    if event["display"]["reported_state"]["brightness"] == 75:
                        break
            self._mock_client.get_status.assert_called_once()

    async def test_busy_device_snapshot_keeps_http_loop_responsive(self) -> None:
        device = (await (await self.client.get("/api/devices")).json())["devices"][0]
        path = f"/api/devices/{device['id']}/command"
        # Publish a known state first. The initial hardware poll can race
        # this test, and a device with no published snapshot has to wait.
        original = [255, 120, 40]
        self.assertEqual((await self.client.post(path, json={"rgb": original})).status, 200)
        entered = threading.Event()
        release = threading.Event()

        def delay_write(*_args, **_kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            self._mock_client.get_status.return_value["color"] = {"r": 1, "g": 2, "b": 3}

        self._mock_client.set_color.side_effect = delay_write
        command = asyncio.create_task(self.client.post(path, json={"rgb": [1, 2, 3]}))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            async with asyncio.timeout(1):
                snapshot, scenes = await asyncio.gather(
                    self.client.get("/api/devices"), self.client.get("/api/scenes")
                )
                self.assertEqual(scenes.status, 200)
                self.assertEqual(snapshot.status, 200)
                pending = (await snapshot.json())["devices"][0]
                self.assertTrue(pending["state_pending"])
                self.assertEqual(pending["rgb"], original)
                self.assertFalse(command.done())
        finally:
            release.set()
            self.assertEqual((await command).status, 200)
        current = (await (await self.client.get("/api/devices")).json())["devices"][0]
        self.assertFalse(current.get("state_pending"))
        self.assertEqual(current["rgb"], [1, 2, 3])

    async def test_http_endpoints_and_ws_push(self) -> None:
        # 1. Ingress UI HTML & static assets (no-cache + traversal guard)
        resp = await self.client.get("/")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers.get("Cache-Control"), "no-cache")
        studio = await resp.text()
        self.assertIn("<title>Wavefront</title>", studio)
        self.assertIn("./static/home.js", studio)
        self.assertIn('href="#control"', studio)
        resp = await self.client.get("/advanced")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers.get("Cache-Control"), "no-cache")
        text = await resp.text()
        self.assertIn("<title>Wavefront · Advanced controls</title>", text)
        self.assertIn("./static/styles.css", text)
        self.assertIn("./static/app.js", text)
        self.assertLess(text.index("./static/light_commands.js"), text.index("./static/app.js"))
        self.assertEqual((await self.client.get("/static/light_commands.js")).status, 200)

        css_resp = await self.client.get("/static/styles.css")
        self.assertEqual(css_resp.status, 200)
        self.assertIn("text/css", css_resp.content_type)
        self.assertEqual(css_resp.headers.get("Cache-Control"), "no-cache")

        js_resp = await self.client.get("/static/app.js")
        self.assertEqual(js_resp.status, 200)
        self.assertIn("javascript", js_resp.content_type)
        self.assertEqual(js_resp.headers.get("Cache-Control"), "no-cache")

        png_resp = await self.client.get("/static/icon.png")
        self.assertEqual(png_resp.status, 200)
        self.assertEqual(png_resp.content_type, "image/png")
        self.assertEqual(png_resp.headers.get("Cache-Control"), "no-cache")
        self.assertTrue((await png_resp.read()).startswith(b"\x89PNG\r\n\x1a\n"))

        missing_resp = await self.client.get("/static/missing.js")
        self.assertEqual(missing_resp.status, 404)
        trav_resp = await self.client.get("/static/..%2Fapp.py")
        self.assertEqual(trav_resp.status, 404)

        # 2. Info & scenes
        info = await (await self.client.get("/api/info")).json()
        self.assertEqual(info["name"], "Wavefront Engine")
        self.assertEqual(info["scene_count"], 161)
        self.assertEqual(len(info["live_displays"]), 1)
        dev_id = info["live_displays"][0]["local_id"]

        scenes = await (await self.client.get("/api/scenes")).json()
        self.assertEqual(len(scenes["scenes"]), 161)

        # 3. WebSocket snapshot + live push when command is issued
        async with self.client.ws_connect("/ws") as ws:
            snap = await ws.receive_json()
            self.assertEqual(snap["type"], "snapshot")
            self.assertEqual(len(snap["live_displays"]), 1)

            # Trigger a custom onboard scene via REST -> should push WS live_display_update
            cmd_resp = await self.client.post(
                f"/api/devices/{dev_id}/command",
                json={"scene": "Christmas Stripe B", "speed": 45, "custom_colors": ["#0080FF", "#FFFFFF"]},
            )
            self.assertEqual(cmd_resp.status, 200)
            ev = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ev["type"], "live_display_update")
            self.assertEqual(ev["display"]["mode"], "scene")
            self.assertEqual(ev["display"]["speed"], 45)
            self.assertTrue(self._mock_client.send_pt_real.called)

            # Exit onboard scene back to solid color via stop_effect
            await self.client.post(f"/api/devices/{dev_id}/command", json={"stop_effect": True})
            ev_stop = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ev_stop["display"]["mode"], "color")
            self.assertEqual(ev_stop["display"]["effect"], "")

            # Power cycling leaves a retired animation stopped.
            await self.client.post(f"/api/devices/{dev_id}/command", json={"effect": "3D: Barber"})
            ev2 = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ev2["display"]["mode"], "stream")
            await asyncio.sleep(0.08)

            await self.client.post(f"/api/devices/{dev_id}/command", json={"on": False})
            ev3 = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ev3["display"]["mode"], "off")
            self.assertEqual(ev3["display"]["effect"], "")
            self.assertFalse(ev3["display"]["on"])

            await self.client.post(f"/api/devices/{dev_id}/command", json={"on": True})
            ev4 = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ev4["display"]["mode"], "color")
            self.assertEqual(ev4["display"]["effect"], "")

            await self.client.post(
                f"/api/devices/{dev_id}/command",
                json={"music_visualizer": "3D Bass Ripples", "music_sensitivity": 165, "music_smoothing": 50},
            )
            ev_ma = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ev_ma["display"]["music_visualizer"], "3D Bass Ripples")
            self.assertEqual(ev_ma["display"]["music_sensitivity"], 165)
            self.assertEqual(ev_ma["display"]["music_smoothing"], 50)

            # Priority-based sync_source switching (sendspin <-> wled_ddp <-> off)
            await self.client.post(f"/api/devices/{dev_id}/command", json={"sync_source": "wled_ddp"})
            ev_wled = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ev_wled["display"]["sync_source"], "wled_ddp")
            self.assertTrue(ev_wled["display"]["ddp_enabled"])
            self.assertFalse(ev_wled["display"]["music_sync_enabled"])

            await self.client.post(f"/api/devices/{dev_id}/command", json={"sync_source": "off"})
            ev_off = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ev_off["display"]["sync_source"], "off")
            self.assertFalse(ev_off["display"]["ddp_enabled"])
            self.assertFalse(ev_off["display"]["music_sync_enabled"])

            await self.client.post(f"/api/devices/{dev_id}/command", json={"sync_source": "sendspin"})
            ev_sp = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ev_sp["display"]["sync_source"], "sendspin")
            self.assertTrue(ev_sp["display"]["ddp_enabled"])
            self.assertTrue(ev_sp["display"]["music_sync_enabled"])

            await self.client.post(f"/api/devices/{dev_id}/command", json={"effect": "3D: Barber"})
            restarted = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(restarted["display"]["mode"], "stream")
            await self.client.post(f"/api/devices/{dev_id}/command", json={"effect": "off"})
            ev5 = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            self.assertEqual(ev5["display"]["mode"], "color")
            self.assertEqual(ev5["display"]["effect"], "")

        # 4. Active 3D map inspection & xLights export endpoints
        mresp = await self.client.get(f"/api/devices/{dev_id}/map")
        self.assertEqual(mresp.status, 200)
        mdata = await mresp.json()
        self.assertEqual(mdata["source"], "cone")
        self.assertEqual(mdata["led_count"], 250)
        self.assertEqual(len(mdata["leds"]), 250)

        xresp = await self.client.get(f"/api/devices/{dev_id}/xmodel")
        self.assertEqual(xresp.status, 200)
        ET.fromstring(await xresp.text())

        # 5. Virtual WLED JSON API (/json, /json/info, /json/state, /json/si, /json/cfg)
        winfo = await (await self.client.get("/json/info")).json()
        self.assertEqual(winfo["brand"], "WLED")
        self.assertEqual(winfo["leds"]["count"], 250)
        self.assertEqual(len(winfo["mac"]), 12)

        wfull = await (await self.client.get("/json")).json()
        self.assertIn("state", wfull)
        self.assertIn("info", wfull)
        self.assertGreater(len(wfull["effects"]), 10)
        self.assertGreater(len(wfull["palettes"]), 5)

        wcfg = await (await self.client.get("/json/cfg")).json()
        self.assertIn("live", wcfg["if"])

        wpost = await (
            await self.client.post(
                "/json/state",
                json={"on": True, "bri": 204, "v": True, "seg": [{"id": 0, "col": [[10, 200, 50]], "fx": 0}]},
            )
        ).json()
        self.assertTrue(wpost["on"])
        self.assertEqual(wpost["seg"][0]["col"][0], [10, 200, 50])
        self.assertEqual(wpost["seg"][0]["fx"], 0)


if __name__ == "__main__":
    unittest.main()
