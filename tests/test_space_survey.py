"""Metric space calibration using known fixtures, captured patterns and camera rays."""

import asyncio
from itertools import combinations
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from govee_h6870.effects.fixtures import solve_fixture_keyframes
from govee_h6870.effects.registration import Model, _register
from govee_h6870.engine import DisplayLayout, DriverRegistry, EngineRuntime, LayoutConflictError, RuntimeConfig
from govee_h6870.engine.survey import replay_survey, survey_file
from govee_h6870.outputs import VirtualDriver
from test_reconstruction import FIXTURES, camera_walk


class TestSymmetricDisplay(unittest.TestCase):
    def test_reflecting_a_square_does_not_invalidate_the_correct_fit(self):
        points = {0: (-1, -1, 0), 1: (1, -1, 0), 2: (1, 1, 1), 3: (-1, 1, 1)}
        for sign in (1, -1):
            fit = _register(Model(points, 1), {i: (x, sign*y, z) for i, (x, y, z) in points.items()})
            self.assertEqual(fit.mirror, sign < 0)
            self.assertEqual(max(fit.errors), 0)

    def test_single_light_display_observed_and_unobserved(self):
        single = Model({0: (0, 0, 0)}, 0)
        fit = _register(single, {0: (1.5, -2.0, 0.7)})
        self.assertEqual(fit.origin, (1.5, -2.0, 0.7))
        self.assertEqual((fit.yaw, fit.width_scale, fit.height_scale, fit.mirror), (0, 1, 1, False))
        with self.assertRaisesRegex(ValueError, "single-light"):
            _register(single, {})


class TestSpaceSurvey(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config = RuntimeConfig(data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
                               devices=[{"driver": "fixture", "device_id": key} for key in ("tree", "area")])
        registry = DriverRegistry()
        # The first display stores legacy tree depth. The second has a
        # different local scale and is mounted at a 90 degree angle.
        a = [(x, -y, z - .1) for x, y, z in FIXTURES[:5]]
        b = [(y / 2, -x / 2, z / 2) for x, y, z in FIXTURES[5:]]
        self.outputs = [VirtualDriver(5, display_layout=DisplayLayout("area", pts, list("abcde"))) for pts in (a, b)]
        drivers = iter(self.outputs)
        registry.register("fixture", lambda cfg: next(drivers))
        self.runtime = await self.enterAsyncContext(EngineRuntime(config, drivers=registry))
        self.ids = ["device:tree", "device:area"]
        self.values = dict(name="Test", display_ids=self.ids, placements={self.ids[0]: {"position": [23, 8, -2]}})
        row = await self.runtime.save_space(self.values, revision=(await self.runtime.space_catalog())["revision"])
        self.sid = row["space_id"]
        self.options = dict(revision=row["revision"], reference=self.ids[0], height_m=1)

    async def test_fit_metric_placement_preserves_both_displays_and_requires_save(self):
        before = await self.runtime.compile_displays(self.ids)
        async with self.runtime.space_scan(self.sid, **self.options) as scan:
            self.assertEqual(scan.info["razer_count"], 10)
            self.assertEqual((await anext(scan.events()))["type"], "slot")
            self.assertTrue(all(o.last_frame[0][1] for o in self.outputs))
            for row in camera_walk():
                scan.submit_keyframe(**row)
            draft = await scan.finish()
        replay = await self.runtime.space_scan_replay(self.sid)
        self.assertEqual(list(replay_survey(replay)["placements"].values()), list(draft["placements"].values()))
        self.assertEqual((await self.runtime.space_catalog())["revision"], self.options["revision"])
        self.assertTrue(draft["placements"][self.ids[0]]["mirror_depth"])
        self.assertAlmostEqual(draft["placements"][self.ids[1]]["rotation"][2], 90, delta=.1)
        for placement in draft["placements"].values():
            self.assertEqual(placement["scale"], [round(v, 5) for v in placement["scale"]])
        await self.runtime.save_space({**self.values, "placements": draft["placements"]},
                                      revision=draft["revision"], space_id=self.sid)
        fitted = await self.runtime.compile_space(self.sid)
        for i, j in combinations(range(len(FIXTURES)), 2):
            self.assertAlmostEqual(math.dist(fitted.points[i], fitted.points[j]),
                                   math.dist(FIXTURES[i], FIXTURES[j]), delta=.005)
        self.assertEqual(await self.runtime.compile_displays(self.ids), before)
        self.assertTrue(all(o.last_frame == ((0, 0, 0),) * 5 for o in self.outputs))

    async def test_invalid_scale_or_busy_output_prevents_any_beacons(self):
        for height in (True, None, -1, float("nan")):
            with self.assertRaises(ValueError):
                async with self.runtime.space_scan(self.sid, **{**self.options, "height_m": height}):
                    self.fail()
        await self.runtime.start_space(self.sid, revision=self.options["revision"])
        async with asyncio.timeout(3):
            while (await self.runtime.space_playback())["state"] != "playing":
                await asyncio.sleep(.01)
        with self.assertRaises(LayoutConflictError):
            async with self.runtime.space_scan(self.sid, **self.options):
                self.fail()

    async def test_bad_local_geometry_is_not_silently_moved(self):
        async with self.runtime.space_scan(self.sid, **self.options) as scan:
            for row in camera_walk():
                # Swapping the two displays' optical IDs invalidates both models.
                for sample in row["points"]:
                    sample["index"] = (sample["index"] + 5) % 10
                scan.submit_keyframe(**row)
            with self.assertRaises(ValueError):
                await scan.finish()
        self.assertEqual((await self.runtime.space_catalog())["revision"], self.options["revision"])
        self.assertIsNotNone(await self.runtime.space_scan_replay(self.sid))

    async def test_catalog_edit_during_capture_rejects_result(self):
        async with self.runtime.space_scan(self.sid, **self.options) as scan:
            await anext(scan.events())
            await self.runtime.save_space({**self.values, "name": "Changed"}, space_id=self.sid,
                                          revision=self.options["revision"])
            with self.assertRaises(LayoutConflictError):
                await scan.finish()
        self.assertTrue(all(o.last_frame == ((0, 0, 0),) * 5 for o in self.outputs))

    async def test_partial_start_failure_restores_other_display(self):
        with patch.object(self.outputs[1], "write_frame", side_effect=OSError("offline")):
            async with asyncio.timeout(3), self.runtime.space_scan(self.sid, **self.options) as scan:
                self.assertEqual((await anext(scan.events()))["type"], "error")
        self.assertTrue(all(o.last_frame == ((0, 0, 0),) * 5 for o in self.outputs))

    async def test_wide_arc_360_walk_succeeds_for_space_survey_only(self):
        frames = camera_walk(angles=range(0, 360, 30))
        with self.assertRaisesRegex(ValueError, "one side"):
            solve_fixture_keyframes(frames, 10)
        async with self.runtime.space_scan(self.sid, **self.options) as scan:
            for row in frames:
                scan.submit_keyframe(**row)
            draft = await scan.finish()
        await self.runtime.save_space({**self.values, "placements": draft["placements"]},
                                      revision=draft["revision"], space_id=self.sid)
        fitted = await self.runtime.compile_space(self.sid)
        for i, j in combinations(range(len(FIXTURES)), 2):
            self.assertAlmostEqual(math.dist(fitted.points[i], fitted.points[j]),
                                   math.dist(FIXTURES[i], FIXTURES[j]), delta=.005)

    async def test_single_point_display_observed_and_unobserved_in_space_survey(self):
        lamp_pos = (0.4, -0.4, 0.9)
        lamp = VirtualDriver(1, display_layout=DisplayLayout("point", [(0, 0, 0)], ["lamp"]))
        self.runtime.manager._drivers.register("lamp", lambda _cfg: lamp)
        await self.runtime.add_device({"driver": "lamp", "device_id": "lamp"})
        ids = [*self.ids, "device:lamp"]
        row = await self.runtime.save_space(
            {"name": "WithLamp", "display_ids": ids},
            revision=(await self.runtime.space_catalog())["revision"],
        )
        opts = dict(revision=row["revision"], reference=self.ids[0], height_m=1)
        all_points = [*FIXTURES, lamp_pos]
        async with self.runtime.space_scan(row["space_id"], **opts) as scan:
            for frame in camera_walk(points=all_points):
                scan.submit_keyframe(**frame)
            draft = await scan.finish()
        self.assertEqual(draft["placements"]["device:lamp"]["scale"], [1.0, 1.0, 1.0])
        self.assertEqual(draft["placements"]["device:lamp"]["rotation"], [0, 0, 0])
        await self.runtime.save_space(
            {"name": "WithLamp", "display_ids": ids, "placements": draft["placements"]},
            revision=draft["revision"], space_id=row["space_id"],
        )
        fitted = await self.runtime.compile_space(row["space_id"])
        for i, j in combinations(range(len(all_points)), 2):
            self.assertAlmostEqual(math.dist(fitted.points[i], fitted.points[j]),
                                   math.dist(all_points[i], all_points[j]), delta=.008)

        # Unobserved single-light display gives an accurate error message.
        opts = dict(revision=(await self.runtime.space_catalog())["revision"], reference=self.ids[0], height_m=1)
        async with self.runtime.space_scan(row["space_id"], **opts) as scan:
            for frame in camera_walk(points=FIXTURES):
                scan.submit_keyframe(**frame)
            with self.assertRaisesRegex(ValueError, "single-light"):
                await scan.finish()

    async def test_cancel_or_edit_during_solve_preserves_prior_saved_survey(self):
        async with self.runtime.space_scan(self.sid, **self.options) as scan:
            for row in camera_walk():
                scan.submit_keyframe(**row)
            await scan.finish()
        path = survey_file(self.runtime, self.sid)
        prior_bytes = path.read_bytes()

        for cancel in (True, False):
            entered, resume = threading.Event(), threading.Event()
            opts = dict(self.options, revision=(await self.runtime.space_catalog())["revision"])

            def slow_solve(*args, **kwargs):
                if kwargs.get("fast_preview"):
                    raise ValueError("skip preview")
                entered.set()
                resume.wait(5)
                return {"placements": {}, "quality": {}, "stats": {}, "captures_used": 2}

            with patch("govee_h6870.engine.survey.register_displays", slow_solve):
                async with self.runtime.space_scan(self.sid, **opts) as scan:
                    for row in camera_walk()[:3]:
                        scan.submit_keyframe(**row)
                    finish = asyncio.create_task(scan.finish())
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                        if cancel:
                            await asyncio.wait_for(scan.cancel(), 1)
                        else:
                            await self.runtime.save_space(
                                {**self.values, "name": "Edited"}, space_id=self.sid, revision=opts["revision"],
                            )
                    finally:
                        resume.set()
                    with self.assertRaises(asyncio.CancelledError if cancel else LayoutConflictError):
                        await finish
            self.assertEqual(path.read_bytes(), prior_bytes)

    async def test_scan_deadline_and_corrupt_survey_and_space_delete_cleanup(self):
        # 2-minute scan deadline enforcement
        async with asyncio.timeout(3), self.runtime.space_scan(self.sid, **self.options) as scan:
            scan._deadline = scan._loop.time() - 1
            error = await anext(scan.events())
            self.assertEqual(error["type"], "error")
            self.assertIn("timed out", error["message"])
        self.assertTrue(all(o.last_frame == ((0, 0, 0),) * 5 for o in self.outputs))

        # Corrupt / non-dict JSON in read_survey raises ValueError
        path = survey_file(self.runtime, self.sid)
        for bad in ("{", "[]", "null", '{"format":"other"}'):
            path.write_text(bad, encoding="utf-8")
            with self.assertRaises(ValueError):
                await self.runtime.space_scan_replay(self.sid)

        # Valid survey file is unlinked when the saved space is deleted
        async with self.runtime.space_scan(self.sid, **self.options) as scan:
            for row in camera_walk():
                scan.submit_keyframe(**row)
            await scan.finish()
        self.assertTrue(path.is_file())
        await self.runtime.delete_space(self.sid, revision=self.options["revision"])
        self.assertFalse(path.exists())
