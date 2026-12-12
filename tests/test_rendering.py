"""Offline rendering contracts across layouts and output implementations."""

import unittest
from unittest.mock import Mock

from govee_h6870.devices import DeviceCapabilities
from govee_h6870.effects import (
    GENERATOR_SCHEMA,
    MUSIC_VISUALIZERS,
    STREAM_EFFECTS,
    AudioState,
    ComposedEffectRenderer,
    EffectPreset,
    MusicEffectEngine,
)
from govee_h6870.outputs import H6870Output
from govee_h6870.protocol import GoveeLanClient
from govee_h6870.rendering import FrameOutput, VirtualOutput, generate_cone_spiral
from govee_h6870.rendering.geometry import deinterleave, interleave, pixel_spans


class TestDeviceCapabilities(unittest.TestCase):
    def test_invalid_counts_ranges_and_flags(self):
        for fields in ({"pixel_count": 0}, {"pixel_count": True}, {"calibration_pixel_count": -1},
                       {"calibration_pixel_count": True}, {"kelvin_range": (True, 5000)},
                       {"kelvin_range": (2000.0, 3000)}, {"kelvin_range": (2000, 3000, 4000)},
                       {"kelvin_range": (3000, 2000)}, {"kelvin_range": (0, 4000)}, {"kelvin_range": [1, 2]},
                       {"onboard_scenes": 1}, {"status_readback": "false"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                DeviceCapabilities(**{"pixel_count": 37, **fields})

    def test_inclusive_endpoint_and_optional_controls_require_all_members(self):
        warm = DeviceCapabilities(250, 243, (2000, 3000), onboard_scenes=True, status_readback=True)
        cool = DeviceCapabilities(250, kelvin_range=(3000, 5000))
        self.assertEqual(DeviceCapabilities.combined([warm, cool]),
                         DeviceCapabilities(500, kelvin_range=(3000, 3000)))

    def test_no_common_white_range_and_no_members(self):
        warm = DeviceCapabilities(37, kelvin_range=(2000, 3000))
        cool = DeviceCapabilities(37, kelvin_range=(3200, 5000))
        self.assertIsNone(DeviceCapabilities.combined([]))
        self.assertEqual(DeviceCapabilities.combined([warm, cool]), DeviceCapabilities(74))


class TestRendering(unittest.TestCase):
    def test_all_effects_follow_the_supplied_geometry(self):
        music = MusicEffectEngine()
        audio = AudioState(playing=True, bass=0.8, highs=0.7, loudness=0.6, peak_flash=1.0)
        layers = {
            name: ComposedEffectRenderer(EffectPreset.from_dict({
                "name": name, "layers": [{"generator": name}],
            }))
            for name in GENERATOR_SCHEMA
        }
        # Reuse stateful renderers across both growing and shrinking layouts.
        for t, count in enumerate((1, 37, 301, 2), start=1):
            points = generate_cone_spiral(count)
            output = VirtualOutput(count)
            for name, build in STREAM_EFFECTS.items():
                with self.subTest(count=count, stream=name):
                    render = build(points, lambda: 50, lambda: [])
                    output.write_frame(render(t))
            for name in MUSIC_VISUALIZERS:
                with self.subTest(count=count, music=name):
                    output.write_frame(music.render(name, audio, points, [], t))
            for name, renderer in layers.items():
                with self.subTest(count=count, layer=name):
                    output.write_frame(renderer.render(points, t, audio=audio))

    def test_unequal_strands_interleave_until_each_runs_out(self):
        counts = (2, 4, 1)
        source = list("abCDEFz")
        self.assertEqual(pixel_spans(counts), (slice(0, 2), slice(2, 6), slice(6, 7)))
        logical = interleave(source, counts)
        self.assertEqual(logical, list("aCzbDEF"))
        self.assertEqual(deinterleave(logical, counts), source)
        for bad in ((2, 5, 1), (0, 7), (-1, 8)):
            with self.assertRaises(ValueError):
                interleave(source, bad)

    def test_interleaving_validates_before_cache_lookup(self):
        for reorder in (interleave, deinterleave):
            self.assertEqual(reorder([], ()), [])
            self.assertEqual(reorder([1, 2, 3], (3,)), [1, 2, 3])
            self.assertEqual(reorder([1, 2, 3], [1, 2]), [1, 2, 3])
            for counts in (True, False, 1.0, (True, 2), (1.0, 2.0), (1, "2"), (0, 3), (-1, 4), (2, 2), ()):
                with self.subTest(counts=counts), self.assertRaises(ValueError):
                    reorder([1, 2, 3], counts)

    def test_interleaving_tracks_point_and_color_order(self):
        physical = list(range(12))
        logical = interleave(physical, 3)
        self.assertEqual(logical, [0, 4, 8, 1, 5, 9, 2, 6, 10, 3, 7, 11])
        self.assertEqual(deinterleave(logical, 3), physical)
        for reorder in (interleave, deinterleave):
            for strands in (0, 5):
                with self.assertRaises(ValueError):
                    reorder(physical, strands)

    def test_virtual_output_snapshots_only_complete_frames(self):
        with self.assertRaises(ValueError):
            generate_cone_spiral(0)
        with self.assertRaises(ValueError):
            VirtualOutput(0)
        output = VirtualOutput(2)
        self.assertIsNone(output.last_frame)
        frame = [(12, 34, 56), (78, 90, 0)]
        output.write_frame(frame)
        frame.reverse()
        with self.assertRaises(ValueError):
            output.write_frame(frame[:1])
        self.assertEqual(output.last_frame, ((12, 34, 56), (78, 90, 0)))
        output.write_frame(frame)
        self.assertEqual(output.last_frame, tuple(frame))

    def test_h6870_output_reverses_before_pairing(self):
        client = Mock(spec=GoveeLanClient)
        frame = [(i, 0, 0) for i in range(250)]
        output: FrameOutput = H6870Output(client, reverse=True)
        self.assertEqual(output.pixel_count, 250)
        with self.assertRaises(ValueError):
            output.write_frame(frame[:243])
        self.assertEqual(client.mock_calls, [])
        output.write_frame(frame)
        client.razer_colors.assert_called_once()
        sent = client.razer_colors.call_args.args[0]
        self.assertEqual(len(sent), 243)
        self.assertEqual([r for r, _, _ in sent[:5]], [248, 246, 244, 242, 241])
        self.assertEqual([r for r, _, _ in sent[-4:]], [6, 4, 2, 0])
        self.assertEqual(frame[0], (0, 0, 0))
        client.razer_arm.assert_not_called()
        client.close.assert_not_called()
