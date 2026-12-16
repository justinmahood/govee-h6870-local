# Designer and preset reference

[Documentation](README.md) / Designer

Use **Create → Open Effect Designer** to build an effect from layers and preview it with synthetic or live audio. The engine stores presets in `<data_dir>/custom_effects.json`. For a shortcut to an existing effect with your favorite palette and speed, [save a look in the browser](USER_GUIDE.md#save-a-look).

Try [a small preset you can import](EXTENDING.md#build-an-effect-in-designer). For a pattern that needs its own calculation at each point, [write a 2D or 3D effect in Python](EXTENDING.md#write-a-2d-or-3d-effect).

[Walkthrough](#try-a-starter-template) · [JSON format](#preset-schema) · [Generators](#generators-reference) · [Blending](#blend-modes) · [Modulation](#modulators) · [Templates](#built-in-starter-templates) · [API](#designer-api)

![The Designer showing the Northern Lights Sweep preset on a virtual tree with three layers and a live 3D preview](images/designer.png)

## Try a starter template

1. Select a device or whole-device assembly in **Control**, then open **Create → Open Effect Designer**. Check the target in the top bar. Keep **Send Live to Tree** off to preview changes without driving the lights.
2. Choose **Northern Lights Sweep**. Toggle its sparkle layer off and on, then adjust its opacity to see how it changes the layers below. Try the front, side and top views on the **Live 3D Stage**.
3. To try music without a speaker, choose **Cozy Holiday Beats** and switch the **Audio Test Bench** between **Beat Loop** and **Heavy Bass Drop**. Use **Manual Sliders** to isolate one audio input.
4. Give the preset a unique name and choose its category. **Save Preset** stores it. **Save & Apply** also starts a stream for a stream or dual-purpose preset. For a music-only preset it selects the visualizer, which needs [live audio](USER_GUIDE.md#choose-a-live-input).
5. To share a preset, use **Export** to copy the JSON. On the other engine, choose **Import**, paste it, review the preview and save it.

A running animation keeps the preset it started with. **Save Preset** updates the next start. Use **Save & Apply** to play your edits now.

To audition edits on the lights before saving, power on the target and enable **Send Live to Tree**. Turn that option off again to release the output. To make a copy of a saved effect, export it and import it as a new draft before renaming it. Changing the name of an existing preset and saving it updates that preset in place.

| Designer category | JSON value | Where to use it |
| --- | --- | --- |
| 3D Stream | `stream` | **Control → Saved**, direct streams and the Home Assistant effect picker |
| Music Visualizer | `music` | The device or assembly visualizer in Advanced controls and Home Assistant |
| Both (Stream + Music) | `both` | Both of the above |

[Music Assistant destinations](USER_GUIDE.md#sync-a-display-or-space-to-music) have a separate choice of spatial visualizers. Saving a music preset leaves those destinations unchanged.

## Preset Schema

```json
{
  "id": "cozy_holiday_beats",
  "name": "Cozy Holiday Beats",
  "category": "music",
  "palette": "Christmas Classic",
  "custom_colors": [],
  "layers": [
    {
      "generator": "wave",
      "axis": "spiral",
      "blend": "replace",
      "opacity": 0.75,
      "enabled": true,
      "color_source": "palette",
      "solid_color": "#ffaa44",
      "color_offset": 0.0,
      "params": {
        "shape": "sine",
        "frequency": 2.0,
        "speed": 0.45,
        "twists": 2.0,
        "sharpness": 1.2,
        "floor": 0.18
      },
      "modulators": [
        {
          "source": "loudness",
          "target": "opacity",
          "min": 0.25,
          "max": 0.95,
          "curve": "linear",
          "lfo_hz": 0.4
        }
      ]
    }
  ]
}
```

### Top-Level Fields

| Field | Type | Constraints / Notes |
| --- | --- | --- |
| `id` | `string` | Auto-slugified lowercase `[a-z0-9_]` up to 48 chars (derived from `name` if omitted). |
| `name` | `string` | Required, up to 64 chars. Cannot collide with built-in stream effects, built-in music visualizers, `"off"`, `"none"`, or another saved preset's display name. |
| `category` | `string` | `"stream"` (standalone 3D stream), `"music"` (audio visualizer), or `"both"` (default). |
| `palette` | `string` | A built-in palette name. `Default` uses the fallback order below. |
| `custom_colors` | array | Up to six colors as hex strings or RGB triplets. Takes precedence over `palette`. |
| `layers` | `LayerSpec[]` | 1 to 6 layers evaluated bottom-to-top. |

### Palette Resolution Order

The renderer uses the first available palette in this order.
1. Preset `custom_colors` (if non-empty)
2. Preset `palette` (if not `"Default"`)
3. Fallback palette from the active playback style or device settings
4. Live Sendspin `album_colors` (if music is playing)
5. Fallback to `Christmas Classic`

A layer can choose its own color source.
- `palette` samples the resolved preset palette
- `solid` uses the layer's `solid_color` hex value
- `album_art` prefers live Sendspin album-art colors when available (falls back to the resolved palette)

`color_offset` (`0.0` to `1.0`) shifts where the layer samples along the palette loop.

## Layer Fields

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `generator` | `string` | `"wave"` | One of the 10 built-in generators below. |
| `axis` | `string` | per generator | Coordinate mapping axis (ignored by generators with no axes). |
| `blend` | `string` | `"replace"` | Pixel composite mode (`replace`, `add`, `screen`, `max`, `multiply`). |
| `opacity` | `float` | `1.0` | Layer opacity (`0.0` to `1.0`). |
| `enabled` | `bool` | `true` | Toggle a layer on/off without removing it. |
| `color_source` | `string` | `"palette"` | `palette`, `solid`, or `album_art`. |
| `solid_color` | `string` | `"#ffaa44"` | Hex RGB used when `color_source` is `"solid"`. |
| `color_offset` | `float` | `0.0` | Palette phase offset (`0.0` to `1.0`). |
| `params` | `object` | per generator | Generator-specific parameters (clamped to schema bounds on load). |
| `modulators` | `ModulatorSpec[]` | `[]` | Up to 6 audio or LFO parameter bindings per layer. |

### Spatial Axes

| Axis | Meaning |
| --- | --- |
| `z` | Vertical height on the tree (`0.0` base to `1.0` tip) |
| `angle` | Horizontal azimuth around the tree (`0.0` to `1.0`) |
| `radius` | Horizontal distance from the tree centerline (`0.0` to `1.0`) |
| `spiral` | Diagonal helix combining azimuth (`twists`) and height `z` |
| `index` | Position in render order, normalized from 0 to 1 using the actual sample count |
| `sphere` | 3D Euclidean distance from a random burst origin (`ripples` only) |
| `base` / `center` | Injection point along the wire (`scroll` only) |

## Generators Reference

The parameter ranges below come from the [generator schema](../packages/rendering/src/rendering/composer.py), also returned by `GET /api/presets`. The step controls the Designer slider increment.

### `solid`

Fills all LEDs with one color.

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `intensity` | `float` | `0.0..1.0` (`0.05`) | `0.35` | Wash brightness. |

### `gradient`

Blends the palette smoothly along the selected axis and drifts over time.

Uses the selected axis (`z`, `angle`, `radius`, `spiral` *(default)*, `index`).

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `scale` | `float` | `0.2..5.0` (`0.1`) | `1.0` | Palette repeats across the tree. |
| `speed` | `float` | `-2.0..2.0` (`0.05`) | `0.25` | Drift speed and direction. |
| `twists` | `float` | `0.0..6.0` (`0.25`) | `2.0` | Diagonal wraps when `axis` is `spiral`. |

### `wave`

Moves bands of light along the selected axis.

Uses the selected axis (`z`, `angle`, `radius`, `spiral` *(default)*, `index`).

| Key | Type | Range / Options (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `shape` | `select` | `sine`, `triangle`, `pulse` | `sine` | Waveform profile (`pulse` uses a 28% duty cycle). |
| `frequency` | `float` | `0.5..8.0` (`0.25`) | `2.5` | Wave bands visible across the tree. |
| `speed` | `float` | `-3.0..3.0` (`0.1`) | `0.7` | Travel speed and direction. |
| `twists` | `float` | `0.0..6.0` (`0.25`) | `2.0` | Spiral wraps when `axis` is `spiral`. |
| `sharpness` | `float` | `0.5..5.0` (`0.25`) | `1.5` | Crest contrast exponent. |
| `floor` | `float` | `0.0..0.5` (`0.05`) | `0.08` | Minimum brightness in wave troughs. |

### `vu_bar`

Fills LEDs up to `level` with an optional falling warm-white peak-hold dot. Bind `level` to a `bass` or `loudness` modulator for audio reactivity.

Uses the selected axis (`z` *(default)*, `radius`, `index`).

| Key | Type | Range / Options (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `level` | `float` | `0.0..1.0` (`0.05`) | `0.55` | Fill height (`0.0` empty to `1.0` full). |
| `peak_hold` | `float` | `0.0..0.98` (`0.02`) | `0.92` | Peak dot decay factor (`0.0` disables peak dot). |
| `mirror` | `select` | `off`, `on` | `off` | `on` expands symmetrically outward from center (`0.5`). |

### `spectrum`

Maps the 16 live audio FFT frequency bins (sub-bass to treble) directly along the chosen axis.

Uses the selected axis (`z` *(default)*, `angle`, `index`).

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `gamma` | `float` | `0.5..2.5` (`0.1`) | `1.15` | Contrast exponent applied to bin magnitude. |
| `gain` | `float` | `0.5..2.5` (`0.1`) | `1.15` | Brightness multiplier. |
| `floor` | `float` | `0.0..0.3` (`0.02`) | `0.05` | Minimum dim backdrop when bins are quiet. |

### `ripples`

Starts up to seven expanding rings or spheres on a timer or in response to audio.

Uses the selected axis (`z` *(default)*, `sphere`).

| Key | Type | Range / Options (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `trigger` | `select` | `periodic`, `bass`, `peak`, `downbeat` | `downbeat` | Spawn trigger source. |
| `rate` | `float` | `0.2..3.0` (`0.1`) | `0.9` | Spawns per second when `trigger` is `periodic`. |
| `threshold` | `float` | `0.2..0.9` (`0.05`) | `0.50` | Minimum audio energy for `bass`, `peak`, or `downbeat`. |
| `speed` | `float` | `0.2..2.5` (`0.1`) | `1.0` | Expansion speed across the tree. |
| `width` | `float` | `0.04..0.25` (`0.01`) | `0.10` | Shell/ring thickness. |
| `cooldown` | `float` | `0.12..1.5` (`0.04`) | `0.24` | Minimum seconds between audio-triggered spawns. |

### `radar`

Sweeps 1 to 4 vertical light beams around the tree with an exponential afterglow trail.

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `speed` | `float` | `-4.0..4.0` (`0.1`) | `1.6` | Angular velocity in rad/s. |
| `width` | `float` | `0.15..2.0` (`0.05`) | `0.55` | Angular width of the leading beam. |
| `tail` | `float` | `0.4..4.0` (`0.1`) | `1.5` | Trail decay rate behind the beam. |
| `arms` | `int` | `1..4` (`1`) | `1` | Number of evenly spaced beams. |

### `sparkles`

Random twinkling dots that flash and decay. Pair with `blend: "add"` and modulate `density` with `highs`.

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `density` | `float` | `0.0..1.0` (`0.05`) | `0.35` | Spawn rate per frame. |
| `decay` | `float` | `0.60..0.97` (`0.01`) | `0.85` | Frame-to-frame fade persistence. |
| `warmth` | `float` | `0.0..1.0` (`0.05`) | `0.65` | Blend toward warm white (`0.0` = pure palette, `1.0` = warm white). |

### `scroll`

Injects color pulses at the start (`base`) or midpoint (`center`) of the wire and scrolls them down the strand with a fading trail.

Uses the selected axis (`base` *(default)*, `center`).

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `speed` | `float` | `0.5..4.0` (`0.1`) | `1.8` | LEDs shifted per frame. |
| `decay` | `float` | `0.88..0.99` (`0.005`) | `0.97` | Trail brightness persistence per shift. |
| `intensity` | `float` | `0.0..1.0` (`0.05`) | `0.75` | Brightness of newly injected pixels. |

### `plane`

Lights LEDs near a rotating plane.

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `speed` | `float` | `0.1..3.0` (`0.1`) | `0.8` | Rotation rate around the tree. |
| `thickness` | `float` | `0.05..0.35` (`0.01`) | `0.14` | Illuminated slice thickness. |
| `tilt` | `float` | `0.0..1.5` (`0.05`) | `0.6` | Vertical tumble rate (`0.0` = vertical spin only). |

## Blend Modes

The renderer blends layers from bottom to top, using each layer’s opacity.

| Mode | Effect | Typical Use |
| --- | --- | --- |
| `replace` | Linear alpha crossfade over lower layers | Base backdrop layer (`layer 0`) |
| `add` | Adds light (clamped at 255) | Sparkles, ripples, radar highlights |
| `screen` | Soft brightening that avoids harsh clipping | Overlapping gradients or tumbling planes |
| `max` | Keeps the brighter channel value per pixel | Combining two distinct patterns without washing out |
| `multiply` | Darkens lower layers where the upper layer is dark | Using `plane` or `wave` as a moving spotlight mask |

## Modulators

Each layer accepts up to six modulators. A modulator maps an audio feature or oscillator to a parameter each frame.

```text
effective_value = min + (max - min) * curve(source_value)
```

| Field | Valid Values |
| --- | --- |
| `source` | `loudness`, `bass`, `mids`, `highs`, `peak`, `downbeat`, `lfo_sine`, `lfo_triangle` |
| `target` | `opacity`, `speed`, `intensity`, `width`, `density`, `level`, `frequency`, `color_shift` |
| `curve` | `linear` (`x`), `sqrt` (boosts quieter signals), `pow2` (emphasizes strong hits) |
| `min`, `max` | Numeric output bounds (can be inverted, e.g. `min: 1.0, max: 0.2`) |
| `lfo_hz` | Oscillator rate in Hz (`0.05..5.0`, default `0.4`) when `source` is `lfo_sine` or `lfo_triangle` |

## Built-in Starter Templates

Choose a template in Designer to see how its layers and modulators are configured.

| Template Name | Category | Palette | Layer Stack |
| --- | --- | --- | --- |
| **Cozy Holiday Beats** | `music` | `Christmas Classic` | Spiral `wave` (loudness -> opacity) + `z` `ripples` (downbeat) + `sparkles` (highs -> density) |
| **3D Bass Shockwave** | `music` | `Cyberpunk` | Dim `solid` wash (loudness -> intensity) + `sphere` `ripples` (bass trigger) |
| **Candy Cane Vortex** | `both` | `Candy Cane` | Spiral `wave` (bass -> speed) + warm white `sparkles` |
| **Northern Lights Sweep** | `stream` | `Aurora` | Vertical `gradient` + `screen` `plane` + `add` `sparkles` |
| **Spectrum & Radar** | `music` | `Cyberpunk` | Vertical `spectrum` + 2-arm `add` `radar` (bass -> speed) |
| **Bass VU & Starlight** | `music` | `Warm Starlight` | `vu_bar` (bass -> level, `sqrt`) + warm white `sparkles` (highs -> density, `pow2`) |

## Designer API

### REST Endpoints

- `GET /api/presets` returns saved presets, templates, and the schema.
- `POST /api/presets` accepts a preset object and broadcasts `presets_update` on success.
- `DELETE /api/presets/{id}` deletes the preset and clears matching active stream and music selections.

### Live Preview WebSocket (`WS /ws/designer`)

The Designer connects to `/ws/designer` and receives packed RGB frames at a target of 25 FPS. Each frame has three bytes per pixel in physical member order, or 750 bytes for one H6870. Every third frame is followed by a JSON meter update. Python applications can use the [same preview session](PYTHON.md#preview-a-preset-in-python) directly.

```json
{
  "type": "meter",
  "loudness": 0.482,
  "bass": 0.615,
  "mids": 0.341,
  "highs": 0.29,
  "peak": 0.9,
  "downbeat": 0.0,
  "live_source": "synth"
}
```

The value of `live_source` is `synth`, `sendspin`, `wled`, or `idle`. Send a `config` message to update the preview. Omitted fields keep their current values. This example targets the [virtual tree](STANDALONE.md#try-a-virtual-tree).

```json
{
  "type": "config",
  "display_id": "device:tree",
  "audio_mode": "beat_120",
  "bpm": 120,
  "send_to_tree": false,
  "paused": false,
  "speed": 50
}
```

Include a `preset` object to replace the preview's preset. Audio modes are `beat_120`, `bass_drop`, `treble_sparkle`, `calm`, `manual`, and `live`. In manual mode, a `manual` object supplies the `bass`, `mids`, `highs`, and `loudness` levels. Live mode reads Sendspin or WLED AudioSync. The messages `{"type": "tap_beat"}` and `{"type": "tap_downbeat"}` inject an audio peak or downbeat for testing.

On connection the first available strand supplies the layout. Select any live display with its full `display_id`. A missing display disconnects live output. You can also use `device_id` for a whole hardware device. An unknown target field disconnects live output. Invalid settings return an `error` message and leave the previous configuration intact.

With `send_to_tree: true`, Designer sends frames to the selected display and takes priority over automatic sync sources. Switching targets, pausing, disabling output or closing the socket releases the previous output. If a selected target is off, missing or removed, the server sends `tree_output` with `enabled: false`. The preview continues. Select an available target and enable output again to send frames. See [source arbitration](ARCHITECTURE.md#live-input-priority) for how live inputs interact.
