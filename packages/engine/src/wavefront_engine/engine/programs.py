"""Internal playback programs. Binding has no device or ownership side effects."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from threading import TIMEOUT_MAX
from typing import Literal

from ..rendering import Frame, Point3D, RGB
from ..rendering.audio import AudioState, MusicEffectEngine, SpatialMusicRenderer
from ..rendering.composer import EffectPreset
from .animations import Animation
from .sources import PlaybackSettings


@dataclass(frozen=True, slots=True)
class Geometry:
    """Local and placed points share sample order. No physical registrations."""

    local: tuple[Point3D, ...]
    placed: tuple[Point3D, ...]
    spans: tuple[tuple[str, slice], ...]

    def span(self, display_id: str) -> slice:
        for key, span in self.spans:
            if key == display_id:
                return span
        raise ValueError("Program references a display outside the selection")


Sample = Callable[[float, AudioState | None], Frame]


@dataclass(frozen=True, slots=True)
class Program:
    """One renderer per playback. Writers share the sampled logical frame."""

    sample: Sample
    audio: Literal["none", "optional", "required"] = "none"
    observe: Callable[[AudioState, float], None] | None = None
    reset: Callable[[], None] | None = None
    animation: Animation | None = None
    duration: float | None = None

    @classmethod
    def effect(cls, render: Animation) -> Program:
        return cls(render.sample, "optional" if render.accepts_audio else "none",
                   reset=render.reset_audio if render.accepts_audio else None, animation=render)

    @classmethod
    def live_music(cls, renderer: MusicEffectEngine, points: list[Point3D], palette: list[RGB], *,
                   effect: str, preset: EffectPreset | None, speed: int, sensitivity: int,
                   smoothing: int, mood: str | None) -> Program:
        """Bind a live settings snapshot without losing this input's envelope."""
        def sample(elapsed: float, audio: AudioState | None) -> Frame:
            assert audio is not None
            return renderer.render(
                "3D Singing Tree" if mood else effect, audio, points, palette, elapsed,
                sensitivity=sensitivity / 100, smoothing=smoothing / 100, speed=float(speed),
                custom_preset=None if mood else preset, speech_mode=mood is not None,
                speech_mood=mood or "cheerful",
            )

        return cls(sample, "required")

    @classmethod
    def music(cls, render: SpatialMusicRenderer) -> Program:
        def sample(elapsed: float, audio: AudioState | None) -> Frame:
            assert audio is not None
            return render.render(audio, elapsed)

        return cls(sample, "required", render.observe, render.reset)


@dataclass(frozen=True, slots=True)
class BoundEffect:
    """Pinned renderer, its controls and the input it accepts."""

    program: Program
    settings: PlaybackSettings
    origin_id: str | None = None

    def validate_audio(self, provider: str | None) -> None:
        if self.program.audio == "required" and provider is None:
            raise ValueError("This effect requires an audio input")
        if self.program.audio == "none" and provider is not None:
            raise ValueError("This effect does not accept audio")


@dataclass(frozen=True, slots=True)
class TimedProgram:
    """A trusted factory for a finite direct program. No serialized cue format."""

    name: str
    duration: float
    compile: Callable[[Geometry], Sample]

    def bind(self, geometry: Geometry) -> Program:
        if (not isinstance(self.name, str) or not self.name.strip() or type(self.duration) not in (int, float)
                or not 0 < self.duration <= TIMEOUT_MAX):
            raise ValueError("Provide a name and a positive finite program duration")
        render = self.compile(geometry)
        if not callable(render):
            raise ValueError("Expected a bound program sampler")

        def sample(elapsed: float, audio: AudioState | None) -> Frame:
            frame = render(elapsed, audio)
            if len(frame) != len(geometry.placed):
                raise ValueError("Expected one color per program sample")
            return frame

        return Program(sample, duration=self.duration)
