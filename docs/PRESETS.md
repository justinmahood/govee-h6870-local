# Custom Presets & Visualizer Designer

Custom 3D animations and audio visualizers are stored as portable JSON presets in `<data_dir>/custom_effects.json`, managed by `govee_h6870/engine/presets.py` (`PresetStore`), and rendered by `govee_h6870/effects/composer.py` (`ComposedEffectRenderer`, stdlib only).

You can build presets visually in the **Designer** tab of the Web UI (`http://localhost:8099` or the Home Assistant sidebar) or author and import JSON directly. Saved presets appear automatically in the **Control** tab and in Home Assistant (`light.*` effects for `stream`/`both` presets and `select.*_music_visualizer` for `music`/`both` presets).

---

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
| `palette` | `string` | Any built-in palette: `Default`, `Christmas Classic`, `Candy Cane`, `Warm Starlight`, `Winter Ice`, `Aurora`, `Cyberpunk`, `Cozy Fireplace`. |
| `custom_colors` | `string[]` | Up to 6 hex strings (e.g. `["#ff2244", "#22dd66"]`). Non-empty `custom_colors` overrides `palette`. |
| `layers` | `LayerSpec[]` | 1 to 6 layers evaluated bottom-to-top. |

### Palette Resolution Order

When rendering a preset, `EffectPreset.resolve_palette()` picks the effective palette in this order:
1. Preset `custom_colors` (if non-empty)
2. Preset `palette` (if not `"Default"`)
3. Active device palette from Control / Home Assistant
4. Live Sendspin `album_colors` (if music is playing)
5. Fallback to `Christmas Classic`

Each layer can further override its color source via `color_source`:
- `palette`: samples the resolved preset palette
- `solid`: uses the layer's `solid_color` hex value
- `album_art`: prefers live Sendspin album-art colors when available (falls back to the resolved palette)

`color_offset` (`0.0` to `1.0`) shifts where the layer samples along the palette loop.

---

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
| `index` | Physical LED wire order (`0` to `249`) |
| `sphere` | 3D Euclidean distance from a random burst origin (`ripples` only) |
| `base` / `center` | Injection point along the wire (`scroll` only) |

---

## Generators Reference

All 10 generators and their exact parameter bounds from `GENERATOR_SCHEMA`:

### `solid` — Solid Wash
Uniform wash across all 250 LEDs. Useful as a low-brightness ambient backdrop under sparkles or ripples.
- **Axes:** none
- **Params:**

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `intensity` | `float` | `0.0..1.0` (`0.05`) | `0.35` | Wash brightness. |

### `gradient` — 3D Gradient
Blends the palette smoothly along the selected axis and drifts over time.
- **Axes:** `z`, `angle`, `radius`, `spiral` *(default)*, `index`
- **Params:**

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `scale` | `float` | `0.2..5.0` (`0.1`) | `1.0` | Palette repeats across the tree. |
| `speed` | `float` | `-2.0..2.0` (`0.05`) | `0.25` | Drift speed and direction. |
| `twists` | `float` | `0.0..6.0` (`0.25`) | `2.0` | Diagonal wraps when `axis` is `spiral`. |

### `wave` — Traveling Wave
Moving bands of light (barber-pole spirals, rising rings, or hard stripes).
- **Axes:** `z`, `angle`, `radius`, `spiral` *(default)*, `index`
- **Params:**

| Key | Type | Range / Options (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `shape` | `select` | `sine`, `triangle`, `pulse` | `sine` | Waveform profile (`pulse` uses a 28% duty cycle). |
| `frequency` | `float` | `0.5..8.0` (`0.25`) | `2.5` | Wave bands visible across the tree. |
| `speed` | `float` | `-3.0..3.0` (`0.1`) | `0.7` | Travel speed and direction. |
| `twists` | `float` | `0.0..6.0` (`0.25`) | `2.0` | Spiral wraps when `axis` is `spiral`. |
| `sharpness` | `float` | `0.5..5.0` (`0.25`) | `1.5` | Crest contrast exponent. |
| `floor` | `float` | `0.0..0.5` (`0.05`) | `0.08` | Minimum brightness in wave troughs. |

### `vu_bar` — VU Level Meter
Fills LEDs up to `level` with an optional falling warm-white peak-hold dot. Bind `level` to a `bass` or `loudness` modulator for audio reactivity.
- **Axes:** `z` *(default)*, `radius`, `index`
- **Params:**

| Key | Type | Range / Options (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `level` | `float` | `0.0..1.0` (`0.05`) | `0.55` | Fill height (`0.0` empty to `1.0` full). |
| `peak_hold` | `float` | `0.0..0.98` (`0.02`) | `0.92` | Peak dot decay factor (`0.0` disables peak dot). |
| `mirror` | `select` | `off`, `on` | `off` | `on` expands symmetrically outward from center (`0.5`). |

### `spectrum` — 16-Band Spectrum
Maps the 16 live audio FFT frequency bins (sub-bass to treble) directly along the chosen axis.
- **Axes:** `z` *(default)*, `angle`, `index`
- **Params:**

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `gamma` | `float` | `0.5..2.5` (`0.1`) | `1.15` | Contrast exponent applied to bin magnitude. |
| `gain` | `float` | `0.5..2.5` (`0.1`) | `1.15` | Brightness multiplier. |
| `floor` | `float` | `0.0..0.3` (`0.02`) | `0.05` | Minimum dim backdrop when bins are quiet. |

### `ripples` — Ripples / Bursts
Launches up to 7 concurrent expanding horizontal rings (`axis: "z"`) or 3D spherical fireworks (`axis: "sphere"`) on audio events or a periodic timer.
- **Axes:** `z` *(default)*, `sphere`
- **Params:**

| Key | Type | Range / Options (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `trigger` | `select` | `periodic`, `bass`, `peak`, `downbeat` | `downbeat` | Spawn trigger source. |
| `rate` | `float` | `0.2..3.0` (`0.1`) | `0.9` | Spawns per second when `trigger` is `periodic`. |
| `threshold` | `float` | `0.2..0.9` (`0.05`) | `0.50` | Minimum audio energy for `bass`, `peak`, or `downbeat`. |
| `speed` | `float` | `0.2..2.5` (`0.1`) | `1.0` | Expansion speed across the tree. |
| `width` | `float` | `0.04..0.25` (`0.01`) | `0.10` | Shell/ring thickness. |
| `cooldown` | `float` | `0.12..1.5` (`0.04`) | `0.24` | Minimum seconds between audio-triggered spawns. |

### `radar` — 3D Rotating Radar
Sweeps 1 to 4 vertical light beams around the tree with an exponential afterglow trail.
- **Axes:** none
- **Params:**

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `speed` | `float` | `-4.0..4.0` (`0.1`) | `1.6` | Angular velocity in rad/s. |
| `width` | `float` | `0.15..2.0` (`0.05`) | `0.55` | Angular width of the leading beam. |
| `tail` | `float` | `0.4..4.0` (`0.1`) | `1.5` | Trail decay rate behind the beam. |
| `arms` | `int` | `1..4` (`1`) | `1` | Number of evenly spaced beams. |

### `sparkles` — Starlight Sparkles
Random twinkling dots that flash and decay. Pair with `blend: "add"` and modulate `density` with `highs`.
- **Axes:** none
- **Params:**

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `density` | `float` | `0.0..1.0` (`0.05`) | `0.35` | Spawn rate per frame. |
| `decay` | `float` | `0.60..0.97` (`0.01`) | `0.85` | Frame-to-frame fade persistence. |
| `warmth` | `float` | `0.0..1.0` (`0.05`) | `0.65` | Blend toward warm white (`0.0` = pure palette, `1.0` = warm white). |

### `scroll` — Strand Scroll
Injects color pulses at the start (`base`) or midpoint (`center`) of the wire and scrolls them down the strand with a fading trail.
- **Axes:** `base` *(default)*, `center`
- **Params:**

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `speed` | `float` | `0.5..4.0` (`0.1`) | `1.8` | LEDs shifted per frame. |
| `decay` | `float` | `0.88..0.99` (`0.005`) | `0.97` | Trail brightness persistence per shift. |
| `intensity` | `float` | `0.0..1.0` (`0.05`) | `0.75` | Brightness of newly injected pixels. |

### `plane` — 3D Tumbling Plane
A glowing flat sheet slicing and tumbling through the 3D tree volume. Works well with `screen` or `add` as a highlight, or `multiply` as a moving spotlight mask.
- **Axes:** none
- **Params:**

| Key | Type | Range (Step) | Default | Description |
| --- | --- | --- | --- | --- |
| `speed` | `float` | `0.1..3.0` (`0.1`) | `0.8` | Rotation rate around the tree. |
| `thickness` | `float` | `0.05..0.35` (`0.01`) | `0.14` | Illuminated slice thickness. |
| `tilt` | `float` | `0.0..1.5` (`0.05`) | `0.6` | Vertical tumble rate (`0.0` = vertical spin only). |

---

## Blend Modes

Layers composite bottom-to-top using standard per-channel math scaled by effective `opacity`:

| Mode | Effect | Typical Use |
| --- | --- | --- |
| `replace` | Linear alpha crossfade over lower layers | Base backdrop layer (`layer 0`) |
| `add` | Adds light (clamped at 255) | Sparkles, ripples, radar highlights |
| `screen` | Soft brightening that avoids harsh clipping | Overlapping gradients or tumbling planes |
| `max` | Keeps the brighter channel value per pixel | Combining two distinct patterns without washing out |
| `multiply` | Darkens lower layers where the upper layer is dark | Using `plane` or `wave` as a moving spotlight mask |

---

## Modulators

Each layer accepts up to 6 modulators that dynamically map a live audio feature or LFO onto a layer parameter each frame:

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

---

## Built-in Starter Templates

Six starter templates are bundled in `STARTER_TEMPLATES` (`govee_h6870/effects/composer.py`) and preloaded in the Designer's template selector:

| Template Name | Category | Palette | Layer Stack |
| --- | --- | --- | --- |
| **Cozy Holiday Beats** | `music` | `Christmas Classic` | Spiral `wave` (loudness -> opacity) + `z` `ripples` (downbeat) + `sparkles` (highs -> density) |
| **3D Bass Shockwave** | `music` | `Cyberpunk` | Dim `solid` wash (loudness -> intensity) + `sphere` `ripples` (bass trigger) |
| **Candy Cane Vortex** | `both` | `Candy Cane` | Spiral `wave` (bass -> speed) + warm white `sparkles` |
| **Northern Lights Sweep** | `stream` | `Aurora` | Vertical `gradient` + `screen` `plane` + `add` `sparkles` |
| **Spectrum & Radar** | `music` | `Cyberpunk` | Vertical `spectrum` + 2-arm `add` `radar` (bass -> speed) |
| **Bass VU & Starlight** | `music` | `Warm Starlight` | `vu_bar` (bass -> level, `sqrt`) + warm white `sparkles` (highs -> density, `pow2`) |

---

## Audio Test Bench & Designer API

### REST Endpoints

- `GET /api/presets` — returns `{"presets": [...], "templates": [...], "schema": {...}}`
- `POST /api/presets` — validates a preset payload, checks reserved/duplicate names, writes `<data_dir>/custom_effects.json` atomically, and broadcasts `presets_update`
- `DELETE /api/presets/{id}` — deletes a saved preset and resets any strand currently using it

### Live Preview WebSocket (`WS /ws/designer`)

The Designer connects to `/ws/designer` and receives live backend-rendered frames at **25 FPS**:

- **Server -> Client (binary):** 750-byte raw RGB frame (`250 LEDs * 3 bytes`) every tick.
- **Server -> Client (JSON, every 3rd frame):**
  ```json
  {
    "type": "meter",
    "loudness": 0.482,
    "bass": 0.615,
    "mids": 0.341,
    "highs": 0.290,
    "peak": 0.900,
    "downbeat": 0.0,
    "live_source": "synth"
  }
  ```
  (`live_source` is `"synth"`, `"sendspin"`, `"wled"`, or `"idle"`.)
- **Client -> Server (JSON):**
  - `{"type": "config", "preset": {...}, "device_id": "...", "audio_mode": "beat_120", "bpm": 120, "manual": {"bass": 0.5, "mids": 0.4, "highs": 0.35, "loudness": 0.45}, "send_to_tree": false, "paused": false, "speed": 50}`
  - `{"type": "tap_beat"}` / `{"type": "tap_downbeat"}` — injects an instant peak or downbeat pulse into the synthetic audio generator.
- **Audio test bench modes (`audio_mode`):** `beat_120`, `bass_drop`, `treble_sparkle`, `calm`, `manual`, and `live` (reads active Sendspin or WLED AudioSync audio).
- **Live tree output (`send_to_tree: true`):** acquires a priority `30` `FrameArbiter` lease (`designer`, `allow_when_off=True`) on the selected strand and automatically restores the strand's previous power/scene/stream/color state when toggled off or when the WebSocket closes.

---

## Authoring Tips

- **Start with a dim base layer** (`solid` at `0.12-0.20` intensity or a slow `gradient`), then stack higher-contrast motion (`ripples`, `radar`, `plane`) with `blend: "add"` or `"screen"`.
- **Keep `sparkles` subtle on quiet passages** by adding a `highs` -> `density` modulator with `curve: "pow2"` and `min: 0.0`.
- **Use `multiply` for 3D masking:** put a colorful `gradient` on layer 0 and a `plane` or `wave` with `blend: "multiply"` on layer 1 to carve moving lit windows through the tree.
- **Design for both music and standalone playback** (`category: "both"`) by keeping base motion active at `min > 0` and using modulators to boost speed or brightness when beats hit.
