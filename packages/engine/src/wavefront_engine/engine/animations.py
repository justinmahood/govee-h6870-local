"""Effect settings shared by local previews and the engine's playback clock."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Sequence

from ..rendering import PALETTES, Point3D, RGB
from ..rendering.audio import AudioEnvelope, RenderTuning
from ..rendering.audio_features import AudioState
from ..rendering.composer import ComposedEffectRenderer, EffectPreset
from ..rendering.geometry import effect_coordinates, rotate_points_z
from ..rendering.spatial import STREAM_EFFECTS, traveling_wave
from .commands import MAX_CUSTOM_COLORS, custom_color

if TYPE_CHECKING:
    from .device_manager import ManagedDevice
    from .display_runtime import ManagedDisplay

WAVE = "Wave · 1 m/s"
# Keep the familiar first choices and include the rest of the stream registry.
STREAM_NAMES = tuple(dict.fromkeys(("3D: Spin", "3D: Rings", "Stream: Rainbow", *STREAM_EFFECTS)))
FIXED_COLORS = ("3D: Aurora", "3D: Campfire", "3D: Matrix", "3D: Snow", "3D: Storm", "Stream: Fire",
                "Stream: Sync Beat")


@dataclass(frozen=True, slots=True)
class EffectStyle:
    """Immutable settings detached from the caller before playback."""

    speed: int = 50
    palette: str = "Default"
    custom: tuple[RGB, ...] = ()

    @classmethod
    def parse(cls, raw: dict | None) -> EffectStyle:
        if raw is None:
            return cls()
        if not isinstance(raw, dict) or raw.keys() - {"speed", "palette", "custom_colors"}:
            raise ValueError("Expected speed, palette or custom_colors in style")
        speed = raw.get("speed", 50)
        if type(speed) is not int or not 0 <= speed <= 100:
            raise ValueError("Speed must be an integer between 0 and 100")
        name = raw.get("palette", "Default")
        if not isinstance(name, str) or name not in PALETTES:
            raise ValueError("Unknown palette")
        colors = raw.get("custom_colors", [])
        if not isinstance(colors, list) or len(colors) > MAX_CUSTOM_COLORS:
            raise ValueError(f"Choose up to {MAX_CUSTOM_COLORS} custom colors")
        if colors and name != "Default":
            raise ValueError("Choose a named palette or custom colors")
        return cls(speed, name, tuple(tuple(custom_color(c)) for c in colors))

    def as_dict(self) -> dict[str, Any]:
        return {"speed": self.speed, "palette": self.palette, "custom_colors": [list(c) for c in self.custom]}

    @property
    def colors(self) -> tuple[RGB, ...]:
        return self.custom or PALETTES[self.palette]


def apply_style(target: ManagedDisplay | ManagedDevice, cmd: dict[str, Any]) -> EffectStyle | None:
    """Resolve a normalized command against the active style or the idle defaults."""
    playing = target._stream_style if target.mode == "stream" else None
    if cmd.get("on") is False or cmd.keys() & {"scene", "rgb", "kelvin", "stop_effect"}:
        playing = None
    if not playing and "effect" not in cmd and not cmd.keys() & {"custom_colors", "palette", "speed"}:
        return None
    default = playing or EffectStyle(target.speed, target.palette, tuple(map(tuple, target.custom_colors)))
    colors = cmd.get("custom_colors", () if "palette" in cmd else default.custom)
    style = EffectStyle(cmd.get("speed", default.speed), cmd.get("palette", default.palette), tuple(map(tuple, colors)))
    if "effect" in cmd:
        return style
    if playing:
        target._stream_style = style
        return style
    target.speed, target.palette = style.speed, style.palette
    target.custom_colors = [list(c) for c in style.custom]
    return None


def target_tuning(target: ManagedDisplay | ManagedDevice) -> RenderTuning:
    # Frame callbacks must not acquire inventory or driver locks.
    return RenderTuning(target.front_yaw_deg, target.music_sensitivity, target.music_smoothing)


class PresetSampler:
    """The same normalized canvas and layer state for drafts and saved effects."""

    def __init__(self, preset: EffectPreset, points: Sequence[Point3D]) -> None:
        self.renderer = ComposedEffectRenderer(preset)
        self.points = effect_coordinates(points)
        self.colors: Sequence[RGB] = ()
        self.speed = 50.0
        self.tuning = RenderTuning()
        self.envelope = AudioEnvelope()

    def sample(self, t: float, audio: AudioState | None) -> list[RGB]:
        if audio is not None:
            audio = self.envelope.shape(audio, self.tuning.gain, self.tuning.smoothing)
        return self.renderer.render(self.points, t, palette=self.colors, speed_pct=self.speed, audio=audio)


class Animation:
    """One stateful renderer. Stream callbacks read new settings without losing phase."""

    def __init__(self, points: tuple[Point3D, ...], effect: str, style: EffectStyle,
                 speed_mps: float | None = None, preset: EffectPreset | None = None,
                 tuning: Callable[[], RenderTuning] = RenderTuning) -> None:
        self._base = points
        self._tuning = tuning
        self._yaw = tuning().front_yaw_deg
        if self._yaw:
            points = tuple(rotate_points_z(list(points), self._yaw))
        self.effect = effect
        self.style = style
        self.speed_mps = speed_mps
        self.name = preset.name if preset else effect
        self._geometry: list[Point3D] = []
        self._composed: PresetSampler | None = None
        if effect == WAVE:
            speed = 1.0 if speed_mps is None else speed_mps
            if type(speed) not in (int, float) or not 0 < speed <= 100:
                raise ValueError("Wave speed must be positive and at most 100 m/s")
            self.speed_mps = speed
            self.name = f"Wave · {speed:g} m/s"
            self._render = traveling_wave(points, speed, palette=style.colors)
        elif speed_mps is not None:
            raise ValueError("Only Wave takes a speed in meters per second")
        elif preset:
            self._composed = PresetSampler(preset, points)
            self._geometry = self._composed.points
        elif isinstance(effect, str) and effect in STREAM_EFFECTS:
            self._geometry = geometry = list(points) if effect in ("3D: Spin", "3D: Rings") else effect_coordinates(points)
            self._render = STREAM_EFFECTS[effect](geometry, lambda: self.style.speed, lambda: self.style.colors)
        else:
            raise ValueError("Unknown animation or outdated Designer preset. Refresh the effect list.")

    def orient(self, points: list[Point3D], yaw: int) -> None:
        """Keep the same renderer and time origin while updating its local coordinates."""
        rotated = rotate_points_z(points, yaw)
        if self.effect == WAVE:
            self._render = traveling_wave(rotated, self.speed_mps, palette=self.style.colors)
            return
        self._geometry[:] = (rotated if self.effect in ("3D: Spin", "3D: Rings")
                             else effect_coordinates(rotated))

    @property
    def accepts_audio(self) -> bool:
        return self._composed is not None

    def reset_audio(self) -> None:
        if self._composed is not None:
            self._composed.envelope = AudioEnvelope()

    def sample(self, t: float, audio: AudioState | None = None) -> list[RGB]:
        tuning = self._tuning()
        if tuning.front_yaw_deg != self._yaw:
            self._yaw = tuning.front_yaw_deg
            self.orient(list(self._base), self._yaw)
        if self._composed is not None:
            self._composed.tuning = tuning
            self._composed.colors = self.style.colors
            self._composed.speed = self.style.speed
            return self._composed.sample(t, audio)
        return self._render(t)

    def __call__(self, t: float) -> list[RGB]:
        return self.sample(t)


class LocalAnimation:
    """Pin the effect and layout. Apply live style and yaw on the next sampled tick."""

    def __init__(self, points: list[Point3D], effect: str, preset: EffectPreset | None,
                 controls: Callable[[], tuple[int, EffectStyle]]) -> None:
        self._points = points
        self._controls = controls
        self._yaw, style = controls()
        self.animation = Animation(tuple(rotate_points_z(points, self._yaw)), effect, style, preset=preset)

    def __call__(self, t: float) -> list[RGB]:
        yaw, self.animation.style = self._controls()
        if yaw != self._yaw:
            self.animation.orient(self._points, yaw)
            self._yaw = yaw
        return self.animation(t)
