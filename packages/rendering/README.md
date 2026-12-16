# Spatial rendering

Render RGB frames for any ordered collection of 3D points. The package runs on Python 3.11 or later using only the standard library. It includes spatial effects, audio visualizers, layered presets, geometry helpers and xLights export. It opens no sockets and requires no controller.

Install from this directory with `python -m pip install .`. In the bundled `govee-h6870` application, replace `govee_h6870_rendering` in the examples with `govee_h6870.rendering`.

## Preview a spatial effect

```python
from govee_h6870_rendering import PALETTES, VirtualOutput, generate_cone_spiral
from govee_h6870_rendering.spatial import STREAM_EFFECTS

preview = VirtualOutput(37)
points = generate_cone_spiral(preview.pixel_count)
render = STREAM_EFFECTS["3D: Double Helix"](points, lambda: 50, lambda: PALETTES["Aurora"])
for elapsed in (0.0, 0.05, 0.10):
    preview.write_frame(render(elapsed))

assert preview.last_frame is not None
print(preview.last_frame[:3])
```

The callbacks supply speed as a percentage and a sequence of RGB tuples. An empty list selects the effect's default colors. The built-in `PALETTES` mapping and its color tuples are read-only. For an editable palette, use `list(PALETTES["Aurora"])`. Build once per layout and pass elapsed seconds on each call. Rebuild when the layout changes.

Each `(x, y, z)` point produces one `(red, green, blue)` tuple in the same order, with integer channels from 0 to 255. Most 3D effects expect a horizontal range of −1 to 1 and a height of 0 to 1. Use your own point list or combine layouts with `compose_unified_points`.

To [write a new effect](https://github.com/justinmahood/wavefront/blob/main/docs/EXTENDING.md#write-a-2d-or-3d-effect), run `python examples/custom_effects.py` from the checkout root. The example compares a 2D diagonal sweep and a 3D spherical ripple on the same four points.

## Render a preset with synthetic audio

```python
from govee_h6870_rendering import generate_cone_spiral
from govee_h6870_rendering.composer import (
    ComposedEffectRenderer, EffectPreset, SyntheticAudioGenerator,
)

preset = EffectPreset.from_dict({
    "name": "Preview",
    "palette": "Aurora",
    "layers": [{"generator": "spectrum", "axis": "index"}],
})
points = generate_cone_spiral(64)
renderer = ComposedEffectRenderer(preset)
audio = SyntheticAudioGenerator().sample("beat_120", 0.5)
frame = renderer.render(points, 0.5, audio=audio)
assert len(frame) == 64
```

Load Designer JSON with `EffectPreset.from_dict` and save it with `preset.to_dict()`. For live input, supply an `AudioState` with normalized features and 16 spectrum bins. The `audio` module provides `MusicEffectEngine` and the built-in `MUSIC_VISUALIZERS`. Audio capture and playback timing belong to the caller.

## Use live audio features and export a layout

```python
from govee_h6870_rendering import generate_cone_spiral
from govee_h6870_rendering.audio import MusicEffectEngine
from govee_h6870_rendering.audio_features import AudioState
from govee_h6870_rendering.spatial import export_xlights_xml

points = generate_cone_spiral(64)
sample = AudioState(playing=True, bass=0.8, loudness=0.5)
music = MusicEffectEngine()
frame = music.render("Beat Scroll", sample, points, [], 0.5)
model_xml = export_xlights_xml(points, name="Preview")
```

Reuse the music renderer across samples to preserve animation state. Save the XML string as an `.xmodel` file to import the layout into xLights.

## Connect an output

Implement `FrameOutput` with a positive integer `pixel_count` and a synchronous `write_frame(frame)` method. Call `check_frame_size(self, frame)` before sending. Copy the sequence if you keep it after returning. `VirtualOutput` retains just the latest frame.

To use a physical strand, send the logical colors to its own adapter. The separate `govee-h6870-control` package provides `map_250_to_243` for the H6870. For a different device, use its corresponding layout and mapping.
