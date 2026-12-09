# Custom Presets & Visualizer Designer

Custom 3D streams and audio visualizers are stored as JSON presets in `<data_dir>/custom_effects.json` and rendered by `govee_h6870/effects/composer.py` (stdlib only).

Presets can be built interactively in the **Visualizer Designer** tab of the Web UI (`http://localhost:8099` or the Home Assistant sidebar) or imported/exported as JSON. Saved presets appear automatically in the Control tab and Home Assistant (`light.*` effects and `select.*_music_visualizer`).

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
      "opacity": 0.8,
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
          "curve": "linear"
        }
      ]
    }
  ]
}
```

### Fields

- `category`: `"stream"` (standalone 3D animation), `"music"` (audio visualizer), or `"both"`.
- `palette`: any built-in palette name (`Default`, `Christmas Classic`, `Candy Cane`, `Warm Starlight`, `Winter Ice`, `Aurora`, `Cyberpunk`, `Cozy Fireplace`). If `custom_colors` (up to 6 hex strings) is non-empty, it overrides `palette`.
- `layers`: 1 to 6 layers evaluated bottom-to-top.

### Generators

| Generator | Axes | Parameters |
|---|---|---|
| `solid` | — | `intensity` |
| `gradient` | `z`, `angle`, `radius`, `spiral`, `index` | `scale`, `speed`, `twists` |
| `wave` | `z`, `angle`, `radius`, `spiral`, `index` | `shape` (`sine`, `triangle`, `pulse`), `frequency`, `speed`, `twists`, `sharpness`, `floor` |
| `vu_bar` | `z`, `radius`, `index` | `level`, `peak_hold`, `mirror` (`off`, `on`) |
| `spectrum` | `z`, `angle`, `index` | `gamma`, `gain`, `floor` |
| `ripples` | `z`, `sphere` | `trigger` (`periodic`, `bass`, `peak`, `downbeat`), `rate`, `threshold`, `speed`, `width`, `cooldown` |
| `radar` | — | `speed`, `width`, `tail`, `arms` |
| `sparkles` | — | `density`, `decay`, `warmth` |
| `scroll` | `base`, `center` | `speed`, `decay`, `intensity` |
| `plane` | — | `speed`, `thickness`, `tilt` |

### Blend Modes & Modulators

- **Blend modes:** `replace`, `add`, `screen`, `max`, `multiply`
- **Color sources:** `palette`, `solid` (`solid_color`), `album_art`
- **Modulator sources:** `loudness`, `bass`, `mids`, `highs`, `peak`, `downbeat`, `lfo_sine`, `lfo_triangle`
- **Modulator targets:** `opacity`, `speed`, `intensity`, `width`, `density`, `level`, `frequency`, `color_shift`
- **Modulator curves:** `linear`, `sqrt`, `pow2`

## Server API

- `GET /api/presets` — returns saved presets, built-in starter templates, and generator schema
- `POST /api/presets` — validates and saves a preset (atomic write)
- `DELETE /api/presets/{id}` — deletes a saved preset
- `WS /ws/designer` — streams live 750-byte RGB frames (250 LEDs) and audio meter telemetry for interactive preview; setting `send_to_tree: true` acquires a high-priority `FrameArbiter` lease (`designer`) and restores prior device state on exit.
