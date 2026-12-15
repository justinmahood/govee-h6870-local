"""Geometry checks that require neither a device nor a particular display shape."""

import copy
import itertools
import math
import unittest

from govee_h6870.effects.fixtures import solve_fixture_keyframes
from govee_h6870.effects.reconstruction import image_observations, reconstruct


FIXTURES = [(-1, .7, .3), (.3, .1, .1), (-.5, -.55, .5), (.2, -.6, 1.1),
            (.56, .5, .8), (.8, -.3, .2), (-.94, 0, 1.65), (.79, -.3, 1.6),
            (.08, .85, 1.2), (-.44, .07, .74)]


def camera_walk(points=FIXTURES, angles=range(-60, 61, 15), aspect=4 / 3):
    # A level phone travels around a non-symmetric collection of lamps.
    frames = []
    for i, angle in enumerate(angles):
        a = math.radians(angle)
        c, s = math.cos(a), math.sin(a)
        view = []
        for j, (x, y, z) in enumerate(points):
            scale = 1.6 / (4 - s * x - c * y)
            view.append(dict(index=j, u=scale * (c * x - s * y) / aspect,
                             v=.5 + scale * (z - .85) / 2, conf=1.0))
        frames.append(dict(burst=i, aspect=aspect, points=view))
    return frames


class TestFixtureSurvey(unittest.TestCase):
    def test_normalization_preserves_shape_without_inventing_missing_positions(self):
        frames = camera_walk()
        for frame in frames[2:]:
            frame["points"][-1]["conf"] = .7
        result = solve_fixture_keyframes(frames, 11)
        self.assertEqual(result["stats"], {"measured": 9, "unresolved": 2})
        channels = result["channels"]
        self.assertEqual([row["point"] for row in channels[-2:]], [None, None])
        self.assertEqual([row["views"] for row in channels[-2:]], [2, 0])
        # A single shared scale retains the aspect ratio. X is camera right,
        # Y comes toward the viewer and Z goes up.
        for row, (x, y, z) in zip(channels[:9], FIXTURES):
            self.assertIsNone(row["reason"])
            self.assertLess(math.dist(row["point"], ((x+.1)/1.55, (y-.125)/1.55, (z-.1)/1.55)), .03)

    def test_walk_without_enough_baseline_or_3d_structure_is_refused(self):
        for frames in (camera_walk()[:2], camera_walk(angles=[0]*6), camera_walk(angles=range(-3, 4)),
                       camera_walk([(x, 0, z) for x, y, z in FIXTURES])):
            with self.subTest(views=len(frames)), self.assertRaises(ValueError):
                solve_fixture_keyframes(frames, 10)


class TestReconstruction(unittest.TestCase):
    def test_preserves_distances_up_to_scale_and_leaves_missing_output_unfilled(self):
        views = [image_observations(row, 11) for row in camera_walk()]
        original = copy.deepcopy(views)
        fit = reconstruct(views, 11)
        self.assertEqual(views, original)
        self.assertEqual(set(fit.points), set(range(10)))
        self.assertEqual(len(fit.good_views), len(views))
        ratios = [math.dist(fit.points[i], fit.points[j]) / math.dist(FIXTURES[i], FIXTURES[j])
                  for i, j in itertools.combinations(range(10), 2)]
        self.assertLess(max(ratios) / min(ratios), 1.12)
        self.assertLess(max(fit.errors.values()), .01)

    def test_portrait_and_landscape_use_the_same_centered_rays(self):
        views = [image_observations(camera_walk(aspect=a)[0], 10) for a in (9/16, 16/9)]
        for i in range(10):
            self.assertLess(math.dist(views[0][i], views[1][i]), 1e-9)
