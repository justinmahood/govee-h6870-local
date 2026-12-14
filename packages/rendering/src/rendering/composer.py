"""Declarative layered 3D animation & audio-visualizer composer (stdlib only).

Defines a portable JSON preset format (`EffectPreset`) composed of 1-6 visual
layers blended bottom-to-top with optional audio/LFO parameter modulators.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import random
import re
from typing import Any, Mapping, Sequence

from .audio_features import AudioState as AudioState, SPECTRUM_BINS as SPECTRUM_BINS
from .colors import PALETTES, RGB
from .geometry import Point3D
from .spatial import clamp8, density_scale, lerp_palette, scale_rgb

BLEND_MODES: tuple[str, ...] = ("replace", "add", "screen", "max", "multiply")
MODULATOR_SOURCES: tuple[str, ...] = (
    "loudness",
    "bass",
    "mids",
    "highs",
    "peak",
    "downbeat",
    "lfo_sine",
    "lfo_triangle",
)
MODULATOR_TARGETS: tuple[str, ...] = (
    "opacity",
    "speed",
    "intensity",
    "width",
    "density",
    "level",
    "frequency",
    "color_shift",
)
MODULATOR_CURVES: tuple[str, ...] = ("linear", "sqrt", "pow2")
COLOR_SOURCES: tuple[str, ...] = ("palette", "solid", "album_art")
CATEGORIES: tuple[str, ...] = ("stream", "music", "both")

# Schema metadata consumed by the Web UI to dynamically render parameter controls.
GENERATOR_SCHEMA: dict[str, dict[str, Any]] = {
    "solid": {
        "label": "Solid Wash",
        "help": "Fills every pixel with a uniform color. Great as a dim ambient backdrop under sparkles or ripples.",
        "axes": [],
        "params": [
            {"key": "intensity", "label": "Intensity", "type": "float", "min": 0.0, "max": 1.0, "step": 0.05, "default": 0.35, "help": "Brightness of the solid wash (left = dim glow, right = full brightness)."},
        ],
    },
    "gradient": {
        "label": "3D Gradient",
        "help": "Smoothly blends the palette across the tree along the chosen axis and slowly drifts over time.",
        "axes": ["z", "angle", "radius", "spiral", "index"],
        "default_axis": "spiral",
        "params": [
            {"key": "scale", "label": "Scale", "type": "float", "min": 0.2, "max": 5.0, "step": 0.1, "default": 1.0, "help": "How many times the palette repeats across the tree (left = wide/smooth, right = tighter repeats)."},
            {"key": "speed", "label": "Drift Speed", "type": "float", "min": -2.0, "max": 2.0, "step": 0.05, "default": 0.25, "help": "Color scroll speed (negative = reverse direction, 0 = still, positive = forward)."},
            {"key": "twists", "label": "Spiral Twists", "type": "float", "min": 0.0, "max": 6.0, "step": 0.25, "default": 2.0, "help": "Number of diagonal wraps around the tree (applies when Axis is spiral)."},
        ],
    },
    "wave": {
        "label": "Traveling Wave",
        "help": "Moving bands of light traveling along the tree (barber-pole spirals, rising rings, or pulsing stripes).",
        "axes": ["z", "angle", "radius", "spiral", "index"],
        "default_axis": "spiral",
        "params": [
            {"key": "shape", "label": "Wave Shape", "type": "select", "options": ["sine", "triangle", "pulse"], "default": "sine", "help": "sine = smooth rolling bands, triangle = linear peaks, pulse = crisp hard-edged stripes."},
            {"key": "frequency", "label": "Frequency", "type": "float", "min": 0.5, "max": 8.0, "step": 0.25, "default": 2.5, "help": "Number of wave bands visible on the tree at once (left = wide, right = many tight bands)."},
            {"key": "speed", "label": "Speed", "type": "float", "min": -3.0, "max": 3.0, "step": 0.1, "default": 0.7, "help": "Travel speed and direction (negative = reverse, positive = forward)."},
            {"key": "twists", "label": "Spiral Twists", "type": "float", "min": 0.0, "max": 6.0, "step": 0.25, "default": 2.0, "help": "How tightly the wave wraps around the tree when Axis is spiral."},
            {"key": "sharpness", "label": "Sharpness", "type": "float", "min": 0.5, "max": 5.0, "step": 0.25, "default": 1.5, "help": "Contrast of the wave crests (left = wide soft glow, right = thin bright ribbons with dark gaps)."},
            {"key": "floor", "label": "Ambient Floor", "type": "float", "min": 0.0, "max": 0.5, "step": 0.05, "default": 0.08, "help": "Minimum brightness in the dark troughs between waves (0 = fully black between bands)."},
        ],
    },
    "vu_bar": {
        "label": "VU Level Meter",
        "help": "Fills the tree up to Fill Level like an audio meter, with an optional floating peak-hold dot. Modulate Fill Level with bass or loudness.",
        "axes": ["z", "radius", "index"],
        "default_axis": "z",
        "params": [
            {"key": "level", "label": "Fill Level", "type": "float", "min": 0.0, "max": 1.0, "step": 0.05, "default": 0.55, "help": "How far the meter fills (0 = empty, 1 = full tree). Bind a Modulator here for audio reactivity."},
            {"key": "peak_hold", "label": "Peak Hold", "type": "float", "min": 0.0, "max": 0.98, "step": 0.02, "default": 0.92, "help": "How slowly the white peak dot falls after a hit (0 = off, right = lingers longer)."},
            {"key": "mirror", "label": "Center Mirror", "type": "select", "options": ["off", "on"], "default": "off", "help": "off = fills from bottom upward; on = expands symmetrically outward from the middle."},
        ],
    },
    "spectrum": {
        "label": "16-Band Spectrum",
        "help": "Maps all 16 live audio frequency bands (sub-bass to treble) directly across the chosen axis.",
        "axes": ["z", "angle", "index"],
        "default_axis": "z",
        "params": [
            {"key": "gamma", "label": "Contrast", "type": "float", "min": 0.5, "max": 2.5, "step": 0.1, "default": 1.15, "help": "Response curve (left = softer/fuller glow, right = darker quiet bands with punchier peaks)."},
            {"key": "gain", "label": "Gain", "type": "float", "min": 0.5, "max": 2.5, "step": 0.1, "default": 1.15, "help": "Boosts spectrum brightness (left = calmer, right = hotter/brighter)."},
            {"key": "floor", "label": "Floor", "type": "float", "min": 0.0, "max": 0.3, "step": 0.02, "default": 0.05, "help": "Minimum dim backdrop brightness when frequency bands are quiet."},
        ],
    },
    "ripples": {
        "label": "Ripples / Bursts",
        "help": "Launches expanding horizontal rings (Axis: z) or 3D spherical fireworks (Axis: sphere) on beats or on a timer.",
        "axes": ["z", "sphere"],
        "default_axis": "z",
        "params": [
            {"key": "trigger", "label": "Trigger", "type": "select", "options": ["periodic", "bass", "peak", "downbeat"], "default": "downbeat", "help": "What spawns a new ripple: periodic timer, bass surge, any audio peak, or bar downbeat."},
            {"key": "rate", "label": "Periodic Rate", "type": "float", "min": 0.2, "max": 3.0, "step": 0.1, "default": 0.9, "help": "Spawns per second when Trigger is set to periodic (left = occasional, right = rapid)."},
            {"key": "threshold", "label": "Audio Threshold", "type": "float", "min": 0.2, "max": 0.9, "step": 0.05, "default": 0.50, "help": "How loud the bass/peak/downbeat must be to fire (left = triggers easily, right = big hits only)."},
            {"key": "speed", "label": "Expand Speed", "type": "float", "min": 0.2, "max": 2.5, "step": 0.1, "default": 1.0, "help": "How fast each ring or firework shell travels across the tree."},
            {"key": "width", "label": "Ring Width", "type": "float", "min": 0.04, "max": 0.25, "step": 0.01, "default": 0.10, "help": "Thickness of the glowing ring or shell (left = razor thin, right = wide band)."},
            {"key": "cooldown", "label": "Cooldown (s)", "type": "float", "min": 0.12, "max": 1.5, "step": 0.04, "default": 0.24, "help": "Minimum seconds between audio-triggered spawns to prevent double-firing."},
        ],
    },
    "radar": {
        "label": "3D Rotating Radar",
        "help": "Sweeps one or more vertical light beams around the tree with a fading afterglow trail.",
        "axes": [],
        "params": [
            {"key": "speed", "label": "Spin Speed", "type": "float", "min": -4.0, "max": 4.0, "step": 0.1, "default": 1.6, "help": "Rotation speed in radians/sec (negative = counter-clockwise, positive = clockwise)."},
            {"key": "width", "label": "Beam Width", "type": "float", "min": 0.15, "max": 2.0, "step": 0.05, "default": 0.55, "help": "Angular width of the bright leading beam (left = narrow spotlight, right = broad sweep)."},
            {"key": "tail", "label": "Afterglow Decay", "type": "float", "min": 0.4, "max": 4.0, "step": 0.1, "default": 1.5, "help": "How fast the trail fades behind the beam (left = long wrap-around tail, right = crisp short fade)."},
            {"key": "arms", "label": "Arms", "type": "int", "min": 1, "max": 4, "step": 1, "default": 1, "help": "Number of evenly spaced beams spinning around the tree (1 to 4)."},
        ],
    },
    "sparkles": {
        "label": "Starlight Sparkles",
        "help": "Random twinkling dots that flash and fade out. Pair with Blend: add and modulate Spawn Density with highs.",
        "axes": [],
        "params": [
            {"key": "density", "label": "Spawn Density", "type": "float", "min": 0.0, "max": 1.0, "step": 0.05, "default": 0.35, "help": "How many new sparkles appear each frame (left = sparse fireflies, right = dense shimmer)."},
            {"key": "decay", "label": "Fade Persistence", "type": "float", "min": 0.60, "max": 0.97, "step": 0.01, "default": 0.85, "help": "How long each sparkle glows before fading (left = crisp strobe, right = slow twinkling fade)."},
            {"key": "warmth", "label": "White Blend", "type": "float", "min": 0.0, "max": 1.0, "step": 0.05, "default": 0.65, "help": "Blends sparkle color toward warm white starlight (0 = pure palette colors, 1 = warm white)."},
        ],
    },
    "scroll": {
        "label": "Strand Scroll",
        "help": "Feeds color pulses into the start or middle of the LED strand and scrolls them along the wire with a fading trail.",
        "axes": ["base", "center"],
        "default_axis": "base",
        "params": [
            {"key": "speed", "label": "Scroll Speed", "type": "float", "min": 0.5, "max": 4.0, "step": 0.1, "default": 1.8, "help": "LEDs shifted per frame (left = slow drift, right = rapid chase)."},
            {"key": "decay", "label": "Trail Decay", "type": "float", "min": 0.88, "max": 0.99, "step": 0.005, "default": 0.97, "help": "How long the scrolled color stays bright as it travels (left = short comet, right = fills whole strand)."},
            {"key": "intensity", "label": "Drive Level", "type": "float", "min": 0.0, "max": 1.0, "step": 0.05, "default": 0.75, "help": "Brightness of newly injected pixels. Modulate with loudness or bass for scrolling beat waves."},
        ],
    },
    "plane": {
        "label": "3D Tumbling Plane",
        "help": "A flat glowing sheet slicing and tumbling through the 3D volume of the tree. Great as an add glow or multiply mask.",
        "axes": [],
        "params": [
            {"key": "speed", "label": "Tumble Speed", "type": "float", "min": 0.1, "max": 3.0, "step": 0.1, "default": 0.8, "help": "How fast the 3D slice rotates around the tree."},
            {"key": "thickness", "label": "Slice Width", "type": "float", "min": 0.05, "max": 0.35, "step": 0.01, "default": 0.14, "help": "Thickness of the illuminated plane (left = thin laser slice, right = wide glowing band)."},
            {"key": "tilt", "label": "Tilt Speed", "type": "float", "min": 0.0, "max": 1.5, "step": 0.05, "default": 0.6, "help": "Vertical wobble rate (0 = vertical spin only, higher = full 3D tumbling)."},
        ],
    },
}


def slugify_preset_id(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", str(raw).strip().lower()).strip("_")
    return slug[:48].rstrip("_") or "custom_effect"


def _finite(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("Preset numbers must be finite")
    return value


def _parse_hex_or_rgb(val: Any, fallback: RGB = (255, 220, 140)) -> RGB:
    if isinstance(val, (list, tuple)) and len(val) == 3:
        return (clamp8(val[0]), clamp8(val[1]), clamp8(val[2]))
    if isinstance(val, str):
        h = val.strip().lstrip("#")
        if len(h) == 6:
            try:
                return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
            except ValueError:
                pass
    return fallback


def _rgb_to_hex(rgb: RGB) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


@dataclass
class ModulatorSpec:
    """Binds a live audio feature or LFO to a layer parameter."""

    source: str = "bass"
    target: str = "opacity"
    min_val: float = 0.0
    max_val: float = 1.0
    curve: str = "linear"
    lfo_hz: float = 0.4

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ModulatorSpec:
        source = str(raw.get("source", "bass"))
        if source not in MODULATOR_SOURCES:
            source = "bass"
        target = str(raw.get("target", "opacity"))
        if target not in MODULATOR_TARGETS:
            target = "opacity"
        curve = str(raw.get("curve", "linear"))
        if curve not in MODULATOR_CURVES:
            curve = "linear"
        lo = _finite(float(raw.get("min", raw.get("min_val", 0.0))))
        hi = _finite(float(raw.get("max", raw.get("max_val", 1.0))))
        if not math.isfinite(hi - lo):
            raise ValueError("Modulator range must be finite")
        hz = max(0.05, min(5.0, _finite(float(raw.get("lfo_hz", 0.4)))))
        return cls(source=source, target=target, min_val=lo, max_val=hi, curve=curve, lfo_hz=hz)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "min": round(self.min_val, 3),
            "max": round(self.max_val, 3),
            "curve": self.curve,
            "lfo_hz": round(self.lfo_hz, 3),
        }


@dataclass
class LayerSpec:
    """One composable visual layer in an EffectPreset."""

    generator: str = "wave"
    axis: str = "spiral"
    blend: str = "replace"
    opacity: float = 1.0
    enabled: bool = True
    color_source: str = "palette"  # palette | solid | album_art
    solid_color: str = "#ffaa44"
    color_offset: float = 0.0
    params: dict[str, Any] = field(default_factory=dict)
    modulators: list[ModulatorSpec] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> LayerSpec:
        gen = str(raw.get("generator", "wave"))
        if gen not in GENERATOR_SCHEMA:
            gen = "wave"
        schema = GENERATOR_SCHEMA[gen]
        axes = schema.get("axes") or []
        axis = str(raw.get("axis", schema.get("default_axis", axes[0] if axes else "")))
        if axes and axis not in axes:
            axis = schema.get("default_axis", axes[0])

        blend = str(raw.get("blend", "replace"))
        if blend not in BLEND_MODES:
            blend = "replace"
        color_source = str(raw.get("color_source", "palette"))
        if color_source not in COLOR_SOURCES:
            color_source = "palette"

        opacity = max(0.0, min(1.0, _finite(float(raw.get("opacity", 1.0)))))
        enabled = bool(raw.get("enabled", True))
        solid_color = _rgb_to_hex(_parse_hex_or_rgb(raw.get("solid_color", "#ffaa44")))
        color_offset = _finite(float(raw.get("color_offset", 0.0))) % 1.0

        # Normalize generator parameters against schema defaults and bounds
        raw_params = raw.get("params")
        if not isinstance(raw_params, Mapping):
            raw_params = {}
        norm_params: dict[str, Any] = {}
        for pdef in schema.get("params", []):
            key = pdef["key"]
            ptype = pdef["type"]
            val = raw_params.get(key, pdef["default"])
            if ptype == "select":
                opts = pdef["options"]
                norm_params[key] = str(val) if str(val) in opts else pdef["default"]
            else:
                try:
                    number = float(val)
                except (TypeError, ValueError):
                    number = float(pdef["default"])
                _finite(number)
                if ptype == "int":
                    norm_params[key] = max(int(pdef["min"]), min(int(pdef["max"]), round(number)))
                else:
                    norm_params[key] = max(float(pdef["min"]), min(float(pdef["max"]), number))

        raw_mods = raw.get("modulators")
        if not isinstance(raw_mods, list):
            raw_mods = []
        mods = [ModulatorSpec.from_dict(m) for m in raw_mods[:6] if isinstance(m, Mapping)]

        return cls(
            generator=gen,
            axis=axis,
            blend=blend,
            opacity=opacity,
            enabled=enabled,
            color_source=color_source,
            solid_color=solid_color,
            color_offset=color_offset,
            params=norm_params,
            modulators=mods,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "generator": self.generator,
            "axis": self.axis,
            "blend": self.blend,
            "opacity": round(self.opacity, 3),
            "enabled": self.enabled,
            "color_source": self.color_source,
            "solid_color": self.solid_color,
            "color_offset": round(self.color_offset, 3),
            "params": dict(self.params),
            "modulators": [m.to_dict() for m in self.modulators],
        }


@dataclass
class EffectPreset:
    """Portable declarative definition for a custom 3D stream or audio visualizer."""

    id: str
    name: str
    category: str = "both"  # stream | music | both
    palette: str = "Default"
    custom_colors: list[str] = field(default_factory=list)
    layers: list[LayerSpec] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> EffectPreset:
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Preset name is required")
        name = name.strip()[:64]
        pid = slugify_preset_id(raw.get("id") or name)
        category = str(raw.get("category", "both")).strip().lower()
        if category not in CATEGORIES:
            category = "both"
        palette = str(raw.get("palette", "Default"))
        if palette not in PALETTES:
            palette = "Default"
        raw_cols = raw.get("custom_colors")
        if not isinstance(raw_cols, list):
            raw_cols = []
        custom_colors = [_rgb_to_hex(_parse_hex_or_rgb(c)) for c in raw_cols[:6]]

        raw_layers = raw.get("layers")
        if not isinstance(raw_layers, list):
            raw_layers = []
        layers = [LayerSpec.from_dict(l) for l in raw_layers[:6] if isinstance(l, Mapping)]
        if not layers:
            raise ValueError("Preset must contain at least one layer")

        return cls(
            id=pid,
            name=name,
            category=category,
            palette=palette,
            custom_colors=custom_colors,
            layers=layers,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "palette": self.palette,
            "custom_colors": list(self.custom_colors),
            "layers": [l.to_dict() for l in self.layers],
        }

    def resolve_palette(self, fallback_pal: Sequence[RGB], album_colors: Sequence[RGB]) -> list[RGB]:
        if self.custom_colors:
            return [_parse_hex_or_rgb(c) for c in self.custom_colors]
        if self.palette != "Default" and self.palette in PALETTES:
            return list(PALETTES[self.palette])
        if fallback_pal:
            return list(fallback_pal)
        if album_colors:
            return list(album_colors)
        return list(PALETTES["Christmas Classic"])


def _apply_curve(x: float, curve: str) -> float:
    x = max(0.0, min(1.0, x))
    if curve == "sqrt":
        return math.sqrt(x)
    if curve == "pow2":
        return x * x
    return x


def _eval_mod_source(source: str, audio: AudioState, now: float, lfo_hz: float) -> float:
    if source == "loudness":
        return audio.loudness
    if source == "bass":
        return audio.bass
    if source == "mids":
        return audio.mids
    if source == "highs":
        return audio.highs
    if source == "peak":
        return audio.peak_flash
    if source == "downbeat":
        return audio.downbeat_flash
    if source == "lfo_sine":
        return 0.5 + 0.5 * math.sin(now * lfo_hz * math.tau)
    if source == "lfo_triangle":
        p = (now * lfo_hz) % 1.0
        return 2.0 * p if p < 0.5 else 2.0 * (1.0 - p)
    return 0.0


def _axis_coord(
    axis: str, idx: int, x: float, y: float, z: float, twists: float = 2.0, *, count: int
) -> float:
    if axis == "z":
        return z
    if axis == "angle":
        return (math.atan2(y, x) / math.tau) % 1.0
    if axis == "radius":
        return min(1.0, math.hypot(x, y))
    if axis == "spiral":
        return ((math.atan2(y, x) / math.tau) * twists + z * 1.5) % 1.0
    if axis == "index":
        return idx / max(1, count - 1)
    return z


def _blend_pixel(
    base: tuple[float, float, float],
    src: RGB,
    blend: str,
    opacity: float,
) -> tuple[float, float, float]:
    op = max(0.0, min(1.0, opacity))
    if op <= 0.001:
        return base
    br, bg, bb = base
    sr, sg, sb = float(src[0]), float(src[1]), float(src[2])
    if blend == "replace":
        inv = 1.0 - op
        return (br * inv + sr * op, bg * inv + sg * op, bb * inv + sb * op)
    if blend == "add":
        return (min(255.0, br + sr * op), min(255.0, bg + sg * op), min(255.0, bb + sb * op))
    if blend == "screen":
        r = 255.0 - (255.0 - br) * (255.0 - sr * op) / 255.0
        g = 255.0 - (255.0 - bg) * (255.0 - sg * op) / 255.0
        b = 255.0 - (255.0 - bb) * (255.0 - sb * op) / 255.0
        return (r, g, b)
    if blend == "max":
        return (max(br, sr * op), max(bg, sg * op), max(bb, sb * op))
    if blend == "multiply":
        mr = 1.0 - op + op * (sr / 255.0)
        mg = 1.0 - op + op * (sg / 255.0)
        mb = 1.0 - op + op * (sb / 255.0)
        return (br * mr, bg * mg, bb * mb)
    return (br * (1.0 - op) + sr * op, bg * (1.0 - op) + sg * op, bb * (1.0 - op) + sb * op)


class _LayerRuntime:
    """Mutable per-layer state (phases, ripples, sparkles, scroll ring buffer)."""

    def __init__(self, seed: int) -> None:
        self.phase: float = 0.0
        self.vu_peak: float = 0.0
        self.ripples: list[dict[str, Any]] = []
        self.last_ripple_t: float = -10.0
        self.sparkles: list[float] = []
        self.scroll_buf: list[RGB] = []
        self.rng = random.Random(seed)

    def ensure_size(self, n: int) -> int:
        n = max(1, int(n))
        if len(self.sparkles) != n:
            if len(self.sparkles) < n:
                self.sparkles.extend([0.0] * (n - len(self.sparkles)))
            else:
                self.sparkles = self.sparkles[:n]
        if len(self.scroll_buf) != n:
            if len(self.scroll_buf) < n:
                self.scroll_buf.extend([(0, 0, 0)] * (n - len(self.scroll_buf)))
            else:
                self.scroll_buf = self.scroll_buf[:n]
        return n


class ComposedEffectRenderer:
    """Stateful renderer executing an `EffectPreset` onto the supplied 3D points."""

    def __init__(self, preset: EffectPreset) -> None:
        self.preset = preset
        self._last_t: float = 0.0
        self._layer_states: list[_LayerRuntime] = [
            _LayerRuntime(seed=3001 + i * 97) for i in range(max(1, len(preset.layers)))
        ]

    def update_preset(self, preset: EffectPreset) -> None:
        """Hot-swap preset definition while preserving smooth runtime state where layer count matches."""
        old_len = len(self._layer_states)
        self.preset = preset
        if len(preset.layers) > old_len:
            for i in range(old_len, len(preset.layers)):
                self._layer_states.append(_LayerRuntime(seed=3001 + i * 97))
        elif len(preset.layers) < old_len:
            self._layer_states = self._layer_states[: len(preset.layers)]

    def render(
        self,
        points: list[Point3D],
        now: float,
        *,
        palette: Sequence[RGB] | None = None,
        audio: AudioState | None = None,
        speed_pct: float = 50.0,
    ) -> list[RGB]:
        if not points:
            return []
        dt = 0.033 if self._last_t <= 0 else min(0.15, max(0.004, now - self._last_t))
        self._last_t = now
        aud = audio if audio is not None else AudioState()
        spd_mult = max(0.2, min(2.5, 0.35 + (float(speed_pct) / 100.0) * 1.65))
        eff_pal = self.preset.resolve_palette(palette or [], aud.album_colors)

        n = len(points)
        canvas: list[tuple[float, float, float]] = [(0.0, 0.0, 0.0)] * n

        for idx, layer in enumerate(self.preset.layers):
            if not layer.enabled or layer.opacity <= 0.001:
                continue
            st = self._layer_states[idx]
            st.ensure_size(n)
            frame, eff_opacity = self._render_layer(layer, st, points, eff_pal, aud, now, dt, spd_mult)
            if eff_opacity <= 0.001:
                continue
            blend = layer.blend
            for i in range(n):
                canvas[i] = _blend_pixel(canvas[i], frame[i], blend, eff_opacity)

        return [(clamp8(r), clamp8(g), clamp8(b)) for r, g, b in canvas]

    def _layer_palette(self, layer: LayerSpec, eff_pal: list[RGB], audio: AudioState) -> list[RGB]:
        if layer.color_source == "solid":
            c = _parse_hex_or_rgb(layer.solid_color)
            return [c]
        if layer.color_source == "album_art" and audio.album_colors:
            return list(audio.album_colors)
        return eff_pal

    def _render_layer(
        self,
        layer: LayerSpec,
        st: _LayerRuntime,
        points: list[Point3D],
        eff_pal: list[RGB],
        audio: AudioState,
        now: float,
        dt: float,
        spd_mult: float,
    ) -> tuple[list[RGB], float]:
        params = dict(layer.params)
        opacity = layer.opacity
        color_shift = layer.color_offset

        # Apply modulators cleanly onto effective copies
        for mod in layer.modulators:
            raw = _eval_mod_source(mod.source, audio, now, mod.lfo_hz)
            shaped = _apply_curve(raw, mod.curve)
            val = mod.min_val + (mod.max_val - mod.min_val) * shaped
            if mod.target == "opacity":
                opacity = max(0.0, min(1.0, val))
            elif mod.target == "color_shift":
                color_shift = (layer.color_offset + val) % 1.0
            else:
                params[mod.target] = val

        pal = self._layer_palette(layer, eff_pal, audio)
        gen = layer.generator
        axis = layer.axis
        n = len(points)

        if gen == "solid":
            inten = max(0.0, min(1.0, float(params.get("intensity", 0.35))))
            col = scale_rgb(lerp_palette(pal, color_shift), inten)
            return ([col] * n, opacity)

        if gen == "gradient":
            scale = float(params.get("scale", 1.0))
            speed = float(params.get("speed", 0.25))
            twists = float(params.get("twists", 2.0))
            st.phase = (st.phase + dt * speed * spd_mult) % 1000.0
            out: list[RGB] = []
            for i, (x, y, z) in enumerate(points):
                u = _axis_coord(axis, i, x, y, z, twists, count=n) * scale - st.phase + color_shift
                out.append(lerp_palette(pal, u))
            return (out, opacity)

        if gen == "wave":
            shape = str(params.get("shape", "sine"))
            freq = max(0.1, float(params.get("frequency", 2.5)))
            speed = float(params.get("speed", 0.7))
            twists = float(params.get("twists", 2.0))
            sharp = max(0.5, float(params.get("sharpness", 1.5)))
            floor = max(0.0, min(0.8, float(params.get("floor", 0.08))))
            st.phase = (st.phase + dt * speed * spd_mult) % 1000.0
            out = []
            for i, (x, y, z) in enumerate(points):
                coord = _axis_coord(axis, i, x, y, z, twists, count=n)
                p = (coord * freq - st.phase) % 1.0
                if shape == "triangle":
                    w = 2.0 * p if p < 0.5 else 2.0 * (1.0 - p)
                elif shape == "pulse":
                    w = 1.0 if p < 0.28 else 0.0
                else:
                    w = 0.5 + 0.5 * math.sin(p * math.tau)
                w = floor + (1.0 - floor) * (w**sharp)
                out.append(scale_rgb(lerp_palette(pal, coord + color_shift - st.phase * 0.15), w))
            return (out, opacity)

        if gen == "vu_bar":
            level = max(0.0, min(1.0, float(params.get("level", 0.55))))
            peak_hold = max(0.0, min(0.99, float(params.get("peak_hold", 0.92))))
            mirror = str(params.get("mirror", "off")) == "on"
            st.vu_peak = max(level, st.vu_peak * peak_hold) if peak_hold > 0 else 0.0
            out = []
            for i, (x, y, z) in enumerate(points):
                c_pos = _axis_coord(axis, i, x, y, z, count=n)
                pos = abs(c_pos - 0.5) * 2.0 if mirror else c_pos
                if pos <= level:
                    out.append(lerp_palette(pal, pos * 0.9 + color_shift))
                elif peak_hold > 0 and abs(pos - st.vu_peak) < 0.04 and st.vu_peak > 0.1:
                    out.append((255, 245, 215))
                else:
                    out.append((0, 0, 0))
            return (out, opacity)

        if gen == "spectrum":
            gamma = max(0.3, float(params.get("gamma", 1.15)))
            gain = max(0.2, float(params.get("gain", 1.15)))
            floor = max(0.0, min(0.5, float(params.get("floor", 0.05))))
            spec = audio.spectrum if len(audio.spectrum) == SPECTRUM_BINS else [0.0] * SPECTRUM_BINS
            n_bins = len(spec)
            out = []
            for i, (x, y, z) in enumerate(points):
                pos = _axis_coord(axis, i, x, y, z, count=n)
                f_idx = min(n_bins - 1.001, max(0.0, pos * (n_bins - 1)))
                b0 = int(f_idx)
                b1 = min(n_bins - 1, b0 + 1)
                frac = f_idx - b0
                mag = spec[b0] * (1.0 - frac) + spec[b1] * frac
                val = min(1.0, (mag**gamma) * gain)
                out.append(scale_rgb(lerp_palette(pal, pos + color_shift), floor + (1.0 - floor) * val))
            return (out, opacity)

        if gen == "ripples":
            trig_mode = str(params.get("trigger", "downbeat"))
            rate = max(0.15, float(params.get("rate", 0.9)))
            thresh = float(params.get("threshold", 0.50))
            speed = max(0.15, float(params.get("speed", 1.0))) * spd_mult
            width = max(0.03, float(params.get("width", 0.10)))
            cooldown = max(0.1, float(params.get("cooldown", 0.24)))

            fire = False
            if trig_mode == "periodic":
                fire = (now - st.last_ripple_t) >= (1.0 / (rate * spd_mult))
            elif trig_mode == "bass":
                fire = audio.bass >= thresh and (now - st.last_ripple_t) >= cooldown
            elif trig_mode == "peak":
                fire = audio.peak_flash >= thresh and (now - st.last_ripple_t) >= cooldown
            elif trig_mode == "downbeat":
                fire = (audio.downbeat_flash >= thresh or audio.peak_flash >= min(0.95, thresh + 0.18)) and (
                    now - st.last_ripple_t
                ) >= cooldown

            if fire:
                st.last_ripple_t = now
                z0 = st.rng.uniform(0.18, 0.85)
                rmax = max(0.12, 0.85 * (1.0 - 0.85 * z0))
                ang = st.rng.uniform(0.0, math.tau)
                rr = st.rng.uniform(0.0, rmax)
                st.ripples.append(
                    {
                        "t0": now,
                        "x": rr * math.cos(ang),
                        "y": rr * math.sin(ang),
                        "z": z0,
                        "color": st.rng.choice(pal),
                        "speed": speed,
                        "width": width,
                    }
                )
                if len(st.ripples) > 7:
                    st.ripples.pop(0)

            st.ripples = [r for r in st.ripples if (now - r["t0"]) * r["speed"] < 1.6]
            out = []
            is_sphere = axis == "sphere"
            for x, y, z in points:
                tr = tg = tb = 0.0
                for rp in st.ripples:
                    age_dist = (now - rp["t0"]) * rp["speed"]
                    fade = max(0.0, 1.0 - age_dist / 1.45) ** 1.3
                    if is_sphere:
                        d = math.sqrt((x - rp["x"]) ** 2 + (y - rp["y"]) ** 2 + (z - rp["z"]) ** 2)
                        shell = math.exp(-((d - age_dist) / rp["width"]) ** 2) * fade
                    else:
                        shell = math.exp(-((z - age_dist) / rp["width"]) ** 2) * fade
                    if shell > 0.01:
                        c = rp["color"]
                        tr += c[0] * shell
                        tg += c[1] * shell
                        tb += c[2] * shell
                out.append((clamp8(tr), clamp8(tg), clamp8(tb)))
            return (out, opacity)

        if gen == "radar":
            speed = float(params.get("speed", 1.6))
            width = max(0.1, float(params.get("width", 0.55)))
            tail = max(0.3, float(params.get("tail", 1.5)))
            arms = max(1, min(4, int(params.get("arms", 1))))
            st.phase = (st.phase + dt * speed * spd_mult) % math.tau
            sector = math.tau / arms
            out = []
            for x, y, z in points:
                ang = math.atan2(y, x) % math.tau
                diff = (st.phase - ang) % sector
                if diff < width:
                    glow = 1.0 - (diff / width) * 0.3
                else:
                    glow = math.exp(-(diff - width) * tail)
                c = lerp_palette(pal, (z * 0.6 + st.phase / math.tau + color_shift) % 1.0)
                out.append(scale_rgb(c, min(1.0, glow)))
            return (out, opacity)

        if gen == "sparkles":
            density = max(0.0, min(1.0, float(params.get("density", 0.35))))
            decay = max(0.5, min(0.98, float(params.get("decay", 0.85))))
            warmth = max(0.0, min(1.0, float(params.get("warmth", 0.65))))
            scale = density_scale(n)
            for i in range(n):
                st.sparkles[i] *= decay
            spawn_n = int(round(density * 22.0 * scale))
            for _ in range(min(int(30 * scale), spawn_n)):
                k = st.rng.randrange(n)
                st.sparkles[k] = max(st.sparkles[k], st.rng.uniform(0.65, 1.0))
            out = []
            for i, (_x, _y, z) in enumerate(points):
                sp = st.sparkles[i]
                if sp > 0.04:
                    pc = lerp_palette(pal, z + color_shift)
                    r = pc[0] * (1.0 - warmth) + 255.0 * warmth
                    g = pc[1] * (1.0 - warmth) + 242.0 * warmth
                    b = pc[2] * (1.0 - warmth) + 210.0 * warmth
                    out.append((clamp8(r * sp), clamp8(g * sp), clamp8(b * sp)))
                else:
                    out.append((0, 0, 0))
            return (out, opacity)

        if gen == "scroll":
            speed = max(0.3, float(params.get("speed", 1.8)))
            decay = max(0.85, min(0.995, float(params.get("decay", 0.97))))
            inten = max(0.0, min(1.0, float(params.get("intensity", 0.75))))
            scale = density_scale(n)
            shift = max(1, min(n, int(round(speed * spd_mult * scale))))
            head_c = scale_rgb(lerp_palette(pal, color_shift + now * 0.12), inten)
            buf = st.scroll_buf
            for i in range(n - 1, shift - 1, -1):
                pr, pg, pb = buf[i - shift]
                buf[i] = (int(pr * decay), int(pg * decay), int(pb * decay))
            for i in range(shift):
                buf[i] = head_c
            if axis == "center":
                mid = n // 2
                return ([buf[min(n - 1, abs(i - mid) * 2)] for i in range(n)], opacity)
            return (list(buf), opacity)

        if gen == "plane":
            speed = float(params.get("speed", 0.8))
            thickness = max(0.04, float(params.get("thickness", 0.14)))
            tilt = float(params.get("tilt", 0.6))
            st.phase += dt * speed * spd_mult
            a = st.phase
            b = st.phase * tilt
            nx, ny, nz = math.cos(a) * math.cos(b), math.sin(a) * math.cos(b), math.sin(b)
            plane_c = lerp_palette(pal, st.phase * 0.08 + color_shift)
            out = []
            for x, y, z in points:
                d = abs(nx * x + ny * y + nz * (z - 0.45))
                g = math.exp(-((d / thickness) ** 2))
                out.append(scale_rgb(plane_c, g))
            return (out, opacity)

        return ([(0, 0, 0)] * n, 0.0)


class SyntheticAudioGenerator:
    """Generates realistic synthetic `AudioState` patterns for testing visualizers without music."""

    MODES: tuple[str, ...] = ("calm", "beat_120", "bass_drop", "treble_sparkle", "manual")

    def __init__(self) -> None:
        self._tap_peak: float = 0.0
        self._tap_downbeat: float = 0.0
        self._last_beat_idx: int = -1

    def tap_beat(self) -> None:
        self._tap_peak = 1.0

    def tap_downbeat(self) -> None:
        self._tap_downbeat = 1.0
        self._tap_peak = 0.9

    def sample(
        self,
        mode: str,
        now: float,
        *,
        bpm: float = 120.0,
        manual: Mapping[str, float] | None = None,
    ) -> AudioState:
        self._tap_peak *= 0.80
        self._tap_downbeat *= 0.82
        bpm = max(60.0, min(180.0, float(bpm)))

        if mode == "manual":
            m = manual or {}
            bass = max(0.0, min(1.0, float(m.get("bass", 0.4))))
            mids = max(0.0, min(1.0, float(m.get("mids", 0.35))))
            highs = max(0.0, min(1.0, float(m.get("highs", 0.3))))
            loud = max(0.0, min(1.0, float(m.get("loudness", (bass + mids + highs) / 3.0))))
            spec = [bass] * 4 + [mids] * 6 + [highs] * 6
            return AudioState(
                loudness=loud,
                bass=bass,
                mids=mids,
                highs=highs,
                spectrum=spec,
                peak_flash=self._tap_peak,
                downbeat_flash=self._tap_downbeat,
                playing=True,
            )

        if mode == "calm":
            wave = 0.25 + 0.12 * math.sin(now * 1.1)
            bass = max(0.0, min(1.0, wave + 0.06 * math.sin(now * 0.7)))
            mids = max(0.0, min(1.0, wave * 0.9 + 0.08 * math.sin(now * 1.5 + 1.0)))
            highs = max(0.0, min(1.0, wave * 0.6 + 0.06 * math.sin(now * 2.3 + 2.0)))
            spec = [max(0.0, min(1.0, wave * (1.0 - 0.03 * i) + 0.05 * math.sin(now * 1.7 + i))) for i in range(SPECTRUM_BINS)]
            return AudioState(
                loudness=wave,
                bass=bass,
                mids=mids,
                highs=highs,
                spectrum=spec,
                peak_flash=self._tap_peak,
                downbeat_flash=self._tap_downbeat,
                playing=True,
            )

        # Periodic beat clock for beat_120, bass_drop, treble_sparkle
        beats_per_s = bpm / 60.0
        beat_f = now * beats_per_s
        beat_idx = int(beat_f)
        beat_frac = beat_f - beat_idx
        is_new_beat = beat_idx != self._last_beat_idx
        if is_new_beat:
            self._last_beat_idx = beat_idx
        bar_pos = beat_idx % 4

        kick = math.exp(-beat_frac * 5.2)
        snare = math.exp(-beat_frac * 6.5) if bar_pos in (1, 3) else 0.0
        hihat = math.exp(-((beat_frac * 2.0) % 1.0) * 8.0)

        if mode == "bass_drop":
            bass = min(1.0, 0.25 + 0.75 * kick)
            mids = min(1.0, 0.18 + 0.55 * snare + 0.15 * math.sin(now * 3.0) ** 2)
            highs = min(1.0, 0.10 + 0.45 * hihat)
        elif mode == "treble_sparkle":
            bass = min(1.0, 0.18 + 0.42 * kick)
            mids = min(1.0, 0.30 + 0.45 * (0.5 + 0.5 * math.sin(now * 4.5)))
            highs = min(1.0, 0.35 + 0.65 * hihat)
        else:  # beat_120
            bass = min(1.0, 0.15 + 0.78 * kick)
            mids = min(1.0, 0.20 + 0.55 * snare + 0.20 * (0.5 + 0.5 * math.sin(now * 2.5)))
            highs = min(1.0, 0.12 + 0.58 * hihat)

        loud = min(1.0, bass * 0.45 + mids * 0.35 + highs * 0.25)
        peak = max(self._tap_peak, 0.9 if (is_new_beat or beat_frac < 0.08) else max(0.0, 1.0 - beat_frac * 4.0) * 0.5)
        downbeat = max(
            self._tap_downbeat,
            1.0 if (bar_pos == 0 and beat_frac < 0.10) else max(0.0, (1.0 - beat_frac * 3.5) if bar_pos == 0 else 0.0),
        )
        spec = []
        for i in range(SPECTRUM_BINS):
            if i < 4:
                v = bass * (1.0 - 0.06 * i)
            elif i < 10:
                v = mids * (0.75 + 0.25 * math.sin(now * 3.5 + i))
            else:
                v = highs * (0.70 + 0.30 * math.cos(now * 6.0 + i * 0.8))
            spec.append(max(0.0, min(1.0, v)))

        return AudioState(
            loudness=loud,
            bass=bass,
            mids=mids,
            highs=highs,
            spectrum=spec,
            peak_flash=peak,
            downbeat_flash=downbeat,
            playing=True,
        )


STARTER_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "tpl_cozy_holiday_beats",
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
                "color_source": "palette",
                "params": {"shape": "sine", "frequency": 2.0, "speed": 0.45, "twists": 2.0, "sharpness": 1.2, "floor": 0.18},
                "modulators": [{"source": "loudness", "target": "opacity", "min": 0.25, "max": 0.95, "curve": "linear"}],
            },
            {
                "generator": "ripples",
                "axis": "z",
                "blend": "add",
                "opacity": 0.95,
                "color_source": "palette",
                "params": {"trigger": "downbeat", "threshold": 0.50, "speed": 1.1, "width": 0.09, "cooldown": 0.25},
                "modulators": [],
            },
            {
                "generator": "sparkles",
                "blend": "add",
                "opacity": 0.9,
                "color_source": "palette",
                "params": {"density": 0.25, "decay": 0.85, "warmth": 0.85},
                "modulators": [{"source": "highs", "target": "density", "min": 0.05, "max": 0.9, "curve": "sqrt"}],
            },
        ],
    },
    {
        "id": "tpl_3d_bass_shockwave",
        "name": "3D Bass Shockwave",
        "category": "music",
        "palette": "Cyberpunk",
        "custom_colors": [],
        "layers": [
            {
                "generator": "solid",
                "blend": "replace",
                "opacity": 0.5,
                "color_source": "palette",
                "params": {"intensity": 0.18},
                "modulators": [{"source": "loudness", "target": "intensity", "min": 0.06, "max": 0.32, "curve": "linear"}],
            },
            {
                "generator": "ripples",
                "axis": "sphere",
                "blend": "add",
                "opacity": 1.0,
                "color_source": "palette",
                "params": {"trigger": "bass", "threshold": 0.55, "speed": 1.15, "width": 0.12, "cooldown": 0.24},
                "modulators": [],
            },
        ],
    },
    {
        "id": "tpl_candy_cane_vortex",
        "name": "Candy Cane Vortex",
        "category": "both",
        "palette": "Candy Cane",
        "custom_colors": [],
        "layers": [
            {
                "generator": "wave",
                "axis": "spiral",
                "blend": "replace",
                "opacity": 1.0,
                "color_source": "palette",
                "params": {"shape": "sine", "frequency": 3.0, "speed": 0.8, "twists": 2.5, "sharpness": 2.0, "floor": 0.1},
                "modulators": [{"source": "bass", "target": "speed", "min": 0.5, "max": 2.2, "curve": "linear"}],
            },
            {
                "generator": "sparkles",
                "blend": "add",
                "opacity": 0.85,
                "color_source": "solid",
                "solid_color": "#fff4d6",
                "params": {"density": 0.28, "decay": 0.86, "warmth": 0.9},
                "modulators": [],
            },
        ],
    },
    {
        "id": "tpl_northern_lights_mask",
        "name": "Northern Lights Sweep",
        "category": "stream",
        "palette": "Aurora",
        "custom_colors": [],
        "layers": [
            {
                "generator": "gradient",
                "axis": "z",
                "blend": "replace",
                "opacity": 1.0,
                "color_source": "palette",
                "params": {"scale": 1.4, "speed": 0.18, "twists": 1.0},
                "modulators": [],
            },
            {
                "generator": "plane",
                "blend": "screen",
                "opacity": 0.75,
                "color_source": "palette",
                "color_offset": 0.45,
                "params": {"speed": 0.55, "thickness": 0.22, "tilt": 0.45},
                "modulators": [],
            },
            {
                "generator": "sparkles",
                "blend": "add",
                "opacity": 0.65,
                "color_source": "palette",
                "params": {"density": 0.18, "decay": 0.91, "warmth": 0.5},
                "modulators": [],
            },
        ],
    },
    {
        "id": "tpl_neon_spectrum_radar",
        "name": "Spectrum & Radar",
        "category": "music",
        "palette": "Cyberpunk",
        "custom_colors": [],
        "layers": [
            {
                "generator": "spectrum",
                "axis": "z",
                "blend": "replace",
                "opacity": 0.9,
                "color_source": "palette",
                "params": {"gamma": 1.15, "gain": 1.25, "floor": 0.06},
                "modulators": [],
            },
            {
                "generator": "radar",
                "blend": "add",
                "opacity": 0.7,
                "color_source": "palette",
                "color_offset": 0.5,
                "params": {"speed": 1.4, "width": 0.45, "tail": 1.8, "arms": 2},
                "modulators": [{"source": "bass", "target": "speed", "min": 0.8, "max": 3.0, "curve": "linear"}],
            },
        ],
    },
    {
        "id": "tpl_bass_vu_starlight",
        "name": "Bass VU & Starlight",
        "category": "music",
        "palette": "Warm Starlight",
        "custom_colors": [],
        "layers": [
            {
                "generator": "vu_bar",
                "axis": "z",
                "blend": "replace",
                "opacity": 1.0,
                "color_source": "palette",
                "params": {"level": 0.2, "peak_hold": 0.94, "mirror": "off"},
                "modulators": [{"source": "bass", "target": "level", "min": 0.08, "max": 1.0, "curve": "sqrt"}],
            },
            {
                "generator": "sparkles",
                "blend": "add",
                "opacity": 0.85,
                "color_source": "solid",
                "solid_color": "#fff2cc",
                "params": {"density": 0.1, "decay": 0.84, "warmth": 1.0},
                "modulators": [{"source": "highs", "target": "density", "min": 0.0, "max": 0.85, "curve": "pow2"}],
            },
        ],
    },
]


def designer_schema_dict() -> dict[str, Any]:
    """Return full schema metadata for dynamic UI form generation."""
    return {
        "generators": GENERATOR_SCHEMA,
        "blend_modes": list(BLEND_MODES),
        "modulator_sources": list(MODULATOR_SOURCES),
        "modulator_targets": list(MODULATOR_TARGETS),
        "modulator_curves": list(MODULATOR_CURVES),
        "color_sources": list(COLOR_SOURCES),
        "categories": list(CATEGORIES),
        "audio_sim_modes": list(SyntheticAudioGenerator.MODES),
    }
