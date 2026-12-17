"""Managed strands, real-time streaming and source arbitration."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, closing, contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import wraps
import json
import logging
from pathlib import Path
import threading
import time
from typing import Any, Callable, Concatenate, ParamSpec, TypeVar
from uuid import uuid4

from .._async import post_to_loop
from .._legacy_calibration import calibration_layout_for
from ..devices import CalibrationLayout, DeviceCapabilities, DeviceDriver, StreamUnavailableError
from ..effects.calibration import triangulate_captures
from ..outputs import VirtualDriver
from ..rendering import PALETTES, Frame, Point3D, RGB, check_frame_size, generate_cone_spiral, rotate_points_z
from ..rendering.audio import DEFAULT_VISUALIZER, MUSIC_VISUALIZERS, AudioState, MusicEffectEngine
from ..rendering.composer import EffectPreset
from ..rendering.geometry import normalize_yaw_deg
from ..rendering.spatial import STREAM_EFFECTS, export_xlights_xml
from .animations import EffectStyle, LocalAnimation, apply_style
from .arbiter import SYNC_POLICIES, FrameArbiter, FrameSource
from .builtin_drivers import (
    bind_builtin_drivers, builtin_name, builtin_recovery, open_h6870, readback_lock,
)
from .camera_map import (
    CalibrationConflictError, camera_metadata, decode_camera_map, encode_layouts, replay_path,
)
from .commands import OnboardScenes, normalize_command, resolve_stop
from .control import ControlCoordinator, OneWaySession, Run
from .config import atomic_write_json
from .driver_registry import DriverDiscovery, DriverRegistry, close_after_failure, discovery_replies
from .events import EventBuffer, live_display
from .delivery import AUDIO_TIMEOUT, DirectSession, LiveSession, Output
from .programs import Program
from .display_definition import DisplayDefinition, OutputMap, physical_outputs
from .display_runtime import DisplayEdit, ManagedDisplay, read_joint_map
from .display_storage import DisplayRecords, allocate_display_id, saved_display_id
from .inventory import Inventory, InventoryStore
from .inventory_json import read_json_inventory
from .spaces import space_records
from .pacing import FramePacer
from .placement import DisplayPlacement, LayoutConflictError
from .presets import PresetStore
from .readback import ReadbackState, read_status, validated_status
from .recovery import RecoveryEdit, RecoveryPlan, RecoveryPolicy, observe_reply, plan_edit, valid_deadline
from .registration import (
    DriverConfig, discovery_registration, inventory_entry, lan_registration, match_registration,
    plan_inventory, slugify_id as slugify_id,
    validate_device_entry as validate_device_entry, validate_device_metadata, virtual_config,
)
from .sources import PlaybackSettings, effective_controls
from .speech import SpeechOverride, new_speech_override, speech_mood
from .streaming import StreamEvent, StreamRunner, StreamStatus

_LOGGER = logging.getLogger(__name__)


_Owner = TypeVar("_Owner", bound="ManagedDevice | DeviceManager")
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


_PIXEL_IDLE = 3.
_packet_time = time.monotonic


@dataclass(frozen=True, slots=True)
class _Suspended:
    borrower: str
    run: Run
    request: FrameSource | None
    mode: str
    effect: str


class ManagedDevice:
    """State machine and streaming worker for one managed driver."""

    def __init__(
        self,
        device_id: str,
        ip: str,
        name: str,
        catalog: OnboardScenes,
        data_dir: Path,
        on_change: Callable[[ManagedDevice], None],
        sku: str = "H6870",
        reverse: bool = False,
        turns: float = 11.0,
        top_down: bool = False,
        default_fps: int = 30,
        max_fps: int = 50,
        preset_store: PresetStore | None = None,
        request_readback: Callable[[ManagedDevice], None] | None = None,
        *,
        driver: DeviceDriver | None = None,
        driver_config: DriverConfig | None = None,
        recovery: RecoveryPolicy | None = None,
        default_sync_source: str = "sendspin",
        control: ControlCoordinator | None = None,
    ) -> None:
        self._control = control or ControlCoordinator()
        self._control_changed = threading.Event()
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
        self._output: DeviceDriver = driver if driver is not None else open_h6870(ip, reverse=reverse)
        if self._output.pixel_count != self.capabilities.pixel_count:
            raise ValueError("Driver frame size does not match device capabilities")
        self.reverse = reverse
        self._readback = ReadbackState(self.capabilities)
        self._request_readback = request_readback if self._readback.enabled else None
        self._readback_lock = readback_lock(self._output)
        self._recovery = recovery if recovery is not None else builtin_recovery(self.driver_type, self._output)
        self._pending_edit: RecoveryEdit | None = None
        self._command_check: RecoveryPlan | None = None
        self._state_lock = threading.RLock()
        self._published_state: dict[str, Any] | None = None
        self._io_lock = threading.Lock()
        self._stream_pacer = FramePacer(max(5, min(self.max_fps, int(default_fps))))
        self._stream_thread: threading.Thread | None = None
        self._stream_status = StreamStatus()
        self._stream_style: EffectStyle | None = None
        self._hw_brightness_dimmed: bool = False
        self._closed: bool = False
        self._driver_close_started = False

        # Authoritative state exposed to Home Assistant & Ingress UI
        # A write-only device is available immediately, but its first power-on
        # still needs to activate the output. Later commands can trust local state.
        self.on: bool = self.capabilities.status_readback and not self.capabilities.follow_external_state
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
        self._live_output: Output | None = None
        self._live_session: LiveSession | None = None
        self._speech_override: SpeechOverride | None = None
        self._manual_off = False
        self._owner: str | None = None
        self._suspended: _Suspended | None = None
        self._resume: FrameSource | None = None
        self._pixels: OneWaySession | None = None
        self._automatic: OneWaySession | None = None
        self._last_packet: float | None = None
        self._suppress_pixels = False
        self._last_frame_settings: PlaybackSettings | EffectStyle | None = None
        self._control_revision = 0
        self._baseline: dict[str, Any] | None = None
        self._last_live_frame: float = 0.0

        # Resolve the geometry once, outside the frame loop.
        self._captures: list[dict[str, Any]] = []
        self._calibration_revision = 0
        self._map_meta: dict[str, Any] = {}
        self.has_camera_map: bool = False
        self.front_yaw_deg: int = 0
        layout = self.capabilities.display_layout
        self._placement = None
        if layout and layout.output_ids and calibration_layout_for(self.capabilities) is None:
            self._placement = DisplayPlacement(data_dir, self.id, self.driver_type, layout)
        self.points_3d: list[Point3D] = self._load_points_3d()

        self._set_sync_source(default_sync_source, persist=False)
        self._settings_file = data_dir / f"settings_{device_id}.json"
        if self._settings_file.is_file():
            try:
                settings = json.loads(self._settings_file.read_text(encoding="utf-8"))
                if isinstance(settings, dict):
                    self._set_sync_source(settings.get("sync_source", default_sync_source), persist=False)
                    for key, low, high in (("music_sensitivity", 10, 300), ("music_smoothing", 0, 95)):
                        value = settings.get(key)
                        if type(value) is int and low <= value <= high:
                            setattr(self, key, value)
                    if "front_yaw_deg" in settings:
                        self.front_yaw_deg = self._normalize_yaw_deg(settings["front_yaw_deg"])
            except (OSError, ValueError, OverflowError) as exc:
                _LOGGER.warning("Could not read preferences for %s: %s", self.id, exc)
        if not self.capabilities.follow_external_state:
            self.poll_status_once(initial=True)

    @staticmethod
    def _normalize_yaw_deg(raw: Any) -> int:
        return normalize_yaw_deg(raw)

    def _save_preferences(self) -> None:
        atomic_write_json(
            self._settings_file,
            {"sync_source": self.sync_source, "front_yaw_deg": self.front_yaw_deg,
             "music_sensitivity": self.music_sensitivity, "music_smoothing": self.music_smoothing},
        )

    @property
    def driver_type(self) -> str:
        if self._driver_name is not None:
            return self._driver_name
        return builtin_name(self._output)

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

    @property
    def display_type(self) -> str:
        layout = self.capabilities.display_layout
        return layout.kind if layout else "strand"

    def _default_points(self) -> list[Point3D]:
        if self._placement:
            return self._placement.points(self.reverse)
        layout = self.capabilities.display_layout
        if layout is not None:
            return list(reversed(layout.points)) if self.reverse else list(layout.points)
        return generate_cone_spiral(self._output.pixel_count, turns=self.turns, top_down=self.top_down)

    def _load_points_3d(self) -> list[Point3D]:
        if self.map_file.is_file() and (
            self.capabilities.display_layout is None or calibration_layout_for(self.capabilities) is not None
        ):
            try:
                data = json.loads(self.map_file.read_text(encoding="utf-8"))
                layout = calibration_layout_for(self.capabilities)
                points, self._map_meta = decode_camera_map(
                    data, self._output.pixel_count, layouts=(layout,) if layout else (),
                )
                self.has_camera_map = True
                return points
            except Exception as exc:
                _LOGGER.warning("Failed loading camera map %s: %s", self.map_file, exc)
        self.has_camera_map = False
        self._map_meta = {}
        return self._default_points()

    @property
    def reachable(self) -> bool:
        return self._readback.reachable

    @property
    def last_seen(self) -> str | None:
        return self._readback.last_seen

    @property
    def reported_state(self) -> dict[str, Any]:
        return self._readback.reported_state

    @property
    def _readback_generation(self) -> int:
        return self._readback.generation

    def _queue_readback(self, *fields: str, edit: RecoveryEdit | None = None) -> None:
        if not self.capabilities.status_readback:
            return
        self._readback.queue(*fields, on=self.on)
        self._command_check = None
        # A late reply can still confirm an edit that has no retry left.
        self._pending_edit = edit
        if self._request_readback:
            self._request_readback(self)

    def _check_edit(self, fields: set[str], cmd: dict[str, Any], was_solid: bool) -> None:
        if self._recovery is None or not self.capabilities.status_readback:
            self._queue_readback(*fields)
            return
        r, g, b = self.rgb
        edit = RecoveryEdit(
            driver=self.driver_type, sku=self.sku, hardware_id=self.hardware_id,
            command=frozenset(cmd), fields=frozenset(fields), was_solid=was_solid, mode=self.mode,
            brightness=self.brightness, rgb=(r, g, b), kelvin=self.kelvin, owner=self._owner,
            lease_id=self._arbiter.active_lease_id(self._owner) if self._owner is not None else None,
            sent_at=time.monotonic(),
        )
        self._queue_readback(*fields, edit=edit)
        self._command_check = plan_edit(self._recovery, edit, self.reported_state)

    @serialized
    def _recover_command(self, generation: int, active: Callable[[], bool]) -> None:
        """Consume one maintenance-authorized attempt, after releasing the read lock."""
        if generation != self._readback_generation:
            return
        check, self._command_check = self._command_check, None
        if check is None or self._closed or not self.on or self._manual_off:
            return
        edit = check.edit
        if (self.hardware_id != edit.hardware_id or self.mode != edit.mode or self._owner != edit.owner
                or self.brightness != edit.brightness or tuple(self.rgb) != edit.rgb or self.kelvin != edit.kelvin):
            return
        with self._io_lock:
            deadline = getattr(check, "deadline", None)
            if not valid_deadline(deadline) or time.monotonic() > deadline or not active():
                return
            if edit.owner is not None and (
                edit.lease_id is None or self._arbiter.active_lease_id(edit.owner) != edit.lease_id
            ):
                return
            if not check.retry(self._output):
                return
        # Verification has its own generation and cannot arm another recovery.
        self._queue_readback(check.field, edit=replace(edit, sent_at=time.monotonic()))

    def _adopt_status(self, reported: dict[str, Any]) -> bool:
        before = (self.on, self.brightness, self.rgb, self.kelvin, self.mode)
        self.on = reported["on"]
        self.brightness = reported.get("brightness", self.brightness)
        self.rgb = reported.get("rgb", self.rgb)
        kelvin = reported.get("kelvin", 0)
        white = self.capabilities.clamp_kelvin(kelvin) if kelvin > 0 else None
        self._last_solid_mode = "white" if white is not None else "color"
        if white is not None:
            self.kelvin = white
        if self.on:
            self._manual_off = False
        self._pre_off_mode = self._last_solid_mode
        self.mode = self._last_solid_mode if self.on else "off"
        self.effect = ""
        return before != (self.on, self.brightness, self.rgb, self.kelvin, self.mode)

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
        # Serialize reads and address changes independently of frame delivery.
        with self._readback_lock:
            with self._state_lock:
                if self._closed or (not initial and self.mode == "mapper"):
                    return
                if generation != self._readback_generation:
                    # Another read may have held the lock through a newer edit.
                    if address_changed:
                        self._notify()
                    return
                pending = self._pending_edit if after_command else None
                follow = self.capabilities.follow_external_state
                if follow and (self._owner is not None or self.mode not in ("off", "color", "white")):
                    return
                revision = self._control_revision
            reported = read_status(self._output)

            with self._state_lock:
                if self._closed or (follow and revision != self._control_revision):
                    return
                result = self._readback.record(
                    generation, reported, self, after_command=after_command, final_attempt=final_attempt,
                )
                if result.stale:
                    # Reads are ordered per device. The next command cannot have
                    # polled yet, so a late reply can still confirm its baseline.
                    current = self._command_check
                    if (generation + 1 == self._readback_generation and current is not None
                            and pending is not None and reported is not None):
                        if not observe_reply(current, reported, command=True, final=False, prior=pending):
                            self._command_check = None
                    if address_changed:
                        self._notify()
                    return
                # Only a current, idle observation may finish a native restore.
                # Keep read_status() read-only, even if a command races the read.
                if follow and self._owner is None and self.mode in ("off", "color", "white"):
                    settle = getattr(self._output, "settle_stream_restore", None)
                    if callable(settle):
                        with self._io_lock:
                            settle(reported)
                if reported is None:
                    if after_command and final_attempt:
                        self._command_check = None
                        self._pending_edit = None
                    if result.changed or (address_changed and not after_command):
                        self._notify()
                    return result.settled
                if self._command_check is not None and not observe_reply(
                    self._command_check, reported, command=after_command, final=final_attempt,
                ):
                    self._command_check = None
                adopted = False
                if initial or (follow and (not after_command or result.settled or final_attempt)):
                    adopted = self._adopt_status(reported)
                if not initial and (adopted or result.changed or address_changed):
                    self._notify()
                if result.settled:
                    self._command_check = None
                if after_command and (result.settled or final_attempt):
                    self._pending_edit = None
                return result.settled

    def _set_address(self, ip: str) -> None:
        with self._readback_lock, self._state_lock, self._io_lock:
            if self._closed:
                return
            self._output.update_address(ip)
            self._command_check = None
            self._pending_edit = None
            self.ip = ip
            self._readback.reset_misses()

    def update_address(self, ip: str) -> None:
        self._set_address(ip)
        if self.capabilities.status_readback:
            self.poll_status_once(address_changed=True)
        else:
            self._notify()

    def _notify(self) -> None:
        self._on_change(self)

    def publish_control_changes(self) -> None:
        """Publish a playback transition even if no new frame was delivered."""
        if not self._state_lock.acquire(blocking=False):
            return
        try:
            self._control_changed.clear()
            if not self._closed:
                self._notify()
        finally:
            self._state_lock.release()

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

    @property
    def frame_source(self) -> FrameSource | None:
        return self._arbiter.request_for(self._owner)

    @serialized
    def to_dict(self) -> dict[str, Any]:
        mood = self.active_speech_mood()
        caps = self.capabilities
        controls = caps.to_dict()
        if calibration_layout_for(caps) is None:
            controls["calibration_pixel_count"] = 0
        return {
            "id": self.id,
            "name": self.name,
            "ip": self.ip,
            "sku": self.sku,
            "driver": self.driver_type,
            "display_type": self.display_type,
            **({"layout_revision": self._placement.revision} if self._placement else {}),
            "capabilities": controls,
            "reachable": self.reachable,
            "last_seen": self.last_seen,
            "reported_state": dict(self.reported_state),
            "on": self.on,
            "brightness": self.brightness,
            **effective_controls(self, "device:" + self.id, [self]),
            "rgb": self.rgb,
            "kelvin": self.kelvin,
            "stream_fps": self.stream_fps,
            "stream_error_count": self._stream_status.errors,
            "direct_delivery": self._stream_status.delivery() if self._stream_style else {},
            "live_sync_delivery": self._live_output.stats.snapshot() if self._live_output else None,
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
        if self._stream_thread is threading.current_thread():
            return
        if self._stream_thread and self._stream_thread.is_alive():
            self._stream_pacer.stop()
            self._stream_thread.join(timeout=1.5)
            if self._stream_thread.is_alive() and self._io_lock.locked():
                raise TimeoutError("Stream worker is still writing to the controller")
        if self._stream_thread is not None or self.mode == "scene":
            self._control.retire(self)
        self._stream_thread = None
        self._stream_style = None

    def _start_stream(self, effect_name: str, *, preset: EffectPreset | None = None,
                      style: EffectStyle | None = None) -> None:
        self._stop_stream()
        refused = False

        def controls() -> tuple[int, EffectStyle]:
            return self.front_yaw_deg, self._stream_style or style

        style = style or EffectStyle(self.speed, self.palette, tuple(map(tuple, self.custom_colors)))
        self._stream_style = style
        if effect_name not in STREAM_EFFECTS and preset is None:
            preset = self.preset_store.find_by_name(effect_name)
        renderer = LocalAnimation(self.points_3d, effect_name, preset, controls)
        pacer = self._stream_pacer = FramePacer(self.stream_fps)

        def publish(event: StreamEvent) -> None:
            if self._closed or self._stream_pacer is not pacer:
                return
            if event != "running":
                self._stream_style = None
                self._control.retire(self)
            if event != "running" and self._owner is None and self.mode == "stream":
                self.effect = ""
                self.mode = self._last_solid_mode
                try:
                    if refused and self._baseline:
                        # An unavailable area was never ours to release.
                        prev, self._baseline = self._baseline, None
                        self.on, self.mode, self.effect = prev["on"], prev["mode"], prev["effect"]
                        self._manual_off = prev["manual_off"]
                    else:
                        self._restore_local_baseline()
                except OSError as exc:
                    self._stream_status.last_error = f"{self._stream_status.last_error}. Restore failed: {exc}"
                    _LOGGER.warning("Could not restore %s after stream failure: %s", self.id, exc)
                self._queue_readback("on", "brightness", "solid")
            self._notify()

        def send(output: Output, sample: Callable[[], Frame]) -> float | None:
            nonlocal refused
            if self._control.external(self):
                return pacer.now() + .05
            sample()
            try:
                if self._write_stream(sample, lambda: pacer.stopped, local=True) is None:
                    return None if pacer.stopped else pacer.now() + .05
            except StreamUnavailableError:
                refused = not output.active
                raise
            output.sent = True
            return 0.0

        runner = StreamRunner(pacer, self._state_lock, publish)
        output = Output(self, self._control_revision, pacer, list(range(len(self.points_3d))))
        DirectSession(renderer, [output], runner, send).start(self, "device:" + self.id)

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
        """Distinguish a strand closed during display dispatch from a completed write."""
        if self._closed:
            return False
        previous = self._owner
        try:
            self.apply_command(cmd)
        except Exception:
            # Finish replacement inside the fenced job even when the caller
            # already received its timeout. A failed Off must never re-wake.
            if previous and self._owner == previous:
                if cmd.get("on") is False:
                    self.discard_stream(previous)
                elif cmd.keys() & {"rgb", "kelvin", "scene"}:
                    self.release_realtime_source(previous)
            raise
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
        resolve_stop(cmd, active=self._owner is None and self._control.owns(self, [self]))
        if not cmd:
            return self.to_dict()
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
        tuning = {key: cmd[key] for key in ("music_sensitivity", "music_smoothing", "front_yaw_deg")
                  if key in cmd and cmd[key] != getattr(self, key)}
        if tuning:
            previous = {key: getattr(self, key) for key in tuning}
            for key, value in tuning.items():
                setattr(self, key, value)
            try:
                self._save_preferences()
            except OSError:
                for key, value in previous.items():
                    setattr(self, key, value)
                raise
        if "stream_fps" in cmd:
            self.stream_fps = cmd["stream_fps"]
        style = apply_style(self, cmd)

        # Power OFF takes immediate priority
        if cmd.get("on") is False:
            if self._pixels:
                self._suppress_pixels = True
            if self._automatic:
                self._control.suppress_audio(self, self._automatic.request.kind, time.monotonic())
            if self._baseline and self._baseline["on"]:
                self._pre_off_mode = self._baseline["mode"]
                self._pre_off_effect = self._baseline["effect"]
            elif self._baseline is None and self.on and self.mode in ("color", "white", "scene"):
                # Restoring an off baseline must not remember a temporary
                # playback label as a local effect for the next power-on.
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
            self._control.forget_scene(self)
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
        baseline = None
        if "effect" in cmd:
            baseline = self._baseline or self._return_state()
            self._start_stream(cmd["effect"], preset=cmd.get("stream_preset"), style=style)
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
                if self.capabilities.follow_external_state:
                    self._output.set_rgb((r, g, b), brightness=self.brightness)
                else:
                    self._output.set_rgb((r, g, b))
            self.on = True
            self.rgb = [r, g, b]
            self._last_solid_mode = "color"
            self.mode = "color"
            self.effect = ""
        elif cmd.get("stop_effect"):
            self._stop_stream()
            self._restore_local_baseline()
        elif "on" in cmd and bool(cmd["on"]) and not self.on:
            if self.capabilities.follow_external_state:
                # The light retains its native color even when powered off.
                with self._io_lock:
                    self._output.set_power(True)
                self.on, self.mode = True, self._last_solid_mode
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
            if self.mode not in ("scene", "stream"):
                self._control.forget_scene(self)
            self._restore_dimmed_brightness()
            self._clear_owner()
            self._baseline = baseline
            if self.on:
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
            self._check_edit(fields, cmd, was_solid)
        self._notify()
        return self.to_dict()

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

    def _play_onboard_scene(self, scene: dict[str, Any], *, restoring: bool = False) -> None:
        if not restoring:
            self._stop_stream()
        with self._io_lock:
            self._output.play_scene(scene, speed=self.speed, colors=self.active_palette_rgb())
        self.on = True
        self.mode = "scene"
        self.effect = scene["label"]
        if not restoring:
            self._control.register(self, [self], "device:" + self.id, "scene")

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
            self._stop_music_writer()
            self.effect = label
            self._notify()
            return True
        if self._arbiter.holds_speech(music, now) or self._owner == music.session_id:
            self.release_realtime_source(music.session_id)
        if music.display_id is None:
            self._notify()
        return False

    def _eligible(self, request: FrameSource, *, allow_when_off: bool = False) -> bool:
        if self._closed or (self._manual_off and not allow_when_off and request.override not in ("speech", "mapper")):
            return False
        # A targeted announcement needs this strand's own renderer, even if a
        # display has an announcement of its own. Recheck under lock at delivery.
        return not (request.display_id and request.kind == "sendspin" and self.active_speech_mood())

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

    def _stop_music_writer(self) -> None:
        if self._automatic:
            self._control.release_input(self, self._automatic)
            self._automatic = None
        if self._live_output is not None:
            self._live_output.pacer.stop()
            self._live_output = None
            self._live_session = None

    def _clear_owner(self) -> None:
        self._stop_music_writer()
        self._control_revision += 1
        self._arbiter.clear()
        self._end_pixels()
        self._suspended = self._resume = None
        self._owner = None
        self._last_frame_settings = None
        self._baseline = None
        self.ddp_fps = 0.0
        self._ddp_frame_times.clear()

    def _return_state(self) -> dict[str, Any]:
        return {
            "on": self.on, "brightness": self.brightness, "mode": self.mode,
            "effect": self.effect if self.mode == "scene" else "",
            "rgb": list(self.rgb), "kelvin": self.kelvin, "manual_off": self._manual_off,
        }

    def _suspend_direct(self, borrower: str) -> None:
        run = self._control.direct(self)
        if run is None or run.kind == "scene":
            return
        request = self.frame_source
        if run.worker is self:
            if self._owner is not None:
                return
        elif not request or request.session_id != (run.key if run.kind == "playback" else run.target_id):
            return
        self._suspended = _Suspended(borrower, run, request, self.mode, self.effect)
        if request is not None:
            self._arbiter.release(request.session_id)

    def _resume_direct(self, source: str) -> bool:
        parked, self._suspended = self._suspended, None
        if not parked or parked.borrower != source or self._manual_off:
            return False
        run, request = parked.run, parked.request
        if self._control.direct(self) is not run or self._control.pending(self):
            return False
        if run.kind == "playback":
            if run.worker._state not in ("starting", "playing"):
                return False
        elif run.pacer.stopped:
            return False
        if request and (not self._eligible(request) or not self._arbiter.try_acquire(request, ttl_s=2.5)):
            return False
        self._control_revision += 1
        self._owner = request.session_id if request else None
        self._resume = request if run.kind == "playback" else None
        self.mode, self.effect = parked.mode, parked.effect
        self._last_live_frame = 0.
        self._notify()
        return True

    def _take_owner(self, source: str) -> None:
        if self._baseline is None:
            self._baseline = self._return_state()
        if self._owner != source:
            self._stop_music_writer()
            self._control_revision += 1
            self._command_check = None
            self._pending_edit = None
            self.ddp_fps = 0.0
            self._ddp_frame_times.clear()
        self._owner = source

    @serialized
    def discard_stream(self, source: str) -> None:
        """A failed restore must not leave a retired writer or retry its write."""
        if self._owner == source:
            self._arbiter.release(source)
            self._clear_owner()
            self.mode = self._last_solid_mode if self.on else "off"
            self.effect = ""
            self._notify()

    @serialized
    def release_realtime_source(self, source: str) -> None:
        if self._closed:
            return
        source = self._normalize_source_id(source)
        if source == "ddp":
            self._end_pixels()
        self._arbiter.release(source)
        had_speech = self._speech_override is not None
        if source == "sendspin":
            self._speech_override = None
        if source == self._owner:
            self._stop_music_writer()
            self._command_check = None
            self._pending_edit = None
            successor = self._arbiter.active_source()
            if self._pixels and successor == "ddp":
                self._control.uncover_pixels(self._pixels)
                if self._suspended:
                    self._suspended = replace(self._suspended, borrower=successor)
            elif self._resume_direct(source):
                return
            if successor is not None:
                self._restore_dimmed_brightness()
                self._owner = successor
                self._last_live_frame = 0.0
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
            # An armed audio effect can be waiting before the first sample,
            # or have paused while the borrower held this output. Re-arm only
            # the pinned admission, never a new registration with the same ID.
            direct = self._control.direct(self)
            if direct and direct.kind == "playback" and direct.worker._state in ("waiting", "pausing"):
                for output in direct.worker._outputs:
                    if output.device is self:
                        output.revision = self._control_revision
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

    def _write_stream(
        self, frame: Frame | Callable[[], Frame | None], cancelled: Callable[[], bool] | None,
        *, local: bool = False,
    ) -> float | None:
        """The driver boundary for direct, coordinated and externally supplied frames."""
        with self._io_lock:
            if (cancelled and cancelled()) or (local and self._control.external(self)):
                return None
            self._output.ensure_stream(self.brightness)
            if callable(frame) and not (cancelled and cancelled()):
                frame = frame()
            if frame is None or (cancelled and cancelled()):
                # A leased writer releases in its owner's cleanup. Standalone
                # workers must disarm before returning the I/O lock to Stop.
                if local:
                    self._output.stop_stream()
                return None
            check_frame_size(self._output, frame)
            started = time.monotonic()
            self._output.write_frame(frame)
            return started

    @serialized
    def _push_live_frame(self, leds: Frame | Callable[[], Frame | None], request: FrameSource, mode: str, effect: str,
                         ttl: float, *, priority: int | None = None, allow_when_off: bool = False) -> bool:
        # A display frame can be waiting on the device when its worker retires.
        if request.cancelled is not None and request.cancelled():
            return False
        if not self._eligible(request, allow_when_off=allow_when_off):
            return False
        # Reject malformed input before it can acquire a lease or stop a running stream.
        if not callable(leds):
            check_frame_size(self._output, leds)
        now = time.monotonic()
        if not self._arbiter.can_accept(request, now=now, custom_priority=priority, allow_when_off=allow_when_off):
            return False
        source = request.session_id
        if now < self.next_frame_time(source):
            return True
        # A new stream can reuse the same owner before the expiry timer runs.
        if ((self._command_check is not None or self._pending_edit is not None)
                and not self._arbiter.has_lease(request, now=now)):
            self._command_check = None
            self._pending_edit = None
        # Serialized from eligibility through acquisition. Failed writes must
        # not refresh the previous lease or strand a new owner without a lease.
        idle = self._owner is None and self.mode != "stream"
        previous = self.frame_source
        if self._pixels and self._owner == "ddp" and source != "ddp":
            self._control.retire(self._pixels)
        if (request.controller == "destination" or source == "ddp"
                or isinstance(self._control.external(self), OneWaySession)) and source != self._owner:
            if self._suspended and self._suspended.borrower == self._owner:
                self._suspended = replace(self._suspended, borrower=source)
            else:
                self._suspend_direct(source)
        self._take_owner(source)
        try:
            if self._stream_thread is not None and (not self._suspended or self._suspended.borrower != source):
                self._stop_stream()
            written = self._write_stream(leds, request.cancelled)
            if written is None:
                return False
            if callable(leds):
                now = written
        except Exception as exc:
            if idle and isinstance(exc, StreamUnavailableError):
                # A failed acquisition must not power off someone else's area.
                self._clear_owner()
                raise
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

        # A style-only edit changes the effective controls without changing
        # the stream label. Publish it once on the next successful frame.
        settings = request.playback.settings if request.playback else request.direct_style
        changed = (not self.on or self.mode != mode or self.effect != effect
                   or previous != request or self._last_frame_settings is not settings)
        self._last_frame_settings = settings
        self.on = True
        self.mode = mode
        self.effect = effect
        if changed:
            self._notify()
        return True

    @serialized
    def push_display_frame(self, leds_250: Frame | Callable[[], Frame | None], *, source: FrameSource, mode: str, label: str,
                           wake_revision: int | None = None) -> bool:
        if source.override == "stream" and self._control.external(self):
            return False
        wake = wake_revision == self._control_revision and self._manual_off
        accepted = self._push_live_frame(leds_250, source, mode, label, 2.5, allow_when_off=wake)
        if accepted and wake:
            self._manual_off = False
        return accepted

    @serialized
    def push_playback_frame(self, sample: Callable[[], Frame | None], source: FrameSource, label: str,
                            revision: int, *, first: bool, pacer: FramePacer) -> tuple[int, float | None] | None:
        """A missing deadline means parked. A missing result means permission was lost."""
        key = source.session_id
        if pacer.stopped or self._closed:
            return None
        visitor = self._control.external(self)
        if source.controller == "destination":
            if not visitor or isinstance(visitor, OneWaySession) or visitor.source is not source:
                return None
        elif visitor:
            return revision, None
        if self._resume is source and self._owner == key:
            self._resume = None
            revision = self._control_revision
        if revision != self._control_revision:
            return None
        if not first and (self._owner != key or not self.has_lease(key)):
            return None
        mode = "music" if source.controller != "direct" else "stream"
        if not self._push_live_frame(sample, source, mode, label, 2.5):
            return None
        return self._control_revision, self.next_frame_time(key)

    def push_designer_frame(self, leds_250: Frame, label: str = "Designer Preview",
                            source: str = "designer", *, display_id: str | None = None) -> None:
        request = FrameSource("designer", source, display_id, override="designer")
        self._push_live_frame(leds_250, request, "designer", label, 2.0)

    def _end_pixels(self) -> None:
        if self._pixels:
            self._control.retire(self._pixels)
            self._pixels = None

    @serialized
    def reclaim_input(self, session: OneWaySession) -> None:
        if self._closed or self._owner != session.request.session_id:
            return
        if self._pixels is session:
            self._suppress_pixels = True
        elif self._automatic is not session:
            return
        self.release_realtime_source(session.request.session_id)

    @serialized
    def push_external_ddp_frame(self, leds_250: Frame) -> None:
        check_frame_size(self._output, leds_250)
        now = _packet_time()
        gap = self._last_packet is None or now - self._last_packet >= _PIXEL_IDLE
        self._last_packet = now
        if gap:
            self._suppress_pixels = False
            if self._pixels:
                self.release_realtime_source("ddp")
        if self._suppress_pixels or (self._pixels and self._pixels.revoked):
            return
        request = FrameSource("ddp", "ddp")
        if not self.can_accept_source(request):
            return
        if self._pixels and self._control.external(self) is not self._pixels:
            self._end_pixels()
        if not self._pixels:
            session = OneWaySession(request, (self,))
            try:
                self._control.admit_external(session, [self])
            except LayoutConflictError:
                return
            self._pixels = session
        try:
            self._push_live_frame(leds_250, request, "ddp", "External DDP", _PIXEL_IDLE)
        finally:
            if self._owner != "ddp":
                self._end_pixels()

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
    def admit_music(self, output: Output, sample: Callable[[], Frame], request: FrameSource, label: str,
                    session: OneWaySession | None) -> bool:
        if output.pacer.stopped or self._control_revision != output.revision:
            return False
        if session:
            if not self.can_accept_source(request):
                return False
            try:
                self._control.admit_external(session, [self])
            except LayoutConflictError:
                return False
        try:
            if request.display_id:
                accepted = self.push_display_frame(sample, source=request, mode="music", label=label)
            else:
                accepted = self._push_live_frame(sample, request, "music", label, 2.5)
            if not accepted:
                return False
            self._stop_music_writer()
            self._automatic = session
            self._live_output = output
            return True
        finally:
            if session and self._automatic is not session:
                self._control.release_input(self, session)

    @serialized
    def continue_music(self, output: Output, sample: Callable[[], Frame], request: FrameSource,
                       label: str) -> float | None:
        if (self._live_output is not output or output.pacer.stopped or (self._automatic and self._automatic.revoked)
                or not self.has_lease(request.session_id)):
            return None
        if not self._push_live_frame(sample, request, "music", label, 2.5):
            return None
        return self.next_frame_time(request.session_id)

    @serialized
    def finish_music(self, output: Output, request: FrameSource, error: str | None = None) -> None:
        if self._live_output is output:
            if error:
                self._stream_status.errors += 1
                self._stream_status.last_error = error
            self.release_realtime_source(request.session_id)

    def render_and_push_music(self, audio: AudioState, source: str, now: float) -> None:
        """Keep an admitted solo writer fed even while its transport is busy."""
        current = self._live_session
        if current and current.request.kind == source and self._speech_override is None:
            if not self._state_lock.acquire(blocking=False):
                # The writer checks its binding again under the device lock.
                # Leave settings and any new admission to the next free tick.
                current.feed(None, audio, current.request, current.label, [self])
                return
            try:
                self._route_music(audio, source, now)
            finally:
                self._state_lock.release()
        else:
            with self._state_lock:
                self._route_music(audio, source, now)

    def _route_music(self, audio: AudioState, source: str, now: float) -> None:
        mood = self.touch_speech_override(now) if source == "sendspin" else None
        request = FrameSource.music(source, speech=mood is not None)
        if not self.can_accept_source(request):
            return
        if request.kind not in self._music_engines:
            self._music_engines[request.kind] = MusicEffectEngine(led_count=self._output.pixel_count)
        program = Program.live_music(
            self._music_engines[request.kind], self.render_points(), self.active_palette_rgb(),
            effect=self.music_visualizer, preset=None if mood else self.preset_store.find_by_name(self.music_visualizer),
            speed=self.speed, sensitivity=self.music_sensitivity, smoothing=self.music_smoothing, mood=mood,
        )
        prefix = "WLED Sync" if request.kind == "wled_audiosync" else "Music"
        label = f"Speaking: {mood}" if mood else f"{prefix}: {self.music_visualizer}"
        current = self._live_session
        if current and current.feed(program, audio, request, label, [self]):
            return
        output = Output(self, self._control_revision, FramePacer(self.stream_fps, clock=time.monotonic),
                        list(range(self._output.pixel_count)))
        session = LiveSession(program, [output], request, label, audio)
        if session.admit(0, self):
            self._live_session = session

    def forget_stream_preset(self, name: str) -> None:
        """Remove deferred restores during a live lease or while powered off."""
        if self._baseline and self._baseline["mode"] == "stream" and self._baseline["effect"] == name:
            self._baseline.update(mode=self._last_solid_mode, effect="")
        if self._pre_off_mode == "stream" and self._pre_off_effect == name:
            self._pre_off_mode, self._pre_off_effect = self._last_solid_mode, ""

    def _restore_native_state(self) -> bool:
        """Let opt-in drivers restore what the hardware held at acquisition."""
        if not self.capabilities.follow_external_state:
            return False
        restore = getattr(self._output, "restore_stream_state", None)
        if not callable(restore):
            return False
        with self._io_lock:
            restored = restore()
        # Never push a guessed solid color after a refused acquisition. A
        # successful write is a target until the next read confirms it.
        target = validated_status(restored) if restored is not None else self.reported_state
        self._adopt_status(target or {"on": False})
        return True

    def _restore_local_baseline(self) -> None:
        """A local stream never edits the saved solid. Restore its power or scene too."""
        prev, self._baseline = self._baseline, None
        if self._restore_native_state():
            self._manual_off = bool(prev and prev["manual_off"] and not self.on)
        elif prev and not prev["on"]:
            with self._io_lock:
                self._output.stop_stream()
                self._output.set_power(False)
            self.on, self.mode, self.effect = False, "off", ""
            self._manual_off = prev["manual_off"]
        elif prev and prev["mode"] == "scene" and (scene := self.catalog.find(prev["effect"])):
            self._play_onboard_scene(scene)
        else:
            self._write_solid_color()

    def _restore_saved_state(self, prev: dict[str, Any] | None) -> None:
        if not prev:
            self._restore_dimmed_brightness()
            return
        if self._restore_native_state():
            self._manual_off = prev["manual_off"] and not self.on
            self._queue_readback("on", "brightness", "solid")
            self._notify()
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
            self._apply_validated_command({"on": False})
            self._manual_off = prev["manual_off"]
        elif (self.capabilities.onboard_scenes and prev.get("mode") == "scene"
              and prev.get("effect") and (scene := self.catalog.find(prev["effect"]))):
            # Keep the assembled display's original admission across handback.
            # Running a fresh command here would give each strand its own owner.
            run = self._control.direct(self)
            if run and run.kind == "scene":
                try:
                    self._play_onboard_scene(scene, restoring=True)
                except OSError:
                    self._control.forget_scene(self)
                    raise
                self._queue_readback("on", "brightness")
                self._notify()
            else:
                self._apply_validated_command({"scene": scene})
        elif self.capabilities.kelvin_range is not None and prev.get("mode") == "white" and prev.get("kelvin"):
            self._apply_validated_command({"kelvin": prev["kelvin"]})
        elif prev.get("rgb"):
            self._apply_validated_command({"rgb": prev["rgb"]})
        else:
            try:
                self._apply_solid_color()
            finally:
                self._queue_readback("on", "brightness", "solid")
            self._notify()

    @serialized
    def mapper_show_pattern(self, mode: str, k: int = 0, arm: bool = False,
                            source: str = "mapper", *, rearm: bool = False) -> None:
        if self._closed:
            return
        if mode == "release":
            self.release_realtime_source(source)
            return
        count = self.calibration_layout().address_count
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
        count = self.calibration_layout().address_count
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
        layout = calibration_layout_for(self.capabilities)
        layouts = (layout,) if layout else ()
        if layouts:
            result.setdefault("calibration_layouts", encode_layouts(layouts))
        points, meta = decode_camera_map(result, self._output.pixel_count, layouts=layouts)
        atomic_write_json(self.map_file, result)
        self._calibration_revision += 1
        self.points_3d, self._map_meta = points, meta
        self.has_camera_map = True
        self._notify()
        return result

    def calibration_layout(self) -> CalibrationLayout:
        layout = calibration_layout_for(self.capabilities)
        if layout is None:
            raise CalibrationConflictError("Camera calibration requires a known address layout")
        return layout

    def calibration_members(self) -> tuple[ManagedDevice, ...]:
        """Validate the layout before a camera solver or beacon session starts."""
        if self._closed:
            raise ValueError("Device has been removed")
        self.calibration_layout()
        return (self,)

    def mapper_solve(self) -> dict[str, Any]:
        with self._state_lock:
            self.calibration_members()
            revision = self._calibration_revision
            captures = list(self._captures)
            layout = self.calibration_layout()
        result = triangulate_captures(captures, layout.pixel_count, layouts=(layout,))
        with self._state_lock:
            if revision != self._calibration_revision or layout != self.calibration_layout():
                raise ValueError("Device calibration changed during solve. Start a new scan.")
            return self.mapper_save_result(result)

    @serialized
    def mapper_clear_saved(self) -> None:
        if self._closed:
            return
        replay_path(self.map_file).unlink(missing_ok=True)
        if self.map_file.is_file():
            self.map_file.unlink()
        self._calibration_revision += 1
        self.points_3d = self._default_points()
        self._map_meta = {}
        self.has_camera_map = False
        self._notify()

    @serialized
    def fixture_outputs(self, revision: str | None = None) -> tuple[str, ...]:
        """Private identities in logical frame order. Reversal belongs to the driver."""
        if self._closed or not self._placement or self._placement.layout.kind != "area":
            raise ValueError("Choose an area with editable light positions")
        if self._placement.stale or (revision is not None and revision != self._placement.revision):
            raise LayoutConflictError("Light positions changed. Reload before scanning.")
        ids = self._placement.layout.output_ids
        return ids[::-1] if self.reverse else ids

    @serialized
    def fixture_beacon(self, frame: list[RGB], revision: str, source: str, *, arm: bool) -> None:
        self.fixture_outputs(revision)
        self.scan_beacon(frame, source, arm=arm)

    @serialized
    def scan_beacon(self, frame: list[RGB], source: str, *, arm: bool) -> None:
        if self._closed:
            raise LayoutConflictError("Device removed during scan")
        if arm:
            if self._owner is not None or self.mode == "stream":
                raise LayoutConflictError("Pause playback before scanning the lights")
        elif self._owner != source or not self._arbiter.has_lease(source):
            raise LayoutConflictError("Light control changed. Start a new scan.")
        request = FrameSource("mapper", source, override="mapper")
        # Stream ordinary logical frames. Keep one connection for the entire
        # scan and reduce beacon intensity without changing the user's brightness.
        colors = [tuple(v // 2 for v in rgb) for rgb in frame]
        if not self._push_live_frame(lambda: colors, request, "mapper", "", 5, allow_when_off=True):
            raise LayoutConflictError("The lights are busy")

    @serialized
    def begin_identification(self, revision: str, index: int) -> str:
        """Highlight one logical output and return its unique, expiring lease."""
        if self._closed or not self._placement:
            raise ValueError("Choose a device with editable light positions")
        if self._placement.revision != revision or self._placement.stale:
            raise LayoutConflictError("Light positions changed. Reload before identifying.")
        if type(index) is not int or not 0 <= index < self.capabilities.pixel_count:
            raise ValueError("Choose a light in this layout")
        if self._owner is not None or self.mode == "stream":
            raise LayoutConflictError("Pause playback before identifying a light")
        key = "identify:" + uuid4().hex
        request = FrameSource("identify", key, override="stream")
        frame = [(0, 0, 0)] * self.capabilities.pixel_count
        frame[index] = (180, 180, 180)
        if not self._push_live_frame(lambda: frame, request, "stream", "Identify", 2.5, allow_when_off=True):
            raise LayoutConflictError("The lights are busy")
        return key

    @serialized
    def set_layout(self, revision: str, points: list | tuple | None) -> dict[str, Any]:
        if self._closed or not self._placement:
            raise ValueError("This device does not support editable output positions")
        self._placement.edit(revision, points, self.reverse)
        self.points_3d = self._placement.points(self.reverse)
        self._notify()
        return self.get_map_info()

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
        source = "camera" if self.has_camera_map else ("driver" if self.capabilities.display_layout else "cone")
        if self._placement and self._placement.saved:
            source = "engine"
        return {
            "device_id": self.id,
            "name": self.name,
            "display_type": self.display_type,
            "source": source,
            **({"placement": self._placement.info(self.reverse)} if self._placement else {}),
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
        if reverse is not None and bool(reverse) != self.reverse:
            self._control_revision += 1
            self.reverse = bool(reverse)
            if self._placement:
                self._placement.revision = uuid4().hex
            if not self.has_camera_map and self.capabilities.display_layout is not None:
                self.points_3d = self._default_points()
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
        if geometry_changed and not self.has_camera_map and self.capabilities.display_layout is None:
            self.points_3d = self._default_points()
        return self.to_dict()

    def _retire(self) -> None:
        """Reject queued work under the state lock before draining display workers."""
        if self._closed:
            return
        self._closed = True
        self._stream_pacer.stop()
        self._pending_edit = None
        self._command_check = None
        self._speech_override = None
        self._clear_owner()

    @serialized
    def close(self) -> None:
        if self._driver_close_started:
            return
        self._driver_close_started = True
        self._retire()
        thread = self._stream_thread
        try:
            self._stop_stream()
        except TimeoutError:
            _LOGGER.warning("Timed out waiting for %s stream worker during close; waiting for I/O lock", self.id)
        finally:
            try:
                with self._io_lock:
                    self._output.close()
            finally:
                if thread is not None and thread.is_alive():
                    thread.join(timeout=1.5)
                self._stream_thread = None


class DeviceManager:
    """Manages device registrations and broadcasts state changes to async listeners."""

    def __init__(
        self, options: dict[str, Any], data_dir: Path, *, drivers: DriverRegistry | None = None,
    ) -> None:
        self.options = options
        if drivers is not None and not isinstance(drivers, DriverRegistry):
            raise TypeError("Use DriverRegistry from the same installation as EngineRuntime")
        registry = drivers if drivers is not None else DriverRegistry()
        self._drivers, self.catalog = bind_builtin_drivers(registry, builtins=options.get("builtin_drivers"))
        # Serialize creators independently from snapshots and unrelated edits.
        self._registration_lock = threading.RLock()
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.preset_store = PresetStore(self.data_dir)
        self.control = ControlCoordinator()
        self.devices: dict[str, ManagedDevice] = {}
        self.displays: dict[str, ManagedDisplay] = {}
        self._state_lock = threading.RLock()  # Serialize device and display registration.
        self.inventory_store = InventoryStore(self.data_dir)
        self.import_inventory: Callable[[Path], Inventory] = read_json_inventory
        self.space_rows: list[dict] = []
        self._display_save_lock = threading.Lock()
        self.request_readback: Callable[[ManagedDevice], None] | None = None
        self.route_audio: Callable[[AudioState, str, float], set[str]] | None = None
        self.pause_audio: Callable[[str], None] | None = None
        self._inventory: tuple[ManagedDevice, ...] = ()
        self._display_order: tuple[ManagedDisplay, ...] = ()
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

    def _schedule_readback(self, device: ManagedDevice) -> None:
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

    def _broadcast_device(self, dev: ManagedDevice) -> None:
        if self.devices.get(dev.id) is not dev:
            return
        state = dev.to_dict()
        dev._published_state = deepcopy(state)
        self.broadcast("live_display_update", {"display": live_display(state)})
        if self._streams or self._subscribers:
            for display in self._display_order:
                display.member_changed(dev.id)

    def _broadcast_display(self, display: ManagedDisplay) -> None:
        if self.displays.get(display.display_id) is not display:
            return
        try:
            self._save_displays()
            display.unsaved_preferences = None
        except OSError as exc:
            # A retry refers only to this generation of in-memory preferences.
            display.unsaved_preferences = uuid4().hex
            _LOGGER.warning("Could not persist display settings: %s", exc)
        self._publish_display(display)

    def _publish_display(self, display: ManagedDisplay) -> None:
        if display.live and self.displays.get(display.display_id) is display:
            display._members_changed.clear()
            state = display.to_dict()
            display._published_state = deepcopy(state)
            self.broadcast("live_display_update", {"display": live_display(state)})

    def publish_inventory(self, scope: str, rows: list[dict[str, Any]]) -> None:
        """Only replace displays belonging to the changed source."""
        self.broadcast("live_displays_update", {
            "scope": scope, "live_displays": [live_display(row) for row in rows],
        })

    def broadcast_sendspin_status(self, status: dict[str, Any]) -> None:
        self.broadcast("sendspin_status", {"sendspin": status})

    def broadcast_wled_status(self, status: dict[str, Any]) -> None:
        self.broadcast("wled_status", {"wled": status})

    def push_display_audio(self, audio: AudioState, source: str, now: float,
                                *, reserved: set[str] | None = None) -> set[str]:
        """Render music once per display and return claimed strand IDs."""
        claimed: set[str] = set()
        displays = self.ordered_displays()
        speaking: set[str] = set()
        if source == "sendspin":
            # Retire expired overrides before any overlapping target tests eligibility.
            for dev in self.ordered_devices():
                # Skip the device lock on ordinary ticks. Only an outstanding
                # speech override needs synchronous priority resolution.
                if dev._speech_override is None:
                    continue
                try:
                    dev.expire_speech(now)
                    if reserved and dev.active_speech_mood(now):
                        reserved.discard(dev.id)
                except OSError as exc:
                    _LOGGER.debug("Could not restore %s after speech: %s", dev.id, exc)
            speaking = {display.id for display in displays if display.prepare_speech(now)}
            displays.sort(key=lambda display: display.id not in speaking)
        for display in displays:
            exclude = claimed
            if reserved and display.id not in speaking:
                if reserved.issuperset(display.member_ids):
                    continue
                exclude = claimed | reserved
            claimed.update(display.render_and_push_music(audio, source, now, exclude=exclude))
        return claimed | reserved if reserved else claimed

    def push_music_audio(self, audio: AudioState, source: str, now: float) -> None:
        """Route one audio snapshot through unified canvases and remaining strands."""
        reserved = self.route_audio(audio, source, now) if self.route_audio else None
        # Direct subscriptions always receive the signal. Only automatic
        # admission and the solo fallback observe the one-way reclaim block.
        excluded = self.control.audio_exclusions(FrameSource.music(source).kind, now, AUDIO_TIMEOUT)
        claimed = self.push_display_audio(audio, source, now, reserved=excluded.union(reserved or ()))
        for dev in self.ordered_devices():
            if dev.id not in claimed:
                try:
                    dev.render_and_push_music(audio, source, now)
                except OSError as exc:
                    _LOGGER.debug("%s frame skipped for %s: %s", source, dev.id, exc)

    def release_source(self, source_id: str) -> None:
        """Release ``source_id``'s real-time lease across all managed displays and devices."""
        self.control.end_audio(FrameSource.music(source_id).kind)
        # A failed restore must not strand the other leases. Release unified
        # sessions before direct inputs, in their original inventory order.
        with ExitStack() as releasing:
            if self.pause_audio:
                # Retire previous display and direct leases before the spatial
                # session restores its baseline and rearms for another song.
                releasing.callback(self.pause_audio, source_id)
            for dev in reversed(self.ordered_devices()):
                releasing.callback(dev.release_realtime_source, source_id)
            for display in reversed(self.configured_displays()):
                releasing.callback(display.release_music_source, source_id)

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

        targets: list[ManagedDevice | ManagedDisplay] = [*self.ordered_devices(), *self.configured_displays()]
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
                    if isinstance(target, ManagedDisplay):
                        for kind, (request, old_label) in target._music_sessions.items():
                            target._music_sessions[kind] = (request, music_label(old_label))
                if reset_stream:
                    target.forget_stream_preset(preset_name)
                local = target.live if isinstance(target, ManagedDisplay) else target._owner is None
                if reset_stream and local and target.mode == "stream" and target.effect == preset_name:
                    try:
                        target.apply_command({"stop_effect": True})
                    except OSError as exc:
                        _LOGGER.warning("Could not stop deleted preset for %s: %s", target.id, exc)
                    else:
                        changed = False  # The command already published the reset.
                if changed:
                    if isinstance(target, ManagedDisplay):
                        self._broadcast_display(target)
                    else:
                        self._broadcast_device(target)

    def on_music_stream_ended(self) -> None:
        """Backwards-compatible alias releasing Sendspin's lease."""
        self.release_source("sendspin")

    def allocate_display_id(self, suggested: str | None = None) -> str:
        return allocate_display_id({d.id for d in self._display_order}, suggested)

    def _save_inventory(self, devices: tuple[ManagedDevice, ...], *,
                        updated: ManagedDevice | None = None, displays: list[dict] | None = None,
                        **changes: Any) -> None:
        rows = []
        for dev in devices:
            row = inventory_entry(dev)
            if dev is updated:
                row.update(changes)
            rows.append(row)
        self.inventory_store.save(devices=rows, displays=displays)

    def add_device(self, row: dict[str, Any]) -> ManagedDevice:
        """Register one configuration using the same preflight as startup."""
        with self._registration_lock:
            with self._state_lock:
                inventory = self._inventory
            cfg, = plan_inventory([row], [], (d.id for d in inventory), drivers=self._drivers)
            return self._register_device(cfg, persist=True, require_new=row.get("device_id") is not None)

    def add_virtual_device(self, row: dict[str, Any], *, persist: bool = True) -> ManagedDevice:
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
    ) -> ManagedDevice:
        with self._registration_lock:
            with self._state_lock:
                devices = self.devices.copy()
            cfg = lan_registration({
                "ip": ip, "device_id": device_id, "hardware_id": hardware_id, "sku": sku,
                "name": name, "reverse": reverse, "turns": turns, "top_down": top_down,
            }, devices, drivers=self._drivers)
            return self._register_device(cfg, persist=persist)

    def _register_device(
        self, cfg: DriverConfig, *, persist: bool, prevalidated: bool = False, require_new: bool = False,
    ) -> ManagedDevice:
        with self._registration_lock:
            if not prevalidated:
                self._drivers._validate(cfg)
            with self._state_lock:
                existing = match_registration(cfg, self._inventory, require_new=require_new)
                if existing is None and cfg.device_id in self.devices:
                    raise ValueError(f"Device ID already registered: {cfg.device_id}")
                if existing is not None:
                    if existing.ip == cfg.ip:
                        if cfg.hardware_id and existing.hardware_id is None:
                            if persist:
                                self._save_inventory(self._inventory, updated=existing, hardware_id=cfg.hardware_id)
                            existing.hardware_id = cfg.hardware_id
                            # Discovery can change stable output IDs without replacing a device.
                            self._rebind_output_maps(changed_id=existing.id)
                        return existing
                    if persist:
                        self._save_inventory(self._inventory, updated=existing, ip=cfg.ip)
                    existing._set_address(cfg.ip)
            if existing is not None:
                existing.poll_status_once(address_changed=True)
                return existing
            return self._open_device(cfg, persist=persist)

    def _open_device(self, cfg: DriverConfig, *, persist: bool) -> ManagedDevice:
        # The registration lock reserves the ID. Open and probe the driver
        # without holding the inventory lock, then publish the completed device.
        driver = self._drivers._create(cfg, validated=True)
        try:
            dev = ManagedDevice(
                control=self.control,
                driver=driver,
                driver_config=cfg,
                recovery=self._drivers._recovery_policy(cfg.driver),
                default_sync_source=self._drivers._default_sync_source(cfg.driver),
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
        self._rebind_output_maps()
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
            for display in self._display_order:
                if device_id in display.member_ids:
                    self._publish_display(display)
        return state

    @serialized
    def reorder_devices(self, device_ids: list[str]) -> list[dict[str, Any]]:
        by_id = {d.id: d for d in self._inventory}
        reordered: list[ManagedDevice] = []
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
        self.publish_inventory("device", payload)
        return payload

    def _save_displays(
        self, displays: tuple[ManagedDisplay, ...] | None = None, *, added: ManagedDisplay | None = None,
        edits: dict[ManagedDisplay, DisplayEdit] | None = None,
        devices: tuple[ManagedDevice, ...] | None = None,
    ) -> None:
        # Serialize the snapshot, commit and publication. Never wait for a
        # device or display lock here. Preference saves may already hold one.
        with self._display_save_lock:
            if displays is None:
                displays = self._display_order
            changes = edits or {}
            rows = [g.to_storage_dict() for g in displays]
            for display, row in zip(displays, rows):
                if display in changes:
                    row.update(changes[display].definition.storage_fields())
            DisplayRecords(rows).validated_parts()
            if devices is None:
                self.inventory_store.save(displays=rows)
            else:
                self._save_inventory(devices, displays=rows)
            # A delayed preference save must not resurrect a removed display.
            for display, edit in changes.items():
                display.commit_edit(edit)
            # Lock-free inventory readers must be able to resolve any new handle
            # as soon as its display appears in the published order.
            if added is not None:
                self.displays[added.display_id] = added
            self._display_order = displays

    @serialized
    def _load_displays(self, rows: list[dict]) -> None:
        outputs = self.output_index() if any("outputs" in row for row in rows) else {}
        for row in rows:
            if "outputs" in row:
                definition = DisplayDefinition.bind(row["name"], OutputMap.from_fields(row), outputs)
            else:
                ids = row["device_ids"]
                definition = DisplayDefinition.build(row["name"], ids, row["arrangement"], row["offsets"],
                                                     read_joint_map(self, row["id"], ids))
            display = ManagedDisplay(row["id"], definition, manager=self, state=row["state"])
            self.displays[display.display_id] = display
            # Failed startup must still close every display constructed so far.
            self._display_order = (*self._display_order, display)

    def output_index(self, *, excluding: str | None = None) -> dict[str, tuple[str, ...]]:
        """Inventory edits resolve stable physical addresses outside of render workers."""
        return {d.id: physical_outputs(d) for d in self._inventory if d.id != excluding}

    @serialized
    def _rebind_output_maps(self, *, changed_id: str | None = None) -> None:
        pending = [d for d in self._display_order if d.definition.output_map is not None
                   and (d.definition.missing or changed_id in d.definition.device_ids)]
        if not pending:
            return
        outputs = self.output_index()
        changed = False
        for display in pending:
            with display._state_lock:
                geometry = display.definition.output_map
                if geometry is None:
                    continue
                new = DisplayDefinition.bind(display.name, geometry, outputs)
                if new != display.definition:
                    edit = display.plan_definition(new)
                    display.commit_edit(edit)
                    display.finish_edit(edit)
                    changed = True
        if changed:
            self.publish_inventory("assembly", self.assembly_states())

    @serialized
    def register_display(
        self,
        *,
        name: str,
        member_ids: list[str],
        arrangement: str = "stacked",
        offsets: dict[str, list[float]] | None = None,
        local_id: str | None = None,
    ) -> ManagedDisplay:
        cleaned_name = str(name or "").strip()
        if not cleaned_name:
            raise ValueError("Display name is required")
        cleaned_members = list(dict.fromkeys(str(m) for m in (member_ids or []) if str(m) in self.devices))
        if len(cleaned_members) < 1:
            raise ValueError("Select at least one registered strand")
        key = self.allocate_display_id(local_id)
        definition = DisplayDefinition.build(cleaned_name[:80], cleaned_members, arrangement, offsets,
                                             read_joint_map(self, key, cleaned_members))
        return self.save_definition(key, definition)

    @serialized
    def save_definition(self, key: str, definition: DisplayDefinition) -> ManagedDisplay:
        display = self.displays.get(saved_display_id(key))
        if display is not None:
            with display._state_lock:
                display.save_edit(display.plan_definition(definition))
            return display
        display = ManagedDisplay(key, definition, manager=self)
        # Preserve catalog order across a v2 round trip.
        new_order = tuple(sorted((*self._display_order, display), key=lambda d: d.definition.output_map is not None))
        try:
            self._save_displays(new_order, added=display)
        except BaseException:
            display.close()
            raise
        if display.live:
            self.publish_inventory("assembly", self.assembly_states())
        _LOGGER.info("Created display %s (%s) with members=%s", display.name, display.id, display.member_ids)
        return display

    @serialized
    def update_display(self, display_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        display = self.displays.get(display_id)
        if display is None:
            raise KeyError(display_id)
        return display.update_config(
            name=changes.get("name") if "name" in changes else None,
            member_ids=changes.get("member_ids") if "member_ids" in changes else None,
            arrangement=changes.get("arrangement") if "arrangement" in changes else None,
            offsets=changes.get("offsets") if "offsets" in changes else None,
        )

    @serialized
    def remove_display(self, display_id: str) -> list[dict[str, Any]]:
        display = self.displays.get(display_id)
        if display is None:
            raise KeyError(display_id)
        new_order = tuple(d for d in self._display_order if d is not display)
        # A solver committing under the display lock must see either a current
        # registration or a closed display, including during persistence.
        with display._state_lock:
            self._save_displays(new_order)
            del self.displays[display_id]
            display.close()
        payload = self.assembly_states()
        if display.live:
            self.publish_inventory("assembly", payload)
        _LOGGER.info("Removed display %s (%s)", display.name, display.id)
        return payload

    def configured_displays(self) -> list[ManagedDisplay]:
        """All registrations, including incomplete maps awaiting repair."""
        return list(self._display_order)

    def ordered_displays(self) -> list[ManagedDisplay]:
        """Only whole-output registrations may drive lights."""
        return [d for d in self._display_order if d.live]

    def assembly_states(self) -> list[dict[str, Any]]:
        return [g.to_dict() for g in self.ordered_displays()]

    @serialized
    def remove_device(self, device_id: str) -> list[dict[str, Any]]:
        dev = self.devices.get(device_id)
        if dev is None:
            raise KeyError(device_id)
        new_inv = tuple(d for d in self._inventory if d.id != device_id)
        with ExitStack() as locks:
            edits: dict[ManagedDisplay, DisplayEdit] = {}
            dropped = []
            outputs = None
            for display in self._display_order:
                if device_id not in display.member_ids:
                    continue
                locks.enter_context(display._state_lock)
                geometry = display.definition.output_map
                if geometry is not None:
                    # Retain the original map for repair. Do not shrink it to
                    # the remaining devices or let them inherit the old lease.
                    if outputs is None:
                        outputs = self.output_index(excluding=device_id)
                    definition = DisplayDefinition.bind(display.name, geometry, outputs)
                    edits[display] = display.plan_definition(definition)
                    continue
                remaining = [mid for mid in display.member_ids if mid != device_id]
                if remaining:
                    edits[display] = display.plan_edit(remaining)
                else:
                    dropped.append(display)

            # Lock the strand after its displays. Release it before dispatching
            # display cleanup to member workers.
            with dev._state_lock:
                if edits or dropped:
                    remaining_displays = tuple(g for g in self._display_order if g not in dropped)
                    self._save_displays(remaining_displays, edits=edits, devices=new_inv)
                else:
                    self._save_inventory(new_inv)
                del self.devices[device_id]
                self._inventory = new_inv
                for display in dropped:
                    del self.displays[display.display_id]
                dev._retire()
            # A previous frame can still be waiting for the device lock to
            # check pacing. Drain it before a potentially slow driver close.
            try:
                for display in (*edits, *dropped):
                    display._stream_pacer.stop()
                for display in (*edits, *dropped):
                    display._stop_stream()
            finally:
                # Preserve the exclusive close boundary for calibration commits.
                with dev._state_lock:
                    try:
                        dev.close()
                    except OSError as exc:
                        _LOGGER.warning("Could not close removed strand %s: %s", dev.id, exc)
            for display in dropped:
                display.close()
            for display, edit in edits.items():
                display.finish_edit(edit)
            if edits or dropped:
                self.publish_inventory("assembly", self.assembly_states())
        payload = self.list_devices()
        self.publish_inventory("device", payload)
        _LOGGER.info("Removed strand %s (%s)", dev.name, dev.id)
        return payload

    def initialize_devices(self) -> list[dict[str, Any]]:
        with self._registration_lock:
            before = set(self._inventory)
            displays = set(self._display_order)
            try:
                return self._initialize_devices()
            except BaseException as exc:
                for display in self._display_order:
                    if display not in displays:
                        close_after_failure(display.close, exc)
                for device in self._inventory:
                    if device not in before:
                        close_after_failure(device.close, exc)
                raise

    def _plan_devices(self, saved: list[dict]) -> list[DriverConfig]:
        plan = plan_inventory(self.options.get("devices") or [], saved, self.devices, drivers=self._drivers)
        for cfg in plan:
            self._drivers._validate(cfg)
        return plan

    def _initialize_devices(self) -> list[dict[str, Any]]:
        imported = None
        plan = []

        def first_start() -> Inventory:
            nonlocal imported, plan
            imported = self.import_inventory(self.data_dir)
            # Validate the complete merged inventory before publishing the
            # migration. In particular, keep the existing seed and ID rules
            # for older physical registrations without an explicit ID.
            try:
                plan = self._plan_devices(imported.devices)
            except ValueError as exc:
                raise ValueError(f"Cannot import devices.json or configured seeds: {exc}") from exc
            for row, cfg in zip(imported.devices, plan):
                row["device_id"] = cfg.device_id
            return imported

        saved = self.inventory_store.load(first_start)
        if saved is not imported:
            # Includes a concurrent first start that won publication.
            DisplayRecords(saved.displays).validated_parts()
            plan = self._plan_devices(saved.devices)
        self.space_rows = space_records(saved.spaces)
        for cfg in plan:
            self._register_device(cfg, persist=False, prevalidated=True)
        if [inventory_entry(d) for d in self._inventory] != saved.devices:
            self._save_inventory(self._inventory)
        if self.options.get("auto_discover", True):
            self.run_discovery()
        self._load_displays(saved.displays)
        return self.list_devices()

    def _accept_discovery(self, driver: str, reply: Mapping[str, Any]) -> None:
        with self._registration_lock:
            with self._state_lock:
                devices = self.devices.copy()
            cfg = discovery_registration(driver, reply, devices, drivers=self._drivers)
            if cfg is not None:
                self._register_device(cfg, persist=True)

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

    def command_device(self, device: ManagedDevice, payload: dict[str, Any]) -> dict[str, Any]:
        """Apply a command from a synchronous host to one pinned registration."""
        def check_registered() -> None:
            if device._closed or self.devices.get(device.id) is not device:
                raise KeyError(device.id)

        return self.control.command(device, "device:" + device.id, payload, check_registered)

    def ordered_devices(self) -> list[ManagedDevice]:
        return list(self._inventory)

    def list_devices(self) -> list[dict[str, Any]]:
        return [d.to_dict() for d in self.ordered_devices()]

    def close_all(self) -> None:
        # Displays release leases on their members. Close them first, and
        # still attempt every remaining close if one driver fails.
        with self._registration_lock, ExitStack() as closing:
            for device in reversed(self.ordered_devices()):
                closing.callback(device.close)
            for display in reversed(self.configured_displays()):
                closing.callback(display.close)
