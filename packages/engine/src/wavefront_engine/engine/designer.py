"""Demand-driven preset previews for embedded applications and the Web UI."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
import inspect
import logging
import time
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from .._async import drain
from ..rendering import Point3D, RGB, generate_cone_spiral
from ..rendering.audio_features import AudioState
from ..rendering.composer import STARTER_TEMPLATES, EffectPreset, SyntheticAudioGenerator
from ..rendering.geometry import effect_coordinates
from .animations import PresetSampler, target_tuning
from ..rendering.audio import AudioEnvelope, RenderTuning
from .programs import Program
from .device_manager import ManagedDevice
from .display_definition import DisplayLayoutSnapshot
from .display_runtime import ManagedDisplay

if TYPE_CHECKING:
    from .runtime import EngineRuntime, RuntimeTarget

_LOGGER = logging.getLogger(__name__)
DEFAULT_PREVIEW_PIXELS = 250
LiveAudio = Callable[[], tuple[str, AudioState]]


@dataclass(frozen=True, slots=True)
class DesignerFrame:
    """One preview in physical member order and the audio sampled for that frame."""

    pixels: tuple[RGB, ...]
    audio: AudioState
    audio_source: str
    output_disabled: Literal["off", "unavailable"] | None = None


@dataclass(frozen=True, slots=True)
class _Settings:
    target: RuntimeTarget | None = None
    live_output: bool = False
    paused: bool = False
    speed: float = 50.0
    audio_mode: str = "beat_120"
    bpm: float = 120.0
    manual: dict[str, float] = field(default_factory=lambda: {
        "bass": 0.5, "mids": 0.4, "highs": 0.35, "loudness": 0.45,
    })


def _number(value: Any, name: str, low: int, high: int) -> float:
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"Expected {name} between {low} and {high}")
    return float(value)


def _parse_changes(engine: EngineRuntime, values: Mapping[str, Any]) -> tuple[dict[str, Any], EffectPreset | None]:
    from .runtime import RuntimeTarget

    if not isinstance(values, Mapping):
        raise ValueError("Expected Designer settings")
    changes = dict(values)
    if changes.keys() - {"target", "preset", "live_output", "paused", "speed", "audio_mode", "bpm", "manual"}:
        raise ValueError("Unknown Designer setting")
    target = changes.get("target")
    if target is not None and (not isinstance(target, RuntimeTarget) or target._engine is not engine):
        raise ValueError("Expected a target from this engine")
    for flag in ("live_output", "paused"):
        if flag in changes and type(changes[flag]) is not bool:
            raise ValueError(f"Expected a boolean for {flag}")
    if "audio_mode" in changes and changes["audio_mode"] not in (*SyntheticAudioGenerator.MODES, "live"):
        raise ValueError("Unknown Designer audio mode")
    if "speed" in changes:
        changes["speed"] = _number(changes["speed"], "speed", 0, 100)
    if "bpm" in changes:
        changes["bpm"] = _number(changes["bpm"], "bpm", 60, 180)
    if "manual" in changes:
        levels = changes["manual"]
        if not isinstance(levels, Mapping) or levels.keys() - {"bass", "mids", "highs", "loudness"}:
            raise ValueError("Expected manual audio levels")
        changes["manual"] = {k: _number(v, k, 0, 1) for k, v in levels.items()}
    preset = None
    if "preset" in changes:
        raw = changes.pop("preset")
        if not isinstance(raw, Mapping):
            raise ValueError("Expected a preset object")
        try:
            preset = EffectPreset.from_dict(raw)
        except (TypeError, OverflowError, RecursionError) as exc:
            raise ValueError("Invalid preset values") from exc
    return changes, preset


def _geometry(target: ManagedDevice | ManagedDisplay) -> tuple[list[Point3D], list[RGB], DisplayLayoutSnapshot | None]:
    if isinstance(target, ManagedDisplay):
        layout = target.layout_snapshot()
        return layout.render_points(target.front_yaw_deg), target.active_palette_rgb(), layout
    return target.render_points(), target.active_palette_rgb(), None


class DesignerSession:
    """One preview with its own renderer, audio generator and optional output lease."""

    def __init__(
        self, engine: EngineRuntime, live_audio: LiveAudio | None, *, preview_pixels: int = DEFAULT_PREVIEW_PIXELS,
    ) -> None:
        if live_audio is not None and (not callable(live_audio) or inspect.iscoroutinefunction(live_audio)):
            raise ValueError("Expected a synchronous live_audio callback")
        self._engine = engine
        self._live_audio = live_audio
        self._synth = SyntheticAudioGenerator()
        self._fallback = generate_cone_spiral(preview_pixels)
        self._draft = PresetSampler(EffectPreset.from_dict(STARTER_TEMPLATES[0]), self._fallback)
        self._program = Program(self._draft.sample, "optional")
        self._settings = _Settings()
        self._source = f"designer:{uuid4()}"
        self._members: tuple[ManagedDevice, ...] = ()
        self._lock = asyncio.Lock()
        self._resumed = asyncio.Event()
        self._resumed.set()
        self._closed = False

    def _check_open(self) -> None:
        self._engine.require_running()
        if self._closed:
            raise RuntimeError("Designer session is closed")

    async def configure(self, values: Mapping[str, Any]) -> None:
        """Validate a partial update before replacing any settings or releasing output."""
        self._check_open()
        changes, preset = _parse_changes(self._engine, values)
        async with self._lock:
            self._check_open()
            previous = self._settings.target
            if "manual" in changes:
                changes["manual"] = {**self._settings.manual, **changes["manual"]}
            settings = replace(self._settings, **changes)
            switched = previous is not None and (
                settings.target is None or previous._target is not settings.target._target
            )
            if switched or settings.audio_mode != self._settings.audio_mode:
                self._draft.envelope = AudioEnvelope()
            if preset is not None:
                self._draft.renderer.update_preset(preset)
            self._settings = settings
            if settings.paused:
                self._resumed.clear()
            else:
                self._resumed.set()
            if self._members and (switched or settings.paused or not settings.live_output):
                await drain(asyncio.to_thread(self._release))

    def tap_beat(self) -> None:
        self._check_open()
        self._synth.tap_beat()

    def tap_downbeat(self) -> None:
        self._check_open()
        self._synth.tap_downbeat()

    def _release(self, keep: tuple[ManagedDevice, ...] = ()) -> None:
        # A display can be edited or deleted after dispatch. Release the exact
        # recipients, even if their IDs now point at different registrations.
        previous, self._members = self._members, keep
        for device in previous:
            if device not in keep:
                try:
                    device.release_realtime_source(self._source)
                except Exception as exc:
                    # Still give the remaining members a chance to restore.
                    _LOGGER.warning("Designer restore failed for %s: %s", device.id, exc)

    def _render(self, now: float, source: str, audio: AudioState) -> DesignerFrame:
        settings = self._settings
        handle = settings.target
        points = self._fallback
        palette: list[RGB] = []
        layout = None
        if handle is not None:
            try:
                points, palette, layout = handle._locked(_geometry)
            except KeyError:
                handle = None

        # Rendering can take longer than a frame period. Leave inventory and
        # target locks free and recheck registration before any actual write.
        self._draft.points = effect_coordinates(points or self._fallback)
        self._draft.colors = palette
        self._draft.speed = settings.speed
        self._draft.tuning = target_tuning(handle._target) if handle else RenderTuning()
        pixels = self._program.sample(now, audio)
        if layout is not None and layout.devices:
            pixels = layout.to_physical_frame(pixels)

        def deliver(target: ManagedDevice | ManagedDisplay) -> bool:
            if isinstance(target, ManagedDisplay):
                assert layout is not None
                if layout.devices != target.members():
                    # The next frame will use the new layout.
                    return True
                members = tuple(layout.devices)
            else:
                members = (target,)
            if not any(member.on for member in members):
                return False
            if not self._closed and self._engine.running:
                if members != self._members:
                    self._release(members)
                label = f"Designer: {self._draft.renderer.preset.name}"
                if isinstance(target, ManagedDisplay):
                    target.push_designer_frame(pixels, label, self._source, layout=layout)
                else:
                    try:
                        target.push_designer_frame(pixels, label, self._source)
                    except OSError as exc:
                        # As for display members, skip a failed write and try the next frame.
                        _LOGGER.debug("Designer frame skipped for %s: %s", target.id, exc)
            return True

        disabled: Literal["off", "unavailable"] | None = None
        if settings.live_output:
            if handle is None:
                disabled = "unavailable"
            else:
                try:
                    if not handle._locked(deliver):
                        disabled = "off"
                except KeyError:
                    disabled = "unavailable"
            if disabled:
                self._release()
                self._settings = replace(settings, live_output=False)
        return DesignerFrame(tuple(pixels), audio, source, disabled)

    def _sample_live(self) -> tuple[str, AudioState]:
        if self._live_audio is None:
            return "idle", AudioState()
        sample = self._live_audio()
        if inspect.iscoroutine(sample):
            sample.close()
        if (not isinstance(sample, tuple) or len(sample) != 2
                or not isinstance(sample[0], str) or not isinstance(sample[1], AudioState)):
            raise ValueError("live_audio must return a source name and AudioState")
        return sample[0], deepcopy(sample[1])

    async def frames(self) -> AsyncIterator[DesignerFrame]:
        """Pull frames at up to 25 FPS. A paused session waits without rendering."""
        while self._engine.running and not self._closed:
            self._check_open()
            await self._resumed.wait()
            async with self._lock:
                if self._closed or not self._engine.running:
                    return
                settings = self._settings
                if settings.paused:
                    continue
                now = time.monotonic()
                if settings.audio_mode == "live":
                    source, audio = self._sample_live()
                else:
                    source = "synth"
                    audio = self._synth.sample(settings.audio_mode, now, bpm=settings.bpm, manual=settings.manual)
                frame = await self._engine._call(lambda: self._render(now, source, audio))
            if self._closed or not self._engine.running:
                return
            yield frame
            if self._closed or not self._engine.running:
                return
            remaining = 0.04 - (time.monotonic() - now)
            if remaining > 0:
                await asyncio.sleep(remaining)

    async def _close(self) -> None:
        self._closed = True
        self._resumed.set()
        # The session lock includes the worker's cancellation drain. A lease
        # cannot be acquired after this final release.
        async with self._lock:
            if self._members:
                await asyncio.to_thread(self._release)
