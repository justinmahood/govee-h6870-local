"""Project the source driving a light without changing its saved controls."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .animations import EffectStyle
from .arbiter import FrameSource

if TYPE_CHECKING:
    from .device_manager import ManagedDevice
    from .display_runtime import ManagedDisplay


@dataclass(frozen=True, slots=True)
class PlaybackSettings:
    effect: str
    label: str
    style: EffectStyle
    speed_mps: float | None


@dataclass(eq=False, slots=True)
class PlaybackSource:
    """Shared by the session's leases. Swap settings atomically under the session lock.

    A reader holding a device or display lock must never wait for a playback
    worker. Keep only immutable settings here, never a renderer or device handle.
    """

    target_id: str | None
    device_ids: frozenset[str]
    complete: bool
    settings: PlaybackSettings

    def matches(self, target_id: str, devices: list[ManagedDevice]) -> bool:
        return (self.complete and self.target_id == target_id
                and self.device_ids == {d.id for d in devices})


def effective_controls(target: ManagedDevice | ManagedDisplay, target_id: str,
                       devices: list[ManagedDevice]) -> dict[str, Any]:
    """Use the delivered frames, never a coincidentally identical set of members."""
    control, style = target._control.view(target_id, devices)
    controls: dict[str, Any] = {
        "mode": target.mode, "effect": target.effect, "speed": target.speed,
        "palette": target.palette, "custom_colors": [list(c) for c in target.custom_colors],
        "source": {"kind": "direct", "target_id": target_id},
        "control": control,
    }
    if style:
        controls.update(style.as_dict())
    requests = [d.frame_source for d in devices]
    request = requests[0] if requests else None
    device = target_id.startswith("device:")
    if control["mode"] == "idle" and any(requests):
        if not request or any(r != request for r in requests):
            control["mode"] = "mixed"
        else:
            control.update(mode="external", controller=request.kind,
                           owner_target_id=request.target_id or request.display_id,
                           effect=request.playback.settings.effect if request.playback else None,
                           execution="external_frames" if request.kind in ("ddp", "mapper", "designer")
                           else "wavefront")
    if any(r != request for r in requests):
        controls.update(source={"kind": "mixed", "target_id": None}, mode="mixed", effect="")
    elif request is not None:
        source = describe_source(request, target_id if device else None)
        controls["source"] = source
        playback = request.playback
        if playback is not None:
            if device or playback.matches(target_id, devices):
                settings = playback.settings
                controls.update(mode="music" if request.controller != "direct" else "stream",
                                effect=settings.label, **settings.style.as_dict())
                source.update(effect_id=settings.effect, speed_mps=settings.speed_mps)
            else:
                # A space, partial layout or another display owns these writers.
                controls.update(mode="shared", effect="")
        elif device and request.direct_style is not None:
            controls.update(request.direct_style.as_dict())
        elif not device:
            if request.display_id and request.display_id != target_id:
                controls.update(mode="shared", effect="")
            elif request.kind in ("designer", "mapper", "ddp") or not request.display_id:
                # Pixel inputs and calibration can bypass the display worker.
                controls.update(mode=devices[0].mode, effect=devices[0].effect)
    elif not device and devices and target.mode not in ("stream", "music"):
        # Portable color and power commands operate on members directly.
        # Their last state may differ from this display's saved preferences.
        active = {(d.mode, d.effect) for d in devices if d.on}
        if not active:
            controls.update(mode="off", effect="")
        elif len(active) == 1:
            mode, effect = next(iter(active))
            if mode in ("color", "white", "scene"):
                controls.update(mode=mode, effect=effect)
            else:
                controls.update(mode="shared", effect="", source={"kind": "direct", "target_id": None})
        else:
            controls.update(mode="mixed", effect="", source={"kind": "mixed", "target_id": None})
    return controls


def describe_source(request: FrameSource, device_id: str | None) -> dict[str, Any]:
    if request.playback:
        return {"kind": request.kind if request.controller != "direct" else "playback",
                "target_id": request.playback.target_id, "session_id": request.session_id}
    kind = "speech" if request.override == "speech" else request.kind
    return {"kind": "direct" if kind == "stream" else kind,
            "target_id": request.display_id or device_id}
