"""Multi-strand Govee H6870 controller, 30-50 FPS stream engine, and mode arbitrator."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import wraps
import json
import logging
from pathlib import Path
import threading
import time
from typing import Any, Callable, Concatenate, Literal, ParamSpec, TypeVar

from .._async import post_to_loop
from ..devices import DeviceCapabilities, DeviceDriver
from ..effects.calibration import triangulate_captures
from ..outputs import H6870Driver, VirtualDriver, supports_h6870_calibration
from ..protocol import GoveeLanClient, discover
from ..rendering import PALETTES, Frame, Point3D, RGB, check_frame_size, generate_cone_spiral, rotate_points_z
from ..rendering.audio import DEFAULT_VISUALIZER, MUSIC_VISUALIZERS, AudioState, MusicEffectEngine
from ..rendering.composer import ComposedEffectRenderer, EffectPreset
from ..rendering.geometry import normalize_yaw_deg
from ..rendering.spatial import STREAM_EFFECTS, export_xlights_xml
from .arbiter import SYNC_POLICIES, FrameArbiter, FrameSource
from .builtin_drivers import bind_builtin_drivers
from .camera_map import CalibrationConflictError, camera_metadata, decode_camera_map
from .commands import OnboardScenes, normalize_command
from .config import atomic_write_json
from .driver_registry import DriverDiscovery, DriverRegistry, close_after_failure, discovery_replies
from .events import EventBuffer
from .groups import GroupEdit, StrandGroup
from .pacing import FramePacer
from .presets import PresetStore
from .registration import (
    DriverConfig, copy_config, physical_config, plan_inventory, slugify_id as slugify_id,
    validate_device_entry as validate_device_entry, validate_device_metadata, virtual_config,
)
from .speech import SpeechOverride, new_speech_override, speech_mood
from .streaming import StreamEvent, StreamRunner, StreamStatus

_LOGGER = logging.getLogger(__name__)


# Discovery and status replies arrive on the same fixed UDP port.
_reply_lock = threading.Lock()

# A busy shared reply port must not turn an old edit into a delayed write.
_RECOVERY_WINDOW = 5.0


@dataclass
class _PendingSolid:
    """A sent color can be confirmed even when it has no retry left."""

    target: dict[str, Any]
    hardware_id: str | None
    deadline: float


@dataclass
class _CommandCheck:
    """Evidence for one explicit edit to an already-on H6870."""

    field: Literal["solid", "brightness"]
    previous: dict[str, Any]
    hardware_id: str | None
    deadline: float
    lease_id: int | None = None
    misses: int = 0

    def confirm_previous(self, prior: _PendingSolid, reported: dict[str, Any]) -> None:
        """Only a complete confirmation of the preceding solid can replace the baseline."""
        if (self.field == "solid" and self.hardware_id == prior.hardware_id
                and reported == prior.target and time.monotonic() <= prior.deadline):
            self.previous = reported

    def observe(self, reported: dict[str, Any], brightness: int, *, command: bool, final: bool) -> bool:
        """Count explicit misses of the requested color or DDP brightness."""
        if (not reported["on"] or reported.get("kelvin") != self.previous["kelvin"]
                or reported.get("rgb") != self.previous["rgb"]):
            return False
        if self.field == "brightness":
            # Only a repeated report of the same pre-edit brightness qualifies.
            if reported.get("brightness") != self.previous["brightness"]:
                return False
        elif reported.get("brightness") != brightness:
            # The first reply can still have the old brightness as well.
            return not final and reported.get("brightness") == self.previous.get("brightness")
        if command:
            self.misses += 1
        return True


def _validated_status(raw: dict[str, Any]) -> dict[str, Any]:
    """Check the whole driver observation before publishing any of it."""
    if not isinstance(raw, dict) or not isinstance(raw.get("on"), bool):
        raise ValueError("Expected a boolean power state")
    reported = {"on": raw["on"]}
    if "brightness" in raw:
        brightness = raw["brightness"]
        if type(brightness) is not int or not 1 <= brightness <= 100:
            raise ValueError("Expected brightness between 1 and 100")
        reported["brightness"] = brightness
    if "kelvin" in raw:
        kelvin = raw["kelvin"]
        if type(kelvin) is not int or kelvin < 0:
            raise ValueError("Expected a nonnegative white temperature")
        reported["kelvin"] = kelvin
    if "rgb" in raw:
        rgb = raw["rgb"]
        if not isinstance(rgb, (tuple, list)) or len(rgb) != 3 or any(
            type(c) is not int or not 0 <= c <= 255 for c in rgb
        ):
            raise ValueError("Expected three RGB channels between 0 and 255")
        reported["rgb"] = list(rgb)
    return reported


_Owner = TypeVar("_Owner", bound="H6870Device | DeviceManager")
_Params = ParamSpec("_Params")
_Result = TypeVar("_Result")


def serialized(
    method: Callable[Concatenate[_Owner, _Params], _Result],
) -> Callable[Concatenate[_Owner, _Params], _Result]:
    """Keep lease decisions, hardware transitions and state publication together."""
    @wraps(method)
    def locked(self: _Owner, /, *args: _Params.args, **kwargs: _Params.kwargs) -> _Result:
        with self._state_lock:
            return method(self, *args, **kwargs)
    return locked


class H6870Device:
    """Authoritative state machine & streaming worker for one Govee H6870 strand."""

    def __init__(
        self,
        device_id: str,
        ip: str,
        name: str,
        catalog: OnboardScenes,
        data_dir: Path,
        on_change: Callable[[H6870Device], None],
        sku: str = "H6870",
        reverse: bool = False,
        turns: float = 11.0,
        top_down: bool = False,
        default_fps: int = 30,
        max_fps: int = 50,
        preset_store: PresetStore | None = None,
        request_readback: Callable[[H6870Device], None] | None = None,
        *,
        driver: DeviceDriver | None = None,
        driver_config: DriverConfig | None = None,
    ) -> None:
        self.hardware_id: str | None = None
        self.id = device_id
        self.ip = ip
        self.name = name
        self.sku = sku
        self.catalog = catalog
        self.data_dir = data_dir
        self._on_change = on_change
        self.preset_store = preset_store or PresetStore(data_dir)
        self.turns = turns
        self.top_down = top_down
        self.max_fps = max(10, min(50, int(max_fps)))

        if driver_config is not None and driver is None:
            raise ValueError("driver_config requires an explicit driver")
        # Keep only registration-time fields. Name, address and geometry can change.
        self._driver_name = driver_config.driver if driver_config else None
        self._driver_options = driver_config.options if driver_config else {}
        self._output: DeviceDriver = driver if driver is not None else H6870Driver(GoveeLanClient(ip))
        if self._output.pixel_count != self.capabilities.pixel_count:
            raise ValueError("Driver frame size does not match device capabilities")
        self.reverse = reverse
        self._request_readback = request_readback if self.capabilities.status_readback else None
        self._readback_generation = 0
        self._readback_fields: set[str] = set()
        self._pending_solid: _PendingSolid | None = None
        self._command_check: _CommandCheck | None = None
        self._state_lock = threading.RLock()
        self._io_lock = threading.Lock()
        self._stream_pacer = FramePacer(max(5, min(self.max_fps, int(default_fps))))
        self._stream_thread: threading.Thread | None = None
        self._stream_status = StreamStatus()
        self._hw_brightness_dimmed: bool = False
        self._closed: bool = False

        # Authoritative state exposed to Home Assistant & Ingress UI
        # A write-only device is available immediately, but its first power-on
        # still needs to activate the output. Later commands can trust local state.
        self.on: bool = self.capabilities.status_readback
        self.brightness: int = 100
        self.mode: str = "color" if self.on else "off"
        self.rgb: list[int] = [255, 180, 100]
        self.kelvin: int = self.capabilities.clamp_kelvin(2700) or 2700
        self.effect: str = ""
        self._last_solid_mode: str = "color"  # color | white (target when stopping an effect)
        self._pre_off_mode: str = "color"
        self._pre_off_effect: str = ""
        self.speed: int = 50
        self.palette: str = "Default"
        self.custom_colors: list[list[int]] = []
        # Live audio/pixel sync priority: "off" | "sendspin" | "wled_ddp"
        #   - sendspin: Sendspin 3D visualizers win during music; DDP/WLED still allowed when idle
        #   - wled_ddp: Sendspin paused; external WLED/DDP/Art-Net has exclusive control
        #   - off:      blocks both automatic Sendspin and DDP/WLED takeover
        self.sync_source: str = "sendspin"
        self.ddp_enabled: bool = True
        self._arbiter = FrameArbiter(SYNC_POLICIES[self.sync_source])
        self.ddp_fps: float = 0.0
        self._ddp_frame_times: list[float] = []

        # Music Assistant (Sendspin) audio-reactive sync
        self.music_sync_enabled: bool = True
        self.music_visualizer: str = DEFAULT_VISUALIZER
        self.music_sensitivity: int = 100   # 10..300%
        self.music_smoothing: int = 35      # 0..95%
        self._music_engines: dict[str, MusicEffectEngine] = {}
        self._speech_override: SpeechOverride | None = None
        self._manual_off = False
        self._owner: str | None = None
        self._baseline: dict[str, Any] | None = None
        self._last_live_frame: float = 0.0

        # 3D coordinates (camera map if present, else parametric cone spiral)
        self._captures: list[dict[str, Any]] = []
        self._calibration_revision = 0
        self._map_meta: dict[str, Any] = {}
        self.has_camera_map: bool = False
        self.front_yaw_deg: int = 0
        self.points_3d: list[Point3D] = self._load_points_3d()

        # Sync initial state from device if reachable
        self.reachable = not self.capabilities.status_readback
        self.last_seen: str | None = None
        self.reported_state: dict[str, Any] = {}
        self._missed_polls = 0
        self._settings_file = data_dir / f"settings_{device_id}.json"
        if self._settings_file.is_file():
            try:
                settings = json.loads(self._settings_file.read_text(encoding="utf-8"))
                if isinstance(settings, dict):
                    self._set_sync_source(settings.get("sync_source", "sendspin"), persist=False)
                    if "front_yaw_deg" in settings:
                        self.front_yaw_deg = self._normalize_yaw_deg(settings["front_yaw_deg"])
            except (OSError, ValueError, OverflowError) as exc:
                _LOGGER.warning("Could not read preferences for %s: %s", self.id, exc)
        self.poll_status_once(initial=True)

    @staticmethod
    def _normalize_yaw_deg(raw: Any) -> int:
        return normalize_yaw_deg(raw)

    def _save_preferences(self) -> None:
        atomic_write_json(
            self._settings_file,
            {"sync_source": self.sync_source, "front_yaw_deg": self.front_yaw_deg},
        )

    @property
    def driver_type(self) -> str:
        if self._driver_name is not None:
            return self._driver_name
        if isinstance(self._output, VirtualDriver):
            return "virtual"
        return "h6870" if isinstance(self._output, H6870Driver) else "custom"

    @serialized
    def virtual_frame(self) -> tuple[RGB, ...]:
        if self.driver_type != "virtual" or not isinstance(self._output, VirtualDriver) or self._closed:
            raise ValueError("Only active virtual devices expose a frame")
        with self._io_lock:
            return self._output.last_frame

    @property
    def capabilities(self) -> DeviceCapabilities:
        return self._output.capabilities

    @property
    def reverse(self) -> bool:
        return self._output.reverse

    @reverse.setter
    def reverse(self, reverse: bool) -> None:
        self._output.reverse = bool(reverse)

    def render_points(self) -> list[Point3D]:
        """Return 3D points rotated by ``front_yaw_deg`` so directional 3D effects face the user."""
        return rotate_points_z(self.points_3d, self.front_yaw_deg)

    @property
    def map_file(self) -> Path:
        return self.data_dir / f"map_{self.id}.json"

    def _load_points_3d(self) -> list[Point3D]:
        if self.map_file.is_file():
            try:
                data = json.loads(self.map_file.read_text(encoding="utf-8"))
                points, self._map_meta = decode_camera_map(data, self._output.pixel_count)
                self.has_camera_map = True
                return points
            except Exception as exc:
                _LOGGER.warning("Failed loading camera map %s: %s", self.map_file, exc)
        self.has_camera_map = False
        self._map_meta = {}
        return generate_cone_spiral(self._output.pixel_count, turns=self.turns, top_down=self.top_down)

    def _queue_readback(self, *fields: str, confirm_solid: bool = False) -> None:
        if not self.capabilities.status_readback:
            return
        # Even a standalone device with no scheduler must supersede old reads.
        self._readback_generation += 1
        self._command_check = None
        self._pending_solid = None
        if confirm_solid and self.driver_type == "h6870" and self.sku.upper() == "H6870":
            white = self.mode == "white"
            target = {
                "on": True, "brightness": self.brightness,
                "kelvin": self.kelvin if white else 0,
                "rgb": [0, 0, 0] if white else list(self.rgb),
            }
            self._pending_solid = _PendingSolid(target, self.hardware_id, time.monotonic() + _RECOVERY_WINDOW)
        # Coalesce a burst of edits without retrying unrelated external changes.
        if not self.on and "on" in fields:
            self._readback_fields.clear()
        self._readback_fields.update(fields)
        if self._request_readback:
            self._request_readback(self)

    @serialized
    def _recover_command(self, generation: int, active: Callable[[], bool]) -> None:
        """Only maintenance can authorize a write, after releasing the shared reply port."""
        if generation != self._readback_generation:
            return
        check, self._command_check = self._command_check, None
        if (check is None or check.misses < 2 or self._closed or not self.on or self._manual_off
                or self.hardware_id != check.hardware_id or not isinstance(self._output, H6870Driver)):
            return
        with self._io_lock:
            if time.monotonic() > check.deadline or not active():
                return
            if check.field == "brightness":
                if (self.mode != "ddp" or self._owner != "ddp" or check.lease_id is None
                        or self._arbiter.active_lease_id("ddp") != check.lease_id):
                    return
                self._output.set_brightness(self.brightness)
            else:
                if self._owner is not None or self.mode not in ("color", "white"):
                    return
                kelvin = self.kelvin if self.mode == "white" else 0
                r, g, b = self.rgb
                rgb = (0, 0, 0) if kelvin else (r, g, b)
                if not self._output.resend_color(rgb, kelvin=kelvin):
                    return
        # Verify the extra packet without arming another recovery.
        self._queue_readback(check.field, confirm_solid=check.field == "solid")

    def _matches_command(self, reported: dict[str, Any]) -> bool:
        # Only power is mandatory. White replies can carry placeholder RGB,
        # and a scene or live source has no single expected solid color.
        fields = self._readback_fields
        if "on" in fields and reported["on"] != self.on:
            return False
        if "brightness" in fields and reported.get("brightness", self.brightness) != self.brightness:
            return False
        if "solid" not in fields:
            return True
        if self.mode == "white":
            return reported.get("kelvin", self.kelvin) == self.kelvin
        if self.mode == "color":
            white = self.capabilities.kelvin_range is not None and reported.get("kelvin", 0) != 0
            return not white and reported.get("rgb", self.rgb) == self.rgb
        return True

    def poll_status_once(
        self, *, initial: bool = False, after_command: bool = False, address_changed: bool = False,
        final_attempt: bool = False, expected_generation: int | None = None,
    ) -> bool | None:
        """Publish actual observations. Return False for a command that needs another read."""
        if self._closed or not self.capabilities.status_readback or (not initial and self.mode == "mapper"):
            return
        generation = self._readback_generation
        if expected_generation is not None and generation != expected_generation:
            return
        # Waiting for a UDP reply must not stall frame delivery.
        with _reply_lock:
            with self._state_lock:
                if self._closed or (not initial and self.mode == "mapper"):
                    return
                if generation != self._readback_generation:
                    # A discovery scan or another strand may have held the port
                    # through the start of a newer command's settling window.
                    if address_changed:
                        self._notify()
                    return
                pending = self._pending_solid if after_command else None
            try:
                reported = _validated_status(self._output.read_status())
            except (OSError, ValueError, TypeError, KeyError, OverflowError):
                reported = None

            with self._state_lock:
                if self._closed:
                    return
                if generation != self._readback_generation:
                    # The shared reply lock means the new command hasn't polled
                    # yet. Never publish a superseded reply or count it as a miss.
                    current = self._command_check
                    if (generation + 1 == self._readback_generation and current is not None
                            and pending is not None and reported is not None):
                        current.confirm_previous(pending, reported)
                    if address_changed:
                        self._notify()
                    return
                if reported is None:
                    if after_command:
                        if final_attempt:
                            self._command_check = None
                            self._pending_solid = None
                            self._readback_fields.clear()
                        return False
                    self._missed_polls += 1
                    if self._missed_polls >= 3 and self.reachable:
                        self.reachable = False
                        self._notify()
                    elif address_changed:
                        self._notify()
                    return
                changed = not self.reachable or self.reported_state != reported
                self._missed_polls = 0
                self.reachable = True
                self.last_seen = datetime.now(timezone.utc).isoformat(timespec="seconds")
                self.reported_state = reported
                if self._command_check is not None and not self._command_check.observe(
                    reported, self.brightness, command=after_command, final=final_attempt,
                ):
                    self._command_check = None
                if initial:
                    self.on = reported["on"]
                    self.brightness = reported.get("brightness", self.brightness)
                    self.rgb = reported.get("rgb", self.rgb)
                    kelvin = reported.get("kelvin", 0)
                    white = self.capabilities.clamp_kelvin(kelvin) if kelvin > 0 else None
                    self._last_solid_mode = "white" if white is not None else "color"
                    if white is not None:
                        self.kelvin = white
                    self._pre_off_mode = self._last_solid_mode
                    self.mode = self._last_solid_mode if self.on else "off"
                elif changed or address_changed:
                    self._notify()
                if after_command:
                    settled = self._matches_command(reported)
                    if settled:
                        self._command_check = None
                    if settled or final_attempt:
                        self._pending_solid = None
                        self._readback_fields.clear()
                    return settled

    def _set_address(self, ip: str) -> None:
        with _reply_lock, self._state_lock, self._io_lock:
            if self._closed:
                return
            self._output.update_address(ip)
            self._command_check = None
            self._pending_solid = None
            self.ip = ip
            self._missed_polls = 0

    def update_address(self, ip: str) -> None:
        self._set_address(ip)
        if self.capabilities.status_readback:
            self.poll_status_once(address_changed=True)
        else:
            self._notify()

    def _notify(self) -> None:
        self._on_change(self)

    def active_palette_rgb(self) -> list[RGB]:
        if self.custom_colors:
            return [(c[0], c[1], c[2]) for c in self.custom_colors]
        return list(PALETTES.get(self.palette, []))

    def stream_effect_names(self) -> list[str]:
        return [*STREAM_EFFECTS.keys(), *self.preset_store.stream_names()]

    def music_visualizer_names(self) -> list[str]:
        return [*MUSIC_VISUALIZERS, *self.preset_store.music_names()]

    def effect_list(self) -> list[str]:
        """Unified HA LightEntity effect list: 3D/2D streams + custom presets + curated favorites."""
        favorites = self.catalog.favorite_labels() if self.capabilities.onboard_scenes else []
        return [*self.stream_effect_names(), *favorites]

    @serialized
    def to_dict(self) -> dict[str, Any]:
        mood = self.active_speech_mood()
        return {
            "id": self.id,
            "name": self.name,
            "ip": self.ip,
            "sku": self.sku,
            "driver": self.driver_type,
            "capabilities": self.capabilities.to_dict(),
            "reachable": self.reachable,
            "last_seen": self.last_seen,
            "reported_state": dict(self.reported_state),
            "on": self.on,
            "brightness": self.brightness,
            "mode": self.mode,
            "rgb": self.rgb,
            "kelvin": self.kelvin,
            "effect": self.effect,
            "speed": self.speed,
            "palette": self.palette,
            "custom_colors": self.custom_colors,
            "stream_fps": self.stream_fps,
            "stream_error_count": self._stream_status.errors,
            "last_stream_error": self._stream_status.last_error,
            "sync_source": self.sync_source,
            "ddp_enabled": self.ddp_enabled,
            "ddp_fps": round(self.ddp_fps, 1),
            "music_sync_enabled": self.music_sync_enabled,
            "music_visualizer": self.music_visualizer,
            "music_visualizers": self.music_visualizer_names(),
            "music_sensitivity": self.music_sensitivity,
            "music_smoothing": self.music_smoothing,
            "speech_active": mood is not None,
            "speech_mood": mood or "",
            "has_camera_map": self.has_camera_map,
            "front_yaw_deg": self.front_yaw_deg,
            "reverse": self.reverse,
            "turns": self.turns,
            "top_down": self.top_down,
            "effects": self.effect_list(),
            "stream_effects": self.stream_effect_names(),
            "palettes": list(PALETTES.keys()),
        }

    # ---------- Stream Lifecycle ----------

    @property
    def stream_fps(self) -> int:
        return self._stream_pacer.fps

    @stream_fps.setter
    @serialized
    def stream_fps(self, value: int) -> None:
        self._stream_pacer.fps = max(5, min(self.max_fps, int(value)))

    def _stop_stream(self) -> None:
        if self._stream_thread and self._stream_thread.is_alive():
            self._stream_pacer.stop()
            self._stream_thread.join(timeout=1.5)
            if self._stream_thread.is_alive() and self._io_lock.locked():
                raise TimeoutError("Stream worker is still writing to the controller")
        self._stream_thread = None

    def _start_stream(self, effect_name: str, *, preset: EffectPreset | None = None) -> None:
        self._stop_stream()
        base_pts = list(self.points_3d)
        last_yaw = self.front_yaw_deg
        live_pts = rotate_points_z(base_pts, last_yaw)
        if effect_name in STREAM_EFFECTS:
            builder = STREAM_EFFECTS[effect_name]
            renderer = builder(live_pts, lambda: float(self.speed), self.active_palette_rgb)
        else:
            preset = preset or self.preset_store.find_by_name(effect_name)
            if preset is None or preset.category not in ("stream", "both"):
                raise ValueError(f"Unknown stream effect: {effect_name!r}")
            comp = ComposedEffectRenderer(preset)

            def renderer(elapsed: float) -> list[RGB]:
                latest = self.preset_store.get(preset.id)
                if (latest is not None and latest is not comp.preset and latest.name == effect_name
                        and latest.category in ("stream", "both")):
                    comp.update_preset(latest)
                return comp.render(
                    live_pts,
                    elapsed,
                    palette=self.active_palette_rgb(),
                    speed_pct=float(self.speed),
                )

        pacer = self._stream_pacer = FramePacer(self.stream_fps)

        def publish(event: StreamEvent) -> None:
            if self._closed or self._stream_pacer is not pacer:
                return
            if event != "running" and self._owner is None and self.mode == "stream":
                self.effect = ""
                self.mode = self._last_solid_mode
                try:
                    self._write_solid_color()
                except OSError as exc:
                    self._stream_status.last_error = f"{self._stream_status.last_error}. Restore failed: {exc}"
                    _LOGGER.warning("Could not restore %s after stream failure: %s", self.id, exc)
                self._queue_readback("on", "brightness", "solid")
            self._notify()

        def step(elapsed: float) -> float:
            nonlocal last_yaw
            cur_yaw = self.front_yaw_deg
            if cur_yaw != last_yaw:
                live_pts[:] = rotate_points_z(base_pts, cur_yaw)
                last_yaw = cur_yaw
            leds = renderer(elapsed)
            with self._io_lock:
                if not pacer.stopped:
                    self._output.ensure_stream(self.brightness)
                    if not pacer.stopped:
                        self._output.write_frame(leds)
            return 0.0

        runner = StreamRunner(pacer, self._state_lock, publish)
        self._stream_status = runner.status
        self._stream_thread = threading.Thread(target=runner.run, args=(step,), name=f"stream-{self.id}", daemon=True)
        self._stream_thread.start()

    # ---------- High-Level Commands ----------

    def _set_sync_source(self, source: str, *, persist: bool = True) -> None:
        src = str(source).strip().lower()
        if src not in SYNC_POLICIES:
            return
        if persist and self.sync_source != src:
            self.sync_source = src
            self._save_preferences()
        else:
            self.sync_source = src
        self.music_sync_enabled = src == "sendspin"
        self.ddp_enabled = src in ("sendspin", "wled_ddp")
        self._arbiter.set_policy(SYNC_POLICIES[src])
        if not self.ddp_enabled:
            self.ddp_fps = 0.0
        self.expire_source()

    @serialized
    def apply_member_command(self, cmd: dict[str, Any]) -> bool:
        """Distinguish a strand closed during group dispatch from a completed write."""
        if self._closed:
            return False
        self.apply_command(cmd)
        return True

    @serialized
    def apply_command(self, cmd: dict[str, Any]) -> dict[str, Any]:
        """Apply a unified state/control command dict from HA or Ingress UI."""
        if self._closed:
            return self.to_dict()
        cmd = normalize_command(
            cmd, catalog=self.catalog, presets=self.preset_store, sync_source=self.sync_source,
            capabilities=self.capabilities,
        )
        try:
            return self._apply_validated_command(cmd)
        except OSError:
            # A multi-write command can fail after changing brightness or
            # retiring a local worker. Publish what actually completed.
            if self.mode == "stream" and self._owner is None and (
                self._stream_pacer.stopped or not (self._stream_thread and self._stream_thread.is_alive())
            ):
                self.mode = self._last_solid_mode if self.on else "off"
                self.effect = ""
            self._queue_readback("on", "brightness", "solid")
            self._notify()
            raise

    def _apply_validated_command(self, cmd: dict[str, Any]) -> dict[str, Any]:
        self._command_check = None
        was_solid = self.on and self._owner is None and self.mode in ("color", "white")
        if "sync_source" in cmd:
            self._set_sync_source(cmd["sync_source"])
        if "music_visualizer" in cmd:
            self.music_visualizer = cmd["music_visualizer"]
            if self.mode == "music":
                prefix = "WLED Sync" if self.effect.startswith("WLED Sync:") else "Music"
                self.effect = f"{prefix}: {self.music_visualizer}"
        if "music_sensitivity" in cmd:
            self.music_sensitivity = cmd["music_sensitivity"]
        if "music_smoothing" in cmd:
            self.music_smoothing = cmd["music_smoothing"]
        if "stream_fps" in cmd:
            self.stream_fps = cmd["stream_fps"]
        if "speed" in cmd:
            self.speed = cmd["speed"]
        if "front_yaw_deg" in cmd and cmd["front_yaw_deg"] != self.front_yaw_deg:
            self.front_yaw_deg = cmd["front_yaw_deg"]
            self._save_preferences()
        if "palette" in cmd:
            self.palette = cmd["palette"]
            self.custom_colors = []
        if "custom_colors" in cmd:
            self.custom_colors = cmd["custom_colors"]

        # Power OFF takes immediate priority
        if cmd.get("on") is False:
            if self._baseline and self._baseline["on"]:
                self._pre_off_mode = self._baseline["mode"]
                self._pre_off_effect = self._baseline["effect"]
            elif self.on and self.mode in ("color", "white", "scene", "stream"):
                self._pre_off_mode = self.mode
                self._pre_off_effect = self.effect
            self._stop_stream()
            with self._io_lock:
                self._output.stop_stream()
                if self._hw_brightness_dimmed:
                    self._output.set_brightness(self.brightness)
                    self._hw_brightness_dimmed = False
                self._output.set_power(False)
            self._clear_owner()
            self._manual_off = True
            self.on = False
            self.mode = "off"
            self.effect = ""
            self.ddp_fps = 0.0
            self._queue_readback("on")
            self._notify()
            return self.to_dict()

        if "brightness" in cmd:
            with self._io_lock:
                self._output.set_brightness(cmd["brightness"])
                self.brightness = cmd["brightness"]
                self._hw_brightness_dimmed = False
            if self._baseline is not None:
                self._baseline["brightness"] = self.brightness

        manual = True
        replayed_scene = False
        if "effect" in cmd:
            self._start_stream(cmd["effect"], preset=cmd.get("stream_preset"))
            self.on, self.mode, self.effect = True, "stream", cmd["effect"]
        elif "scene" in cmd:
            self._play_onboard_scene(cmd["scene"])
        elif "kelvin" in cmd:
            k = cmd["kelvin"]
            self._stop_stream()
            with self._io_lock:
                self._output.set_white(k)
            self.on = True
            self.kelvin = k
            self._last_solid_mode = "white"
            self.mode = "white"
            self.effect = ""
        elif "rgb" in cmd:
            r, g, b = cmd["rgb"]
            self._stop_stream()
            with self._io_lock:
                self._output.set_rgb((r, g, b))
            self.on = True
            self.rgb = [r, g, b]
            self._last_solid_mode = "color"
            self.mode = "color"
            self.effect = ""
        elif cmd.get("stop_effect"):
            self._apply_solid_color()
        elif "on" in cmd and bool(cmd["on"]) and not self.on:
            if self._pre_off_mode == "stream" and self._pre_off_effect in self.stream_effect_names():
                self._start_stream(self._pre_off_effect)
                self.on, self.mode, self.effect = True, "stream", self._pre_off_effect
            elif self.capabilities.onboard_scenes and self._pre_off_mode == "scene" and self._pre_off_effect:
                scene = self.catalog.find(self._pre_off_effect)
                if scene:
                    self._play_onboard_scene(scene)
                else:
                    self._apply_solid_color()
            else:
                if self._pre_off_mode in ("color", "white"):
                    self._last_solid_mode = self._pre_off_mode
                self._apply_solid_color()
        else:
            manual = False
            if cmd.get("on") and self.capabilities.status_readback and self.reported_state.get("on") is not True:
                with self._io_lock:
                    if self.mode == "stream":
                        self._output.ensure_stream(self.brightness, force=True)
                    else:
                        self._output.set_power(True)
            if (
                self.capabilities.onboard_scenes and self.mode == "scene" and self.effect
                and {"speed", "palette", "custom_colors"}.intersection(cmd)
            ):
                scene = self.catalog.find(self.effect)
                if scene and scene.get("customizable"):
                    self._play_onboard_scene(scene)
                    replayed_scene = True

        if manual:
            self._restore_dimmed_brightness()
            self._clear_owner()
            self._manual_off = False
        fields = cmd.keys() & {"on", "brightness"}
        if manual or replayed_scene:
            fields.add("on")
            if self.mode == "stream":
                fields.add("brightness")
            if self.mode in ("color", "white"):
                fields.add("solid")
                if "rgb" not in cmd and "kelvin" not in cmd:
                    fields.add("brightness")  # Restoring a solid writes both.
        if fields:
            explicit_solid = "solid" in fields and ("rgb" in cmd or "kelvin" in cmd)
            self._queue_readback(*fields, confirm_solid=explicit_solid)
            self._command_check = self._plan_recovery(cmd, was_solid)
        self._notify()
        return self.to_dict()

    def _plan_recovery(self, cmd: dict[str, Any], was_solid: bool) -> _CommandCheck | None:
        previous = self.reported_state
        if (self.driver_type != "h6870" or self.sku.upper() != "H6870" or not previous.get("on")
                or "kelvin" not in previous or "rgb" not in previous):
            return None
        if was_solid and self._pending_solid is not None:
            return _CommandCheck("solid", previous, self.hardware_id, self._pending_solid.deadline)
        # With power already confirmed on, HA/WLED's on=True writes only brightness.
        if (self.mode == "ddp" and self._owner == "ddp" and "brightness" in cmd
                and cmd.keys() <= {"on", "brightness"} and cmd.get("on", True) is True
                and "brightness" in previous and previous["brightness"] != self.brightness):
            lease_id = self._arbiter.active_lease_id("ddp")
            if lease_id is not None:
                deadline = time.monotonic() + _RECOVERY_WINDOW
                return _CommandCheck("brightness", previous, self.hardware_id, deadline, lease_id=lease_id)
        return None

    def _apply_solid_color(self) -> None:
        """Exit any scene or stream and push the saved solid RGB or Kelvin white to hardware."""
        self._stop_stream()
        self._write_solid_color()

    def _write_solid_color(self) -> None:
        kelvin = self.capabilities.clamp_kelvin(self.kelvin) if self._last_solid_mode == "white" else None
        with self._io_lock:
            if kelvin is not None:
                self._output.set_white(kelvin, brightness=self.brightness)
                self.kelvin = kelvin
            else:
                r, g, b = self.rgb
                self._output.set_rgb((r, g, b), brightness=self.brightness)
        self.on = True
        self.mode = self._last_solid_mode = "white" if kelvin is not None else "color"
        self.effect = ""

    def _play_onboard_scene(self, scene: dict[str, Any]) -> None:
        self._stop_stream()
        with self._io_lock:
            self._output.play_scene(scene, speed=self.speed, colors=self.active_palette_rgb())
        self.on = True
        self.mode = "scene"
        self.effect = scene["label"]

    # ---------- Real-Time Input Arbitration & External Takeover ----------

    @staticmethod
    def _normalize_source_id(source: str) -> str:
        return "wled_audiosync" if source == "wled" else source

    @serialized
    def active_speech_mood(self, now: float | None = None) -> str | None:
        return speech_mood(self._speech_override, now)

    @serialized
    def touch_speech_override(self, now: float | None = None) -> str | None:
        """Thread-safely inspect active speech mood and extend soft TTL up to hard_expires_at."""
        mood = self.active_speech_mood(now)
        if mood is None:
            return None
        ov = self._speech_override
        if ov is not None:
            t = time.monotonic() if now is None else now
            hard_cap = float(ov.get("hard_expires_at", ov.get("expires_at", t)))
            ov["expires_at"] = min(hard_cap, max(float(ov.get("expires_at", t)), t + 3.5))
        return mood

    @serialized
    def arm_speech(self, mood: str = "cheerful", ttl_s: float = 25.0) -> dict[str, Any]:
        if self._closed:
            return self.to_dict()
        self._speech_override = new_speech_override(mood, ttl_s)
        self._notify()
        return self.to_dict()

    @serialized
    def disarm_speech(self, *, token: str | None = None) -> dict[str, Any]:
        if self._closed:
            return self.to_dict()
        ov = self._speech_override
        if ov is not None:
            if token is not None and ov.get("token") != token:
                return self.to_dict()
            self._speech_override = None
            if self._arbiter.holds_speech("sendspin"):
                self.finish_speech(FrameSource.music("sendspin"), f"Music: {self.music_visualizer}")
            else:
                self._notify()
        return self.to_dict()

    @serialized
    def finish_speech(self, music: FrameSource, label: str, now: float | None = None) -> bool:
        """Keep Razer armed if the ordinary input still wins on this strand."""
        if self._closed:
            return False
        if self._eligible(music) and self._arbiter.downgrade_speech(music, now):
            self.effect = label
            self._notify()
            return True
        if self._arbiter.holds_speech(music, now) or self._owner == music.session_id:
            self.release_realtime_source(music.session_id)
        if music.group_id is None:
            self._notify()
        return False

    def _eligible(self, request: FrameSource, *, allow_when_off: bool = False) -> bool:
        if self._closed or (self._manual_off and not allow_when_off and request.override not in ("speech", "mapper")):
            return False
        # A targeted announcement needs this strand's own renderer, even if a
        # group has an announcement of its own. Recheck under lock at delivery.
        return not (request.group_id and request.kind == "sendspin" and self.active_speech_mood())

    @serialized
    def can_accept_source(self, source: str | FrameSource, *, priority: int | None = None) -> bool:
        """Check eligibility before rendering. Actual delivery must still acquire the lease."""
        if isinstance(source, str):
            speech = source == "sendspin" and self.active_speech_mood() is not None
            request = FrameSource.music(source, speech=speech)
        else:
            request = source
        return self._eligible(request) and self._arbiter.can_accept(request, custom_priority=priority)

    @serialized
    def has_lease(self, session_id: str) -> bool:
        return not self._closed and self._arbiter.has_lease(session_id)

    def _restore_dimmed_brightness(self, target_brightness: int | None = None) -> None:
        """Restore hardware brightness if structured-light calibration temporarily dimmed it."""
        if not self._hw_brightness_dimmed or self._closed:
            return
        bri = max(1, min(100, int(self.brightness if target_brightness is None else target_brightness)))
        try:
            with self._io_lock:
                self._output.set_brightness(bri)
            self._hw_brightness_dimmed = False
        except OSError as exc:
            _LOGGER.debug("Brightness restore skipped for %s: %s", self.id, exc)

    def _clear_owner(self) -> None:
        self._arbiter.clear()
        self._owner = None
        self._baseline = None
        self.ddp_fps = 0.0
        self._ddp_frame_times.clear()

    def _take_owner(self, source: str) -> None:
        if self._owner is None:
            self._baseline = {
                "on": self.on,
                "brightness": self.brightness,
                "mode": self.mode,
                "effect": self.effect,
                "rgb": list(self.rgb),
                "kelvin": self.kelvin,
                "manual_off": self._manual_off,
            }
        if self._owner != source:
            self._command_check = None
            self._pending_solid = None
            self.ddp_fps = 0.0
            self._ddp_frame_times.clear()
        self._owner = source

    @serialized
    def release_realtime_source(self, source: str) -> None:
        if self._closed:
            return
        source = self._normalize_source_id(source)
        self._arbiter.release(source)
        had_speech = self._speech_override is not None
        if source == "sendspin":
            self._speech_override = None
        if source == self._owner:
            self._command_check = None
            self._pending_solid = None
            successor = self._arbiter.active_source()
            if successor is not None:
                self._restore_dimmed_brightness()
                self._owner = successor
                self._last_live_frame = 0.0
                if had_speech and source == "sendspin":
                    self._notify()
                return
            baseline = self._baseline
            try:
                self._restore_saved_state(baseline)
            except Exception as exc:
                # The lease is already gone. A failed restore must not leave
                # an owner that can no longer renew or release its session.
                self._clear_owner()
                if baseline is not None and not baseline["on"]:
                    self.on = False
                    self._manual_off = baseline["manual_off"]
                self.mode = self._last_solid_mode if self.on else "off"
                self.effect = ""
                self._stream_status.errors += 1
                self._stream_status.last_error = f"Restore failed: {exc}"
                self._notify()
                raise
            self._clear_owner()
        elif had_speech and source == "sendspin":
            self._notify()

    @serialized
    def expire_speech(self, now: float | None = None) -> None:
        if self._closed:
            return
        had_override = self._speech_override is not None
        if self.active_speech_mood(now) is None:
            self._speech_override = None
            if self._arbiter.holds_speech("sendspin", now):
                self.finish_speech(FrameSource.music("sendspin"), f"Music: {self.music_visualizer}", now)
            elif had_override:
                self._notify()

    @serialized
    def expire_source(self) -> None:
        self.expire_speech()
        if self._owner and self._arbiter.active_source() != self._owner:
            self.release_realtime_source(self._owner)

    def tick_ddp_idle(self) -> None:
        """Compatibility entry point for embedded receivers that drive expiry."""
        self.expire_source()

    @serialized
    def restore_after_music(self) -> None:
        if self.mode == "music" and self._owner is not None:
            self.release_realtime_source(self._owner)

    @serialized
    def next_frame_time(self, source: str) -> float:
        """Earliest monotonic time for this source. Rechecked on actual delivery."""
        if self._normalize_source_id(source) != self._owner:
            return 0.0
        return self._last_live_frame + 1.0 / self.max_fps

    @serialized
    def _push_live_frame(self, leds: Frame, request: FrameSource, mode: str, effect: str,
                         ttl: float, *, priority: int | None = None, allow_when_off: bool = False) -> bool:
        if not self._eligible(request, allow_when_off=allow_when_off):
            return False
        # Reject malformed input before it can acquire a lease or stop a running stream.
        check_frame_size(self._output, leds)
        now = time.monotonic()
        if not self._arbiter.can_accept(request, now=now, custom_priority=priority, allow_when_off=allow_when_off):
            return False
        source = request.session_id
        if now < self.next_frame_time(source):
            return True
        # A new stream can reuse the same owner before the expiry timer runs.
        if self._command_check is not None and not self._arbiter.has_lease(request, now=now):
            self._command_check = None
        # Serialized from eligibility through acquisition. Failed writes must
        # not refresh the previous lease or strand a new owner without a lease.
        self._take_owner(source)
        try:
            self._stop_stream()
            with self._io_lock:
                self._output.ensure_stream(self.brightness)
                self._output.write_frame(leds)
        except Exception:
            if not self._arbiter.has_lease(request):
                try:
                    self.release_realtime_source(source)
                except OSError as exc:
                    _LOGGER.debug("Could not restore %s after failed delivery: %s", self.id, exc)
            raise
        self._arbiter.try_acquire(
            request, ttl_s=ttl, now=now, custom_priority=priority, allow_when_off=allow_when_off
        )
        self._last_live_frame = now
        if mode == "ddp":
            self._ddp_frame_times.append(now)
            self._ddp_frame_times = [t for t in self._ddp_frame_times if t >= now - 2.0]
            self.ddp_fps = len(self._ddp_frame_times) / 2.0

        changed = not self.on or self.mode != mode or self.effect != effect
        self.on = True
        self.mode = mode
        self.effect = effect
        if changed:
            self._notify()
        return True

    def push_group_frame(self, leds_250: Frame, *, source: FrameSource, mode: str, label: str) -> bool:
        return self._push_live_frame(leds_250, source, mode, label, 2.5)

    def push_designer_frame(self, leds_250: Frame, label: str = "Designer Preview",
                            source: str = "designer") -> None:
        request = FrameSource("designer", source, override="designer")
        self._push_live_frame(leds_250, request, "designer", label, 2.0)

    def push_external_ddp_frame(self, leds_250: Frame) -> None:
        self._push_live_frame(leds_250, FrameSource("ddp", "ddp"), "ddp", "External DDP", 3.0)

    def push_music_frame(self, leds_250: Frame, source: str | FrameSource = "sendspin",
                         *, priority: int | None = None, allow_when_off: bool = False,
                         label: str | None = None) -> None:
        if isinstance(source, str):
            request = FrameSource.music(source)
        else:
            request = source
        prefix = {"wled_audiosync": "WLED Sync", "sendspin": "Music"}.get(request.kind, request.kind)
        label = label or f"{prefix}: {self.music_visualizer}"
        self._push_live_frame(leds_250, request, "music", label, 2.5, priority=priority, allow_when_off=allow_when_off)

    @serialized
    def render_and_push_music(self, audio: AudioState, source: str, now: float) -> None:
        """Render a direct input only when this strand can accept it."""
        mood = self.touch_speech_override(now) if source == "sendspin" else None
        request = FrameSource.music(source, speech=mood is not None)
        if not self.can_accept_source(request):
            return
        if request.kind not in self._music_engines:
            self._music_engines[request.kind] = MusicEffectEngine(led_count=self._output.pixel_count)
        leds = self._music_engines[request.kind].render(
            "3D Singing Tree" if mood else self.music_visualizer,
            audio,
            self.render_points(),
            self.active_palette_rgb(),
            now,
            sensitivity=self.music_sensitivity / 100.0,
            smoothing=self.music_smoothing / 100.0,
            speed=float(self.speed),
            custom_preset=None if mood else self.preset_store.find_by_name(self.music_visualizer),
            speech_mode=mood is not None,
            speech_mood=mood or "cheerful",
        )
        self.push_music_frame(leds, request, label=f"Speaking: {mood}" if mood else None)

    def forget_stream_preset(self, name: str) -> None:
        """Remove deferred restores during a live lease or while powered off."""
        if self._baseline and self._baseline["mode"] == "stream" and self._baseline["effect"] == name:
            self._baseline.update(mode=self._last_solid_mode, effect="")
        if self._pre_off_mode == "stream" and self._pre_off_effect == name:
            self._pre_off_mode, self._pre_off_effect = self._last_solid_mode, ""

    def _restore_saved_state(self, prev: dict[str, Any] | None) -> None:
        if not prev:
            self._restore_dimmed_brightness()
            return
        if prev.get("brightness"):
            target_bri = max(1, min(100, int(prev["brightness"])))
            self.brightness = target_bri
            if prev.get("on") or self._hw_brightness_dimmed:
                with self._io_lock:
                    self._output.set_brightness(target_bri)
                self._hw_brightness_dimmed = False
        elif self._hw_brightness_dimmed:
            self._restore_dimmed_brightness()
        if not prev.get("on"):
            self.apply_command({"on": False})
            self._manual_off = prev["manual_off"]
        elif (
            self.capabilities.onboard_scenes and prev.get("mode") == "scene"
            and prev.get("effect") and self.catalog.find(prev["effect"]) is not None
        ):
            self.apply_command({"scene": prev["effect"]})
        elif prev.get("mode") == "stream" and prev.get("effect"):
            if prev["effect"] in self.stream_effect_names():
                self.apply_command({"effect": prev["effect"]})
            else:
                try:
                    self._apply_solid_color()
                finally:
                    self._queue_readback("on", "brightness", "solid")
                self._notify()
        elif self.capabilities.kelvin_range is not None and prev.get("mode") == "white" and prev.get("kelvin"):
            self.apply_command({"kelvin": prev["kelvin"]})
        elif prev.get("rgb"):
            self.apply_command({"rgb": prev["rgb"]})

    def _calibration_count(self) -> int:
        count = self.capabilities.calibration_pixel_count
        if not count:
            raise CalibrationConflictError("This device does not support camera calibration")
        return count

    @serialized
    def mapper_show_pattern(self, mode: str, k: int = 0, arm: bool = False,
                            source: str = "mapper", *, rearm: bool = False) -> None:
        if self._closed:
            return
        if mode == "release":
            self.release_realtime_source(source)
            return
        count = self._calibration_count()
        if not arm and self._owner != source:
            raise CalibrationConflictError("Start a calibration session before sending patterns")
        if not self._arbiter.try_acquire(FrameSource("mapper", source, override="mapper"), ttl_s=5.0):
            raise CalibrationConflictError("Another session is controlling the strand")
        had_owner = self._owner == source
        self._take_owner(source)
        try:
            self._stop_stream()
            leds: list[RGB] = [(0, 0, 0)] * count
            if mode == "all":
                leds = [(180, 180, 180)] * count
            elif mode == "single" and 0 <= k < count:
                leds[k] = (255, 255, 255)
            with self._io_lock:
                if arm:
                    self._output.prepare_calibration(self.brightness)
                self._output.write_calibration(leds, arm=arm, rearm=rearm, pattern=True)
        except Exception:
            if arm and not had_owner:
                try:
                    self.release_realtime_source(source)
                except Exception as exc:
                    _LOGGER.debug("Restore after failed calibration arm on %s failed: %s", self.id, exc)
            raise

        self.on = True
        self.mode = "mapper"
        self.effect = ""
        if arm:
            self._notify()

    @serialized
    def mapper_show_colors(
        self,
        leds_243: list[RGB],
        *,
        arm: bool = False,
        source: str = "mapper",
        rearm: bool = False,
    ) -> None:
        """Display a raw controller frame during structured-light 3D calibration."""
        if self._closed:
            raise ValueError("Device has been removed")
        count = self._calibration_count()
        if not arm and self._owner != source:
            raise CalibrationConflictError("Start a calibration session before sending patterns")
        if not self._arbiter.try_acquire(FrameSource("mapper", source, override="mapper"), ttl_s=5.0):
            raise CalibrationConflictError("Another session is controlling the strand")
        self._take_owner(source)
        self._stop_stream()
        frame = list(leds_243[:count])
        if len(frame) < count:
            frame.extend([(0, 0, 0)] * (count - len(frame)))
        dimmed_now = False
        try:
            with self._io_lock:
                if arm:
                    # Reduce bloom while scanning. Track dimming before any frame
                    # writes so a failed start can restore the user's brightness.
                    self._output.prepare_calibration(max(15, min(self.brightness, 30)))
                    self._hw_brightness_dimmed = True
                    dimmed_now = True
                self._output.write_calibration(frame, arm=arm, rearm=rearm, pattern=False)
        except OSError:
            if dimmed_now:
                self._restore_dimmed_brightness()
            raise

        self.on = True
        self.mode = "mapper"
        self.effect = ""
        if arm:
            self._notify()

    @serialized
    def mapper_add_capture(self, angle_deg: float, points: list[dict[str, Any]]) -> int:
        capture = {"angle_deg": angle_deg, "points": points}
        self._captures = [c for c in self._captures if c["angle_deg"] != angle_deg] + [capture]
        self._calibration_revision += 1
        return len(self._captures)

    @serialized
    def mapper_reset(self) -> None:
        self._captures = []
        self._calibration_revision += 1

    @serialized
    def mapper_save_result(self, result: dict[str, Any]) -> dict[str, Any]:
        """Persist a solved 3D map dict (from fixed-angle or live-video SfM) and activate it."""
        if self._closed:
            raise ValueError("Device has been removed")
        result = {**result, "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        points, meta = decode_camera_map(result, self._output.pixel_count)
        atomic_write_json(self.map_file, result)
        self._calibration_revision += 1
        self.points_3d, self._map_meta = points, meta
        self.has_camera_map = True
        if self._owner is None and self.mode == "stream" and self.effect:
            self._start_stream(self.effect)
        self._notify()
        return result

    def calibration_members(self) -> tuple[H6870Device, ...]:
        """Validate the layout before a camera solver or beacon session starts."""
        if self._closed:
            raise ValueError("Device has been removed")
        self._calibration_count()
        if not supports_h6870_calibration(self.capabilities):
            raise CalibrationConflictError("Camera calibration requires H6870 calibration frames")
        return (self,)

    def mapper_solve(self) -> dict[str, Any]:
        with self._state_lock:
            self.calibration_members()
            revision = self._calibration_revision
            captures = list(self._captures)
            count = self._output.pixel_count
        result = triangulate_captures(captures, count)
        with self._state_lock:
            if revision != self._calibration_revision:
                raise ValueError("Device calibration changed during solve. Start a new scan.")
            return self.mapper_save_result(result)

    @serialized
    def mapper_clear_saved(self) -> None:
        if self._closed:
            return
        if self.map_file.is_file():
            self.map_file.unlink()
        self._calibration_revision += 1
        self.points_3d = generate_cone_spiral(self._output.pixel_count, turns=self.turns, top_down=self.top_down)
        self._map_meta = {}
        self.has_camera_map = False
        self._notify()

    @serialized
    def get_map_info(self) -> dict[str, Any]:
        obs = self._map_meta.get("observed_views") or []
        leds = [
            {
                "index": i,
                "x": round(x, 4),
                "y": round(y, 4),
                "z": round(z, 4),
                "observed_views": int(obs[i]) if i < len(obs) else 0,
            }
            for i, (x, y, z) in enumerate(self.points_3d)
        ]
        return {
            "device_id": self.id,
            "name": self.name,
            "source": "camera" if self.has_camera_map else "cone",
            "has_camera_map": self.has_camera_map,
            "led_count": len(leds),
            **camera_metadata(self._map_meta),
            "turns": self.turns,
            "top_down": self.top_down,
            "pending_captures": [
                {"angle_deg": c["angle_deg"], "points": len(c.get("points", []))}
                for c in self._captures
            ],
            "leds": leds,
        }

    @serialized
    def _xmodel_data(self) -> tuple[list[Point3D], str]:
        return list(self.points_3d), f"{self.name} 3D"

    def export_xmodel(self) -> str:
        return export_xlights_xml(*self._xmodel_data())

    @serialized
    def update_config(
        self,
        *,
        name: str | None = None,
        reverse: bool | None = None,
        turns: float | None = None,
        top_down: bool | None = None,
    ) -> dict[str, Any]:
        """Update editable strand metadata and parametric cone geometry."""
        if self._closed:
            return self.to_dict()
        geometry_changed = False
        if name is not None:
            cleaned = str(name).strip()
            if not cleaned:
                raise ValueError("Strand name cannot be empty")
            self.name = cleaned[:80]
        if reverse is not None:
            self.reverse = bool(reverse)
        if turns is not None:
            t_val = max(1.0, min(40.0, float(turns)))
            if t_val != self.turns:
                self.turns = t_val
                geometry_changed = True
        if top_down is not None:
            td_val = bool(top_down)
            if td_val != self.top_down:
                self.top_down = td_val
                geometry_changed = True
        if geometry_changed and not self.has_camera_map:
            self.points_3d = generate_cone_spiral(self._output.pixel_count, turns=self.turns, top_down=self.top_down)
            if self._owner is None and self.mode == "stream" and self.effect:
                self._start_stream(self.effect)
        return self.to_dict()

    @serialized
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._pending_solid = None
        self._command_check = None
        self._speech_override = None
        self._clear_owner()
        try:
            self._stop_stream()
        finally:
            with self._io_lock:
                self._output.close()


def _discover_lan(timeout: float) -> list[dict[str, Any]]:
    # Discovery and status readback use the same UDP reply port. Release
    # it before registration, which may itself need to probe the device.
    with _reply_lock:
        found = discover(timeout=timeout)
    return [{"ip": d.ip, "device_id": d.device_id or None, "sku": d.sku or "H6870"} for d in found]


class DeviceManager:
    """Manages one or more H6870 strands and broadcasts state changes to async listeners."""

    def __init__(
        self, options: dict[str, Any], data_dir: Path, *, drivers: DriverRegistry | None = None,
    ) -> None:
        self.options = options
        if drivers is not None and not isinstance(drivers, DriverRegistry):
            raise TypeError("drivers must be a DriverRegistry")
        registry = drivers if drivers is not None else DriverRegistry()
        self._drivers, self.catalog = bind_builtin_drivers(registry, lambda ip: GoveeLanClient(ip), _discover_lan)
        # Serialize creators independently from snapshots and unrelated edits.
        self._registration_lock = threading.RLock()
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.preset_store = PresetStore(self.data_dir)
        self.devices: dict[str, H6870Device] = {}
        self.groups: dict[str, StrandGroup] = {}
        self._state_lock = threading.RLock()  # Serialize device & group registration.
        self._groups_io_lock = threading.Lock()  # Serialize groups.json persistence across threads.
        self.request_readback: Callable[[H6870Device], None] | None = None
        self._inventory: tuple[H6870Device, ...] = ()
        self._group_order: tuple[StrandGroup, ...] = ()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        # Only the owner loop changes membership. Workers iterate a stable tuple.
        self._streams: tuple[EventBuffer, ...] = ()

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def detach_loop(self) -> None:
        self._loop = None
        self._subscribers.clear()
        self._close_streams()

    def _close_streams(self) -> None:
        """Stop publishing and wake readers on the owner loop before driver cleanup."""
        streams, self._streams = self._streams, ()
        for stream in streams:
            stream.close()

    def _schedule_readback(self, device: H6870Device) -> None:
        # Devices may be registered before maintenance starts or outlive it.
        callback = self.request_readback
        if callback is not None:
            callback(device)

    @contextmanager
    def _event_buffer(self) -> Iterator[EventBuffer]:
        if self._loop is not asyncio.get_running_loop():
            raise RuntimeError("Subscribe on the engine loop")
        stream = EventBuffer()
        self._streams = (*self._streams, stream)
        try:
            yield stream
        finally:
            self._streams = tuple(other for other in self._streams if other is not stream)
            stream.close()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        """Low-level queue for existing integrations. Prefer EngineRuntime.events()."""
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        """Publish changes to runtime streams and legacy queue subscribers."""
        loop = self._loop
        streams = self._streams
        if loop is None or (not streams and not self._subscribers):
            return
        event = {"type": event_type, **payload}
        for stream in streams:
            stream.post(event)
        if not self._subscribers:
            return

        def _put() -> None:
            for q in list(self._subscribers):
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:
                    pass

        post_to_loop(loop, _put)

    def _broadcast_device(self, dev: H6870Device) -> None:
        if self.devices.get(dev.id) is not dev:
            return
        self.broadcast("device_update", {"device": dev.to_dict()})

    def _broadcast_group(self, grp: StrandGroup) -> None:
        if self.groups.get(grp.id) is not grp:
            return
        try:
            self._save_groups()
        except OSError as exc:
            _LOGGER.warning("Could not persist groups.json: %s", exc)
        self._publish_group(grp)

    def _publish_group(self, grp: StrandGroup) -> None:
        if self.groups.get(grp.id) is grp:
            self.broadcast("group_update", {"group": grp.to_dict()})

    def broadcast_sendspin_status(self, status: dict[str, Any]) -> None:
        self.broadcast("sendspin_status", {"sendspin": status})

    def broadcast_wled_status(self, status: dict[str, Any]) -> None:
        self.broadcast("wled_status", {"wled": status})

    def push_music_audio_groups(self, audio: AudioState, source: str, now: float) -> set[str]:
        """Render music once per group and return claimed strand IDs."""
        claimed: set[str] = set()
        groups = self.ordered_groups()
        if source == "sendspin":
            # Retire expired overrides before any overlapping target tests eligibility.
            for dev in self.ordered_devices():
                try:
                    dev.expire_speech(now)
                except OSError as exc:
                    _LOGGER.debug("Could not restore %s after speech: %s", dev.id, exc)
            speaking = {group.id for group in groups if group.prepare_speech(now)}
            groups.sort(key=lambda group: group.id not in speaking)
        for group in groups:
            claimed.update(group.render_and_push_music(audio, source, now, exclude=claimed))
        return claimed

    def push_music_audio(self, audio: AudioState, source: str, now: float) -> None:
        """Route one audio snapshot through unified canvases and remaining strands."""
        claimed = self.push_music_audio_groups(audio, source, now)
        for dev in self.ordered_devices():
            if dev.id not in claimed:
                try:
                    dev.render_and_push_music(audio, source, now)
                except OSError as exc:
                    _LOGGER.debug("%s frame skipped for %s: %s", source, dev.id, exc)

    def release_source(self, source_id: str) -> None:
        """Release ``source_id``'s real-time lease across all managed groups and devices."""
        # A failed restore must not strand the other leases. Release unified
        # sessions before direct inputs, in their original inventory order.
        with ExitStack() as releasing:
            for dev in reversed(self.ordered_devices()):
                releasing.callback(dev.release_realtime_source, source_id)
            for grp in reversed(self.ordered_groups()):
                releasing.callback(grp.release_music_source, source_id)

    def broadcast_all_devices(self) -> None:
        for dev in self.ordered_devices():
            self._broadcast_device(dev)

    def on_preset_deleted(self, preset_name: str) -> None:
        self.reset_preset_references(preset_name)

    def reset_preset_references(self, preset_name: str, *, replacement: EffectPreset | None = None) -> None:
        """Reset selections that no longer exist after a delete, rename or category change."""
        category = replacement.category if replacement and replacement.name == preset_name else None
        reset_music = category not in ("both", "music")
        reset_stream = category not in ("both", "stream")
        if not reset_music and not reset_stream:
            return

        def music_label(label: str) -> str:
            if label.startswith(("Music:", "Music (", "WLED Sync:", "WLED Sync (")) and label.endswith(": " + preset_name):
                return label[:-len(preset_name)] + DEFAULT_VISUALIZER
            return label

        targets: list[H6870Device | StrandGroup] = [*self.ordered_devices(), *self.ordered_groups()]
        for target in targets:
            # Wait for a command that already resolved the deleted preset.
            # Never hold the store lock while waiting for a controller.
            with target._state_lock:
                if target._closed:
                    continue
                changed = reset_music and target.music_visualizer == preset_name
                if changed:
                    target.music_visualizer = DEFAULT_VISUALIZER
                if reset_music and target.mode == "music":
                    label = music_label(target.effect)
                    changed = changed or label != target.effect
                    target.effect = label
                    if isinstance(target, StrandGroup):
                        for kind, (request, old_label) in target._music_sessions.items():
                            target._music_sessions[kind] = (request, music_label(old_label))
                if reset_stream:
                    target.forget_stream_preset(preset_name)
                local = isinstance(target, StrandGroup) or target._owner is None
                if reset_stream and local and target.mode == "stream" and target.effect == preset_name:
                    try:
                        target.apply_command({"stop_effect": True})
                    except OSError as exc:
                        _LOGGER.warning("Could not stop deleted preset for %s: %s", target.id, exc)
                    else:
                        changed = False  # The command already published the reset.
                if changed:
                    if isinstance(target, StrandGroup):
                        self._broadcast_group(target)
                    else:
                        self._broadcast_device(target)

    def on_music_stream_ended(self) -> None:
        """Backwards-compatible alias releasing Sendspin's lease."""
        self.release_source("sendspin")

    def _devices_file(self) -> Path:
        return self.data_dir / "devices.json"

    def _save_inventory(self, devices: tuple[H6870Device, ...], *,
                        updated: H6870Device | None = None, **changes: Any) -> None:
        rows = []
        for dev in devices:
            row = {
                "device_id": dev.id, "name": dev.name,
                "reverse": dev.reverse, "turns": dev.turns, "top_down": dev.top_down,
            }
            if dev.driver_type == "virtual":
                row.update(driver="virtual", pixel_count=dev.capabilities.pixel_count)
            elif dev.driver_type == "h6870":
                row.update(ip=dev.ip, hardware_id=dev.hardware_id, sku=dev.sku)
            else:
                row.update(driver=dev.driver_type, options=dev._driver_options)
            if dev is updated:
                row.update(changes)
            rows.append(row)
        atomic_write_json(self._devices_file(), rows)

    def add_device(self, row: dict[str, Any]) -> H6870Device:
        """Register one configuration using the same preflight as startup."""
        with self._registration_lock:
            with self._state_lock:
                inventory = self._inventory
            cfg, = plan_inventory([row], [], (d.id for d in inventory), drivers=self._drivers)
            if cfg.driver == "h6870" and row.get("device_id") is not None:
                # An explicit ID requests a new registration. Never substitute
                # another handle or update its address behind the caller's back.
                for device in inventory:
                    if device.driver_type == "h6870" and (
                        device.ip == cfg.ip or (cfg.hardware_id and device.hardware_id == cfg.hardware_id)
                    ):
                        raise ValueError(f"LAN device already registered as {device.id}")
            return self._register_device(cfg, persist=True)

    def add_virtual_device(self, row: dict[str, Any], *, persist: bool = True) -> H6870Device:
        return self._register_device(virtual_config(row, drivers=self._drivers), persist=persist)

    def _add_device(
        self,
        ip: str,
        device_id: str | None = None,
        name: str | None = None,
        sku: str = "H6870",
        reverse: bool = False,
        turns: float = 11.0,
        top_down: bool = False,
        persist: bool = True,
        hardware_id: str | None = None,
    ) -> H6870Device:
        with self._registration_lock:
            _, address = validate_device_entry({
                "ip": ip, "device_id": device_id, "hardware_id": hardware_id, "sku": sku,
                "name": name, "reverse": reverse, "turns": turns, "top_down": top_down,
            }, drivers=self._drivers)
            cfg = physical_config(
                address, device_id, name, sku, self.devices,
                reverse=reverse, turns=turns, top_down=top_down, hardware_id=hardware_id,
            )
            return self._register_device(cfg, persist=persist)

    def _existing_lan_device(self, cfg: DriverConfig, *, persist: bool) -> H6870Device | None:
        # An address can be reused after a DHCP lease expires. Only adopt it
        # when the stored and discovered identities are compatible.
        lan = [d for d in self._inventory if d.driver_type == "h6870"]
        by_id = next((d for d in lan if cfg.hardware_id and d.hardware_id == cfg.hardware_id), None)
        by_ip = next((d for d in lan if cfg.ip and d.ip == cfg.ip), None)
        if by_ip is not None and cfg.hardware_id and by_ip is not by_id:
            if by_id is not None or by_ip.hardware_id is not None:
                raise ValueError(f"Conflicting hardware identity at {cfg.ip}")
            if persist:
                self._save_inventory(self._inventory, updated=by_ip, hardware_id=cfg.hardware_id)
            by_ip.hardware_id = cfg.hardware_id
        return by_id or by_ip

    def _register_device(
        self, cfg: DriverConfig, *, persist: bool, prevalidated: bool = False,
    ) -> H6870Device:
        with self._registration_lock:
            if not prevalidated:
                self._drivers._validate(cfg)
            with self._state_lock:
                existing = self._existing_lan_device(cfg, persist=persist) if cfg.driver == "h6870" else None
                if existing is None and cfg.device_id in self.devices:
                    raise ValueError(f"Device ID already registered: {cfg.device_id}")
                if existing is not None:
                    if existing.ip == cfg.ip:
                        return existing
                    if persist:
                        self._save_inventory(self._inventory, updated=existing, ip=cfg.ip)
                    existing._set_address(cfg.ip)
            if existing is not None:
                existing.poll_status_once(address_changed=True)
                return existing
            return self._open_device(cfg, persist=persist)

    def _open_device(self, cfg: DriverConfig, *, persist: bool) -> H6870Device:
        # The registration lock reserves the ID. Open and probe the driver
        # without holding the inventory lock, then publish the completed device.
        driver = self._drivers._create(cfg, validated=True)
        try:
            dev = H6870Device(
                driver=driver,
                driver_config=cfg,
                device_id=cfg.device_id,
                ip=cfg.ip,
                name=cfg.name,
                catalog=self.catalog,
                data_dir=self.data_dir,
                on_change=self._broadcast_device,
                request_readback=self._schedule_readback,
                sku=cfg.sku,
                reverse=cfg.reverse,
                turns=cfg.turns,
                top_down=cfg.top_down,
                default_fps=int(self.options.get("default_fps", 30)),
                max_fps=int(self.options.get("max_fps", 50)),
                preset_store=self.preset_store,
            )
        except BaseException as exc:
            close_after_failure(driver.close, exc)
            raise
        dev.hardware_id = cfg.hardware_id
        try:
            with self._state_lock:
                inventory = (*self._inventory, dev)
                if persist:
                    self._save_inventory(inventory)
                self.devices[dev.id] = dev
                self._inventory = inventory
        except BaseException as exc:
            close_after_failure(dev.close, exc)
            raise
        self._broadcast_device(dev)
        _LOGGER.info("Registered %s (%s, id=%s)", dev.name, dev.ip or dev.driver_type, dev.id)
        return dev

    @serialized
    def update_device(self, device_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        dev = self.devices.get(device_id)
        if dev is None:
            raise KeyError(device_id)
        if "options" in changes:
            raise ValueError("Driver options are fixed at registration")
        if "driver" in changes or "pixel_count" in changes:
            raise ValueError("Driver and pixel count are fixed at registration")
        validate_device_metadata(changes)
        normalized: dict[str, Any] = {k: changes[k] for k in ("reverse", "top_down") if k in changes}
        if changes.get("name") is not None:
            normalized["name"] = changes["name"].strip()[:80]
        if "turns" in changes:
            normalized["turns"] = float(changes["turns"])
        with dev._state_lock:
            previous = dev.name
            self._save_inventory(self._inventory, updated=dev, **normalized)
            state = dev.update_config(**normalized)
            self._broadcast_device(dev)
        if dev.name != previous:
            for group in self._group_order:
                if device_id in group.member_ids:
                    self._publish_group(group)
        return state

    @serialized
    def reorder_devices(self, device_ids: list[str]) -> list[dict[str, Any]]:
        by_id = {d.id: d for d in self._inventory}
        reordered: list[H6870Device] = []
        seen: set[str] = set()
        for raw_id in device_ids:
            sid = str(raw_id)
            if sid in by_id and sid not in seen:
                reordered.append(by_id[sid])
                seen.add(sid)
        for dev in self._inventory:
            if dev.id not in seen:
                reordered.append(dev)
                seen.add(dev.id)
        new_inv = tuple(reordered)
        self._save_inventory(new_inv)
        self._inventory = new_inv
        payload = self.list_devices()
        self.broadcast("devices_update", {"devices": payload})
        return payload

    def _groups_file(self) -> Path:
        return self.data_dir / "groups.json"

    def _save_groups(
        self, groups: tuple[StrandGroup, ...] | None = None, *, added: StrandGroup | None = None,
        edits: dict[StrandGroup, GroupEdit] | None = None,
    ) -> None:
        # Read and publish the order under the same lock as the file. A delayed
        # preference save must never resurrect a removed group.
        with self._groups_io_lock:
            if groups is None:
                groups = self._group_order
            changes = edits or {}
            rows = [g.to_storage_dict() for g in groups]
            for group, row in zip(groups, rows):
                if group in changes:
                    row.update(changes[group].fields())
            atomic_write_json(self._groups_file(), rows)
            # No delayed preference save can write the previous layout back
            # between the file replacement and the in-memory swap.
            for group, edit in changes.items():
                group.commit_edit(edit)
            # Lock-free inventory readers must be able to resolve any new handle
            # as soon as its group appears in the published order.
            if added is not None:
                self.groups[added.id] = added
            self._group_order = groups

    @serialized
    def _load_groups(self) -> None:
        path = self._groups_file()
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            _LOGGER.warning("Cannot load %s: %s", path, exc)
            return
        if not isinstance(raw, list):
            return
        for row in raw:
            if not isinstance(row, dict):
                continue
            gid = slugify_id(str(row.get("id") or row.get("name") or ""))
            if not gid or gid in self.groups:
                continue
            name = str(row.get("name") or gid).strip()[:80]
            if not isinstance(row.get("member_ids"), list):
                _LOGGER.warning("Skipping group %s with malformed member IDs", gid)
                continue
            members = [m for m in row["member_ids"] if isinstance(m, str) and m]
            if not members:
                continue
            grp = StrandGroup(
                gid,
                name,
                members,
                manager=self,
                catalog=self.catalog,
                preset_store=self.preset_store,
                data_dir=self.data_dir,
                on_change=self._broadcast_group,
                on_runtime_change=self._publish_group,
                arrangement=str(row.get("arrangement") or "stacked"),
                offsets=row.get("offsets") if isinstance(row.get("offsets"), dict) else None,
                state=row.get("state") if isinstance(row.get("state"), dict) else None,
            )
            self.groups[gid] = grp
            # Failed startup must still close every group constructed so far.
            self._group_order = (*self._group_order, grp)

    @serialized
    def create_group(
        self,
        *,
        name: str,
        member_ids: list[str],
        arrangement: str = "stacked",
        offsets: dict[str, list[float]] | None = None,
        group_id: str | None = None,
    ) -> dict[str, Any]:
        cleaned_name = str(name or "").strip()
        if not cleaned_name:
            raise ValueError("Group name is required")
        cleaned_members = list(dict.fromkeys(str(m) for m in (member_ids or []) if str(m) in self.devices))
        if len(cleaned_members) < 1:
            raise ValueError("Select at least one registered strand")
        if group_id is not None and (
            not isinstance(group_id, str) or not group_id.isascii() or not group_id.isprintable()
            or len(group_id) > 80 or not slugify_id(group_id)
        ):
            raise ValueError("Expected a printable ASCII group ID of at most 80 characters")
        raw = group_id or "grp_" + "".join(c if c.isascii() else "_" for c in cleaned_name)
        stem = slugify_id(raw)[:80].rstrip("_") or "grp_canvas"
        gid = stem
        idx = 2
        while gid in self.groups:
            suffix = f"_{idx}"
            gid = stem[:80 - len(suffix)].rstrip("_") + suffix
            idx += 1
        grp = StrandGroup(
            gid,
            cleaned_name[:80],
            cleaned_members,
            manager=self,
            catalog=self.catalog,
            preset_store=self.preset_store,
            data_dir=self.data_dir,
            on_change=self._broadcast_group,
            on_runtime_change=self._publish_group,
            arrangement=arrangement,
            offsets=offsets,
        )
        new_order = (*self._group_order, grp)
        try:
            self._save_groups(new_order, added=grp)
        except BaseException:
            grp.close()
            raise
        self.broadcast("groups_update", {"groups": self.list_groups()})
        _LOGGER.info("Created unified group %s (%s) with members=%s", grp.name, grp.id, grp.member_ids)
        return grp.to_dict()

    @serialized
    def update_group(self, group_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        grp = self.groups.get(group_id)
        if grp is None:
            raise KeyError(group_id)
        return grp.update_config(
            name=changes.get("name") if "name" in changes else None,
            member_ids=changes.get("member_ids") if "member_ids" in changes else None,
            arrangement=changes.get("arrangement") if "arrangement" in changes else None,
            offsets=changes.get("offsets") if "offsets" in changes else None,
        )

    @serialized
    def remove_group(self, group_id: str) -> list[dict[str, Any]]:
        grp = self.groups.get(group_id)
        if grp is None:
            raise KeyError(group_id)
        new_order = tuple(g for g in self._group_order if g.id != group_id)
        # A solver committing under the group lock must see either a current
        # registration or a closed group, including during persistence.
        with grp._state_lock:
            self._save_groups(new_order)
            del self.groups[group_id]
            grp.close()
        payload = self.list_groups()
        self.broadcast("groups_update", {"groups": payload})
        _LOGGER.info("Removed unified group %s (%s)", grp.name, grp.id)
        return payload

    def ordered_groups(self) -> list[StrandGroup]:
        return list(self._group_order)

    def list_groups(self) -> list[dict[str, Any]]:
        return [g.to_dict() for g in self.ordered_groups()]

    @serialized
    def remove_device(self, device_id: str) -> list[dict[str, Any]]:
        dev = self.devices.get(device_id)
        if dev is None:
            raise KeyError(device_id)
        new_inv = tuple(d for d in self._inventory if d.id != device_id)
        with ExitStack() as locks:
            edits: dict[StrandGroup, GroupEdit] = {}
            dropped = []
            for group in self._group_order:
                if device_id not in group.member_ids:
                    continue
                locks.enter_context(group._state_lock)
                remaining = [mid for mid in group.member_ids if mid != device_id]
                if remaining:
                    edits[group] = group.plan_edit(remaining)
                else:
                    dropped.append(group)

            # Lock the strand after its groups. Release it before dispatching
            # group cleanup to member workers.
            with dev._state_lock:
                self._save_inventory(new_inv)
                if edits or dropped:
                    try:
                        self._save_groups(tuple(g for g in self._group_order if g not in dropped), edits=edits)
                    except OSError:
                        # The inventory spans two files. Restore the first write
                        # before surfacing the failure, with all targets still live.
                        self._save_inventory(self._inventory)
                        raise
                del self.devices[device_id]
                self._inventory = new_inv
                for group in dropped:
                    del self.groups[group.id]
                try:
                    dev.close()
                except OSError as exc:
                    _LOGGER.warning("Could not close removed strand %s: %s", dev.id, exc)
            for group in dropped:
                group.close()
            for group, edit in edits.items():
                group.finish_edit(edit)
            if edits or dropped:
                self.broadcast("groups_update", {"groups": self.list_groups()})
        payload = self.list_devices()
        self.broadcast("devices_update", {"devices": payload})
        _LOGGER.info("Removed strand %s (%s)", dev.name, dev.id)
        return payload

    def initialize_devices(self) -> list[dict[str, Any]]:
        with self._registration_lock:
            before = set(self._inventory)
            groups = set(self._group_order)
            try:
                return self._initialize_devices()
            except BaseException as exc:
                for group in self._group_order:
                    if group not in groups:
                        close_after_failure(group.close, exc)
                for device in self._inventory:
                    if device not in before:
                        close_after_failure(device.close, exc)
                raise

    def _initialize_devices(self) -> list[dict[str, Any]]:
        saved = []
        if self._devices_file().is_file():
            try:
                saved = json.loads(self._devices_file().read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValueError(f"Cannot load {self._devices_file()}") from exc
            if not isinstance(saved, list):
                raise ValueError(f"Expected a list in {self._devices_file()}")
        plan = plan_inventory(self.options.get("devices") or [], saved, self.devices, drivers=self._drivers)
        for cfg in plan:
            self._drivers._validate(cfg)
        for cfg in plan:
            self._register_device(cfg, persist=False, prevalidated=True)
        if self.devices:
            self._save_inventory(self._inventory)
        if self.options.get("auto_discover", True):
            self.run_discovery()
        self._load_groups()
        return self.list_devices()

    def _accept_discovery(self, driver: str, reply: Mapping[str, Any]) -> None:
        if not isinstance(reply, Mapping) or reply.get("driver", driver) != driver:
            raise ValueError(f"Expected a {driver} registration")
        row = copy_config(dict(reply))
        if driver == "h6870":
            sku = row["sku"]
            if not isinstance(sku, str) or (not sku.upper().startswith("H687") and self.devices):
                return
            identity = row["device_id"]
            self._add_device(ip=row["ip"], device_id=identity, hardware_id=identity, sku=sku)
            return

        row["driver"] = driver
        _, key = validate_device_entry(row, drivers=self._drivers)
        with self._registration_lock:
            with self._state_lock:
                existing = self.devices.get(key)
                if existing is not None and existing.driver_type == driver:
                    return  # Retain the user's settings across repeated scans.
            self.add_device(row)

    def run_discovery(self, timeout: float = 2.5, *, driver: str | None = None) -> list[dict[str, Any]]:
        return self._scan_devices(self._drivers._discovery_services(driver, timeout), timeout)

    def _scan_devices(self, services: dict[str, DriverDiscovery], timeout: float) -> list[dict[str, Any]]:
        for name, scan in services.items():
            with closing(discovery_replies(name, scan, float(timeout))) as replies:
                for reply in replies:
                    try:
                        self._accept_discovery(name, reply)
                    except ValueError as exc:
                        _LOGGER.warning("Skipping invalid %s discovery reply: %s", name, exc)
        return self.list_devices()

    def ordered_devices(self) -> list[H6870Device]:
        return list(self._inventory)

    def list_devices(self) -> list[dict[str, Any]]:
        return [d.to_dict() for d in self.ordered_devices()]

    def close_all(self) -> None:
        # Groups release leases on their members. Close them first, and
        # still attempt every remaining close if one driver fails.
        with self._registration_lock, ExitStack() as closing:
            for device in reversed(self.ordered_devices()):
                closing.callback(device.close)
            for group in reversed(self.ordered_groups()):
                closing.callback(group.close)
