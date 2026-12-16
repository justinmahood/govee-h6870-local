"""Internal playback programs. Binding has no device or ownership side effects."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import math
from typing import Literal

from ..rendering import Frame, Point3D
from ..rendering.audio import AudioState, SpatialMusicRenderer
from .animations import Animation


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
        return cls(render.sample, "optional" if render.accepts_audio else "none", animation=render)

    @classmethod
    def music(cls, render: SpatialMusicRenderer) -> Program:
        def sample(elapsed: float, audio: AudioState | None) -> Frame:
            assert audio is not None
            return render.render(audio, elapsed)

        return cls(sample, "required", render.observe, render.reset)


@dataclass(frozen=True, slots=True)
class TimedProgram:
    """A trusted factory for a finite direct program. No serialized cue format."""

    name: str
    duration: float
    compile: Callable[[Geometry], Sample]

    def bind(self, geometry: Geometry) -> Program:
        if (not isinstance(self.name, str) or not self.name.strip() or type(self.duration) not in (int, float)
                or not 0 < self.duration < math.inf):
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
