"""Validate a light command before the strand or display changes any state."""

from __future__ import annotations

import re
from typing import Any, Protocol

from ..devices import DeviceCapabilities
from ..rendering import PALETTES
from ..rendering.audio import MUSIC_VISUALIZERS
from ..rendering.geometry import normalize_yaw_deg
from ..rendering.spatial import STREAM_EFFECTS
from .arbiter import SYNC_POLICIES
from .presets import PresetStore

MAX_CUSTOM_COLORS = 15

_LIMITS = {
    "brightness": (1, 100),
    "speed": (0, 100),
    "music_sensitivity": (10, 300),
    "music_smoothing": (0, 95),
}
_FLAGS = {"on", "stop_effect", "ddp_enabled", "music_sync_enabled"}
_FIELDS = _FLAGS | set(_LIMITS) | {
    "kelvin", "stream_fps", "front_yaw_deg", "rgb", "custom_colors", "palette",
    "sync_source", "music_visualizer", "effect", "scene",
}


class OnboardScenes(Protocol):
    """Scene lookups used by commands, controls and inventory snapshots."""

    def find(self, query: str | int) -> dict[str, Any] | None: ...

    def favorite_labels(self) -> list[str]: ...

    def summary_list(self) -> list[dict[str, Any]]: ...


def _integer(value: Any, field: str) -> int:
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError(f"Expected an integer for {field}")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Expected an integer for {field}") from exc


def _rgb(value: Any) -> list[int]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError("Expected three RGB channels")
    channels = [_integer(c, "RGB") for c in value]
    if not all(0 <= c <= 255 for c in channels):
        raise ValueError("RGB channels must be between 0 and 255")
    return channels


def custom_color(value: Any) -> list[int]:
    if isinstance(value, str):
        code = value.strip().removeprefix("#")
        if not re.fullmatch(r"[0-9a-fA-F]{6}", code):
            raise ValueError("Expected a six-digit hex color")
        return list(bytes.fromhex(code))
    return _rgb(value)


def display_command(values: Any) -> dict[str, Any]:
    """The portable, whole-output subset shared by all display drivers."""
    if not isinstance(values, dict) or not values or values.keys() - {"on", "brightness", "rgb"}:
        raise ValueError("Choose power, brightness or RGB")
    if "on" in values and type(values["on"]) is not bool:
        raise ValueError("Expected a boolean for on")
    if values.get("on") is False and len(values) != 1:
        raise ValueError("Send power off separately")
    if "brightness" in values and (type(values["brightness"]) is not int or not 1 <= values["brightness"] <= 100):
        raise ValueError("Expected brightness from 1 to 100")
    command = values.copy()
    if "rgb" in values:
        rgb = values["rgb"]
        if not isinstance(rgb, (list, tuple)) or not all(type(c) is int for c in rgb):
            raise ValueError("Expected three integer RGB channels")
        command["rgb"] = _rgb(rgb)
    return command


def normalize_command(
    raw: dict[str, Any], *, catalog: OnboardScenes, presets: PresetStore, sync_source: str,
    capabilities: DeviceCapabilities | None,
) -> dict[str, Any]:
    """Return a fresh command with a resolved scene record or a stream name.

    Target-specific FPS limits remain with the pacers. A stop request may also
    carry an explicit solid color, as in WLED's switch to the Solid effect.
    """
    if not isinstance(raw, dict):
        raise ValueError("A light command must be a JSON object")
    cmd = raw.copy()
    for key in cmd:
        if key not in _FIELDS:
            raise ValueError(f"Unknown command field: {key}")
        if key in _FLAGS and not isinstance(cmd[key], bool):
            raise ValueError(f"Expected a boolean for {key}")
    for key, (lo, hi) in _LIMITS.items():
        if key in cmd:
            cmd[key] = max(lo, min(hi, _integer(cmd[key], key)))
    if "kelvin" in cmd:
        # A display with no registered members still validates command syntax
        # before reporting the skipped IDs. There is no range to clamp to.
        kelvin = _integer(cmd["kelvin"], "kelvin")
        if capabilities is not None:
            kelvin = capabilities.clamp_kelvin(kelvin)
        if kelvin is None:
            raise ValueError("This target does not support white temperature")
        cmd["kelvin"] = kelvin
    if "stream_fps" in cmd:
        cmd["stream_fps"] = _integer(cmd["stream_fps"], "stream_fps")
    if "front_yaw_deg" in cmd:
        try:
            # Preserve the documented reset for booleans and non-finite
            # values, but reject missing or non-numeric input.
            yaw = cmd["front_yaw_deg"]
            cmd["front_yaw_deg"] = 0 if isinstance(yaw, bool) else normalize_yaw_deg(float(yaw))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Expected a number for front_yaw_deg") from exc
    if "rgb" in cmd:
        cmd["rgb"] = _rgb(cmd["rgb"])
    if "custom_colors" in cmd:
        if not isinstance(cmd["custom_colors"], list):
            raise ValueError("Expected a list of custom colors")
        if len(cmd["custom_colors"]) > MAX_CUSTOM_COLORS:
            raise ValueError(f"Expected at most {MAX_CUSTOM_COLORS} custom colors")
        cmd["custom_colors"] = [custom_color(c) for c in cmd["custom_colors"]]
    if "palette" in cmd and (not isinstance(cmd["palette"], str) or cmd["palette"] not in PALETTES):
        raise ValueError("Unknown palette")
    if "music_visualizer" in cmd:
        name = cmd["music_visualizer"]
        if not isinstance(name, str) or (name not in MUSIC_VISUALIZERS and name not in presets.music_names()):
            raise ValueError("Unknown music visualizer")

    if "sync_source" in cmd:
        source = cmd["sync_source"]
        if not isinstance(source, str) or source.strip().lower() not in SYNC_POLICIES:
            raise ValueError("Unknown sync source")
        cmd["sync_source"] = source.strip().lower()
    else:
        for flag, source in (("ddp_enabled", "wled_ddp"), ("music_sync_enabled", "sendspin")):
            if cmd.get(flag):
                sync_source = cmd["sync_source"] = source
            elif flag in cmd and sync_source == source:
                sync_source = cmd["sync_source"] = "off"

    _resolve_effect(cmd, catalog, presets)
    if "scene" in cmd and capabilities is not None and not capabilities.onboard_scenes:
        raise ValueError("This target does not support onboard scenes")
    if sum(key in cmd for key in ("effect", "scene", "kelvin", "rgb")) > 1:
        raise ValueError("Choose a single effect, scene, white temperature or RGB color")
    return cmd


def resolve_stop(cmd: dict[str, Any], *, active: bool) -> None:
    """Resolve normalized Stop aliases before mutating preferences or hardware."""
    if not cmd.get("stop_effect"):
        return
    # HA sends on=true with effect Off. Only an explicit color or power-off
    # has replacement semantics. Preserve independent edits, e.g. brightness.
    if cmd.get("on") is True:
        del cmd["on"]
    if not active or cmd.keys() & {"rgb", "kelvin"} or cmd.get("on") is False:
        del cmd["stop_effect"]


def _resolve_effect(cmd: dict[str, Any], catalog: OnboardScenes, presets: PresetStore) -> None:
    if not cmd.get("stop_effect"):
        cmd.pop("stop_effect", None)
    if "effect" not in cmd and "scene" not in cmd:
        return
    if "effect" in cmd and "scene" in cmd:
        raise ValueError("Choose either effect or scene")
    explicit_scene = "scene" in cmd
    value = cmd.pop("scene" if explicit_scene else "effect")
    if value is None or (isinstance(value, str) and value.strip().lower() in ("", "none", "off")):
        cmd["stop_effect"] = True
        return
    if cmd.get("stop_effect"):
        raise ValueError("Cannot start and stop an effect together")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("Expected an effect name or a scene name or number")

    # A forwarded scene label must still mean the same scene if a user has
    # also given a preset that name. HA's effect picker can select either.
    if explicit_scene:
        scene = catalog.find(value)
        if scene is None:
            raise ValueError(f"Unknown scene: {value!r}")
        cmd["scene"] = scene
    elif value in STREAM_EFFECTS:
        cmd["effect"] = value
    elif (preset := presets.find_by_name(str(value))) and preset.category in ("stream", "both"):
        cmd["effect"] = preset.name
        cmd["stream_preset"] = preset
    elif (scene := catalog.find(value)) is not None:
        cmd["scene"] = scene
    else:
        raise ValueError(f"Unknown effect or scene: {value!r}")
