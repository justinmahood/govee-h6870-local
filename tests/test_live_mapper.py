"""Tests for the continuous handheld Live Video 3D LED Mapper (GF(3) ECC, SfM + BA, /ws/mapper)."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp.test_utils import AioHTTPTestCase
from govee_h6870.effects.mapper_sfm import (
    RB_COLORS,
    SYMBOL_COLORS,
    SYNC_GREEN,
    SYNC_WHITE,
    RedBlueCodebook,
    TernaryCodebook,
    solve_sfm_keyframes,
)
from govee_h6870.effects.spatial import (
    LED_COUNT,
    RAZER_COUNT,
    compose_unified_points,
    generate_cone_spiral,
    razer_index_to_physical_250,
)
from govee_h6870.engine.server import KEY_MANAGER, create_app


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(v: tuple[float, float, float]) -> tuple[float, float, float]:
    m = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]) or 1.0
    return (v[0] / m, v[1] / m, v[2] / m)


def _simulate_corner_walk_keyframes(
    gt_pts: list[tuple[float, float, float]],
    *,
    num_views: int = 9,
    arc_deg: float = 110.0,
    focal: float = 1.65,
    aspect: float = 4.0 / 3.0,
    noise_std: float = 0.0025,
    outlier_rate: float = 0.03,
    seed: int = 42,
) -> list[dict]:
    """Generate synthetic perspective walk-around keyframes of a corner tree with occlusion."""
    rng = random.Random(seed)
    count = len(gt_pts)
    strand_count = max(1, count // LED_COUNT)
    razer_per_strand = RAZER_COUNT
    keyframes: list[dict] = []

    for vi in range(num_views):
        frac = vi / max(1, num_views - 1)
        az = math.radians(-arc_deg / 2.0 + frac * arc_deg)
        rad = 2.6 + 0.14 * math.sin(vi * 1.1)
        cam_z = 0.52 + 0.10 * math.cos(vi * 0.9)
        C = (rad * math.cos(az), rad * math.sin(az), cam_z)
        target = (0.02 * math.sin(vi), -0.02 * math.cos(vi), 0.48)
        fwd = _norm((target[0] - C[0], target[1] - C[1], target[2] - C[2]))
        roll = math.radians(4.0 * math.sin(vi * 0.8))
        up_w = (math.sin(roll) * math.sin(az), -math.sin(roll) * math.cos(az), math.cos(roll))
        right = _norm(_cross(fwd, up_w))
        down = _norm(_cross(fwd, right))

        obs = []
        for s in range(strand_count):
            for k in range(razer_per_strand):
                phys_idx = s * LED_COUNT + razer_index_to_physical_250(k)[0]
                r_idx = s * razer_per_strand + k
                px, py, pz = gt_pts[phys_idx]

                # Back-side tree self-occlusion: hide LEDs facing away from camera
                dot_front = px * math.cos(az) + py * math.sin(az)
                if dot_front < -0.15:
                    continue
                if rng.random() < 0.10:
                    continue

                rel = (px - C[0], py - C[1], pz - C[2])
                xc = _dot(right, rel)
                yc = _dot(down, rel)
                zc = _dot(fwd, rel)
                if zc <= 0.2:
                    continue

                u = (focal * xc / zc) / aspect + rng.gauss(0.0, noise_std)
                v_down = (focal * yc / zc) + rng.gauss(0.0, noise_std)
                v = 0.5 * (1.0 - v_down)

                if rng.random() < outlier_rate:
                    u += rng.uniform(-0.35, 0.35)
                    v += rng.uniform(-0.25, 0.25)

                if -0.98 <= u <= 0.98 and 0.02 <= v <= 0.98:
                    obs.append({"index": r_idx, "u": u, "v": v, "conf": 1.0})
        keyframes.append({"burst": vi, "aspect": aspect, "points": obs})
    return keyframes


class TestTernaryCodebook(unittest.TestCase):
    def test_codebook_distance_and_error_correction(self) -> None:
        cb = TernaryCodebook(486)
        self.assertEqual(cb.slots, 9)
        self.assertEqual(cb.total_frames, 10)
        self.assertEqual(len(cb.codewords), 486)

        # Verify all codewords contain all 3 symbols and >= 4 transitions
        for w in cb.codewords:
            self.assertEqual(set(w), {0, 1, 2})
            transitions = sum(1 for a, b in zip(w, w[1:]) if a != b)
            self.assertGreaterEqual(transitions, 4)

        # Verify d_min >= 3 across a thorough sample and exact+1-err+1-erasure decoding
        for idx in (0, 1, 42, 242, 243, 400, 485):
            word = cb.codewords[idx]
            # Exact decode
            dec = cb.decode(word)
            self.assertEqual(dec, (idx, 1.0))

            # Single-symbol error correction at every slot
            for pos in range(cb.slots):
                for alt in (0, 1, 2):
                    if alt == word[pos]:
                        continue
                    corrupted = list(word)
                    corrupted[pos] = alt
                    self.assertEqual(cb.decode(corrupted), (idx, 0.8))

            # Single-symbol erasure recovery at every slot
            for pos in range(cb.slots):
                erased: list[int | None] = list(word)
                erased[pos] = None
                self.assertEqual(cb.decode(erased), (idx, 0.9))

        # Static constant colors and 2+ erasures must be rejected
        for sym in (0, 1, 2):
            self.assertIsNone(cb.decode([sym] * cb.slots))
        erased2: list[int | None] = list(cb.codewords[5])
        erased2[0] = None
        erased2[4] = None
        self.assertIsNone(cb.decode(erased2))

        # Frame colors check
        sync_frame = cb.frame_colors_for_slot(0)
        self.assertEqual(len(sync_frame), 486)
        self.assertTrue(all(c == SYNC_WHITE for c in sync_frame))
        slot1 = cb.frame_colors_for_slot(1)
        self.assertEqual(slot1[17], SYMBOL_COLORS[cb.codewords[17][0]])

    def test_large_multi_strand_codebook_auto_scales(self) -> None:
        cb3 = TernaryCodebook(729)
        self.assertEqual(cb3.slots, 10)
        self.assertEqual(len(cb3.codewords), 729)
        self.assertEqual(cb3.decode(cb3.codewords[728]), (728, 1.0))

    def test_red_blue_green_sync_codebook(self) -> None:
        cb1 = RedBlueCodebook(243)
        self.assertEqual(cb1.slots, 14)
        self.assertEqual(cb1.total_frames, 15)

        cb2 = RedBlueCodebook(486)
        self.assertEqual(cb2.slots, 15)
        self.assertEqual(cb2.total_frames, 16)
        self.assertEqual(cb2.to_client_dict()["scheme"], "rb_green_sync")
        self.assertTrue(all(c == SYNC_GREEN for c in cb2.frame_colors_for_slot(0)))
        self.assertEqual(cb2.frame_colors_for_slot(1)[12], RB_COLORS[cb2.codewords[12][0]])

        for idx in (0, 17, 242, 243, 485):
            w = cb2.codewords[idx]
            self.assertEqual(sum(w) % 2, 0)  # Even parity (SECDED d_min = 4)
            self.assertGreaterEqual(sum(w), 4)
            self.assertGreaterEqual(cb2.slots - sum(w), 4)
            self.assertEqual(cb2.decode(w), (idx, 1.0))
            for pos in range(cb2.slots):
                mut = list(w)
                mut[pos] = 1 - mut[pos]
                self.assertEqual(cb2.decode(mut), (idx, 0.8))
                era: list[int | None] = list(w)
                era[pos] = None
                self.assertEqual(cb2.decode(era), (idx, 0.9))
            # Verify 2-bit errors are detected and rejected (never mis-decoded!)
            for p1 in (0, 5, 11):
                for p2 in (p1 + 1, p1 + 3):
                    if p2 < cb2.slots:
                        mut2 = list(w)
                        mut2[p1] = 1 - mut2[p1]
                        mut2[p2] = 1 - mut2[p2]
                        self.assertIsNone(cb2.decode(mut2))

        self.assertIsNone(cb2.decode([0] * cb2.slots))
        self.assertIsNone(cb2.decode([1] * cb2.slots))


class TestCornerTreeSfMSolver(unittest.TestCase):
    def test_500_led_interleaved_corner_tree_reconstruction(self) -> None:
        cone = generate_cone_spiral(LED_COUNT)
        gt = compose_unified_points([cone, cone], arrangement="interleaved")
        keyframes = _simulate_corner_walk_keyframes(gt, num_views=9, arc_deg=110.0, seed=7)

        res = solve_sfm_keyframes(keyframes, count=500, strand_count=2, fast_preview=False)
        self.assertEqual(res["method"], "live_video_sfm")
        self.assertEqual(res["led_count"], 500)
        self.assertEqual(len(res["leds"]), 500)
        self.assertEqual(len(res["cameras"]), 9)

        stats = res["stats"]
        self.assertGreater(stats["multi_view_leds"], 250)
        self.assertGreater(stats["interpolated_leds"], 40)
        self.assertGreater(stats["arc_deg"], 85.0)
        self.assertLess(stats["arc_deg"], 135.0)
        self.assertLess(stats["reproj_err_pct"], 1.2)

        # Verify upright Z correlation against ground truth height
        zs_gt = [p[2] for p in gt]
        zs_est = [d["z"] for d in res["leds"]]
        mg = sum(zs_gt) / len(zs_gt)
        me = sum(zs_est) / len(zs_est)
        cov = sum((a - mg) * (b - me) for a, b in zip(zs_gt, zs_est))
        sg = math.sqrt(sum((a - mg) ** 2 for a in zs_gt))
        se = math.sqrt(sum((b - me) ** 2 for b in zs_est))
        corr_z = cov / (sg * se)
        self.assertGreater(corr_z, 0.96, f"Expected upright Z correlation > 0.96, got {corr_z:.4f}")

        # Verify optimal yaw+scale Procrustes 3D accuracy on multi-view LEDs
        mv_idx = [d["index"] for d in res["leds"] if d["observed_views"] >= 2]
        best_med = 999.0
        for deg in range(0, 360, 4):
            rad = math.radians(deg)
            c, s = math.cos(rad), math.sin(rad)
            errs = []
            for idx in mv_idx:
                d = res["leds"][idx]
                rx = d["x"] * c - d["y"] * s
                ry = d["x"] * s + d["y"] * c
                rz = d["z"]
                gx, gy, gz = gt[idx]
                errs.append(math.sqrt((rx - gx) ** 2 + (ry - gy) ** 2 + (rz - gz) ** 2))
            errs.sort()
            med = errs[len(errs) // 2]
            if med < best_med:
                best_med = med
        self.assertLess(best_med, 0.06, f"Expected multi-view median 3D error < 0.06, got {best_med:.4f}")

    def test_single_strand_fast_preview_and_insufficient_views(self) -> None:
        gt = generate_cone_spiral(LED_COUNT)
        keyframes = _simulate_corner_walk_keyframes(gt, num_views=4, arc_deg=70.0, seed=11)
        res = solve_sfm_keyframes(keyframes, count=LED_COUNT, strand_count=1, fast_preview=True)
        self.assertEqual(res["led_count"], LED_COUNT)
        self.assertEqual(len(res["leds"]), LED_COUNT)
        self.assertLess(res["stats"]["reproj_err_pct"], 1.5)

        with self.assertRaises(ValueError):
            solve_sfm_keyframes(keyframes[:1], count=LED_COUNT, strand_count=1)


class _FakeClient:
    def __init__(self, ip: str, *_args, **_kwargs):
        self.ip = ip
        self.sent_frames: list[list[tuple[int, int, int]]] = []
        self.armed: list[bool] = []

    def close(self) -> None:
        pass

    def get_status(self, **_kwargs):
        return {"onOff": 1, "brightness": 80, "color": {"r": 255, "g": 200, "b": 100}, "colorTemInKelvin": 0}

    def set_power(self, _on: bool) -> None:
        pass

    def set_brightness(self, _pct: int) -> None:
        pass

    def razer_arm(self, enable: bool) -> None:
        self.armed.append(bool(enable))

    def razer_colors(self, leds) -> None:
        self.sent_frames.append(list(leds))

    def send_razer_frame(self, leds) -> None:
        self.sent_frames.append(list(leds))


class TestLiveMapperWebSocket(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._patch = patch("govee_h6870.engine.device_manager.GoveeLanClient", _FakeClient)
        self._patch.start()
        opts = {
            "devices": [
                {"name": "Strand A", "ip": "192.0.2.10"},
                {"name": "Strand B", "ip": "192.0.2.11"},
            ],
            "auto_discover": False,
            "sendspin_enabled": False,
            "wled_enabled": False,
            "ddp_port": 0,
            "artnet_port": 0,
        }
        return create_app(options=opts, data_dir=Path(self._tmp.name))

    async def tearDownAsync(self):
        await super().tearDownAsync()
        self._patch.stop()
        self._tmp.cleanup()

    async def test_static_mapper_live_js_served(self) -> None:
        resp = await self.client.get("/static/mapper_live.js")
        self.assertEqual(resp.status, 200)
        text = await resp.text()
        self.assertIn("createLiveVideoMapper", text)

    async def test_ws_mapper_group_scan_preview_save_and_release(self) -> None:
        resp_g = await self.client.post(
            "/api/groups",
            json={
                "name": "Mega Tree",
                "member_ids": ["h6870_0210", "h6870_0211"],
                "arrangement": "interleaved",
            },
        )
        self.assertEqual(resp_g.status, 200)
        created = await resp_g.json()
        gid = created["group"]["id"]

        cone = generate_cone_spiral(LED_COUNT)
        gt = compose_unified_points([cone, cone], arrangement="interleaved")
        keyframes = _simulate_corner_walk_keyframes(gt, num_views=5, arc_deg=90.0, seed=19)

        async with self.client.ws_connect("/ws/mapper") as ws:
            await ws.send_json({"type": "start", "group_id": gid, "slot_ms": 120})
            started = await ws.receive_json(timeout=5.0)
            self.assertEqual(started["type"], "started", started)
            self.assertEqual(started["led_count"], 500)
            self.assertEqual(started["razer_count"], 486)
            self.assertEqual(started["codebook"]["slots"], 15)
            self.assertEqual(started["codebook"]["scheme"], "rb_green_sync")

            # Wait for at least one beacon slot message
            slot_msg = await ws.receive_json(timeout=5.0)
            self.assertEqual(slot_msg["type"], "slot")

            # Stream keyframes and collect acks + live 3D preview
            got_preview = False
            for kf in keyframes:
                await ws.send_json({"type": "keyframe", **kf})
            deadline = asyncio.get_running_loop().time() + 8.0
            acks = 0
            while asyncio.get_running_loop().time() < deadline and (acks < len(keyframes) or not got_preview):
                msg = await ws.receive_json(timeout=4.0)
                if msg["type"] == "keyframe_ack":
                    acks += 1
                elif msg["type"] == "preview_3d":
                    got_preview = True
                    self.assertEqual(msg["map"]["led_count"], 500)
                    self.assertEqual(msg["map"]["method"], "live_video_sfm")

            self.assertEqual(acks, len(keyframes))
            self.assertTrue(got_preview, "Expected live preview_3d push during scan")

            # Finish & Save
            await ws.send_json({"type": "finish"})
            saved_msg = None
            deadline = asyncio.get_running_loop().time() + 10.0
            while asyncio.get_running_loop().time() < deadline:
                msg = await ws.receive_json(timeout=5.0)
                if msg["type"] == "saved":
                    saved_msg = msg
                    break
                self.assertNotEqual(msg["type"], "error", f"Unexpected error: {msg}")

            self.assertIsNotNone(saved_msg)
            smap = saved_msg["map"]
            self.assertEqual(smap["method"], "live_video_sfm")
            self.assertEqual(smap["arrangement"], "joint_camera_map")
            self.assertEqual(len(smap["leds"]), 500)
            self.assertEqual(len(smap["cameras"]), 5)

        # Verify persisted group map & clean lease release on both strands
        resp = await self.client.get(f"/api/groups/{gid}/map")
        self.assertEqual(resp.status, 200)
        gmap = await resp.json()
        self.assertTrue(gmap["has_joint_camera_map"])
        self.assertEqual(gmap["method"], "live_video_sfm")
        self.assertEqual(len(gmap["cameras"]), 5)

        mgr = self.app[KEY_MANAGER]
        for dev_id in ("h6870_0210", "h6870_0211"):
            dev = mgr.devices[dev_id]
            self.assertFalse(dev.to_dict().get("active_source"), f"Expected lease released on {dev_id}")

    async def test_ws_mapper_cancel_releases_device_lease(self) -> None:
        async with self.client.ws_connect("/ws/mapper") as ws:
            await ws.send_json({"type": "start", "device_id": "h6870_0210", "slot_ms": 120})
            started = await ws.receive_json(timeout=5.0)
            self.assertEqual(started["type"], "started", started)
            self.assertEqual(started["led_count"], 250)

            await ws.send_json({"type": "cancel"})
            deadline = asyncio.get_running_loop().time() + 4.0
            got_cancel = False
            while asyncio.get_running_loop().time() < deadline:
                msg = await ws.receive_json(timeout=2.0)
                if msg["type"] == "cancelled":
                    got_cancel = True
                    break
            self.assertTrue(got_cancel)

        dev = self.app[KEY_MANAGER].devices["h6870_0210"]
        self.assertFalse(dev.to_dict().get("active_source"))


if __name__ == "__main__":
    unittest.main()
