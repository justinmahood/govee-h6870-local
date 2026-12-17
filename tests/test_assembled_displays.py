"""Assembled displays, single-pass rendering, Designer and joint calibration."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp.test_utils import AioHTTPTestCase
from wavefront.engine.inventory import read_inventory
from wavefront.effects.audio import MUSIC_VISUALIZERS, SPEECH_MOODS, AudioState, MusicEffectEngine
from wavefront.effects.composer import ComposedEffectRenderer, EffectPreset, STARTER_TEMPLATES
from wavefront.effects.spatial import (
    LED_COUNT,
    RAZER_COUNT,
    STREAM_EFFECTS,
    compose_unified_points,
    export_xlights_xml,
    generate_cone_spiral,
    rotate_points_z,
    triangulate_captures,
)
from wavefront.server import KEY_MANAGER, create_app


class TestUnifiedSpatialAndAudio(unittest.TestCase):
    def test_compose_stacked_and_side_by_side_500_leds(self) -> None:
        cone = generate_cone_spiral(LED_COUNT)

        stacked = compose_unified_points([cone, cone], arrangement="stacked")
        self.assertEqual(len(stacked), 500)
        self.assertLessEqual(max(p[2] for p in stacked[:250]), 0.5001)
        self.assertGreaterEqual(min(p[2] for p in stacked[250:]), 0.4999)

        sbs = compose_unified_points([cone, cone], arrangement="side_by_side")
        self.assertEqual(len(sbs), 500)
        mean_x0 = sum(p[0] for p in sbs[:250]) / 250
        mean_x1 = sum(p[0] for p in sbs[250:]) / 250
        self.assertLess(mean_x0, -0.2)
        self.assertGreater(mean_x1, 0.2)
        for x, y, z in sbs:
            self.assertTrue(-1.01 <= x <= 1.01)
            self.assertTrue(-1.01 <= y <= 1.01)
            self.assertTrue(-0.01 <= z <= 1.01)

        inter = compose_unified_points([cone, cone], arrangement="interleaved")
        self.assertEqual(len(inter), 500)
        # Both strands span full height [0, 1] and Strand 1 is rotated 180 deg around Z
        self.assertAlmostEqual(min(p[2] for p in inter[:250]), 0.0, places=3)
        self.assertAlmostEqual(max(p[2] for p in inter[:250]), 1.0, places=3)
        self.assertAlmostEqual(min(p[2] for p in inter[250:]), 0.0, places=3)
        self.assertAlmostEqual(max(p[2] for p in inter[250:]), 1.0, places=3)
        self.assertAlmostEqual(inter[0][0], -inter[250][0], places=4)
        self.assertAlmostEqual(inter[0][1], -inter[250][1], places=4)

        from wavefront.rendering.geometry import deinterleave, interleave

        phys_ids = list(range(500))
        gathered = interleave(phys_ids, 2)
        self.assertEqual(gathered[:6], [0, 250, 1, 251, 2, 252])
        self.assertEqual(deinterleave(gathered, 2), phys_ids)

    def test_500_led_xlights_xml_and_joint_triangulation(self) -> None:
        cone = generate_cone_spiral(LED_COUNT)
        sbs = compose_unified_points([cone, cone], arrangement="side_by_side")
        xml = export_xlights_xml(sbs, name='Left & "Right" <Trees> 500')
        root = ET.fromstring(xml)
        self.assertEqual(root.tag, "custommodel")
        self.assertEqual(root.attrib["name"], 'Left & "Right" <Trees> 500')
        self.assertIn("500", root.attrib["CustomModel"])

        # Synthetic 2-strand joint captures at 0 deg and 90 deg using a realistic spiral projection
        import math

        caps = []
        for angle_deg in (0.0, 90.0):
            th = math.radians(angle_deg)
            pts = []
            for k in range(0, RAZER_COUNT * 2, 2):
                frac = k / (RAZER_COUNT * 2)
                phi = frac * 14.0 * math.tau
                rad = max(0.08, 0.9 * (1.0 - 0.8 * frac))
                px, py, pz = rad * math.cos(phi), rad * math.sin(phi), frac
                u = -px * math.sin(th) + py * math.cos(th)
                pts.append({"index": k, "u": u * 0.5, "v": pz})
            caps.append({"angle_deg": angle_deg, "points": pts})
        solved = triangulate_captures(caps, count=500, strand_count=2)
        self.assertEqual(solved["led_count"], 500)
        self.assertEqual(len(solved["leds"]), 500)
        self.assertGreater(solved["stats"]["multi_view_leds"], 200)

    def test_all_stream_music_and_composer_render_500_leds(self) -> None:
        cone = generate_cone_spiral(LED_COUNT)
        pts_500 = compose_unified_points([cone, cone], arrangement="stacked")

        for name, builder in STREAM_EFFECTS.items():
            fn = builder(pts_500, lambda: 50.0, lambda: [(255, 0, 0), (0, 255, 0)])
            leds = fn(1.5)
            self.assertEqual(len(leds), 500, f"Stream {name} returned {len(leds)} LEDs")

        # Start MusicEffectEngine at default 250 and dynamically resize to 500
        engine = MusicEffectEngine()
        audio = AudioState(
            loudness=0.8,
            bass=0.9,
            mids=0.6,
            highs=0.75,
            spectrum=[0.5] * 16,
            peak_flash=0.9,
            downbeat_flash=1.0,
            playing=True,
        )
        for vis in MUSIC_VISUALIZERS:
            leds = engine.render(vis, audio, pts_500, [(255, 0, 0), (0, 255, 0), (0, 0, 255)], now=10.0)
            self.assertEqual(len(leds), 500, f"Music visualizer {vis} returned {len(leds)} LEDs")

        preset = EffectPreset.from_dict(STARTER_TEMPLATES[0])
        comp = ComposedEffectRenderer(preset)
        cleds = comp.render(pts_500, 1.0, palette=[(255, 0, 0), (0, 255, 0)], audio=audio)
        self.assertEqual(len(cleds), 500)

    def test_volumetric_3d_showcase_scenes(self) -> None:
        expected_scenes = (
            "3D: Tree Face",
            "3D: Metaballs",
            "3D: Double Helix",
            "3D: Torus",
            "3D: Orbit",
            "3D: Matrix",
            "3D: Gyroid",
            "3D: Storm",
            "3D: Campfire",
            "3D: Collider",
            "3D: Starfall",
            "3D: Kaleidoscope",
        )
        palette_driven = {
            "3D: Tree Face",
            "3D: Metaballs",
            "3D: Double Helix",
            "3D: Torus",
            "3D: Orbit",
            "3D: Gyroid",
            "3D: Collider",
            "3D: Starfall",
            "3D: Kaleidoscope",
        }
        cone = generate_cone_spiral(LED_COUNT)
        pts_500 = compose_unified_points([cone, cone], arrangement="interleaved")

        pal_a = [(255, 0, 0), (0, 0, 255)]
        pal_b = [(0, 255, 0), (255, 255, 0)]

        for name in expected_scenes:
            self.assertIn(name, STREAM_EFFECTS)
            builder = STREAM_EFFECTS[name]

            # Works on both 250-LED single strand and 500-LED interleaved display
            for pts in (cone, pts_500):
                fn = builder(pts, lambda: 55.0, lambda: pal_a)
                f1 = fn(0.05)
                self.assertEqual(len(f1), len(pts), f"{name} returned wrong LED count")
                for r, g, b in f1:
                    self.assertTrue(0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255)
                # Advance enough frames to verify real animation (including storm bolts)
                f2 = f1
                for step in range(1, 14):
                    f2 = fn(0.05 + step * 0.08)
                self.assertNotEqual(f1, f2, f"{name} did not animate across frames")

            # Speed responsiveness: fast vs slow advance differently
            fn_slow = builder(pts_500, lambda: 15.0, lambda: pal_a)
            fn_fast = builder(pts_500, lambda: 90.0, lambda: pal_a)
            for step in range(1, 8):
                t = step * 0.08
                out_slow = fn_slow(t)
                out_fast = fn_fast(t)
            self.assertNotEqual(out_slow, out_fast, f"{name} did not respond to speed")

            # Palette responsiveness for palette-driven scenes
            if name in palette_driven:
                fn_a = builder(pts_500, lambda: 50.0, lambda: pal_a)
                fn_b = builder(pts_500, lambda: 50.0, lambda: pal_b)
                self.assertNotEqual(fn_a(0.1), fn_b(0.1), f"{name} did not respond to palette")

        # Verify audio-reactive 3D Singing Tree responds clearly to vocals (quiet vs loud)
        self.assertIn("3D Singing Tree", MUSIC_VISUALIZERS)
        eng_quiet = MusicEffectEngine()
        eng_loud = MusicEffectEngine()
        quiet = AudioState(loudness=0.0, mids=0.0, bass=0.0, playing=False)
        loud = AudioState(
            loudness=0.9,
            bass=0.7,
            mids=0.95,
            highs=0.6,
            spectrum=[0.85] * 16,
            peak_flash=0.8,
            downbeat_flash=0.9,
            playing=True,
        )
        fq = eng_quiet.render("3D Singing Tree", quiet, pts_500, pal_a, now=1.0)
        for step in range(6):
            fl = eng_loud.render("3D Singing Tree", loud, pts_500, pal_a, now=1.0 + step * 0.04)
        self.assertEqual(len(fq), 500)
        self.assertEqual(len(fl), 500)
        self.assertNotEqual(fq, fl)

        # Verify normalize_yaw_deg & rotate_points_z handle Inf/NaN/bool/boundary angles safely
        import math
        from wavefront.effects.spatial import normalize_yaw_deg

        for bad in ("inf", "-inf", "Infinity", "nan", float("inf"), float("-inf"), float("nan"), True, False, None, "abc"):
            self.assertEqual(normalize_yaw_deg(bad), 0, f"Expected 0 for {bad!r}")
        self.assertEqual(normalize_yaw_deg(180), 180)
        self.assertEqual(normalize_yaw_deg(-180), -180)
        self.assertEqual(normalize_yaw_deg(270), -90)
        self.assertEqual(normalize_yaw_deg(-270), 90)
        self.assertEqual(normalize_yaw_deg(540), 180)

        for bad_rot in (float("nan"), float("inf"), float("-inf"), "bad"):
            rot_bad = rotate_points_z([(1.0, 0.0, 0.5)], bad_rot)  # type: ignore[arg-type]
            self.assertEqual(rot_bad, [(1.0, 0.0, 0.5)])
            self.assertTrue(all(math.isfinite(c) for p in rot_bad for c in p))

        # Verify rotate_points_z rotates front-facing face around the trunk cleanly
        rot90 = rotate_points_z(pts_500, 90.0)
        self.assertEqual(len(rot90), 500)
        # Positive +90 deg shifts (+1, 0) to canonical front (0, -1)
        p_test = rotate_points_z([(1.0, 0.0, 0.5)], 90.0)[0]
        self.assertAlmostEqual(p_test[0], 0.0, places=4)
        self.assertAlmostEqual(p_test[1], -1.0, places=4)
        self.assertAlmostEqual(p_test[2], 0.5, places=4)
        # Tree Face live-updates when points mutate in place
        live_pts = list(pts_500)
        face_fn = STREAM_EFFECTS["3D: Tree Face"](live_pts, lambda: 50.0, lambda: pal_a)
        f_front = face_fn(0.1)
        live_pts[:] = rotate_points_z(pts_500, 90.0)
        f_rot = face_fn(0.101)
        self.assertNotEqual(f_front, f_rot)

        # Verify all speech moods render cleanly and differ visually under speech_mode=True
        mood_frames: dict[str, list[tuple[int, int, int]]] = {}
        for mood in SPEECH_MOODS:
            eng_m = MusicEffectEngine()
            for step in range(4):
                fr = eng_m.render(
                    "Beat Scroll",  # speech_mode must override normal visualizer
                    loud,
                    pts_500,
                    pal_a,
                    now=2.2 + step * 0.04,
                    speech_mode=True,
                    speech_mood=mood,
                )
            self.assertEqual(len(fr), 500)
            mood_frames[mood] = fr
        self.assertNotEqual(mood_frames["cheerful"], mood_frames["santa"])
        self.assertNotEqual(mood_frames["cheerful"], mood_frames["mischievous"])
        self.assertNotEqual(mood_frames["cheerful"], mood_frames["sleepy"])

    def test_ha_displays_boundary_validation(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "ha_displays_standalone",
            ROOT / "custom_components" / "wavefront" / "displays.py",
        )
        assert spec is not None and spec.loader is not None
        displays_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(displays_mod)

        # inventory() filters malformed live_displays and handles non-list/null values
        self.assertEqual(displays_mod.inventory({"live_displays": None}), [])
        self.assertEqual(displays_mod.inventory({"live_displays": "bad"}), [])
        valid_live = {"id": "device:s1", "kind": "device", "local_id": "s1"}
        self.assertEqual(
            displays_mod.inventory({"live_displays": [valid_live, None, {}, "x", {"kind": "device"}]}),
            [valid_live],
        )
        self.assertEqual(displays_mod.inventory({"devices": None, "groups": "bad"}), [])

        assembly = {"id": "display:s1", "kind": "assembly", "local_id": "s1"}
        rows = {"live_displays": [
            valid_live, assembly, None, {}, {**assembly, "kind": "device"},
            {**valid_live, "local_id": "other"}, {**assembly, "id": "group:s1"},
            {**valid_live, "id": []}, {**valid_live, "kind": "unknown"},
        ]}
        self.assertEqual(displays_mod.inventory(rows), [valid_live, assembly])
        self.assertEqual(displays_mod.inventory(rows, scope="device"), [valid_live])
        self.assertEqual(displays_mod.inventory(rows, scope="assembly"), [assembly])


class TestAssembledDisplayServer(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._data_dir = Path(self._tmp.name)
        self._patcher = patch("wavefront.engine.builtin_drivers.GoveeLanClient")
        mock_cls = self._patcher.start()
        self._mock_clients: list[unittest.mock.MagicMock] = []

        def _make_client(*args, **kwargs):
            inst = unittest.mock.MagicMock()
            inst.ip = args[0] if args else kwargs.get("ip", "127.0.0.1")
            inst.get_status.return_value = {
                "onOff": 1,
                "brightness": 80,
                "color": {"r": 255, "g": 120, "b": 40},
                "colorTemInKelvin": 0,
            }
            self._mock_clients.append(inst)
            return inst

        mock_cls.side_effect = _make_client
        opts = {
            "api_port": 0,
            "ddp_port": 0,
            "artnet_port": 0,
            "auto_discover": False,
            "sendspin_enabled": False,
            "wled_enabled": False,
            "wled_port": 0,
            "wled_mdns": False,
            "wled_audiosync_port": 0,
            "devices": [
                {"ip": "192.0.2.10", "name": "Bottom Tree"},
                {"ip": "192.0.2.20", "name": "Top Tree"},
            ],
        }
        return create_app(options=opts, data_dir=self._data_dir)

    async def tearDownAsync(self) -> None:
        await super().tearDownAsync()
        self._patcher.stop()
        self._tmp.cleanup()

    async def create_display(self, name, members, arrangement="stacked"):
        revision = (await (await self.client.get("/api/displays")).json())["revision"]
        response = await self.client.post("/api/displays", json={
            "revision": revision, "name": name, "assembly": {"device_ids": members, "arrangement": arrangement},
        })
        self.assertEqual(response.status, 201)
        key = (await response.json())["display_id"]
        info = await (await self.client.get("/api/info")).json()
        return next(d for d in info["live_displays"] if d["id"] == key)

    async def edit_display(self, key, changes=None):
        catalog = await (await self.client.get("/api/displays")).json()
        url = f"/api/displays/{key}"
        body = {"revision": catalog["revision"]}
        if changes is None:
            return await self.client.delete(url, json=body)
        row = next(d for d in catalog["items"] if d["id"] == key)
        return await self.client.put(url, json={
            **body, "name": row["name"], "assembly": {**row["assembly"], **changes},
        })

    async def test_retired_endpoints_and_commands_cannot_control_a_display(self):
        ids = [d["id"] for d in (await (await self.client.get("/api/devices")).json())["devices"]]
        pair = await self.create_display("Pair", ids)
        self.assertEqual((await self.client.get("/api/groups")).status, 404)
        command = {"brightness": 14}
        stale = pair["local_id"]
        response = await self.client.post(f"/api/groups/{stale}/command", json=command)
        self.assertEqual(response.status, 404)
        async with self.client.ws_connect("/ws") as ws:
            snapshot = await ws.receive_json()
            self.assertNotIn("groups", snapshot)
            self.assertNotIn("devices", snapshot)
            self.assertIn(pair["id"], [row["id"] for row in snapshot["live_displays"]])
            await ws.send_json({"type": "group_command", "group_id": stale, "data": command})
            self.assertEqual((await ws.receive_json(timeout=2))["type"], "error")
            await ws.send_json({"type": "display_command", "display_id": "group:" + stale, "data": command})
            self.assertEqual((await ws.receive_json(timeout=2))["type"], "error")
        for client in self._mock_clients:
            client.set_brightness.assert_not_called()

    async def test_invalid_light_commands_return_errors_without_writing(self) -> None:
        devices = (await (await self.client.get("/api/devices")).json())["devices"]
        ids = [d["id"] for d in devices]
        display_id = (await self.create_display("Pair", ids))["id"]
        invalid = {"brightness": 14, "effect": "no such effect"}
        async with self.client.ws_connect("/ws") as ws:
            await ws.receive_json()
            for target in ("device:" + ids[0], display_id):
                for body in ({"json": invalid}, {"json": []}, {"data": "{"}):
                    response = await self.client.post(f"/api/displays/{target}/live/command", **body)
                    self.assertEqual(response.status, 400)
                    self.assertIn("error", await response.json())
                await ws.send_json({"type": "display_command", "display_id": target, "data": invalid})
                reply = await ws.receive_json(timeout=2)
                self.assertEqual(reply["type"], "error")
                self.assertIn("Unknown effect", reply["message"])
            for text in ("{", "[]"):
                await ws.send_str(text)
                self.assertEqual((await ws.receive_json(timeout=2))["type"], "error")
            for message in ({"type": "command", "device_id": []}, {"type": "command", "device_id": ids[0]},
                            {"type": "display_command", "display_id": "missing"}):
                await ws.send_json(message)
                self.assertEqual((await ws.receive_json(timeout=2))["type"], "error")
            await ws.send_json({"type": "ping"})
            self.assertEqual((await ws.receive_json(timeout=2))["type"], "pong")
        for client in self._mock_clients:
            client.set_brightness.assert_not_called()

    async def test_display_command_reports_partial_failure_on_http_and_ws(self) -> None:
        devices = (await (await self.client.get("/api/devices")).json())["devices"]
        left, right = [d["id"] for d in devices]
        display_id = (await self.create_display("Pair", [left, right]))["id"]
        self._mock_clients[0].set_brightness.side_effect = OSError("no route")
        payload = {"brightness": 22}
        single = await self.client.post(f"/api/devices/{left}/command", json=payload)
        self.assertEqual(single.status, 502)
        self.assertIn(left, (await single.json())["error"])
        expected = {"succeeded": [right], "failed": [left], "skipped": []}
        response = await self.client.post(f"/api/displays/{display_id}/live/command", json=payload)
        self.assertEqual(response.status, 502)
        result = await response.json()
        self.assertIn(left, result["error"])
        self.assertEqual(result["members"], expected)
        self._mock_clients[1].set_brightness.assert_called_once_with(22)

        async with self.client.ws_connect("/ws") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "display_command", "display_id": display_id, "data": {"brightness": 42}})
            async with asyncio.timeout(2):
                while (reply := await ws.receive_json())["type"] != "error":
                    self.assertIn(reply["type"], ("live_display_update",))
            self.assertEqual(reply["members"], expected)
            self.assertEqual(reply["display_id"], display_id)
            self._mock_clients[1].set_brightness.assert_called_with(42)

        self._mock_clients[0].set_brightness.side_effect = None
        retry = await self.client.post(f"/api/displays/{display_id}/live/command", json=payload)
        self.assertEqual(retry.status, 200)
        self.assertEqual((await retry.json())["display"]["brightness"], 22)

    async def test_mixed_designer_frame_uses_physical_order(self):
        physical = (await (await self.client.get("/api/devices")).json())["devices"][0]
        added = await self.client.post("/api/devices", json={"driver": "virtual", "pixel_count": 37})
        virtual = (await added.json())["device"]
        display_id = (await self.create_display("Mixed", [virtual["id"], physical["id"]], "interleaved"))["id"]

        def render(points, *args, **kwargs):
            return [(i % 256, i // 256, 0) for i in range(len(points))]

        with patch("wavefront.rendering.composer.ComposedEffectRenderer.render", side_effect=render):
            async with self.client.ws_connect("/ws/designer") as ws:
                await ws.send_json({"type": "config", "display_id": display_id, "paused": False})
                for _ in range(10):
                    msg = await ws.receive(timeout=2)
                    if isinstance(msg.data, bytes) and len(msg.data) == 861:
                        order = [*range(0, 74, 2), *range(1, 74, 2), *range(74, 287)]
                        self.assertEqual(msg.data, b"".join(bytes((i % 256, i // 256, 0)) for i in order))
                        return
        self.fail("Expected a 287-pixel Designer frame")

    async def test_unified_display_lifecycle_streaming_designer_and_joint_calibration(self) -> None:
        devs = (await (await self.client.get("/api/devices")).json())["devices"]
        self.assertEqual(len(devs), 2)
        d0, d1 = devs[0]["id"], devs[1]["id"]

        ws = await self.client.ws_connect("/ws")
        snap = await ws.receive_json()
        self.assertEqual(snap["type"], "snapshot")
        self.assertEqual([d["local_id"] for d in snap["live_displays"]], [d0, d1])
        display = await self.create_display("Giant 500 Tree", [d0, d1])
        display_id = display["id"]
        self.assertEqual(display["led_count"], 500)
        self.assertEqual(display["razer_count"], 486)
        self.assertEqual(display["arrangement"], "stacked")

        ws_ev = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
        self.assertEqual(ws_ev["type"], "live_displays_update")
        self.assertEqual(len(ws_ev["live_displays"]), 1)

        # The layout editor persisted a live assembly
        persisted = read_inventory(self._data_dir).displays
        self.assertEqual(len(persisted), 1)
        self.assertEqual(persisted[0]["device_ids"], [d0, d1])

        # Verify /map and /xmodel return 500 LEDs
        rmap = await self.client.get(f"/api/displays/{display_id}/live/map")
        self.assertEqual(rmap.status, 200)
        map_data = await rmap.json()
        self.assertEqual(map_data["led_count"], 500)
        self.assertEqual(map_data["leds"][0]["strand_index"], 0)
        self.assertEqual(map_data["leds"][250]["strand_index"], 1)

        rxm = await self.client.get(f"/api/displays/{display_id}/live/xmodel")
        self.assertEqual(rxm.status, 200)
        xml_txt = await rxm.text()
        self.assertIn("500", xml_txt)

        # PATCH to interleaved (both strands span z=0..1, 180 deg offset)
        ri = await self.edit_display(display_id, {"arrangement": "interleaved"})
        self.assertEqual(ri.status, 200)
        int_map = await (await self.client.get(f"/api/displays/{display_id}/live/map")).json()
        self.assertEqual(int_map["arrangement"], "interleaved")
        self.assertAlmostEqual(int_map["leds"][0]["x"], -int_map["leds"][250]["x"], places=3)

        # PATCH to side_by_side with offsets
        rp = await self.edit_display(
            display_id, {"arrangement": "side_by_side", "offsets": {d0: [-1.5, 0, 0], d1: [1.5, 0, 0]}},
        )
        self.assertEqual(rp.status, 200)
        sbs_map = await (await self.client.get(f"/api/displays/{display_id}/live/map")).json()
        self.assertLess(sbs_map["leds"][0]["x"], 0.0)
        self.assertGreater(sbs_map["leds"][250]["x"], 0.0)

        # Start single-pass 500-LED stream and confirm both physical controllers receive Razer frames
        rcmd = await self.client.post(f"/api/displays/{display_id}/live/command", json={"effect": "3D: Tree Face"})
        self.assertEqual(rcmd.status, 200)
        # The writers start independently. Exercise a live edit only once both
        # have delivered a frame, then require both to keep delivering.
        strands = self._mock_clients[:2]
        self.assertEqual(len(strands), 2)

        async def wait_for_frames(previous):
            async with asyncio.timeout(2):
                while any(c.razer_colors.call_count <= n for c, n in zip(strands, previous, strict=True)):
                    await asyncio.sleep(0.01)

        await wait_for_frames([0, 0])
        # Rotate Facing Angle live on the fly without interrupting the active stream
        ryaw = await self.client.post(f"/api/displays/{display_id}/live/command", json={"front_yaw_deg": 45})
        self.assertEqual(ryaw.status, 200)
        yaw_state = (await ryaw.json())["display"]
        self.assertEqual(yaw_state["front_yaw_deg"], 45)
        self.assertEqual(yaw_state["mode"], "stream")
        await wait_for_frames([c.razer_colors.call_count for c in strands])
        persisted_yaw = read_inventory(self._data_dir).displays
        self.assertEqual(persisted_yaw[0]["state"]["front_yaw_deg"], 45)
        # Also verify single-device front_yaw_deg command, disk persistence, and non-finite rejection
        rdyaw = await self.client.post(f"/api/devices/{d0}/command", json={"front_yaw_deg": -30})
        self.assertEqual(rdyaw.status, 200)
        self.assertEqual((await rdyaw.json())["device"]["front_yaw_deg"], -30)
        dev_prefs = json.loads((self._data_dir / f"settings_{d0}.json").read_text(encoding="utf-8"))
        self.assertEqual(dev_prefs["front_yaw_deg"], -30)

        # Non-finite / boundary yaw values must never raise OverflowError (HTTP 500)
        for bad_val in ("inf", "-inf", "nan", True):
            rg_bad = await self.client.post(f"/api/displays/{display_id}/live/command", json={"front_yaw_deg": bad_val})
            self.assertEqual(rg_bad.status, 200)
            self.assertEqual((await rg_bad.json())["display"]["front_yaw_deg"], 0)
            rd_bad = await self.client.post(f"/api/devices/{d0}/command", json={"front_yaw_deg": bad_val})
            self.assertEqual(rd_bad.status, 200)
            self.assertEqual((await rd_bad.json())["device"]["front_yaw_deg"], 0)

        rg_180 = await self.client.post(f"/api/displays/{display_id}/live/command", json={"front_yaw_deg": 180})
        self.assertEqual(rg_180.status, 200)
        self.assertEqual((await rg_180.json())["display"]["front_yaw_deg"], 180)
        rd_180 = await self.client.post(f"/api/devices/{d0}/command", json={"front_yaw_deg": 180})
        self.assertEqual(rd_180.status, 200)
        self.assertEqual((await rd_180.json())["device"]["front_yaw_deg"], 180)

        # Reload via a fresh DeviceManager to confirm persisted yaw survives restart (and Infinity doesn't crash)
        from wavefront.engine.device_manager import DeviceManager

        reloaded = DeviceManager(self.app[KEY_MANAGER].options, self._data_dir)
        reloaded.initialize_devices()
        self.assertEqual(reloaded.devices[d0].front_yaw_deg, 180)
        self.assertEqual(reloaded.displays[display_id].front_yaw_deg, 180)
        for d in list(reloaded.devices.values()):
            d.close()
        for g in list(reloaded.ordered_displays()):
            g.close()

        # Single-pass unified audio dispatch claims both strands
        mgr = self.app[KEY_MANAGER]
        audio = AudioState(loudness=0.7, bass=0.8, mids=0.5, highs=0.5, spectrum=[0.4] * 16, playing=True)
        claimed = await asyncio.to_thread(mgr.push_display_audio, audio, "sendspin", time.monotonic())
        self.assertEqual(claimed, {d0, d1})
        await asyncio.to_thread(mgr.release_source, "sendspin")

        # Speech override: start 3D: Gyroid, arm santa speech, send Sendspin audio, verify baseline restores!
        rgyr = await self.client.post(f"/api/displays/{display_id}/live/command", json={"effect": "3D: Gyroid", "music_visualizer": "Beat Scroll"})
        self.assertEqual(rgyr.status, 200)
        rarm = await self.client.post(f"/api/displays/{display_id}/live/speech/arm", json={"mood": "santa", "ttl_s": 20})
        self.assertEqual(rarm.status, 200)
        self.assertTrue((await rarm.json())["display"]["speech_active"])
        claimed_sp = await asyncio.to_thread(mgr.push_display_audio, audio, "sendspin", time.monotonic())
        self.assertEqual(claimed_sp, {d0, d1})
        live_state = mgr.displays[display_id].to_dict()
        self.assertEqual(live_state["mode"], "music")
        self.assertIn("Speaking (", live_state["effect"])
        await asyncio.to_thread(mgr.release_source, "sendspin")
        restored_state = mgr.displays[display_id].to_dict()
        self.assertFalse(restored_state["speech_active"])
        self.assertEqual(restored_state["mode"], "stream")
        self.assertEqual(restored_state["effect"], "3D: Gyroid")

        # Device speech arm/disarm endpoint and /api/speech/options check
        rdarm = await self.client.post(f"/api/devices/{d0}/speech/arm", json={"mood": "mischievous", "ttl_s": 15})
        self.assertEqual(rdarm.status, 200)
        self.assertTrue((await rdarm.json())["device"]["speech_active"])
        rddis = await self.client.post(f"/api/devices/{d0}/speech/arm", json={"disarm": True})
        self.assertEqual(rddis.status, 200)
        self.assertFalse((await rddis.json())["device"]["speech_active"])
        ropts = await self.client.get("/api/speech/options")
        self.assertEqual(ropts.status, 200)
        self.assertIn("moods", await ropts.json())

        # Turn off display
        roff = await self.client.post(f"/api/displays/{display_id}/live/command", json={"on": False})
        self.assertEqual(roff.status, 200)
        self.assertFalse((await roff.json())["display"]["on"])

        # Designer WS streams 1500-byte (500-LED) frames for the unified display
        dws = await self.client.ws_connect("/ws/designer")
        await dws.send_json({"type": "config", "display_id": display_id, "audio_mode": "beat_120", "paused": False})
        got_1500 = False
        for _ in range(10):
            msg = await asyncio.wait_for(dws.receive(), timeout=2.0)
            if isinstance(msg.data, (bytes, bytearray)) and len(msg.data) == 1500:
                got_1500 = True
                break
        self.assertTrue(got_1500, "Expected 1500-byte binary RGB frame for 500-LED unified display")
        await dws.close()

        # Joint 500-LED calibration pattern (matching UI flow: off+arm -> single -> release), capture, and solve
        p0 = await self.client.post(
            f"/api/displays/{display_id}/live/mapper/pattern",
            json={"mode": "off", "arm": True, "session": "s1"},
        )
        self.assertEqual(p0.status, 200)
        # Concurrent competing session must be rejected with 409 (not silently swallowed!)
        p_conflict = await self.client.post(
            f"/api/displays/{display_id}/live/mapper/pattern",
            json={"mode": "off", "arm": True, "session": "s2"},
        )
        self.assertEqual(p_conflict.status, 409)
        p1 = await self.client.post(
            f"/api/displays/{display_id}/live/mapper/pattern",
            json={"mode": "single", "k": 10, "arm": False, "session": "s1"},
        )
        self.assertEqual(p1.status, 200)
        p2 = await self.client.post(
            f"/api/displays/{display_id}/live/mapper/pattern",
            json={"mode": "single", "k": 260, "arm": False, "session": "s1"},
        )
        self.assertEqual(p2.status, 200)
        await self.client.post(
            f"/api/displays/{display_id}/live/mapper/pattern",
            json={"mode": "release", "session": "s1"},
        )
        for ang in (0.0, 90.0):
            pts = [{"index": k, "u": (k / 486.0 - 0.5) * 0.8, "v": k / 486.0} for k in range(0, 486, 6)]
            cap_r = await self.client.post(
                f"/api/displays/{display_id}/live/mapper/capture",
                json={"angle_deg": ang, "points": pts},
            )
            self.assertEqual(cap_r.status, 200)
        solve_r = await self.client.post(f"/api/displays/{display_id}/live/mapper/solve", json={})
        self.assertEqual(solve_r.status, 200)
        solved = await solve_r.json()
        self.assertEqual(solved["led_count"], 500)
        self.assertTrue((self._data_dir / "display_maps" / f"map_{display_id.removeprefix('display:')}.json").is_file())

        # DELETE display
        rdel = await self.edit_display(display_id)
        self.assertEqual(rdel.status, 200)
        self.assertEqual((await rdel.json())["displays"], [])

        await ws.close()

    async def test_display_onboard_scenes_hex_colors_priorities_and_clean_delete(self) -> None:
        devs = (await (await self.client.get("/api/devices")).json())["devices"]
        d0, d1 = devs[0]["id"], devs[1]["id"]
        display_id = (await self.create_display("Left & Right", [d0, d1], "interleaved"))["id"]
        mgr = self.app[KEY_MANAGER]
        display = mgr.displays[display_id]

        # 1. Onboard scenes work via both `scene` and `effect` (no AttributeError on dict catalog entry)
        custom_scene = next(s for s in mgr.catalog.scenes if s.get("customizable"))
        r_scene = await self.client.post(f"/api/displays/{display_id}/live/command", json={"scene": custom_scene["label"]})
        self.assertEqual(r_scene.status, 200)
        body = (await r_scene.json())["display"]
        self.assertEqual(body["mode"], "scene")
        self.assertEqual(body["effect"], custom_scene["label"])

        r_eff_scene = await self.client.post(f"/api/displays/{display_id}/live/command", json={"effect": custom_scene["label"]})
        self.assertEqual(r_eff_scene.status, 200)
        self.assertEqual((await r_eff_scene.json())["display"]["mode"], "scene")

        # 2. Hex string custom_colors parse and re-dispatch customizable type=5 scene
        before_pt = self._mock_clients[0].send_pt_real.call_count
        r_hex = await self.client.post(
            f"/api/displays/{display_id}/live/command",
            json={"custom_colors": ["#ff100a", "#0adc23", "#ffaf19"], "speed": 72},
        )
        self.assertEqual(r_hex.status, 200)
        g_hex = (await r_hex.json())["display"]
        self.assertEqual(g_hex["custom_colors"], [[255, 16, 10], [10, 220, 35], [255, 175, 25]])
        self.assertGreater(self._mock_clients[0].send_pt_real.call_count, before_pt)

        # 3. A new effect cannot silently reclaim a whole-engine Sendspin interval.
        original_guard = display.to_dict()["control"]["guard"]
        audio = AudioState(loudness=0.8, bass=0.9, mids=0.6, highs=0.6, spectrum=[0.5] * 16, playing=True)
        claimed = await asyncio.to_thread(mgr.push_display_audio, audio, "sendspin", time.monotonic())
        self.assertEqual(claimed, {d0, d1})
        self.assertEqual(display.mode, "music")
        denied = await self.client.post(f"/api/displays/{display_id}/live/command", json={"effect": "3D: Rings"})
        self.assertEqual(denied.status, 409)
        owner = display.to_dict()["control"]
        take = await self.client.post("/api/control/take", json={
            "target_id": display_id, "control_session_id": owner["control_session_id"], "if_control": owner["guard"],
        })
        self.assertEqual(take.status, 200)
        self.assertEqual((await take.json())["departure"], "not_applicable")
        self.assertEqual(display.to_dict()["control"]["guard"], original_guard)
        self.assertEqual(len(mgr.control.active_runs()), 1)

        self._mock_clients[0].razer_colors.reset_mock()
        r_stream = await self.client.post(f"/api/displays/{display_id}/live/command", json={"effect": "3D: Rings"})
        self.assertEqual(r_stream.status, 200, await r_stream.text())
        await asyncio.sleep(0.15)
        self.assertEqual(display.mode, "stream")
        self.assertGreater(self._mock_clients[0].razer_colors.call_count, 0)

        # 4. Higher-priority WLED AudioSync / Sendspin can preempt the display stream (prio 5) and resume on release
        claimed_wled = await asyncio.to_thread(mgr.push_display_audio, audio, "wled_audiosync", time.monotonic())
        self.assertEqual(claimed_wled, {d0, d1})
        self.assertEqual(display.mode, "music")
        await asyncio.sleep(0.18)
        self.assertIsNotNone(display._stream_thread)
        self.assertTrue(display._stream_thread.is_alive(), "Display stream worker should yield on preemption, not die")
        await asyncio.to_thread(mgr.release_source, "wled_audiosync")
        self.assertEqual(display.mode, "stream")
        self.assertEqual(display.effect, "3D: Rings")

        # 5. Concurrent atomic_write_json calls never collide on a shared temp filename
        import concurrent.futures
        from wavefront.engine.config import atomic_write_json

        target_json = self._data_dir / "concurrent_test.json"

        def _write_idx(n: int) -> None:
            atomic_write_json(target_json, {"n": n})

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_write_idx, i) for i in range(40)]
            for f in futs:
                f.result()
        self.assertIn("n", json.loads(target_json.read_text(encoding="utf-8")))

        # 6. Deleting an active display while Designer targets it stops stream first, leaves no leases,
        #    never raises RuntimeError on release, and never resurrects over WS
        ws = await self.client.ws_connect("/ws")
        await ws.receive_json()  # snapshot
        dws = await self.client.ws_connect("/ws/designer")
        await dws.send_json(
            {"type": "config", "display_id": display_id, "audio_mode": "beat_120", "paused": False, "send_to_tree": True}
        )
        await asyncio.sleep(0.12)

        rdel = await self.edit_display(display_id)
        self.assertEqual(rdel.status, 200)
        self.assertTrue(display._closed)
        # Releasing realtime source after executor shutdown must not raise RuntimeError
        display.release_realtime_source("designer:late")
        await dws.close()
        await asyncio.sleep(0.08)
        # No lingering display:<display_id> lease on any member strand
        for dev in mgr.ordered_devices():
            self.assertNotEqual(dev._owner, display_id)

        # A Designer member update queued before deletion is legitimate. Confirm
        # the removal actually reached the client before testing stale delivery.
        async with asyncio.timeout(2):
            while True:
                ev = await ws.receive_json()
                if ev["type"] == "live_displays_update" and ev["scope"] == "assembly":
                    self.assertNotIn(display_id, [row["id"] for row in ev["live_displays"]])
                    break
            mgr._broadcast_display(display)
            display.member_changed(d0)
            display.publish_member_changes()
            # A marker on the same event queue drains all preceding callbacks.
            mgr.broadcast("wled_status", {"wled": {"marker": "after-removal"}})
            while True:
                ev = await ws.receive_json()
                if ev.get("wled", {}).get("marker") == "after-removal":
                    break
                if ev["type"] == "live_display_update":
                    self.assertNotEqual(ev["display"]["id"], display_id, "Deleted display resurrected")
        await ws.close()

    async def test_ha_external_prefix_and_service_display_targeting(self) -> None:
        # Exercise HA light external-prefix check and service display target resolution with lightweight HA stubs
        import importlib
        import types

        fake_ha = types.ModuleType("homeassistant")
        fake_const = types.ModuleType("homeassistant.const")
        fake_const.CONF_HOST = "host"
        fake_const.CONF_PORT = "port"
        fake_const.CONF_URL = "url"
        fake_const.Platform = types.SimpleNamespace(
            LIGHT="light", SELECT="select", NUMBER="number", SENSOR="sensor", BUTTON="button"
        )
        fake_core = types.ModuleType("homeassistant.core")
        fake_core.HomeAssistant = object
        fake_core.ServiceCall = object
        fake_core.callback = lambda fn: fn
        fake_ce = types.ModuleType("homeassistant.config_entries")
        fake_ce.ConfigEntry = object
        fake_exc = types.ModuleType("homeassistant.exceptions")
        fake_exc.ConfigEntryNotReady = Exception
        fake_exc.HomeAssistantError = RuntimeError
        fake_helpers = types.ModuleType("homeassistant.helpers")
        fake_cv = types.ModuleType("homeassistant.helpers.config_validation")
        fake_cv.string = str
        fake_cv.make_entity_service_schema = lambda s: s
        fake_dr = types.ModuleType("homeassistant.helpers.device_registry")
        fake_dr.DeviceInfo = dict
        fake_er = types.ModuleType("homeassistant.helpers.entity_registry")
        fake_ep = types.ModuleType("homeassistant.helpers.entity_platform")
        fake_ep.AddEntitiesCallback = object
        fake_entity = types.ModuleType("homeassistant.helpers.entity")
        fake_entity.DeviceInfo = dict
        fake_entity.Entity = object
        fake_entity.EntityCategory = types.SimpleNamespace(CONFIG="config", DIAGNOSTIC="diagnostic")
        fake_aio = types.ModuleType("homeassistant.helpers.aiohttp_client")
        fake_aio.async_get_clientsession = lambda hass: None
        fake_comp = types.ModuleType("homeassistant.components")
        fake_light = types.ModuleType("homeassistant.components.light")
        fake_light.ATTR_BRIGHTNESS = "brightness"
        fake_light.ATTR_COLOR_TEMP_KELVIN = "color_temp_kelvin"
        fake_light.ATTR_EFFECT = "effect"
        fake_light.ATTR_RGB_COLOR = "rgb_color"
        fake_light.EFFECT_OFF = "off"
        fake_light.ColorMode = types.SimpleNamespace(RGB="rgb", COLOR_TEMP="color_temp")
        fake_light.LightEntity = object
        fake_light.LightEntityFeature = types.SimpleNamespace(EFFECT=1)
        fake_util = types.ModuleType("homeassistant.util")
        fake_color = types.ModuleType("homeassistant.util.color")
        fake_color.brightness_to_value = lambda scale, b: int(round(b * 100 / 255))
        fake_color.value_to_brightness = lambda scale, v: int(round(v * 255 / 100))
        fake_vol = types.ModuleType("voluptuous")
        fake_vol.Schema = lambda x: x
        fake_vol.Required = lambda x: x
        fake_vol.Optional = lambda x: x
        fake_vol.All = lambda *a: a
        fake_vol.Any = lambda *a: a
        fake_vol.Coerce = lambda x: x
        fake_vol.Range = lambda **kw: kw
        fake_vol.Length = lambda **kw: kw
        fake_vol.ExactSequence = lambda x: x

        # Build fake registries with a unified display device + entity
        display_ha_dev = types.SimpleNamespace(
            id="ha_dev_grp_1",
            identifiers={("wavefront", "display:tree")},
            area_id="living_room",
            labels={"holiday"},
        )
        strand_ha_dev = types.SimpleNamespace(
            id="ha_dev_s1",
            identifiers={("wavefront", "s1")},
            area_id="living_room",
            labels=set(),
        )
        fake_dr.async_get = lambda hass: types.SimpleNamespace(
            devices={display_ha_dev.id: display_ha_dev, strand_ha_dev.id: strand_ha_dev},
            async_get=lambda did: {display_ha_dev.id: display_ha_dev, strand_ha_dev.id: strand_ha_dev}.get(did),
        )
        display_ent = types.SimpleNamespace(
            entity_id="light.megatree",
            device_id=display_ha_dev.id,
            platform="wavefront",
            area_id="living_room",
            labels=set(),
        )
        fake_er.async_get = lambda hass: types.SimpleNamespace(
            entities={display_ent.entity_id: display_ent},
            async_get=lambda eid: {display_ent.entity_id: display_ent}.get(eid),
        )

        fake_ms = types.ModuleType("homeassistant.components.media_source")
        fake_ms.async_resolve_media = unittest.mock.AsyncMock(
            return_value=types.SimpleNamespace(url="/api/tts_proxy/test.mp3")
        )
        fake_tts_ms = types.ModuleType("homeassistant.components.tts.media_source")
        fake_tts_ms.generate_media_source_id = unittest.mock.MagicMock(
            return_value="media-source://tts/tts.google_ai_tts?message=hi"
        )
        fake_tts = types.ModuleType("homeassistant.components.tts")
        fake_tts.media_source = fake_tts_ms
        fake_tts.generate_media_source_id = fake_tts_ms.generate_media_source_id
        fake_mp = types.ModuleType("homeassistant.components.media_player")
        fake_mp.async_process_play_media_url = lambda hass, url: f"http://ha.local{url}"
        fake_comp.media_source = fake_ms
        fake_comp.tts = fake_tts
        fake_comp.media_player = fake_mp
        fake_cv.boolean = bool
        fake_cv.entity_id = str
        fake_vol.Optional = lambda x, **kw: x
        fake_vol.In = lambda vals: vals

        stubs = {
            "homeassistant": fake_ha,
            "homeassistant.const": fake_const,
            "homeassistant.core": fake_core,
            "homeassistant.config_entries": fake_ce,
            "homeassistant.exceptions": fake_exc,
            "homeassistant.helpers": fake_helpers,
            "homeassistant.helpers.config_validation": fake_cv,
            "homeassistant.helpers.device_registry": fake_dr,
            "homeassistant.helpers.entity_registry": fake_er,
            "homeassistant.helpers.entity_platform": fake_ep,
            "homeassistant.helpers.entity": fake_entity,
            "homeassistant.helpers.aiohttp_client": fake_aio,
            "homeassistant.components": fake_comp,
            "homeassistant.components.light": fake_light,
            "homeassistant.components.media_source": fake_ms,
            "homeassistant.components.tts": fake_tts,
            "homeassistant.components.tts.media_source": fake_tts_ms,
            "homeassistant.components.media_player": fake_mp,
            "homeassistant.util": fake_util,
            "homeassistant.util.color": fake_color,
            "voluptuous": fake_vol,
        }
        prior_cc = {k: v for k, v in sys.modules.items() if k.startswith("custom_components")}
        try:
            with patch.dict(sys.modules, stubs):
                for k in [k for k in sys.modules if k.startswith("custom_components")]:
                    sys.modules.pop(k, None)
                ha_init = importlib.import_module("custom_components.wavefront")
                ha_light = importlib.import_module("custom_components.wavefront.light")

                # External effect prefixes cover Music, WLED Sync, and Speaking labels
                self.assertTrue("Music (Giant Tree): Spectrum".startswith(ha_light._EXTERNAL_EFFECT_PREFIXES))
                self.assertTrue("WLED Sync (Giant Tree): Bars".startswith(ha_light._EXTERNAL_EFFECT_PREFIXES))
                self.assertTrue("Speaking: santa".startswith(ha_light._EXTERNAL_EFFECT_PREFIXES))
                self.assertTrue("Speaking (Giant Tree): santa".startswith(ha_light._EXTERNAL_EFFECT_PREFIXES))

                # entity_id, device_id, and area_id resolve to one assembled display
                arm_calls: list[dict[str, object]] = []

                async def _fake_arm(tid, *, mood="cheerful", ttl_s=25.0, disarm=False, token=None):
                    arm_calls.append({"tid": tid, "mood": mood, "disarm": disarm, "token": token})
                    return {"token": "tok_1"}

                fake_client = ha_init.WavefrontClient(None, "http://localhost")
                fake_client._handle_ws_message({
                    "type": "snapshot",
                    "live_displays": [
                        {"id": "device:s1", "kind": "device", "local_id": "s1"},
                        {"id": "device:s2", "kind": "device", "local_id": "s2"},
                        {"id": "display:tree", "kind": "assembly", "local_id": "tree", "member_ids": ["s1", "s2"]},
                    ],
                })
                fake_client.async_arm_speech = _fake_arm
                registered_svcs: dict[str, object] = {}
                ma_calls: list[tuple[str, str, dict[str, object]]] = []
                created_tasks: list[asyncio.Task[object]] = []

                async def _fake_svc_call(domain, service, data, blocking=False):
                    ma_calls.append((domain, service, dict(data)))

                fake_services = types.SimpleNamespace(
                    has_service=lambda dom, svc: (dom, svc) == ("music_assistant", "play_announcement"),
                    async_register=lambda dom, svc, handler, schema=None: registered_svcs.__setitem__(svc, handler),
                    async_call=_fake_svc_call,
                )
                fake_hass = types.SimpleNamespace(
                    data={"wavefront": {"e1": fake_client}},
                    services=fake_services,
                    states=types.SimpleNamespace(async_all=lambda dom: [types.SimpleNamespace(entity_id="tts.google_ai_tts")]),
                    async_create_task=lambda coro: created_tasks.append(asyncio.create_task(coro)),
                )

                res_ent = ha_init._resolve_targets(fake_hass, types.SimpleNamespace(data={"entity_id": "light.megatree"}))
                self.assertEqual(res_ent, [(fake_client, "display:tree")])

                res_dev = ha_init._resolve_targets(fake_hass, types.SimpleNamespace(data={"device_id": "ha_dev_grp_1"}))
                self.assertEqual(res_dev, [(fake_client, "display:tree")])

                res_area = ha_init._resolve_targets(fake_hass, types.SimpleNamespace(data={"area_id": "living_room"}))
                self.assertEqual(res_area, [(fake_client, "display:tree")])

                # Register and invoke wavefront.speak targeting the existing HA light entity
                ha_init._async_register_services(fake_hass)
                speak_handler = registered_svcs["speak"]
                await speak_handler(
                    types.SimpleNamespace(
                        data={
                            "entity_id": "light.megatree",
                            "message": "Ho ho ho!",
                            "media_player_entity_id": "media_player.main_floor",
                            "mood": "santa",
                            "use_pre_announce": False,
                            "announcement_volume": 65,
                        }
                    )
                )
                self.assertEqual([arm["tid"] for arm in arm_calls], ["display:tree"])
                self.assertEqual(arm_calls[0]["mood"], "santa")
                fake_tts_ms.generate_media_source_id.assert_called_once()
                self.assertEqual(ma_calls[0][0], "music_assistant")
                self.assertEqual(ma_calls[0][1], "play_announcement")
                self.assertEqual(ma_calls[0][2]["announce_volume"], 65)
                self.assertEqual(ma_calls[0][2]["use_pre_announce"], False)
                for t in created_tasks:
                    t.cancel()
                    try:
                        await t
                    except asyncio.CancelledError:
                        pass

                # presets_update shallow-copies display dicts so a late HTTP reply cannot overwrite updated lists
                preset_client = ha_init.WavefrontClient(None, "http://localhost")
                preset_client._handle_ws_message({
                    "type": "snapshot",
                    "live_displays": [
                        {
                            "id": "device:s1",
                            "kind": "device",
                            "local_id": "s1",
                            "stream_effects": ["Old Stream"],
                            "effects": ["Old Stream", "Fav Scene"],
                            "music_visualizers": ["Old Vis"],
                        }
                    ],
                })
                original_display = preset_client.displays["device:s1"]

                async def _late_http_post(path, payload, *, timeout_s=10.0):
                    # Simulate a presets_update arriving while the HTTP command is in flight
                    preset_client._handle_ws_message({
                        "type": "presets_update",
                        "stream_effects": ["New Stream"],
                        "music_visualizers": ["New Vis"],
                    })
                    return {
                        "display": {
                            "id": "device:s1",
                            "kind": "device",
                            "local_id": "s1",
                            "stream_effects": ["Stale Stream"],
                            "effects": ["Stale Stream", "Fav Scene"],
                            "music_visualizers": ["Stale Vis"],
                        }
                    }

                preset_client._async_post_json = _late_http_post
                await preset_client.async_send_display_command("device:s1", {"brightness": 80})
                updated_display = preset_client.displays["device:s1"]
                self.assertIsNot(updated_display, original_display)
                self.assertEqual(original_display["stream_effects"], ["Old Stream"])
                self.assertEqual(updated_display["stream_effects"], ["New Stream"])
                self.assertEqual(updated_display["effects"], ["New Stream", "Fav Scene"])
                self.assertEqual(updated_display["music_visualizers"], ["New Vis"])

                # Malformed live/legacy WS display messages are safely ignored without clobbering state
                for bad_msg in (
                    None, [], {"type": "snapshot", "live_displays": None},
                    {"type": "live_display_update", "display": {"id": "device:s1"}},
                    {"type": "live_displays_update", "scope": "device", "live_displays": None},
                    {"type": "live_displays_update", "scope": "invalid", "live_displays": []},
                    {"type": "live_displays_update", "live_displays": []},
                    {"type": "live_display_update", "display": None},
                    {"type": "live_display_update", "display": {}},
                    {"type": "live_display_update"},
                    {"type": "device_update", "device": None},
                    {"type": "devices_update", "devices": None},
                ):
                    preset_client._handle_ws_message(bad_msg)
                self.assertIs(preset_client.displays["device:s1"], updated_display)

                # Valid live_displays_update filters malformed rows inside the list
                preset_client._handle_ws_message({
                    "type": "live_displays_update",
                    "scope": "device",
                    "live_displays": [
                        {"id": "device:s1", "kind": "device", "local_id": "s1", "brightness": 55},
                        None,
                        {},
                        "bad",
                    ],
                })
                self.assertEqual(list(preset_client.displays.keys()), ["device:s1"])
                self.assertEqual(preset_client.displays["device:s1"]["brightness"], 55)
        finally:
            for k in [k for k in sys.modules if k.startswith("custom_components")]:
                sys.modules.pop(k, None)
            sys.modules.update(prior_cc)

    async def test_speech_arbitration_hard_ttl_concurrency_and_api_validation(self) -> None:
        devs = (await (await self.client.get("/api/devices")).json())["devices"]
        d0, d1 = devs[0]["id"], devs[1]["id"]
        display_id = (await self.create_display("Talk Tree", [d0, d1], "stacked"))["id"]
        mgr = self.app[KEY_MANAGER]
        dev0 = mgr.devices[d0]
        display = mgr.displays[display_id]

        # 1. Single-device speech priority 32 preempts Designer (30) and yields to Mapper (40)
        dev0.apply_command({"on": True, "rgb": [255, 180, 100]})
        dev0.push_designer_frame([(10, 20, 30)] * LED_COUNT, source="designer:s1")
        self.assertEqual(dev0._owner, "designer:s1")
        dev0.arm_speech("santa", 20.0)
        self.assertTrue(dev0.can_accept_source("sendspin"))
        dev0.push_music_frame(
            [(255, 50, 50)] * LED_COUNT,
            source="sendspin",
            priority=32,
            allow_when_off=True,
            label="Speaking: santa",
        )
        self.assertEqual(dev0._owner, "sendspin")
        self.assertEqual(dev0.effect, "Speaking: santa")
        dev0.release_realtime_source("sendspin")
        dev0.release_realtime_source("designer:s1")

        # When Mapper (priority 40) owns the strand, speech must NOT claim can_accept_source
        dev0.mapper_show_pattern("all", arm=True, source="mapper:m1")
        dev0.arm_speech("cheerful", 20.0)
        self.assertFalse(dev0.can_accept_source("sendspin"))
        dev0.mapper_show_pattern("release", source="mapper:m1")
        dev0.disarm_speech()

        # 2. Hard TTL cap stops speech from sticking permanently during continuous music playback
        audio = AudioState(loudness=0.8, bass=0.7, mids=0.9, highs=0.5, spectrum=[0.6] * 16, playing=True)
        display.arm_speech("santa", 5.0)
        tok1 = display._speech_override["token"]
        t_start = time.monotonic()
        self.assertTrue(display.render_and_push_music(audio, "sendspin", t_start))
        self.assertTrue(display.effect.startswith("Speaking ("))
        # Simulate time passing beyond hard_expires_at while music keeps streaming
        display._speech_override["hard_expires_at"] = t_start - 1.0
        display._speech_override["expires_at"] = t_start + 50.0
        self.assertTrue(display.render_and_push_music(audio, "sendspin", t_start + 0.1))
        self.assertTrue(display.effect.startswith("Music ("), f"Expected regular music after hard TTL, got {display.effect}")

        # 3. Token-guarded disarm prevents stale utterance timer from cancelling a newer utterance
        display.arm_speech("mischievous", 20.0)
        tok2 = display._speech_override["token"]
        self.assertNotEqual(tok1, tok2)
        display.disarm_speech(token=tok1)
        self.assertEqual(display.active_speech_mood(), "mischievous")
        display.disarm_speech(token=tok2)
        self.assertIsNone(display.active_speech_mood())
        mgr.release_source("sendspin")

        # 4. Concurrent touch_speech_override + disarm_speech never raises TypeError
        import concurrent.futures

        def _touch_loop() -> None:
            for _ in range(100):
                dev0.touch_speech_override()

        def _toggle_loop() -> None:
            for _ in range(50):
                dev0.arm_speech("cheerful", 15.0)
                dev0.disarm_speech()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_touch_loop)
            f2 = pool.submit(_toggle_loop)
            f1.result()
            f2.result()

        # 5. Speech API input validation returns HTTP 400 (never 500)
        for bad_body in ("[]", "null", "{bad json"):
            r_arm = await self.client.post(
                f"/api/displays/{display_id}/live/speech/arm",
                data=bad_body,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(r_arm.status, 400)
            r_darm = await self.client.post(
                f"/api/devices/{d0}/speech/arm",
                data=bad_body,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(r_darm.status, 400)
            r_say = await self.client.post(
                "/api/speech/say",
                data=bad_body,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(r_say.status, 400)

        for bad_ttl in ("abc", True, "inf", "nan"):
            r_bad_ttl = await self.client.post(f"/api/displays/{display_id}/live/speech/arm", json={"ttl_s": bad_ttl})
            self.assertEqual(r_bad_ttl.status, 400)

        # With SUPERVISOR_TOKEN present, invalid volume / entity prefixes fail 400 BEFORE arming speech
        display.disarm_speech()
        with patch.dict("os.environ", {"SUPERVISOR_TOKEN": "test_token"}):
            for bad_payload in (
                {"message": "hi", "media_player_entity_id": "media_player.sp", "tts_entity_id": "tts.g", "announcement_volume": "loud"},
                {"message": "hi", "media_player_entity_id": "media_player.sp", "tts_entity_id": "tts.g", "announcement_volume": 50.5},
                {"message": "hi", "media_player_entity_id": "media_player.sp", "tts_entity_id": "tts.g", "announcement_volume": 150},
                {"message": "hi", "media_player_entity_id": "light.not_a_player", "tts_entity_id": "tts.g"},
                {"message": "hi", "media_player_entity_id": "media_player.sp", "tts_entity_id": "sensor.not_tts"},
            ):
                r_bad = await self.client.post("/api/speech/say", json=bad_payload)
                self.assertEqual(r_bad.status, 400, f"Expected 400 for {bad_payload}")
                self.assertIsNone(display.active_speech_mood(), "Failed validation must not arm speech")


if __name__ == "__main__":
    unittest.main()
