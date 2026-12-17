"""Run the same render contracts against the bundled and standalone packages."""

from importlib.util import find_spec
import json
import unittest

if find_spec("wavefront") is None:
    from wavefront_rendering import PALETTES, VirtualOutput, generate_cone_spiral
    from wavefront_rendering.audio import MUSIC_VISUALIZERS, AudioState, MusicEffectEngine, SpatialMusicRenderer
    from wavefront_rendering.composer import GENERATOR_SCHEMA, ComposedEffectRenderer, EffectPreset
    from wavefront_rendering.composer import STARTER_TEMPLATES, SyntheticAudioGenerator
    from wavefront_rendering.geometry import SpaceTransform, deinterleave, interleave, pixel_spans
    from wavefront_rendering.spatial import STREAM_EFFECTS, export_xlights_xml, traveling_wave
else:
    from wavefront.rendering import PALETTES, VirtualOutput, generate_cone_spiral
    from wavefront.rendering.audio import MUSIC_VISUALIZERS, AudioState, MusicEffectEngine, SpatialMusicRenderer
    from wavefront.rendering.composer import GENERATOR_SCHEMA, ComposedEffectRenderer, EffectPreset
    from wavefront.rendering.composer import STARTER_TEMPLATES, SyntheticAudioGenerator
    from wavefront.rendering.geometry import SpaceTransform, deinterleave, interleave, pixel_spans
    from wavefront.rendering.spatial import STREAM_EFFECTS, export_xlights_xml, traveling_wave


TREE_EFFECTS = ("3D: Collider", "3D: Starfall", "3D: Kaleidoscope")


class TestRendering(unittest.TestCase):
    def test_pulse_arrivals_use_euclidean_meters_and_the_original_album_color(self):
        anchor = (1, 2, 3)
        points = [anchor, (1, 2, 4), (1, 5, 7), (0, 2, 3)]
        renderer = SpatialMusicRenderer(points, "Bass Pulse", origin=anchor, speed_mps=2)
        red, blue = (220, 0, 0), (0, 0, 220)
        beat = AudioState(bass=0.9, album_colors=[red])
        quiet = AudioState(album_colors=[blue])
        self.assertEqual(renderer.render(beat, 10)[0], red)
        self.assertNotIn(red, renderer.render(beat, 10.49))
        self.assertEqual(renderer.render(quiet, 10.5)[1::2], [red, red])
        self.assertEqual(renderer.render(quiet, 12.5)[2], red)
        renderer.render(beat, 13)
        renderer.reset()
        self.assertNotIn(red, renderer.render(quiet, 13.5))

    def test_spectrum_spans_a_flat_installation_and_uses_the_same_bins_for_coincident_lights(self):
        points = [(-3, 1, 1), (4, 1, 1), (-3, 1, 1)]
        renderer = SpatialMusicRenderer(points, "3D Spectrum")
        sample = AudioState(album_colors=[(255, 255, 255)])
        sample.spectrum[0] = 1
        a, b, c = renderer.render(sample, 1)
        self.assertGreater(sum(a), sum(b))
        self.assertEqual(a, c)
        for speed in (0, -1, True, float("inf"), float("nan"), 101):
            with self.assertRaises(ValueError):
                SpatialMusicRenderer(points, "Bass Pulse", speed_mps=speed)

    def assert_rgb_frame(self, output, frame):
        output.write_frame(frame)
        for pixel in output.last_frame:
            self.assertIsInstance(pixel, tuple)
            self.assertEqual(len(pixel), 3)
            for channel in pixel:
                self.assertIs(type(channel), int)
                self.assertTrue(0 <= channel <= 255, pixel)

    def test_space_transform_uses_bottom_center_and_keeps_point_order(self):
        points = [(1, 1, 0.2), (3, 1, 1.2)]
        transform = SpaceTransform((5, -1, 0.25), (0, 0, 90), (2, 1, 3))
        a, b = transform.place(points)
        self.assertEqual(a, (5, -3, 0.25))
        self.assertEqual(b, (5, 1, 3.25))
        self.assertEqual(points[0], (1, 1, 0.2))
        self.assertEqual(transform.place(points[:1]), (transform.position,))
        rotated = SpaceTransform((0, 0, 0), (90, 90, 0)).place([(0, 0, 0), (0, 0, 1)])[1]
        for v, expected in zip(rotated, (0, -1, 0)):
            self.assertAlmostEqual(v, expected)

    def test_metric_wave_time_depends_on_distance_and_speed(self):
        wave = traveling_wave([(0, 0, 0), (1, -3, 1), (0, 2, 4)], speed_mps=2)
        self.assertEqual(wave(0)[0], wave(0.5)[1])
        self.assertEqual(wave(0)[0], wave(0)[2])
        self.assertNotEqual(wave(0)[0], wave(0)[1])
        for speed in (True, 0, -1, float("inf")):
            with self.assertRaises(ValueError):
                traveling_wave([(0, 0, 0)], speed)

    def test_complete_spatial_music_set_and_palette_override(self):
        self.assertEqual(set(SpatialMusicRenderer.EFFECTS), set(MUSIC_VISUALIZERS) | {"Bass Pulse"})
        sample = AudioState(playing=True, bass=1, album_colors=[(255, 0, 0)])
        for name in SpatialMusicRenderer.EFFECTS:
            renderer = SpatialMusicRenderer([(0, 0, -50), (2, 4, 100)], name, palette=[(0, 255, 0)])
            frame = renderer.render(sample, 1)
            self.assertEqual(len(frame), 2)
            if name == "Bass Pulse":
                self.assertEqual(frame[0], (0, 255, 0))

    def test_speech_takes_precedence_over_a_custom_music_preset(self):
        points = generate_cone_spiral(37)
        audio = AudioState(playing=True, mids=0.8, loudness=0.7)
        preset = EffectPreset.from_dict(STARTER_TEMPLATES[0])
        args = ("Beat Scroll", audio, points, [], 1.0)
        expected = MusicEffectEngine().render(*args, speech_mode=True)
        self.assertNotEqual(MusicEffectEngine().render(*args, custom_preset=preset), expected)
        self.assertEqual(MusicEffectEngine().render(*args, speech_mode=True, custom_preset=preset), expected)

    def test_all_effects_follow_the_supplied_geometry(self):
        music = MusicEffectEngine()
        audio = AudioState(playing=True, bass=0.8, highs=0.7, loudness=0.6, peak_flash=1.0)
        layers = {}
        for name, schema in GENERATOR_SCHEMA.items():
            for axis in schema["axes"] or [""]:
                preset = EffectPreset.from_dict({
                    "name": name, "layers": [{"generator": name, "axis": axis}],
                })
                self.assertEqual(preset.layers[0].axis, axis)
                layers[name, axis] = ComposedEffectRenderer(preset)
        # Reuse stateful renderers across both growing and shrinking layouts.
        for t, count in enumerate((1, 37, 301, 2), start=1):
            points = generate_cone_spiral(count)
            output = VirtualOutput(count)
            for name, build in STREAM_EFFECTS.items():
                with self.subTest(count=count, stream=name):
                    render = build(points, lambda: 50, lambda: [])
                    self.assert_rgb_frame(output, render(t))
            for name in MUSIC_VISUALIZERS:
                with self.subTest(count=count, music=name):
                    self.assert_rgb_frame(output, music.render(name, audio, points, [], t))
            with self.subTest(count=count, speech=True):
                self.assert_rgb_frame(output, music.render("Center Burst", audio, points, [], t, speech_mode=True))
            for name, renderer in layers.items():
                with self.subTest(count=count, layer=name):
                    self.assert_rgb_frame(output, renderer.render(points, t, audio=audio))

    def test_portable_presets_with_synthetic_audio(self):
        output = VirtualOutput(37)
        points = generate_cone_spiral(output.pixel_count)
        music = MusicEffectEngine()
        audio = SyntheticAudioGenerator().sample("beat_120", 0.5)
        self.assertTrue(STARTER_TEMPLATES)
        for template in STARTER_TEMPLATES:
            with self.subTest(name=template["name"]):
                preset = EffectPreset.from_dict(template)
                loaded = EffectPreset.from_dict(json.loads(json.dumps(preset.to_dict())))
                self.assertEqual(loaded.to_dict(), preset.to_dict())
                frame = music.render(loaded.name, audio, points, [], 0.5, custom_preset=loaded)
                self.assert_rgb_frame(output, frame)

    def test_invalid_preset_containers_keep_the_schema_defaults(self):
        layer = {"generator": "gradient"}
        expected = EffectPreset.from_dict({"name": "Test", "layers": [layer]})
        preset = EffectPreset.from_dict({
            "name": "Test", "custom_colors": "invalid",
            "layers": [{**layer, "params": None, "modulators": {}}],
        })
        self.assertEqual(preset, expected)
        with self.assertRaisesRegex(ValueError, "at least one layer"):
            EffectPreset.from_dict({"name": "Test", "layers": None})

    def test_invalid_names_and_overflowing_modulator_ranges_are_rejected(self):
        for name in (None, 42, "  "):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Preset name"):
                EffectPreset.from_dict({"name": name, "layers": [{}]})
        for lo, hi in ((-1e308, 1e308), (1e308, -1e308)):
            layer = {"modulators": [{"target": "color_shift", "min": lo, "max": hi}]}
            with self.subTest(low=lo), self.assertRaisesRegex(ValueError, "range must be finite"):
                EffectPreset.from_dict({"name": "Test", "layers": [layer]})

    def test_storm_renders_through_a_lightning_strike(self):
        output = VirtualOutput(37)
        render = STREAM_EFFECTS["3D: Storm"](generate_cone_spiral(output.pixel_count), lambda: 50, lambda: [])
        # At 50% speed the first bolt appears after four 0.1 second steps.
        for step in range(12):
            self.assert_rgb_frame(output, render(step * 0.1))

    def test_tree_effects_animate_at_50_fps_and_skip_to_the_same_instant(self):
        points = generate_cone_spiral(250)
        for name in TREE_EFFECTS:
            with self.subTest(effect=name):
                build = STREAM_EFFECTS[name]
                live = build(points, lambda: 50, lambda: [])
                sparse = build(points, lambda: 50, lambda: [])
                first = previous = live(0)
                for tick in range(1, 201):
                    frame = live(tick / 50)
                    self.assertNotEqual(previous, frame)
                    if tick % 10 == 0:
                        self.assertEqual(frame, sparse(tick / 50))
                    previous = frame
                # The four-second preview loops at default speed.
                self.assertEqual(first, frame)

    def test_tree_effects_keep_phase_during_live_speed_and_palette_edits(self):
        points = generate_cone_spiral(37)
        for name in TREE_EFFECTS:
            with self.subTest(effect=name):
                speed, colors = 50, []
                build = STREAM_EFFECTS[name]
                live = build(points, lambda: speed, lambda: colors)
                before = live(1.25)
                speed = 90
                self.assertEqual(before, live(1.25))
                self.assertNotEqual(live(1.4), build(points, lambda: 50, lambda: [])(1.4))
                colors = [(0, 0, 0)]
                self.assertEqual(live(1.4), [(0, 0, 0)] * len(points))
                colors = [(255, 0, 0)]
                self.assertTrue(any(r > g for r, g, b in live(1.4)))

    def test_export_custom_xlights_model(self):
        from xml.etree.ElementTree import fromstring

        points = generate_cone_spiral(37)
        model = fromstring(export_xlights_xml(points, name="Left & Right"))
        self.assertEqual(model.get("name"), "Left & Right")
        cells = model.attrib["CustomModel"].replace("|", ",").replace(";", ",").split(",")
        self.assertEqual(sorted(int(c) for c in cells if c), list(range(1, 38)))

    def test_xlights_name_replaces_characters_forbidden_by_xml_10(self):
        from xml.etree.ElementTree import fromstring

        invalid = "\x00\x08\x0b\x0c\x0e\x1f\ud800\ufffe\uffff"
        xml = export_xlights_xml([(0, 0, 0)], name=f'Left & "{invalid}" 🌲')
        self.assertEqual(fromstring(xml).get("name"), 'Left & "' + "\ufffd" * len(invalid) + '" 🌲')

    def test_builtin_palettes_are_read_only_and_custom_colors_are_independent(self):
        colors = PALETTES["Aurora"]
        with self.assertRaises(TypeError):
            PALETTES["New"] = colors
        with self.assertRaises(TypeError):
            colors[0] = (1, 2, 3)
        preset = EffectPreset.from_dict({
            "name": "Aurora", "palette": "Aurora", "layers": [{"generator": "gradient"}],
        })
        custom = preset.resolve_palette([], [])
        custom[0] = (1, 2, 3)
        self.assertEqual(preset.resolve_palette([], []), list(colors))
        self.assertNotEqual(colors[0], custom[0])

    def test_empty_layout_produces_empty_frames(self):
        for name, build in STREAM_EFFECTS.items():
            with self.subTest(stream=name):
                render = build([], lambda: 50, lambda: [])
                self.assertEqual(render(1.0), [])
        music = MusicEffectEngine()
        for name in MUSIC_VISUALIZERS:
            with self.subTest(music=name):
                self.assertEqual(music.render(name, AudioState(), [], [], 1.0), [])
        preset = EffectPreset.from_dict({"name": "Empty", "layers": [{"generator": "gradient"}]})
        self.assertEqual(ComposedEffectRenderer(preset).render([], 1.0), [])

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

    def test_pixel_counts_must_be_positive_integers(self):
        for factory in (generate_cone_spiral, VirtualOutput):
            for count in (0, -1, True, False, 1.0, 2.5, float("nan"), float("inf"), -float("inf"), "2", None):
                with self.subTest(factory=factory, count=count), self.assertRaises(ValueError):
                    factory(count)

    def test_virtual_output_snapshots_only_complete_frames(self):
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

    def test_spatial_effects_reflect_in_place_point_updates(self):
        initial = [(0.0, 0.0, 0.1), (0.6, -0.4, 0.9)]
        moved = [(0.52, 0.0, 0.46), (-0.45, 0.35, 0.55)]
        for name in ("3D: Metaballs", "3D: Torus", "3D: Orbit", "3D: Gyroid", *TREE_EFFECTS):
            with self.subTest(effect=name):
                live = list(initial)
                render_live = STREAM_EFFECTS[name](live, lambda: 50, lambda: [])
                render_moved = STREAM_EFFECTS[name](list(moved), lambda: 50, lambda: [])
                render_stale = STREAM_EFFECTS[name](list(initial), lambda: 50, lambda: [])
                render_live(0.5)
                render_moved(0.5)
                render_stale(0.5)
                live[:] = moved
                frame_live = render_live(0.6)
                self.assertEqual(frame_live, render_moved(0.6))
                self.assertNotEqual(frame_live, render_stale(0.6))

        face_pts = [(0.0, -0.5, 0.64), (0.0, 0.5, 0.64)]
        face_moved = [(0.0, -0.5, 0.64), (0.55, 0.5, 0.64)]
        render_face = STREAM_EFFECTS["3D: Tree Face"](face_pts, lambda: 50, lambda: [])
        render_face_moved = STREAM_EFFECTS["3D: Tree Face"](list(face_moved), lambda: 50, lambda: [])
        render_face_stale = STREAM_EFFECTS["3D: Tree Face"](list(face_pts), lambda: 50, lambda: [])
        render_face(0.0)
        render_face_moved(0.0)
        render_face_stale(0.0)
        face_pts[1] = face_moved[1]
        frame_face = render_face(0.1)
        self.assertEqual(frame_face, render_face_moved(0.1))
        self.assertNotEqual(frame_face, render_face_stale(0.1))
