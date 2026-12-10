"""Phase 3 tests: Unified 500-LED 3D canvas groups, single-pass rendering, Designer & joint calibration."""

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
from govee_h6870.effects.audio import MUSIC_VISUALIZERS, AudioState, MusicEffectEngine
from govee_h6870.effects.composer import ComposedEffectRenderer, EffectPreset, STARTER_TEMPLATES
from govee_h6870.effects.spatial import (
    LED_COUNT,
    RAZER_COUNT,
    STREAM_EFFECTS,
    compose_unified_points,
    export_xlights_xml,
    generate_cone_spiral,
    triangulate_captures,
)
from govee_h6870.engine.server import KEY_MANAGER, create_app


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

        from govee_h6870.engine.groups import _gather_interleaved, _scatter_interleaved

        phys_ids = list(range(500))
        gathered = _gather_interleaved(phys_ids, 2)
        self.assertEqual(gathered[:6], [0, 250, 1, 251, 2, 252])
        self.assertEqual(_scatter_interleaved(gathered, 2), phys_ids)

    def test_500_led_xlights_xml_and_joint_triangulation(self) -> None:
        cone = generate_cone_spiral(LED_COUNT)
        sbs = compose_unified_points([cone, cone], arrangement="side_by_side")
        xml = export_xlights_xml(sbs, name="Twin Trees 500")
        root = ET.fromstring(xml)
        self.assertEqual(root.tag, "custommodel")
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


class TestUnifiedGroupsServer(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._data_dir = Path(self._tmp.name)
        self._patcher = patch("govee_h6870.engine.device_manager.GoveeLanClient")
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

    async def test_unified_group_lifecycle_streaming_designer_and_joint_calibration(self) -> None:
        devs = (await (await self.client.get("/api/devices")).json())["devices"]
        self.assertEqual(len(devs), 2)
        d0, d1 = devs[0]["id"], devs[1]["id"]

        ws = await self.client.ws_connect("/ws")
        snap = await ws.receive_json()
        self.assertEqual(snap["type"], "snapshot")
        self.assertEqual(snap["groups"], [])

        # Create 500-LED stacked unified group
        rc = await self.client.post(
            "/api/groups",
            json={"name": "Giant 500 Tree", "member_ids": [d0, d1], "arrangement": "stacked"},
        )
        self.assertEqual(rc.status, 200)
        grp = (await rc.json())["group"]
        gid = grp["id"]
        self.assertEqual(grp["led_count"], 500)
        self.assertEqual(grp["razer_count"], 486)
        self.assertEqual(grp["arrangement"], "stacked")

        ws_ev = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
        self.assertEqual(ws_ev["type"], "groups_update")
        self.assertEqual(len(ws_ev["groups"]), 1)

        # Verify persisted groups.json
        persisted = json.loads((self._data_dir / "groups.json").read_text(encoding="utf-8"))
        self.assertEqual(len(persisted), 1)
        self.assertEqual(persisted[0]["member_ids"], [d0, d1])

        # Verify /map and /xmodel return 500 LEDs
        rmap = await self.client.get(f"/api/groups/{gid}/map")
        self.assertEqual(rmap.status, 200)
        map_data = await rmap.json()
        self.assertEqual(map_data["led_count"], 500)
        self.assertEqual(map_data["leds"][0]["strand_index"], 0)
        self.assertEqual(map_data["leds"][250]["strand_index"], 1)

        rxm = await self.client.get(f"/api/groups/{gid}/xmodel")
        self.assertEqual(rxm.status, 200)
        xml_txt = await rxm.text()
        self.assertIn("500", xml_txt)

        # PATCH to interleaved (both strands span z=0..1, 180 deg offset)
        ri = await self.client.patch(f"/api/groups/{gid}", json={"arrangement": "interleaved"})
        self.assertEqual(ri.status, 200)
        int_map = await (await self.client.get(f"/api/groups/{gid}/map")).json()
        self.assertEqual(int_map["arrangement"], "interleaved")
        self.assertAlmostEqual(int_map["leds"][0]["x"], -int_map["leds"][250]["x"], places=3)

        # PATCH to side_by_side with offsets
        rp = await self.client.patch(
            f"/api/groups/{gid}",
            json={"arrangement": "side_by_side", "offsets": {d0: [-1.5, 0, 0], d1: [1.5, 0, 0]}},
        )
        self.assertEqual(rp.status, 200)
        sbs_map = await (await self.client.get(f"/api/groups/{gid}/map")).json()
        self.assertLess(sbs_map["leds"][0]["x"], 0.0)
        self.assertGreater(sbs_map["leds"][250]["x"], 0.0)

        # Start single-pass 500-LED stream and confirm both physical controllers receive Razer frames
        rcmd = await self.client.post(f"/api/groups/{gid}/command", json={"effect": "3D: Rings"})
        self.assertEqual(rcmd.status, 200)
        await asyncio.sleep(0.18)
        self.assertGreater(self._mock_clients[0].razer_colors.call_count, 0)
        self.assertGreater(self._mock_clients[1].razer_colors.call_count, 0)

        # Single-pass unified audio dispatch claims both strands
        mgr = self.app[KEY_MANAGER]
        audio = AudioState(loudness=0.7, bass=0.8, mids=0.5, highs=0.5, spectrum=[0.4] * 16, playing=True)
        claimed = await asyncio.to_thread(mgr.push_music_audio_groups, audio, "sendspin", time.monotonic())
        self.assertEqual(claimed, {d0, d1})
        await asyncio.to_thread(mgr.release_source, "sendspin")

        # Turn off group
        roff = await self.client.post(f"/api/groups/{gid}/command", json={"on": False})
        self.assertEqual(roff.status, 200)
        self.assertFalse((await roff.json())["group"]["on"])

        # Designer WS streams 1500-byte (500-LED) frames for the unified group
        dws = await self.client.ws_connect("/ws/designer")
        await dws.send_json({"type": "config", "group_id": gid, "audio_mode": "beat_120", "paused": False})
        got_1500 = False
        for _ in range(10):
            msg = await asyncio.wait_for(dws.receive(), timeout=2.0)
            if isinstance(msg.data, (bytes, bytearray)) and len(msg.data) == 1500:
                got_1500 = True
                break
        self.assertTrue(got_1500, "Expected 1500-byte binary RGB frame for 500-LED unified group")
        await dws.close()

        # Joint 500-LED calibration pattern (matching UI flow: off+arm -> single -> release), capture, and solve
        p0 = await self.client.post(
            f"/api/groups/{gid}/mapper/pattern",
            json={"mode": "off", "arm": True, "session": "s1"},
        )
        self.assertEqual(p0.status, 200)
        # Concurrent competing session must be rejected with 409 (not silently swallowed!)
        p_conflict = await self.client.post(
            f"/api/groups/{gid}/mapper/pattern",
            json={"mode": "off", "arm": True, "session": "s2"},
        )
        self.assertEqual(p_conflict.status, 409)
        p1 = await self.client.post(
            f"/api/groups/{gid}/mapper/pattern",
            json={"mode": "single", "k": 10, "arm": False, "session": "s1"},
        )
        self.assertEqual(p1.status, 200)
        p2 = await self.client.post(
            f"/api/groups/{gid}/mapper/pattern",
            json={"mode": "single", "k": 260, "arm": False, "session": "s1"},
        )
        self.assertEqual(p2.status, 200)
        await self.client.post(
            f"/api/groups/{gid}/mapper/pattern",
            json={"mode": "release", "session": "s1"},
        )
        for ang in (0.0, 90.0):
            pts = [{"index": k, "u": (k / 486.0 - 0.5) * 0.8, "v": k / 486.0} for k in range(0, 486, 6)]
            cap_r = await self.client.post(
                f"/api/groups/{gid}/mapper/capture",
                json={"angle_deg": ang, "points": pts},
            )
            self.assertEqual(cap_r.status, 200)
        solve_r = await self.client.post(f"/api/groups/{gid}/mapper/solve", json={})
        self.assertEqual(solve_r.status, 200)
        solved = await solve_r.json()
        self.assertEqual(solved["led_count"], 500)
        self.assertTrue((self._data_dir / f"map_group_{gid}.json").is_file())

        # DELETE group
        rdel = await self.client.delete(f"/api/groups/{gid}")
        self.assertEqual(rdel.status, 200)
        self.assertEqual((await rdel.json())["groups"], [])

        await ws.close()


if __name__ == "__main__":
    unittest.main()
