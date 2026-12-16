"""Tests for the continuous handheld Live Video 3D LED Mapper (GF(3) ECC, SfM + BA, /ws/mapper)."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from itertools import combinations
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp import WSCloseCode, WSMsgType, web
from aiohttp.test_utils import AioHTTPTestCase
from govee_h6870.devices import CalibrationLayout, DeviceCapabilities
from govee_h6870.effects.calibration import CalibrationGeometry
from govee_h6870.effects.mapper_sfm import (
    RB_COLORS,
    SYMBOL_COLORS,
    SYNC_GREEN,
    SYNC_WHITE,
    RedBlueCodebook,
    TernaryCodebook,
    _expand_keyframes_to_physical,
    solve_sfm_keyframes,
)
from govee_h6870.effects.spatial import (
    LED_COUNT,
    RAZER_COUNT,
    compose_unified_points,
    generate_cone_spiral,
)
from govee_h6870.engine import DisplayLayout, DriverRegistry, EngineRuntime, RuntimeConfig
from govee_h6870.engine.camera_map import replay_path
from govee_h6870.engine.survey import survey_file
from govee_h6870.outputs import VirtualDriver
from govee_h6870.server import KEY_MANAGER, KEY_RUNTIME, create_app
from scripts.benchmark_mapper import (
    _false_corrections,
    placement_errors,
    simulate_corner_walk_keyframes as _simulate_corner_walk_keyframes,
)
from scripts.replay_mapper import legacy_camera_check, reference_errors, replay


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

    def test_binary_missing_slots_require_a_unique_exact_match(self):
        for count in (243, 486, 972):
            cb = RedBlueCodebook(count)
            for index in (0, count - 1):
                word = cb.codewords[index]
                for gaps, confidence in ((2, 0.7), (3, 0.55)):
                    for positions in combinations(range(cb.slots), gaps):
                        partial = [None if i in positions else bit for i, bit in enumerate(word)]
                        self.assertEqual(cb.decode(partial), (index, confidence))
                self.assertIsNone(cb.decode([None] * 4 + list(word[4:])))
                self.assertIsNone(cb.decode([None, None, 1 - word[2], *word[3:]]))
                self.assertIsNone(cb.decode([2, *word[1:]]))
                self.assertIsNone(cb.decode(word[:-1]))


class TestCornerTreeSfMSolver(unittest.TestCase):
    def test_benchmark_injects_reproducible_corrections_only_for_missing_addresses(self):
        frames = [{"points": [{"index": i} for i in range(2 * RAZER_COUNT - 2)]}]
        injected = _false_corrections(frames, 50, seed=7)
        self.assertEqual(injected, _false_corrections(frames, 50, seed=7))
        self.assertEqual(sorted(p["index"] for p in injected[0]), [484, 485])
        self.assertTrue(all(p["conf"] == 0.8 for p in injected[0]))
        self.assertEqual(_false_corrections(frames, 0, seed=7), [[]])

    def test_one_bit_confirmation_is_per_address_and_uses_actual_adjacent_bursts(self):
        # Two physical LEDs share the first address. Confirm it once at the
        # raw address level, with the camera's aspect applied horizontally.
        layout = CalibrationLayout(13, ((0, 1),) + tuple((i,) for i in range(2, 13)))
        geometry = CalibrationGeometry([layout], 13, None)
        frames = [
            {"burst": burst, "aspect": 0.5, "points": [
                {"index": i, "u": 0, "v": 0.5, "conf": 1.0} for i in range(12)
            ]} for burst in (4, 5, 6, 8)
        ]
        first, middle, last, gap = (f["points"] for f in frames)
        first[0].update(conf=0.8, u=0.18)  # 4.5% of frame height
        middle[0]["conf"] = 0.9  # one missing color still confirms the previous and next frames
        last[0].update(conf=0.8, v=0.46)
        gap[0]["conf"] = 0.8  # missing burst 7
        middle[1].update(conf=0.8, u=0.21)
        middle[2].update(conf=0.8, v=0.56)
        first[3]["conf"] = middle[3]["conf"] = 0.8  # cannot confirm one another
        last[3]["conf"] = 0.7  # multi-gap recovery is preserved but cannot confirm
        first[4]["conf"] = 0.55
        before = deepcopy(frames)
        indices, views, rejected = _expand_keyframes_to_physical(frames, geometry)
        self.assertEqual(frames, before)
        self.assertEqual(indices, [0, 1, 2, 3])
        self.assertEqual(rejected, 5)
        self.assertEqual([set(range(13)) - set(view) for view in views],
                         [{4}, {2, 3, 4}, set(), {0, 1}])
        self.assertEqual(views[0][0], views[0][1])
        self.assertEqual(views[0][5][2], 0.55)

    def test_spurious_corrected_view_cannot_change_preview_or_final_geometry(self):
        frames = _simulate_corner_walk_keyframes(generate_cone_spiral(LED_COUNT), num_views=5)
        ghost = {"aspect": 4 / 3, "burst": 2, "points": [
            {"index": i, "u": -1.8, "v": 0.5, "conf": 0.8} for i in range(16)
        ]}
        for f in frames[2:]:
            f["burst"] += 1
        with_ghost = [*frames[:2], ghost, *frames[2:]]
        for preview in (True, False):
            expected = solve_sfm_keyframes(frames, fast_preview=preview)
            actual = solve_sfm_keyframes(with_ghost, fast_preview=preview)
            self.assertEqual(actual["leds"], expected["leds"])
            self.assertEqual(actual["stats"]["unconfirmed_corrections"], 16)
            self.assertEqual([c["view"] for c in actual["cameras"]], [0, 1, 3, 4, 5])
        with self.assertRaisesRegex(ValueError, "after filtering"):
            solve_sfm_keyframes([ghost, {**ghost, "burst": 3}])

    def test_placement_benchmark_removes_yaw_and_counts_each_address_once(self):
        truth = generate_cone_spiral(LED_COUNT)
        leds = [dict(x=-y, y=x, z=z, observed_views=3) for x, y, z in truth]
        leds[0].update(z=0.25, observed_views=0)
        leds[1].update(z=0.25, observed_views=0)  # Same physical address
        errors = placement_errors(truth, leds)
        self.assertEqual(errors["interpolated"], [0.25])
        self.assertEqual(len(errors["multi-view"]), RAZER_COUNT - 1)
        self.assertAlmostEqual(max(errors["multi-view"]), 0)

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
        self.assertEqual(stats["final_reproj_behind_camera"], 0)
        self.assertEqual(stats["final_reproj_samples"], sum(
            p["observed_views"] for p in res["leds"] if p["observed_views"] >= 2
        ))
        self.assertLessEqual(stats["final_reproj_median_pct"], stats["final_reproj_p95_pct"])
        self.assertLess(stats["final_reproj_p95_pct"], 2.0)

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

        errors = placement_errors(gt, res["leds"])
        self.assertEqual(len(errors["all"]), 2 * RAZER_COUNT)
        multi = sorted(errors["multi-view"])
        self.assertLess(multi[len(multi) // 2], 0.06)

    def test_export_blocks_repairs_that_disagree_with_camera_observations(self):
        frames = _simulate_corner_walk_keyframes(generate_cone_spiral(LED_COUNT), num_views=5)
        with patch.object(CalibrationGeometry, "repair_outliers", return_value=0):
            baseline = solve_sfm_keyframes(frames, fast_preview=True)

        def perturb(self, points, threshold):
            for i, (x, y, z) in enumerate(points):
                points[i] = x, y, (0.9 if z < 0.5 else 0.1)
            return len(points)

        with patch.object(CalibrationGeometry, "repair_outliers", perturb):
            changed = solve_sfm_keyframes(frames, fast_preview=True)
        stats = changed["stats"]
        self.assertEqual(stats["outlier_repairs_blocked"], stats["multi_view_leds"] + stats["single_view_leds"])
        self.assertEqual(stats["outliers_repaired"], stats["interpolated_leds"])
        self.assertEqual(stats["final_reproj_p95_pct"], baseline["stats"]["final_reproj_p95_pct"])
        for before, after in zip(baseline["leds"], changed["leds"]):
            if before["observed_views"]:
                self.assertEqual(before, after)

    def test_legacy_camera_check_treats_crossing_180_as_continuous(self):
        angles = [166, 172, 178, -176, -170, -164]
        cameras = [{"view": i, "pos": [math.cos(a), math.sin(a), 0]}
                   for i, a in enumerate(map(math.radians, angles))]
        self.assertIn("Largest step 6.0°", legacy_camera_check(cameras))
        for c in cameras[3:]:
            c["pos"] = [1, 0, 0]
        self.assertIn("jumped 178°", legacy_camera_check(cameras))

    def test_independent_reference_holds_out_each_address(self):
        leds = [{"x": x, "y": y, "z": z} for x, y, z in generate_cone_spiral(14)]
        groups = [[0, 1]] + [[i] for i in range(2, 14)]
        mapping = {"leds": leds, "calibration_layouts": [{"pixel_count": 14, "addresses": groups}]}
        ref = {}
        for i, group in enumerate(groups):
            x, y, z = [sum(leds[k][axis] for k in group) / len(group) for axis in "xyz"]
            ref[str(i)] = {"x": 200 + 90 * x + 30 * y, "y": 450 - 280 * z}
        self.assertAlmostEqual(max(reference_errors(mapping, ref).values()), 0)
        ref["0"]["x"] += 40
        self.assertAlmostEqual(reference_errors(mapping, ref)[0], 40)
        with self.assertRaises(ValueError):
            reference_errors(mapping, {"0": ref["0"]})

    def test_custom_layout_uses_raw_addresses_and_logical_strand_boundaries(self):
        # Reuse the projection fixture, treating the sampled points as
        # independently controllable pixels on two non-Govee strands.
        views = _simulate_corner_walk_keyframes(generate_cone_spiral(LED_COUNT), num_views=5)
        layouts = (CalibrationLayout.one_to_one(79), CalibrationLayout.one_to_one(164))
        result = solve_sfm_keyframes(views, layouts=layouts, fast_preview=True)
        self.assertNotIn("sku", result)
        self.assertEqual(result["led_count"], 243)
        self.assertEqual([p["strand_index"] for p in result["leds"]], [0] * 79 + [1] * 164)
        self.assertGreater(result["stats"]["multi_view_leds"], 100)
        self.assertLess(result["stats"]["reproj_err_pct"], 1.5)
        with self.assertRaisesRegex(ValueError, "counts"):
            solve_sfm_keyframes(views, count=250, layouts=layouts)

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
        self.brightness_calls: list[int] = []
        self.power_calls: list[bool] = []

    def close(self) -> None:
        pass

    def get_status(self, **_kwargs):
        return {"onOff": 1, "brightness": 80, "color": {"r": 255, "g": 200, "b": 100}, "colorTemInKelvin": 0}

    def set_power(self, on: bool) -> None:
        self.power_calls.append(bool(on))

    def set_brightness(self, pct: int) -> None:
        self.brightness_calls.append(int(pct))

    def set_color(self, *_args, **_kwargs) -> None:
        pass

    def razer_arm(self, enable: bool) -> None:
        self.armed.append(bool(enable))

    def razer_colors(self, leds) -> None:
        self.sent_frames.append(list(leds))

    def send_razer_frame(self, leds) -> None:
        self.sent_frames.append(list(leds))


class TestMixedLiveScan(unittest.IsolatedAsyncioTestCase):
    async def test_reconstruct_and_save_a_paired_strand_and_a_short_strip(self):
        panel = VirtualDriver(45)
        panel._capabilities = DeviceCapabilities(45, calibration_layout=CalibrationLayout.one_to_one(45))
        panel.prepare_calibration = Mock()
        panel.write_calibration = Mock()
        registry = DriverRegistry()
        registry.register("panel", lambda cfg: panel)
        config = RuntimeConfig(
            auto_discover=False, data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())),
            devices=[{"ip": "192.0.2.10"}, {"device_id": "wall", "driver": "panel"}],
        )
        self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient", _FakeClient))
        async with EngineRuntime(config, drivers=registry) as runtime:
            target = await runtime.assemble_display(name="Mixed", member_ids=list(runtime.devices))
            cone = generate_cone_spiral(LED_COUNT)
            views = _simulate_corner_walk_keyframes(compose_unified_points([cone, cone], arrangement="interleaved"))
            async with target.live_calibration() as scan:
                self.assertEqual(scan.info["calibration_counts"], [243, 45])
                # Keep the original decode available even when the solver rejects it.
                views[0]["points"][0].update(conf=0.8, u=1.8)
                for view in views:
                    # Only the first 45 sampled locations of the second spiral exist on this strip.
                    scan.submit_keyframe([p for p in view["points"] if p["index"] < 288], aspect=view["aspect"])
                result = await scan.finish()
            self.assertEqual(result["method"], "live_video_sfm")
            self.assertNotIn("sku", result)
            self.assertEqual([p["strand_index"] for p in result["leds"]], [0] * 250 + [1] * 45)
            self.assertLess(result["stats"]["reproj_err_pct"], 1.5)
            self.assertEqual((await target.map_info())["source"], "joint_camera")
            exported = await target.calibration_replay()
            self.assertEqual([s["pixel_count"] for s in exported["calibration_layouts"]], [250, 45])
            self.assertEqual(exported["keyframes"][0]["points"][0]["conf"], 0.8)
            self.assertEqual(result["stats"]["unconfirmed_corrections"], 1)
            self.assertEqual(replay(exported)["leds"], result["leds"])
            exported["keyframes"][0]["points"].append(exported["keyframes"][0]["points"][0])
            with self.assertRaisesRegex(ValueError, "duplicate"):
                replay(exported)


class TestLiveMapperWebSocket(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.controllers: dict[str, _FakeClient] = {}

        def connect(ip: str) -> _FakeClient:
            self.controllers[ip] = _FakeClient(ip)
            return self.controllers[ip]

        self._patch = patch("govee_h6870.engine.builtin_drivers.GoveeLanClient", connect)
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

    async def test_rejected_device_scan_is_downloadable_and_bad_files_are_reported(self):
        dev = self.app[KEY_MANAGER].ordered_devices()[0]
        url = f"/api/devices/{dev.id}/map/replay"
        self.assertEqual((await self.client.get(url)).status, 404)
        target = self.app[KEY_RUNTIME].devices[dev.id]
        with patch("govee_h6870.engine.live_calibration.solve_sfm_keyframes", side_effect=ValueError("bad walk")):
            async with target.live_calibration() as scan:
                for burst in range(2):
                    scan.submit_keyframe([{"index": i, "u": i / 10, "v": 0.4} for i in range(8)], burst=burst)
                with self.assertRaisesRegex(ValueError, "bad walk"):
                    await scan.finish()
        response = await self.client.get(url)
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["outcome"], "rejected")
        self.assertFalse(dev.map_file.exists())
        for bad in ("{", "[]", "null"):
            replay_path(dev.map_file).write_text(bad, encoding="utf-8")
            self.assertEqual((await self.client.get(url)).status, 409)

    async def test_space_scan_http_replay_and_ws_error_messages(self):
        runtime = self.app[KEY_RUNTIME]
        catalog = await (await self.client.get("/api/spaces")).json()
        ids = [d["id"] for d in catalog["displays"] if d["source"] == "device"]
        created = await (await self.client.post("/api/spaces", json={
            "revision": catalog["revision"], "name": "Front Yard", "display_ids": ids,
        })).json()
        sid = created["space_id"]
        url = f"/api/spaces/{sid}/scan"

        # 404 when space does not exist or has no saved survey yet
        self.assertEqual((await self.client.get("/api/spaces/missing/scan")).status, 404)
        self.assertEqual((await self.client.get(url)).status, 404)

        # 200 attachment + Cache-Control: no-store for valid survey
        payload = {"format": "space_scan_v1", "keyframes": [], "models": [], "reference": 0, "height_m": 2.0}
        path = survey_file(runtime, sid)
        path.write_text(json.dumps(payload), encoding="utf-8")
        resp = await self.client.get(url)
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        self.assertIn("attachment", resp.headers["Content-Disposition"])
        self.assertIn("space-scan.json", resp.headers["Content-Disposition"])
        self.assertEqual(await resp.json(), payload)

        # 409 for corrupt or non-dict JSON
        for bad in ("{", "[]", "null", '{"format":"wrong"}'):
            path.write_text(bad, encoding="utf-8")
            self.assertEqual((await self.client.get(url)).status, 409)

        # 409 when a member display is unavailable
        path.write_text(json.dumps(payload), encoding="utf-8")
        first_dev_id = next(iter(runtime.devices))
        await runtime.devices[first_dev_id].remove()
        self.assertEqual((await self.client.get(url)).status, 409)

        # WebSocket unknown space_id returns "Saved space not found." (distinct from strand/group error)
        async with self.client.ws_connect("/ws/mapper") as ws, asyncio.timeout(4):
            rev = (await runtime.space_catalog())["revision"]
            await ws.send_json({
                "type": "start_space_scan", "space_id": "0" * 32, "revision": rev,
                "reference": ids[0], "height_m": 2.0,
            })
            err = await ws.receive_json()
            self.assertEqual(err, {"type": "error", "message": "Saved space not found."})

        # WebSocket start_fixtures on a busy area device rejects synchronously without emitting "started"
        pts = [(i / 10, (i % 3) / 10, (i % 2) / 2) for i in range(10)]
        area_driver = VirtualDriver(10, display_layout=DisplayLayout("area", pts, [f"L{i}" for i in range(10)]))
        runtime.manager._drivers.register("area10", lambda _cfg: area_driver)
        area = await runtime.add_device({"driver": "area10", "device_id": "busy_area"})
        area_rev = (await area.map_info())["placement"]["revision"]
        await area.command({"effect": "3D: Spin"})
        async with self.client.ws_connect("/ws/mapper") as ws, asyncio.timeout(4):
            await ws.send_json({"type": "start_fixtures", "device_id": area.id, "revision": area_rev})
            msg = await ws.receive_json()
            self.assertEqual(msg["type"], "error")
            self.assertIn("Pause playback", msg["message"])

    async def _next_result(self, ws):
        async with asyncio.timeout(4):
            while True:
                msg = await ws.receive_json()
                if msg["type"] not in ("slot", "keyframe_ack"):
                    return msg

    async def _send_views(self, ws):
        points = [{"index": i, "u": i / 10, "v": 0.5} for i in range(8)]
        for burst in range(2):
            await ws.send_json({"type": "keyframe", "burst": burst, "points": points})

    async def test_disconnect_during_error_reply_is_not_retried(self):
        virtual = await self.app[KEY_RUNTIME].add_device({
            "driver": "virtual", "device_id": "desk", "pixel_count": 5,
        })
        for request in ({"type": "start", "device_id": "missing"}, {"type": "start", "device_id": virtual.id},
                        {"type": "finish"}):
            with (
                self.assertNoLogs("aiohttp.server", level="ERROR"),
                patch.object(web.WebSocketResponse, "send_json", side_effect=ConnectionResetError) as send,
            ):
                async with self.client.ws_connect("/ws/mapper") as ws:
                    await ws.send_json(request)
                    self.assertIn((await ws.receive(timeout=2)).type, (WSMsgType.CLOSE, WSMsgType.CLOSED))
                send.assert_awaited_once()
                self.assertEqual(send.await_args.args[0]["type"], "error")

    async def test_compressed_preview_drains_before_cancel_restart_or_save(self):
        first, second = self.app[KEY_MANAGER].ordered_devices()
        send_json = web.WebSocketResponse.send_json

        def solve(*args, count, **kwargs):
            return {"leds": [{"x": i, "y": 0, "z": 0} for i in range(count)]}

        for operation, response in (("cancel", "cancelled"), ("start", "started"), ("finish", "saved")):
            entered, resume, completed = asyncio.Event(), asyncio.Event(), asyncio.Event()

            async def paused(socket, message):
                if message["type"] == "preview_3d":
                    entered.set()
                    await resume.wait()
                    await send_json(socket, message)
                    completed.set()
                else:
                    await send_json(socket, message)

            with (
                self.subTest(operation=operation),
                patch("govee_h6870.engine.live_calibration.solve_sfm_keyframes", solve),
                patch.object(web.WebSocketResponse, "send_json", paused),
            ):
                async with self.client.ws_connect("/ws/mapper", compress=15) as ws, asyncio.timeout(5):
                    await ws.send_json({"type": "start", "device_id": first.id})
                    self.assertEqual((await ws.receive_json())["type"], "started")
                    await self._send_views(ws)
                    await entered.wait()
                    relay = next(t for t in asyncio.all_tasks() if t.get_name() == "live-mapper-events")
                    try:
                        await ws.send_json({"type": operation, "device_id": second.id})
                        while not relay.cancelling():
                            await asyncio.sleep(0)
                        self.assertFalse(completed.is_set())
                    finally:
                        resume.set()
                    self.assertEqual((await self._next_result(ws))["type"], "preview_3d")
                    self.assertEqual((await self._next_result(ws))["type"], response)
                    self.assertTrue(completed.is_set())
                    if operation == "start":
                        await ws.send_json({"type": "cancel"})
                        self.assertEqual((await self._next_result(ws))["type"], "cancelled")

    async def test_removal_and_disconnect_during_final_solve(self):
        engine = self.app[KEY_RUNTIME]
        send_json = web.WebSocketResponse.send_json
        for device, remove in zip(engine.manager.ordered_devices(), (True, False)):
            entered, resume = threading.Event(), threading.Event()
            active_on_reply = []

            def solve(*args, count, **kwargs):
                entered.set()
                resume.wait(5)
                return {"leds": [{"x": 1, "y": 2, "z": 3}] * count}

            async def record(socket, message):
                if message["type"] in ("saved", "error"):
                    active_on_reply.append(len(engine._scans))
                await send_json(socket, message)

            with (
                self.assertNoLogs("aiohttp.server", level="ERROR"),
                patch("govee_h6870.engine.live_calibration.solve_sfm_keyframes", solve),
                patch.object(web.WebSocketResponse, "send_json", record),
            ):
                async with self.client.ws_connect("/ws/mapper") as ws, asyncio.timeout(5):
                    await ws.send_json({"type": "start", "device_id": device.id})
                    self.assertEqual((await ws.receive_json())["type"], "started")
                    await ws.send_json({"type": "finish"})
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                        if remove:
                            await engine.devices[device.id].remove()
                        else:
                            # aiohttp's test server cancels handlers on disconnect.
                            # Keep the CPU worker blocked until the scan is gone.
                            ws._response.close()
                            while engine._scans:
                                await asyncio.sleep(0)
                    finally:
                        resume.set()
                    if remove:
                        error = await self._next_result(ws)
                        self.assertEqual(error["type"], "error")
                        self.assertIn("removed", error["message"])
                        self.assertEqual(active_on_reply, [0])
                    else:
                        self.assertEqual(active_on_reply, [])
                    self.assertFalse(device.map_file.exists())
                    self.assertIsNone(device._owner)

    async def test_group_alias_speed_restart_and_failed_start_on_one_connection(self):
        engine = self.app[KEY_RUNTIME]
        room = await engine.assemble_display(name="Pair", member_ids=list(engine.devices))
        async with self.client.ws_connect("/ws/mapper") as ws, asyncio.timeout(5):
            await ws.send_json({"type": "start", "device_id": "assembly:" + room.id, "slot_ms": "bad"})
            started = await ws.receive_json()
            self.assertEqual(started["type"], "started")
            self.assertEqual(started["slot_ms"], 185)
            self.assertEqual(started["strand_count"], 2)
            self.assertEqual((await ws.receive_json())["type"], "slot")
            await ws.send_json({"type": "set_speed", "slot_ms": 1})
            while (await ws.receive_json())["slot_ms"] != 110:
                pass
            await ws.send_json({"type": "start", "display_id": "missing", "device_id": next(iter(engine.devices))})
            self.assertIn("Select a strand", (await self._next_result(ws))["message"])
            self.assertTrue(all(d._owner is None for d in engine.manager.ordered_devices()))
            self.assertFalse(engine._scans)
            await ws.send_json({"type": "finish"})
            self.assertIn("No active scan", (await ws.receive_json())["message"])
            await ws.send_json({"type": "start", "device_id": next(iter(engine.devices))})
            self.assertEqual((await ws.receive_json())["strand_count"], 1)
            await ws.send_json({"type": "cancel"})
            self.assertEqual(await self._next_result(ws), {"type": "cancelled"})
            self.assertFalse(engine._scans)

    async def test_stopping_runtime_ends_active_mapper_connection(self):
        engine = self.app[KEY_RUNTIME]
        device = engine.manager.ordered_devices()[0]
        async with self.client.ws_connect("/ws/mapper") as ws, asyncio.timeout(4):
            await ws.send_json({"type": "start", "device_id": device.id})
            self.assertEqual((await ws.receive_json())["type"], "started")
            self.assertEqual((await ws.receive_json())["type"], "slot")
            await engine.stop()
            while (message := await ws.receive()).type == WSMsgType.TEXT:
                pass
            self.assertEqual(message.type, WSMsgType.CLOSE)
            self.assertEqual(message.data, WSCloseCode.GOING_AWAY)
            self.assertIsNone(device._owner)
            self.assertFalse(engine._scans)

    async def test_shutdown_during_final_solve_discards_the_result(self):
        engine = self.app[KEY_RUNTIME]
        device = engine.manager.ordered_devices()[0]
        entered, resume = threading.Event(), threading.Event()

        def delayed(*_args, count, **_kwargs):
            entered.set()
            resume.wait(5)
            return {"leds": [{"x": 1, "y": 2, "z": 3}] * count}

        with patch("govee_h6870.engine.live_calibration.solve_sfm_keyframes", delayed):
            async with self.client.ws_connect("/ws/mapper") as ws, asyncio.timeout(4):
                try:
                    await ws.send_json({"type": "start", "device_id": device.id})
                    self.assertEqual((await ws.receive_json())["type"], "started")
                    await ws.send_json({"type": "finish"})
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    await engine.stop()
                    while (message := await ws.receive()).type == WSMsgType.TEXT:
                        pass
                    self.assertEqual(message.type, WSMsgType.CLOSE)
                    self.assertEqual(message.data, WSCloseCode.GOING_AWAY)
                finally:
                    resume.set()
        self.assertFalse(device.map_file.exists())

    async def test_incompatible_layout_rejected_before_scan_or_fixed_angle_solve(self):
        dev = self.app[KEY_MANAGER].ordered_devices()[0]
        async with self.client.ws_connect("/ws/mapper") as ws:
            for caps in (DeviceCapabilities(250), DeviceCapabilities(250, 100), DeviceCapabilities(37, 243)):
                with (
                    self.subTest(caps=caps),
                    patch.object(dev._output, "capabilities", caps),
                    patch.object(dev, "mapper_show_colors") as write,
                    patch("govee_h6870.engine.device_manager.triangulate_captures") as solve,
                ):
                    await ws.send_json({"type": "start", "device_id": dev.id})
                    message = await ws.receive_json(timeout=2)
                    self.assertEqual(message["type"], "error")
                    self.assertIn("calibration", message["message"])
                    response = await self.client.post(f"/api/devices/{dev.id}/mapper/solve")
                    self.assertEqual(response.status, 400)
                    self.assertIn("calibration", (await response.json())["error"])
                    solve.assert_not_called()
                    write.assert_not_called()
                    self.assertIsNone(dev._owner)

    async def test_finish_with_preview_in_flight_saves_exactly_once(self):
        dev = self.app[KEY_MANAGER].ordered_devices()[0]
        entered, release = threading.Event(), threading.Event()

        def solve(_views, *, count, layouts, fast_preview):
            if fast_preview:
                entered.set()
                release.wait(8)
            return {"leds": [{"x": 1, "y": 2, "z": 3}] * count}

        with (
            patch("govee_h6870.engine.live_calibration.solve_sfm_keyframes", side_effect=solve) as solver,
            patch.object(dev, "mapper_save_result", wraps=dev.mapper_save_result) as save,
        ):
            async with self.client.ws_connect("/ws/mapper") as ws:
                await ws.send_json({"type": "start", "device_id": dev.id})
                self.assertEqual((await self._next_result(ws))["type"], "started")
                try:
                    await self._send_views(ws)
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    await ws.send_json({"type": "finish"})
                    self.assertEqual((await self._next_result(ws))["type"], "saved")
                finally:
                    release.set()
            self.assertEqual([c.kwargs["fast_preview"] for c in solver.call_args_list], [True, False])
            save.assert_called_once()
            self.assertTrue(dev.map_file.is_file())
            self.assertIsNone(dev._owner)

    async def test_new_scan_can_preview_while_previous_solver_is_still_running(self):
        first, second = self.app[KEY_MANAGER].ordered_devices()
        entered, release = threading.Event(), threading.Event()

        def solve(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                release.wait(8)
                return {"source": "old"}
            return {"source": "new"}

        with patch("govee_h6870.engine.live_calibration.solve_sfm_keyframes", side_effect=solve):
            async with self.client.ws_connect("/ws/mapper") as ws:
                try:
                    for dev in (first, second):
                        await ws.send_json({"type": "start", "device_id": dev.id})
                        self.assertEqual((await self._next_result(ws))["type"], "started")
                        await self._send_views(ws)
                        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    self.assertEqual(await self._next_result(ws), {"type": "preview_3d", "map": {"source": "new"}})
                finally:
                    release.set()
                await ws.send_json({"type": "cancel"})
                self.assertEqual((await self._next_result(ws))["type"], "cancelled")
        self.assertIsNone(first._owner)
        self.assertIsNone(second._owner)

    async def test_reorder_during_final_solve_rejects_stale_result(self):
        manager = self.app[KEY_MANAGER]
        ids = [dev.id for dev in manager.ordered_devices()]
        group = manager.register_display(name="Pair", member_ids=ids)
        group.mapper_save_result({"leds": [{"x": 1, "y": 2, "z": 3}] * group.led_count})
        original = group.map_file.read_bytes()
        entered, release = threading.Event(), threading.Event()

        def solve(_views, *, count, layouts, fast_preview):
            entered.set()
            release.wait(8)
            return {"leds": [{"x": 7, "y": 8, "z": 9}] * count}

        with patch("govee_h6870.engine.live_calibration.solve_sfm_keyframes", side_effect=solve):
            async with self.client.ws_connect("/ws/mapper") as ws:
                await ws.send_json({"type": "start", "group_id": group.id})
                self.assertEqual((await self._next_result(ws))["type"], "started")
                await ws.send_json({"type": "finish"})
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    await asyncio.to_thread(manager.update_display, group.display_id, {"member_ids": ids[::-1]})
                finally:
                    release.set()
                response = await self._next_result(ws)
                self.assertEqual(response["type"], "error")
                self.assertIn("member", response["message"].lower())
        self.assertEqual(group.map_file.read_bytes(), original)
        self.assertTrue(all(d._owner is None for d in manager.ordered_devices()))

    async def test_member_replacement_stops_beacons_and_releases_original_strands(self):
        manager = self.app[KEY_MANAGER]
        first, second = manager.ordered_devices()
        spare = manager._add_device("192.0.2.12")
        gid = manager.register_display(name="Pair", member_ids=[first.id, second.id]).display_id
        async with self.client.ws_connect("/ws/mapper") as ws:
            await ws.send_json({"type": "start", "display_id": gid})
            self.assertEqual((await self._next_result(ws))["type"], "started")
            self.assertEqual((await ws.receive_json(timeout=3))["type"], "slot")
            await asyncio.to_thread(manager.update_display, gid, {"member_ids": [first.id, spare.id]})
            error = await self._next_result(ws)
            self.assertEqual(error["type"], "error")
            self.assertIn("member", error["message"].lower())
            self.assertIsNone(first._owner)
            self.assertIsNone(second._owner)
            await self._send_views(ws)
            await ws.send_json({"type": "finish"})
            self.assertIn("No active scan", (await ws.receive_json(timeout=2))["message"])
        self.assertEqual(self.controllers[spare.ip].sent_frames, [])
        for dev in (first, second):
            self.assertIsNone(dev._owner)
            self.assertFalse(dev._hw_brightness_dimmed)
            self.assertEqual(self.controllers[dev.ip].brightness_calls[-1], dev.brightness)

    async def test_removal_during_scan_restores_surviving_members(self):
        manager = self.app[KEY_MANAGER]
        first, second = manager.ordered_devices()
        for remove_group in (True, False):
            gid = manager.register_display(name="Pair", member_ids=[first.id, second.id]).display_id
            async with self.client.ws_connect("/ws/mapper") as ws:
                await ws.send_json({"type": "start", "display_id": gid})
                self.assertEqual((await self._next_result(ws))["type"], "started")
                self.assertEqual((await ws.receive_json(timeout=3))["type"], "slot")
                if remove_group:
                    await asyncio.to_thread(manager.remove_display, gid)
                else:
                    await asyncio.to_thread(manager.remove_device, first.id)
                error = await self._next_result(ws)
                self.assertEqual(error["type"], "error")
                self.assertIn("removed" if remove_group else "member", error["message"].lower())
                self.assertIsNone(second._owner)
                self.assertFalse(second._hw_brightness_dimmed)

    async def test_handler_cancellation_drains_blocked_beacon(self):
        dev = self.app[KEY_MANAGER].ordered_devices()[0]
        original, prepare = dev.mapper_show_colors, web.WebSocketResponse.prepare
        entered, proceed = threading.Event(), threading.Event()
        handler = None

        async def capture(socket, request):
            nonlocal handler
            handler = asyncio.current_task()
            return await prepare(socket, request)

        def delayed(*args, **kwargs):
            original(*args, **kwargs)
            entered.set()
            if not proceed.wait(4):
                raise TimeoutError

        with patch.object(dev, "mapper_show_colors", delayed), patch.object(web.WebSocketResponse, "prepare", capture):
            ws = await self.client.ws_connect("/ws/mapper")
            try:
                await ws.send_json({"type": "start", "device_id": dev.id})
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                handler.cancel()
                await asyncio.sleep(0)
                self.assertIsNotNone(dev._owner)
                self.assertFalse(handler.done())
            finally:
                proceed.set()
                await asyncio.wait_for(asyncio.gather(handler, return_exceptions=True), 3)
                await ws.close()
            self.assertIsNone(dev._owner)
            self.assertFalse(dev._hw_brightness_dimmed)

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
            await ws.send_json({"type": "start", "display_id": "assembly:" + gid, "slot_ms": 120})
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
                    self.assertGreater(msg["map"]["stats"]["final_reproj_samples"], 0)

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
        self.assertEqual(gmap["stats"]["final_reproj_p95_pct"], smap["stats"]["final_reproj_p95_pct"])
        self.assertNotIn("keyframes", gmap)
        replay_response = await self.client.get(f"/api/displays/assembly:{gid}/live/map/replay")
        legacy = await self.client.get(f"/api/groups/{gid}/map/replay")
        self.assertEqual(await legacy.read(), await replay_response.read())
        self.assertEqual(replay_response.status, 200)
        self.assertEqual(replay_response.headers["Cache-Control"], "no-store")
        exported = await replay_response.json()
        self.assertEqual(len(exported["keyframes"]), len(keyframes))
        self.assertNotIn("member_ids", exported)
        self.assertEqual((await asyncio.to_thread(replay, exported))["leds"], smap["leds"])
        self.assertEqual(len(gmap["cameras"]), 5)

        mgr = self.app[KEY_MANAGER]
        for dev_id in ("h6870_0210", "h6870_0211"):
            dev = mgr.devices[dev_id]
            self.assertIsNone(dev._owner, f"Expected owner released on {dev_id}")
            self.assertIsNone(dev._arbiter.active_source(), f"Expected arbiter lease released on {dev_id}")
            self.assertNotEqual(dev.mode, "mapper", f"Expected mode restored on {dev_id}")
            self.assertFalse(dev._hw_brightness_dimmed, f"Expected hardware brightness restored on {dev_id}")
            self.assertEqual(self.controllers[dev.ip].brightness_calls[-1], dev.brightness)

    async def test_ws_mapper_cancel_releases_device_lease(self) -> None:
        dev = self.app[KEY_MANAGER].devices["h6870_0210"]
        dev.brightness = 90
        async with self.client.ws_connect("/ws/mapper") as ws:
            await ws.send_json({"type": "start", "device_id": "h6870_0210", "slot_ms": 120})
            started = await ws.receive_json(timeout=5.0)
            self.assertEqual(started["type"], "started", started)
            self.assertEqual(started["led_count"], 250)

            # Immediately cancel while arm=True (~210ms) may still be in-flight
            await ws.send_json({"type": "cancel"})
            deadline = asyncio.get_running_loop().time() + 4.0
            got_cancel = False
            while asyncio.get_running_loop().time() < deadline:
                msg = await ws.receive_json(timeout=2.0)
                if msg["type"] == "cancelled":
                    got_cancel = True
                    break
            self.assertTrue(got_cancel)

        # Wait briefly to confirm no late worker thread re-arms after cancel
        await asyncio.sleep(0.25)
        self.assertIsNone(dev._owner)
        self.assertIsNone(dev._arbiter.active_source())
        self.assertNotEqual(dev.mode, "mapper")
        self.assertFalse(dev._hw_brightness_dimmed)
        if self.controllers[dev.ip].brightness_calls:
            self.assertEqual(self.controllers[dev.ip].brightness_calls[-1], 90)

    async def test_ws_mapper_abrupt_disconnect_and_malformed_payloads(self) -> None:
        dev = self.app[KEY_MANAGER].devices["h6870_0210"]
        dev.brightness = 85

        ws = await self.client.ws_connect("/ws/mapper")
        await ws.send_json({"type": "start", "device_id": "h6870_0210", "slot_ms": 120})
        started = await ws.receive_json(timeout=5.0)
        self.assertEqual(started["type"], "started")
        slot_msg = await ws.receive_json(timeout=5.0)
        self.assertEqual(slot_msg["type"], "slot")

        # Send malformed / non-dict / NaN / out-of-bounds payloads; WS must stay healthy
        await ws.send_str("[]")
        await ws.send_str("null")
        await ws.send_str('{"type":"set_speed","slot_ms":"bad"}')
        await ws.send_str(
            '{"type":"keyframe","aspect":NaN,"points":[{"index":0,"u":0.1,"v":0.2}]}'
        )
        await ws.send_str(
            '{"type":"keyframe","aspect":1.33,"points":['
            '{"index":999999,"u":0.1,"v":0.2},'
            '{"index":0,"u":NaN,"v":0.2},'
            '{"index":1,"u":0.1,"v":0.2},'
            '{"index":2,"u":0.2,"v":0.2},'
            '{"index":3,"u":0.3,"v":0.2},'
            '{"index":4,"u":0.4,"v":0.2},'
            '{"index":5,"u":0.5,"v":0.2},'
            '{"index":6,"u":0.6,"v":0.2}'
            ']}'
        )
        ack = None
        for _ in range(10):
            msg = await ws.receive_json(timeout=3.0)
            if msg["type"] == "keyframe_ack":
                ack = msg
                break
        self.assertIsNotNone(ack)
        self.assertEqual(ack["points_in_keyframe"], 6)
        self.assertNotIn("999999", ack["led_views"])
        self.assertNotIn(999999, ack["led_views"])

        # Abrupt disconnect mid-beacon (no cancel message) must still release lease & restore brightness
        await ws.close()
        await asyncio.sleep(0.3)
        self.assertIsNone(dev._owner)
        self.assertIsNone(dev._arbiter.active_source())
        self.assertNotEqual(dev.mode, "mapper")
        self.assertFalse(dev._hw_brightness_dimmed)
        self.assertEqual(self.controllers[dev.ip].brightness_calls[-1], 85)

    async def test_brightness_restoration_off_preempted_override_and_closed_guards(self) -> None:
        mgr = self.app[KEY_MANAGER]
        dev = mgr.devices["h6870_0210"]
        frame = [(10, 20, 30)] * RAZER_COUNT

        # (a) Strand started OFF: hardware brightness must restore BEFORE set_power(False)
        dev.apply_command({"brightness": 95})
        dev.apply_command({"on": False})
        self.controllers[dev.ip].brightness_calls.clear()
        self.controllers[dev.ip].power_calls.clear()
        dev.mapper_show_colors(frame, arm=True, source="mapper_live:off_case")
        self.assertTrue(dev._hw_brightness_dimmed)
        self.assertEqual(self.controllers[dev.ip].brightness_calls[-1], 30)
        dev.release_realtime_source("mapper_live:off_case")
        self.assertFalse(dev._hw_brightness_dimmed)
        self.assertEqual(self.controllers[dev.ip].brightness_calls[-1], 95)
        self.assertFalse(dev.on)
        self.assertEqual(self.controllers[dev.ip].power_calls[-1], False)

        # (b) Preempted successor (Sendspin active while mapper finishes): brightness still restores
        dev.apply_command({"on": True, "brightness": 88, "rgb": [255, 100, 50]})
        dev.push_music_frame([(255, 0, 0)] * LED_COUNT, source="sendspin")
        self.controllers[dev.ip].brightness_calls.clear()
        dev.mapper_show_colors(frame, arm=True, source="mapper_live:succ_case")
        self.assertEqual(self.controllers[dev.ip].brightness_calls[-1], 30)
        dev.release_realtime_source("mapper_live:succ_case")
        self.assertFalse(dev._hw_brightness_dimmed)
        self.assertEqual(self.controllers[dev.ip].brightness_calls[-1], 88)
        dev.release_realtime_source("sendspin")

        # (c) Manual command mid-scan (rgb without brightness): brightness still restores
        dev.apply_command({"on": True, "brightness": 77, "rgb": [200, 200, 200]})
        self.controllers[dev.ip].brightness_calls.clear()
        dev.mapper_show_colors(frame, arm=True, source="mapper_live:manual_case")
        self.assertEqual(self.controllers[dev.ip].brightness_calls[-1], 30)
        dev.apply_command({"rgb": [0, 255, 0]})
        self.assertFalse(dev._hw_brightness_dimmed)
        self.assertEqual(self.controllers[dev.ip].brightness_calls[-1], 77)

        # (d) Closed device guards on mapper_show_colors & mapper_save_result
        dev2 = mgr.devices["h6870_0211"]
        mgr.remove_device("h6870_0211")
        with self.assertRaises(ValueError):
            dev2.mapper_show_colors(frame, arm=True, source="mapper_live:closed")
        with self.assertRaises(ValueError):
            dev2.mapper_save_result({"leds": []})


if __name__ == "__main__":
    unittest.main()
