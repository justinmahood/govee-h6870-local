"""Commands, streaming, speech and calibration for a configured display."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import json
import logging
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING, Any, Callable

from .._legacy_calibration import calibration_layout_for
from ..devices import DeviceCapabilities
from ..effects.calibration import triangulate_captures
from ..rendering import PALETTES, Frame, Point3D, RGB
from ..rendering.audio import DEFAULT_VISUALIZER, MUSIC_VISUALIZERS, AudioState, MusicEffectEngine
from ..rendering.composer import EffectPreset
from ..rendering.geometry import (
    normalize_yaw_deg,
    pixel_spans,
)
from ..rendering.spatial import STREAM_EFFECTS, export_xlights_xml
from . import member_commands
from .member_commands import DisplayCommandError
from .animations import EffectStyle, LocalAnimation, apply_style
from .arbiter import SYNC_POLICIES, FrameSource
from .camera_map import CalibrationConflictError, camera_metadata, decode_camera_map, encode_layouts, replay_path
from .commands import MAX_CUSTOM_COLORS, normalize_command, resolve_stop
from .config import atomic_write_json
from .delivery import DirectSession, LiveSession, Output
from .programs import Program
from .display_definition import DisplayLayoutSnapshot, DisplayDefinition, VALID_ARRANGEMENTS
from .display_storage import saved_display_id
from .pacing import FramePacer
from .speech import SpeechOverride, new_speech_override, speech_mood
from .sources import effective_controls
from .streaming import StreamEvent, StreamRunner, StreamStatus

if TYPE_CHECKING:
    from .device_manager import DeviceManager, ManagedDevice

_LOGGER = logging.getLogger(__name__)

def _saved_int(raw: Any, default: int, minimum: int, maximum: int) -> int:
    if isinstance(raw, bool):
        return default
    try:
        return max(minimum, min(maximum, int(raw)))
    except (TypeError, ValueError, OverflowError):
        return default


def _saved_kelvin(raw: Any) -> int:
    """Ignore unset or corrupt values before applying the members' white range."""
    default = 2700
    if isinstance(raw, bool):
        return default
    # Above the safe integer range even enormous floats pass is_integer().
    if isinstance(raw, float) and (not raw.is_integer() or abs(raw) >= 2**53):
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    return value if value > 0 else default


def _saved_rgb(raw: Any) -> list[int] | None:
    if not isinstance(raw, list) or len(raw) != 3 or any(isinstance(c, bool) for c in raw):
        return None
    try:
        return [max(0, min(255, int(c))) for c in raw]
    except (TypeError, ValueError, OverflowError):
        return None


def _sizes(devs: list[ManagedDevice]) -> tuple[int, ...]:
    return tuple(d.capabilities.pixel_count for d in devs)


def _map_file(manager: DeviceManager, key: str) -> Path:
    return manager.data_dir / "display_maps" / f"map_{key}.json"


def _calibration_size(devs: list[ManagedDevice], expected: int) -> int:
    if len(devs) != expected or any(calibration_layout_for(d.capabilities) is None for d in devs):
        return 0
    return sum(d.capabilities.calibration_pixel_count for d in devs)


def read_joint_map(manager: DeviceManager, key: str, ids: list[str]) -> tuple[list[Point3D] | None, dict[str, Any]]:
    path = _map_file(manager, key)
    if ids and path.is_file():
        devs = [d for mid in ids if (d := manager.devices.get(mid)) is not None]
        if not _calibration_size(devs, len(ids)):
            return None, {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("display_id") != saved_display_id(key):
                raise ValueError("Camera map belongs to a different display")
            layouts = tuple(d.calibration_layout() for d in devs)
            return decode_camera_map(data, sum(_sizes(devs)), member_ids=ids, layouts=layouts)
        except (OSError, ValueError, RecursionError) as exc:
            _LOGGER.warning("Ignoring joint 3D map %s: %s", path, exc)
    return None, {}


@dataclass(frozen=True, slots=True)
class DisplayEdit:
    """Resolved layout and calibration, ready to persist before changing a live display."""

    definition: DisplayDefinition
    previous_members: list[ManagedDevice] | None


class ManagedDisplay:
    """Render one canvas and dispatch each device's logical pixel range."""

    def __init__(
        self,
        local_id: str,
        definition: DisplayDefinition,
        *,
        manager: DeviceManager,
        state: dict[str, Any] | None = None,
    ) -> None:
        self.id = local_id
        self._manager = manager
        self._control = manager.control
        self.catalog = manager.catalog
        self.preset_store = manager.preset_store
        self.data_dir = manager.data_dir
        self._on_change = manager._broadcast_display
        self._on_runtime_change = manager._publish_display
        self.map_file = _map_file(manager, local_id)
        self.definition = definition
        self.binding_epoch = 0
        # Member writers can run in parallel while the display lock is held.
        # Signal a refresh without entering that lock or doing controller I/O.
        self._members_changed = threading.Event()
        self.unsaved_preferences: str | None = None
        self._state_lock = threading.RLock()
        self._published_state: dict[str, Any] | None = None
        self._closed: bool = False
        self._stream_thread: threading.Thread | None = None
        self._stream_status = StreamStatus()
        self._stream_style: EffectStyle | None = None
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix=f"display-{self.id[:8]}")
        self._music_engines: dict[str, MusicEffectEngine] = {}
        self._live_sessions: dict[str, LiveSession] = {}

        st = state or {}
        # Older files may have captured a worker or lease mid-frame. Loading
        # preferences never starts a worker or sends a command to a strand.
        mode = st.get("mode")
        self.on = st.get("on") is True and mode in ("color", "white", "scene")
        self.mode: str = mode if self.on and isinstance(mode, str) else "off"
        self.effect = ""
        if self.mode == "scene":
            label = st.get("effect")
            scene = self.catalog.find(label) if isinstance(label, str) and label.strip() else None
            if scene is None:
                self.on, self.mode = False, "off"
            else:
                self.effect = scene["label"]
        self._last_solid_mode = "white" if st.get("last_solid_mode", mode) == "white" else "color"
        self.brightness = _saved_int(st.get("brightness"), 100, 1, 100)
        # A whole-display solid can be recalled separately from stopping a run.
        solid_level = st.get("solid_brightness", self.brightness if mode in ("color", "white") else None)
        self._solid_brightness = solid_level if type(solid_level) is int and 1 <= solid_level <= 100 else None
        self.rgb = _saved_rgb(st.get("rgb")) or [255, 180, 100]
        caps = self._control_capabilities(self.members())
        # Keep the saved preference when the current members lack a shared
        # white range. A later membership change can make it usable again.
        self.kelvin = _saved_kelvin(st.get("kelvin"))
        if caps is not None:
            self.kelvin = caps.clamp_kelvin(self.kelvin) or self.kelvin
        self._restore_mode((self.on, self.mode, self.effect), caps)
        self._manual_state = (self.on, self.mode, self.effect)
        self.speed = _saved_int(st.get("speed"), 50, 0, 100)
        pal = str(st.get("palette", "Default"))
        self.palette: str = pal if pal in PALETTES else "Default"
        colors = st.get("custom_colors")
        self.custom_colors: list[list[int]] = []
        if isinstance(colors, list):
            self.custom_colors = [rgb for c in colors[:MAX_CUSTOM_COLORS] if (rgb := _saved_rgb(c)) is not None]
        self._stream_pacer = FramePacer(_saved_int(st.get("stream_fps"), 30, 10, 50))
        self.front_yaw_deg: int = self._normalize_yaw_deg(st.get("front_yaw_deg", 0))
        # Existing coordinate maps have never opted into untargeted audio.
        default_sync = "off" if self.definition.output_map is not None else "sendspin"
        src = str(st.get("sync_source", default_sync)).strip().lower()
        self.sync_source: str = src if src in SYNC_POLICIES else default_sync
        vis = st.get("music_visualizer")
        self.music_visualizer = vis if isinstance(vis, str) and vis in self.music_visualizer_names() else DEFAULT_VISUALIZER
        self.music_sensitivity: int = _saved_int(st.get("music_sensitivity"), 100, 10, 300)
        self.music_smoothing: int = _saved_int(st.get("music_smoothing"), 35, 0, 95)
        self._music_sessions: dict[str, tuple[FrameSource, str]] = {}
        self._music_baseline: tuple[bool, str, str] | None = None
        self._speech_override: SpeechOverride | None = None

        self._captures: list[dict[str, Any]] = []
        self._calibration_revision = 0
        # Readers on the event loop must not wait on the state lock during
        # controller writes or file I/O. Only hold this lock to swap snapshots.
        self._geometry_lock = threading.Lock()

    @property
    def name(self) -> str:
        return self.definition.name

    @property
    def member_ids(self) -> list[str]:
        return list(self.definition.device_ids)

    @property
    def arrangement(self) -> str:
        return self.definition.arrangement

    @property
    def offsets(self) -> dict[str, list[float]]:
        return {k: list(v) for k, v in self.definition.offsets.items()}

    @property
    def has_joint_camera_map(self) -> bool:
        return self.definition.joint_points is not None

    @property
    def live(self) -> bool:
        return self.definition.complete

    def members(self) -> list[ManagedDevice]:
        definition = self.definition
        if not definition.complete:
            return []
        return [d for mid in definition.device_ids if (d := self._manager.devices.get(mid)) is not None]

    @staticmethod
    def _control_capabilities(devs: list[ManagedDevice]) -> DeviceCapabilities | None:
        return DeviceCapabilities.combined([d.capabilities for d in devs])

    def _restore_mode(
        self, state: tuple[bool, str, str], caps: DeviceCapabilities | None = None,
    ) -> None:
        """Reconcile a saved mode with the current members without sending commands."""
        self.on, self.mode, self.effect = state
        if not self.on:
            self.mode, self.effect = "off", ""
            return
        caps = caps or self._control_capabilities(self.members())
        if caps is None:
            return
        if self.mode == "white":
            kelvin = caps.clamp_kelvin(self.kelvin)
            if kelvin is None:
                self.mode, self.effect = "color", ""
            else:
                self.kelvin = kelvin
        elif self.mode == "scene" and not caps.onboard_scenes:
            self.mode, self.effect = "color", ""

    @property
    def led_count(self) -> int:
        return sum(_sizes(self.members()))

    def layout_snapshot(self) -> DisplayLayoutSnapshot:
        # Copy references only. Point lists, maps and offsets are replaced on edit.
        with self._geometry_lock:
            assembly = self.definition
            devs = [d for mid in assembly.device_ids if (d := self._manager.devices.get(mid)) is not None]
            return assembly.layout(devs)

    @property
    def points_3d(self) -> list[Point3D]:
        return self.layout_snapshot().points_3d()

    @staticmethod
    def _normalize_yaw_deg(raw: Any) -> int:
        return normalize_yaw_deg(raw)

    def render_points(self) -> list[Point3D]:
        """Return 3D points in logical render order rotated by front_yaw_deg."""
        return self.layout_snapshot().render_points(self.front_yaw_deg)

    def to_physical_frame(self, frame: list[RGB]) -> list[RGB]:
        return self.layout_snapshot().to_physical_frame(frame)

    def active_palette_rgb(self) -> list[RGB]:
        if self.custom_colors:
            return [(c[0], c[1], c[2]) for c in self.custom_colors]
        return list(PALETTES.get(self.palette, []))

    def stream_effect_names(self) -> list[str]:
        return [*STREAM_EFFECTS.keys(), *self.preset_store.stream_names()]

    def music_visualizer_names(self) -> list[str]:
        return [*MUSIC_VISUALIZERS, *self.preset_store.music_names()]

    def effect_list(self) -> list[str]:
        return self._effects_for(DeviceCapabilities.combined([d.capabilities for d in self.members()]))

    def _effects_for(self, capabilities: DeviceCapabilities | None) -> list[str]:
        favorites = self.catalog.favorite_labels() if capabilities and capabilities.onboard_scenes else []
        return [*self.stream_effect_names(), *favorites]

    @property
    def display_id(self) -> str:
        """The stable catalog key shared with spaces, music and output leases."""
        return saved_display_id(self.id)

    def _dispatch_parallel(
        self,
        devs: list[ManagedDevice],
        fn: Callable[[int, ManagedDevice], Any],
        *,
        raise_errors: bool = False,
        recoverable: type[Exception] = Exception,
        log_level: int = logging.DEBUG,
        timeout: float | None = 3.0,
    ) -> list[Any]:
        if not devs:
            return []
        # Drain all submitted writes before propagating a fatal exception.
        # If shutdown interrupts submission, only run unscheduled calls inline.
        futures = []
        if len(devs) > 1 and not self._closed:
            for i, dev in enumerate(devs):
                try:
                    futures.append(self._executor.submit(fn, i, dev))
                except RuntimeError:
                    break
        results: list[Any] = []
        first_err: Exception | None = None
        for i, dev in enumerate(devs):
            try:
                result = futures[i].result(timeout=timeout) if i < len(futures) else fn(i, dev)
                results.append(result)
            except Exception as exc:
                if (raise_errors or not isinstance(exc, recoverable)) and first_err is None:
                    first_err = exc
                else:
                    _LOGGER.log(log_level, "Display %s member %s dispatch error: %s: %s",
                                self.id, dev.id, type(exc).__name__, exc)
                results.append(None)
        if first_err is not None:
            raise first_err
        return results

    @property
    def stream_fps(self) -> int:
        return self._stream_pacer.fps

    @stream_fps.setter
    def stream_fps(self, value: int) -> None:
        with self._state_lock:
            self._stream_pacer.fps = max(10, min(50, int(value)))

    def _stop_stream(self, *, deadline: float | None = None) -> None:
        if self._stream_thread and self._stream_thread.is_alive():
            self._stream_pacer.stop()
            # Leave time to dispatch restoration even if a writer is still in I/O.
            timeout = 1.5 if deadline is None else max(0, deadline - time.monotonic()) / 2
            self._stream_thread.join(timeout=timeout)
        self._stream_thread = None
        self._stream_style = None
        self._control.retire(self)

    def yield_stream(self, *, release_members: set[str] | None = None) -> bool:
        """Stop an active stream so another control path can take manual ownership."""
        with self._state_lock:
            if self._closed:
                return False
            if self._music_baseline is not None and self._music_baseline[1] == "stream":
                self._music_baseline = (self._music_baseline[0], self._last_solid_mode, "")
            active = self.mode == "stream" or bool(self._stream_thread and self._stream_thread.is_alive())
            if not active:
                return False
            self._stop_stream()
            devs = self.members()
            if release_members is not None:
                devs = [d for d in devs if d.id in release_members]
            if devs:
                self._dispatch_parallel(devs, lambda _i, d: d.release_realtime_source(self.display_id))
            return True

    def finish_stream_yield(self, *, release_members: set[str] = frozenset(), mode: str | None = None) -> None:
        """Finalize runtime state after member devices receive a manual command."""
        with self._state_lock:
            if self._closed or (self._stream_thread and self._stream_thread.is_alive()):
                return
            if release_members:
                devs = [d for d in self.members() if d.id in release_members]
                if devs:
                    self._dispatch_parallel(devs, lambda _i, d: d.release_realtime_source(self.display_id))
            if self.mode == "stream":
                any_on = any(d.on for d in self.members())
                self._restore_mode((any_on, mode or self._last_solid_mode, ""))
                self._on_runtime_change(self)

    def _release_display_leases(self, devs: list[ManagedDevice] | None = None, *,
                                release_stream: bool = True) -> None:
        targets = devs if devs is not None else self.members()
        src = self.display_id
        sessions = list(self._music_sessions.values())
        self._music_sessions.clear()
        for session in self._live_sessions.values():
            session.stop()
        self._live_sessions.clear()
        self._restore_music_baseline()

        def _rel(_i: int, d: ManagedDevice) -> None:
            if release_stream:
                d.release_realtime_source(src)
            for request, _label in sessions:
                d.release_realtime_source(request.session_id)

        if release_stream or sessions:
            self._dispatch_parallel(targets, _rel)

    def _start_stream(self, effect_name: str, *, preset: EffectPreset | None = None,
                      wake: bool = False, style: EffectStyle | None = None) -> None:
        self._stop_stream()
        layout = self.layout_snapshot()
        devs = layout.devices
        if not devs:
            return
        spans = pixel_spans(layout.sizes)
        # Compile the scatter once. Both direct and coordinated writers
        # gather from a shared logical frame via their pinned slot lists.
        slots = layout.to_physical_frame(list(range(spans[-1].stop)))

        def controls() -> tuple[int, EffectStyle]:
            return self.front_yaw_deg, self._stream_style or style

        style = style or EffectStyle(self.speed, self.palette, tuple(map(tuple, self.custom_colors)))
        self._stream_style = style
        if effect_name not in STREAM_EFFECTS and preset is None:
            preset = self.preset_store.find_by_name(effect_name)
        renderer = LocalAnimation(layout.base_render_points(), effect_name, preset, controls)
        pacer = self._stream_pacer = FramePacer(self.stream_fps)
        request = FrameSource("stream", self.display_id, self.display_id, override="stream",
                              cancelled=lambda: pacer.stopped)
        label = f"{self.name}: {effect_name}"

        def publish(event: StreamEvent) -> None:
            if self._closed or self._stream_pacer is not pacer:
                return
            if event != "running":
                self._stream_style = None
                self._control.retire(self)
                # Only retire this stream. A live source may still be driving
                # the same display and must keep its independent lease.
                self.release_realtime_source(request.session_id)
                if self.mode == "music":
                    self._music_baseline = self._manual_state
                elif self.mode == "stream":
                    # Starting a stream powers members on. A newly created
                    # display can still have an idle "off" manual snapshot.
                    any_on = any(d.on for d in self.members())
                    if event == "failed" and self._manual_state[0] and any_on:
                        self._restore_mode(self._manual_state)
                    else:
                        self._restore_mode((any_on, self._last_solid_mode, ""))
            self._on_runtime_change(self)

        def render(elapsed: float) -> list[RGB]:
            nonlocal request
            colors = renderer(elapsed)
            if len(colors) != spans[-1].stop:
                raise ValueError(f"Expected {spans[-1].stop} pixels, got {len(colors)}")
            style = renderer.animation.style
            if request.direct_style != style:
                request = replace(request, direct_style=style)
            return colors

        def send(output: Output, sample: Callable[[], Frame]) -> float | None:
            if self._closed or self.members() != devs:
                pacer.stop()
                return None
            device = output.device
            # Prepare the tick before acquiring the device lock. Re-sample
            # after a slow handshake so this output skips missed frames.
            sample()
            if pacer.stopped:
                return None
            if device.push_display_frame(sample, source=request, mode="stream", label=label,
                                         wake_revision=output.revision if wake else None):
                output.sent = True
                return device.next_frame_time(request.session_id)
            if not device._closed and not device._manual_off and device._owner is not None:
                return pacer.now() + 0.15
            return None

        outputs = [Output(d, d._control_revision, pacer.fork(), slots[span])
                   for d, span in zip(devs, spans, strict=True)]
        runner = StreamRunner(pacer, self._state_lock, publish)
        DirectSession(render, outputs, runner, send).start(self, self.display_id)

    def _dispatch_command(
        self, devs: list[ManagedDevice], payload: dict[str, Any],
    ) -> dict[str, list[str]]:
        return member_commands.dispatch(self._manager, devs, lambda d: d.apply_member_command(payload))

    def recall_saved_solid(self) -> dict[str, Any]:
        if self._solid_brightness is None:
            raise ValueError("Set a display color before recalling it")
        color = {"kelvin": self.kelvin} if self._last_solid_mode == "white" else {"rgb": list(self.rgb)}
        return {**color, "brightness": self._solid_brightness}

    def _scene_command(self, label: str, brightness: int) -> dict[str, Any]:
        payload = {"scene": label, "brightness": brightness, "speed": self.speed}
        if self.custom_colors:
            payload["custom_colors"] = list(self.custom_colors)
        else:
            payload["palette"] = self.palette
        return payload

    def apply_command(self, cmd: dict[str, Any]) -> dict[str, Any]:
        """Apply a lighting or config command across the display."""
        with self._state_lock:
            if self._closed:
                return self.to_dict()
            if not self.live:
                raise ValueError("Include every output of each device before controlling the lights")
            devs = self.members()
            capabilities = self._control_capabilities(devs)
            cmd = normalize_command(
                cmd, catalog=self.catalog, presets=self.preset_store, sync_source=self.sync_source,
                capabilities=capabilities,
            )
            resolve_stop(cmd, active=self._control.owns(self, devs))
            scene_stop = cmd.get("stop_effect") and self.mode == "scene"
            if scene_stop:
                # A partial native upload must never make Stop power a failed
                # member on or overwrite one that subsequently changed hands.
                devs = [d for d in devs if self._control.owns(self, [d])]
            if not cmd:
                return self.to_dict()
            style = apply_style(self, cmd)
            if style and cmd.keys() <= {"speed", "palette", "custom_colors", "on"}:
                self._on_runtime_change(self)
                return self.to_dict()
            if "front_yaw_deg" in cmd:
                self.front_yaw_deg = cmd["front_yaw_deg"]
            if "stream_fps" in cmd:
                self.stream_fps = cmd["stream_fps"]
            if "music_visualizer" in cmd:
                self.music_visualizer = cmd["music_visualizer"]
            if "music_sensitivity" in cmd:
                self.music_sensitivity = cmd["music_sensitivity"]
            if "music_smoothing" in cmd:
                self.music_smoothing = cmd["music_smoothing"]
            if "sync_source" in cmd:
                self.sync_source = cmd["sync_source"]
                self._drop_ineligible_music()

            if cmd.get("stop_effect") and self.mode == "stream":
                # A direct animation owns leases, not a display-wide return color.
                # Only restore devices that actually accepted this generation.
                deadline = time.monotonic() + member_commands.COMMAND_TIMEOUT
                self._stop_stream(deadline=deadline)

                def restore(device: ManagedDevice) -> bool:
                    device.release_realtime_source(self.display_id)
                    return True

                try:
                    outcomes = member_commands.dispatch(self._manager, devs, restore, deadline=deadline)
                finally:
                    mode = self._manual_state if self._manual_state[0] else (
                        any(d.on for d in devs), self._last_solid_mode, "")
                    self._restore_mode(mode, capabilities)
                    self._on_runtime_change(self)
                if outcomes["failed"] or outcomes["skipped"]:
                    raise DisplayCommandError(outcomes)
                if "brightness" not in cmd:
                    return self.to_dict()
                del cmd["stop_effect"]

            # Resolve one member command. An explicit level still requires a
            # successful write before admission.
            # Control can dim the members directly, including during coordinated
            # playback. Keep their shared level across Stop and the next start.
            # Only fall back to the saved display level for mixed or missing levels.
            brightness = cmd.get("brightness", self.brightness)
            if "brightness" not in cmd and devs:
                level = devs[0].brightness
                if all(d.brightness == level for d in devs):
                    brightness = level
            payload: dict[str, Any] | None = None
            next_state: tuple[bool, str, str] | None = None
            if cmd.get("on") is False or cmd.keys() & {"effect", "scene", "kelvin", "rgb", "stop_effect"}:
                # A replacement (including the display's solid on Stop)
                # clears its lease itself. Releasing first replays the old
                # color, producing a second restore or a flash before Off.
                replacing = self.mode == "stream" and "effect" not in cmd
                self._stop_stream()
                self._release_display_leases(devs, release_stream=not replacing)
                if self.mode == "stream":
                    self._restore_mode(self._manual_state, capabilities)

            if cmd.get("on") is False:
                payload = {"on": False}
                next_state = (False, "off", "")
            elif "effect" in cmd:
                # Let each output capture its own baseline before its first
                # write. Never pre-wake or normalize a mixed display.
                if "brightness" not in cmd:
                    self._restore_mode((True, "stream", cmd["effect"]), capabilities)
                    self._start_stream(self.effect, preset=cmd.get("stream_preset"),
                                       wake=bool(cmd.get("on")), style=style)
                    self._on_runtime_change(self)
                    return self.to_dict()
                payload = {"brightness": brightness}
                next_state = (True, "stream", cmd["effect"])
            elif "scene" in cmd:
                label = cmd["scene"]["label"]
                payload = self._scene_command(label, brightness)
                next_state = (True, "scene", label)
            elif (
                cmd.keys() & {"kelvin", "rgb", "stop_effect"}
                or (cmd.get("on") and "brightness" not in cmd and self.mode in ("off", "color", "white"))
            ):
                # A plain power-on recalls the saved solid, including after a restart.
                payload = {"on": True, "brightness": brightness}
                kelvin = cmd.get("kelvin")
                if capabilities is not None and kelvin is None and "rgb" not in cmd and self._last_solid_mode == "white":
                    kelvin = capabilities.clamp_kelvin(self.kelvin)
                if kelvin is not None:
                    payload["kelvin"] = kelvin
                    next_state = (True, "white", "")
                else:
                    payload["rgb"] = list(cmd.get("rgb", self.rgb))
                    next_state = (True, "color", "")
            elif cmd.get("on") is True:
                # Home Assistant includes on=True when dimming. Let each member
                # keep its own color or native white temperature and wake if needed.
                payload = {"on": True, "brightness": brightness}
                mode = self._last_solid_mode if self.mode == "off" else self.mode
                next_state = (True, mode, self.effect)
            elif (
                capabilities is not None and capabilities.onboard_scenes and self.mode == "scene" and self.effect
                and {"speed", "palette", "custom_colors"}.intersection(cmd)
            ):
                scene = self.catalog.find(self.effect)
                if scene and scene.get("customizable"):
                    payload = self._scene_command(scene["label"], brightness)
            if payload is None and "brightness" in cmd:
                payload = {"brightness": brightness}

            if payload is None:
                self._on_change(self)
                return self.to_dict()

            results = self._dispatch_command(devs, payload)
            if not scene_stop:
                addressed = {d.id for d in devs}
                results["skipped"] = [mid for mid in self.member_ids
                                      if mid not in addressed or mid in results["skipped"]]
            if cmd.get("stop_effect") and results["failed"]:
                for device in devs:
                    if device.id in results["failed"]:
                        device.discard_stream(self.display_id)
            if not results["succeeded"] or ("effect" in cmd and (results["failed"] or results["skipped"])):
                self._on_change(self)
                raise DisplayCommandError(results)

            self.brightness = brightness
            if "rgb" in cmd or "kelvin" in cmd:
                self._solid_brightness = brightness
            if "scene" in payload:
                applied = [d for d in devs if d.id in results["succeeded"]]
                self._control.register(self, applied, self.display_id, "scene", binding=devs)
            if next_state is not None:
                if "kelvin" in payload:
                    self.kelvin = payload["kelvin"]
                    self._last_solid_mode = "white"
                elif "rgb" in payload:
                    self.rgb = payload["rgb"]
                    self._last_solid_mode = "color"
                self._restore_mode(next_state, capabilities)
                if "effect" in cmd:
                    self._start_stream(self.effect, preset=cmd.get("stream_preset"),
                                       wake=bool(cmd.get("on")), style=style)

            if self.mode in ("off", "color", "white", "scene"):
                self._manual_state = (self.on, self.mode, self.effect)
            self._on_change(self)
            if results["failed"] or results["skipped"]:
                raise DisplayCommandError(results)
            return self.to_dict()

    # ---------- Single-Pass Unified Music, Speech & Designer ----------

    def active_speech_mood(self, now: float | None = None) -> str | None:
        with self._state_lock:
            return speech_mood(self._speech_override, now)

    def arm_speech(self, mood: str = "cheerful", ttl_s: float = 25.0) -> dict[str, Any]:
        """Temporarily override this display's visualizer to speech-tuned 3D Singing Tree."""
        with self._state_lock:
            if self._closed:
                return self.to_dict()
            self._speech_override = new_speech_override(mood, ttl_s)
            self._on_runtime_change(self)
            return self.to_dict()

    def disarm_speech(self, *, token: str | None = None) -> dict[str, Any]:
        with self._state_lock:
            if self._closed:
                return self.to_dict()
            ov = self._speech_override
            if ov is not None:
                if token is not None and ov.get("token") != token:
                    return self.to_dict()
                self._speech_override = None
                self._finish_speech(time.monotonic())
                self._on_runtime_change(self)
            return self.to_dict()

    def _finish_speech(self, now: float) -> None:
        current = self._music_sessions.get("sendspin")
        if not current or current[0].override != "speech":
            return
        music = FrameSource.music("sendspin", self.display_id)
        if self.sync_source == "sendspin":
            label = f"Music ({self.name}): {self.music_visualizer}"
            retained = self._dispatch_parallel(
                self.members(), lambda _i, d: d.finish_speech(music, label, now), timeout=None,
            )
            if any(retained):
                self._music_sessions["sendspin"] = (music, label)
                self._show_music_session()
                return
        self._release_music_session("sendspin")
        self._update_music_state()

    def needs_speech_maintenance(self) -> bool:
        # A lock-free scheduling hint only. An arm racing an idle check will
        # be seen on the next tick. prepare_speech rechecks under the lock.
        session = self._music_sessions.get("sendspin")
        return self._speech_override is not None or (session is not None and session[0].override == "speech")

    def prepare_speech(self, now: float | None = None) -> str | None:
        """End expired overrides before resolving overlapping displays."""
        with self._state_lock:
            if self._closed:
                return None
            armed = self._speech_override is not None
            mood = self.active_speech_mood(now)
            session = self._music_sessions.get("sendspin")
            if mood is None and (armed or (session and session[0].override == "speech")):
                self._speech_override = None
                self._finish_speech(time.monotonic() if now is None else now)
                self._on_runtime_change(self)
            return mood

    def _music_engine_for(self, source: str) -> MusicEffectEngine:
        if source not in self._music_engines:
            self._music_engines[source] = MusicEffectEngine(led_count=self.led_count)
        return self._music_engines[source]

    def _retire_unused_music(self, request: FrameSource, devs: list[ManagedDevice]) -> None:
        if request.kind in self._music_sessions and not any(d.has_lease(request.session_id) for d in devs):
            self._release_music_session(request.kind)
            self._update_music_state()
            self._on_runtime_change(self)

    def _live_idle(self, session: LiveSession) -> None:
        with self._state_lock:
            if self._live_sessions.get(session.request.kind) is session:
                self._retire_unused_music(session.request, self.members())

    def render_and_push_music(
        self, audio: AudioState, source: str, now: float, *, exclude: set[str] | None = None
    ) -> set[str]:
        """Render the complete canvas, returning only members that accepted their slice."""
        with self._state_lock:
            if self._closed:
                return set()
            mood = self.prepare_speech(now) if source == "sendspin" else None
            is_speech = mood is not None
            request = FrameSource.music(source, self.display_id, speech=is_speech)
            if request.priority_for(SYNC_POLICIES[self.sync_source]) is None:
                return set()
            layout = self.layout_snapshot()
            devs = layout.devices
            # Do not compact the canvas when a member is ineligible or already claimed.
            sizes = layout.sizes
            current = self._live_sessions.get(request.kind)
            positions = {
                d.id: span for d, span in zip(devs, pixel_spans(sizes))
                if (not exclude or d.id not in exclude) and (
                    (current and current.owns(d) and current.request == request and d._speech_override is None)
                    or d.can_accept_source(request))
            }
            if not positions:
                self._retire_unused_music(request, devs)
                return set()
            pts = layout.render_points(self.front_yaw_deg)
            if len(pts) != sum(sizes):
                return set()

            if is_speech and self._speech_override is not None:
                # Keep soft TTL alive up to non-extendable hard_expires_at cap
                hard_cap = float(self._speech_override.get("hard_expires_at", self._speech_override["expires_at"]))
                self._speech_override["expires_at"] = min(
                    hard_cap,
                    max(float(self._speech_override["expires_at"]), time.monotonic() + 3.5),
                )

            if is_speech:
                label = f"Speaking ({self.name}): {mood}"
            else:
                prefix = "Music" if request.kind == "sendspin" else "WLED Sync"
                label = f"{prefix} ({self.name}): {self.music_visualizer}"
            program = Program.live_music(
                self._music_engine_for(request.kind), pts, self.active_palette_rgb(), effect=self.music_visualizer,
                preset=None if is_speech else self.preset_store.find_by_name(self.music_visualizer),
                speed=self.speed, sensitivity=self.music_sensitivity, smoothing=self.music_smoothing, mood=mood,
            )
            targets = [d for d in devs if d.id in positions]
            if current and current.feed(program, audio, request, label, targets):
                return set(positions)
            if current:
                current.stop()
            slots = layout.to_physical_frame(list(range(len(pts))))
            outputs = [Output(d, d._control_revision, FramePacer(d.stream_fps, clock=time.monotonic),
                              slots[positions[d.id]])
                       for d in targets]
            session = LiveSession(program, outputs, request, label, audio, on_idle=self._live_idle)
            self._live_sessions[request.kind] = session
            # Settle first-frame arbitration before trying an individual fallback.
            results = self._dispatch_parallel(targets, session.admit, timeout=None)
            accepted = {d.id for d, ok in zip(targets, results) if ok}
            if not accepted:
                self._live_sessions.pop(request.kind, None)
                self._retire_unused_music(request, devs)
                return set()
            if self._music_baseline is None:
                self._music_baseline = (self.on, self.mode, self.effect)
            self._music_sessions[request.kind] = (request, label)
            if self._show_music_session():
                self._on_runtime_change(self)
            return accepted

    def _show_music_session(self) -> bool:
        # Different members can accept different inputs on the same tick.
        # Report the highest priority so the status stays stable between ticks.
        policy = SYNC_POLICIES[self.sync_source]
        _, label = max(self._music_sessions.values(), key=lambda item: item[0].priority_for(policy) or 0)
        if self.mode != "music" or self.effect != label:
            self.on = True
            self.mode = "music"
            self.effect = label
            return True
        return False

    def _drop_ineligible_music(self) -> None:
        removed = False
        for request, _ in list(self._music_sessions.values()):
            if request.priority_for(SYNC_POLICIES[self.sync_source]) is None:
                self._release_music_session(request.kind)
                removed = True
        if removed:
            self._update_music_state()

    def release_music_source(self, source: str) -> None:
        with self._state_lock:
            changed = source in ("sendspin", "speech") and self._speech_override is not None
            if changed:
                self._speech_override = None
            kind = "sendspin" if source == "speech" else FrameSource.music(source).kind
            current = self._music_sessions.get(kind)
            if current and (source != "speech" or current[0].override == "speech"):
                try:
                    self._release_music_session(kind, raise_errors=True)
                finally:
                    self._update_music_state()
                    self._on_runtime_change(self)
            elif changed:
                self._on_runtime_change(self)

    def _release_music_session(self, kind: str, *, raise_errors: bool = False) -> None:
        request, _ = self._music_sessions.pop(kind)
        session = self._live_sessions.pop(kind, None)
        if session:
            session.stop()
        self._dispatch_parallel(
            self.members(), lambda _i, d: d.release_realtime_source(request.session_id),
            timeout=None, raise_errors=raise_errors,
        )

    def _update_music_state(self) -> None:
        if self._music_sessions:
            self._show_music_session()
            return
        self._restore_music_baseline()
        if self.mode == "stream" and not (self._stream_thread and self._stream_thread.is_alive()):
            self._restore_mode(self._manual_state)

    def forget_stream_preset(self, name: str) -> None:
        """Retire a suspended renderer without releasing the current music session."""
        baseline = self._music_baseline
        if baseline is not None and baseline[1:] == ("stream", name):
            self._music_baseline = (baseline[0], self._last_solid_mode, "")
            self._stop_stream()
            self.release_realtime_source(self.display_id)

    def _restore_music_baseline(self) -> None:
        if self._music_baseline is None:
            return
        _, mode, effect = self._music_baseline
        if mode == "stream" and effect not in self.stream_effect_names():
            self.forget_stream_preset(effect)
        on, mode, effect = self._music_baseline
        self._music_baseline = None
        if mode == "music":
            mode, effect = self._last_solid_mode, ""
        self._restore_mode((on, mode, effect))

    def push_designer_frame(
        self, leds: list[RGB], label: str = "Designer Preview", source: str = "designer",
        *, layout: DisplayLayoutSnapshot | None = None,
    ) -> None:
        if self._closed:
            return
        layout = layout or self.layout_snapshot()
        devs, sizes = layout.devices, layout.sizes
        # Discard a stale preview instead of sending its pixels to different members.
        if not devs or devs != self.members() or layout.output_map is not self.definition.output_map:
            return
        spans = pixel_spans(sizes)

        def _push(idx: int, d: ManagedDevice) -> None:
            chunk = leds[spans[idx]]
            if len(chunk) < sizes[idx]:
                chunk = [*chunk, *((0, 0, 0),) * (sizes[idx] - len(chunk))]
            d.push_designer_frame(chunk, label=label, source=source, display_id=self.display_id)

        # A queued frame must finish before a preview can release its lease.
        self._dispatch_parallel(devs, _push, timeout=None)

    def release_realtime_source(self, source: str) -> None:
        devs = self.members()
        self._dispatch_parallel(devs, lambda _i, d: d.release_realtime_source(source))

    # ---------- Joint Multi-Strand Camera Calibration ----------

    def mapper_show_pattern(self, mode: str, k: int = 0, arm: bool = False, source: str = "mapper") -> None:
        if self._closed:
            return
        devs = self.members() if mode == "release" else list(self.calibration_members())
        if mode == "release":
            self._dispatch_parallel(devs, lambda _i, d: d.mapper_show_pattern("release", source=source))
            return
        if mode == "single":
            spans = pixel_spans(tuple(d.calibration_layout().address_count for d in devs))
            if type(k) is not int or not 0 <= k < spans[-1].stop:
                raise ValueError(f"k={k} out of range (0..{spans[-1].stop - 1})")
        # Member arbitration pauses the lower-priority display stream. Keep
        # its worker alive so a release or a failed arm resumes delivery.
        try:
            if mode in ("off", "clear"):
                self._dispatch_parallel(
                    devs,
                    lambda _i, d: d.mapper_show_pattern("off", arm=arm, source=source),
                    raise_errors=True,
                )
                return
            if mode == "all":
                self._dispatch_parallel(
                    devs,
                    lambda _i, d: d.mapper_show_pattern("all", arm=arm, source=source),
                    raise_errors=True,
                )
                return
            if mode == "single":
                def _show(idx: int, d: ManagedDevice) -> None:
                    span = spans[idx]
                    if span.start <= k < span.stop:
                        local_k = k - span.start
                        d.mapper_show_pattern(
                            "single",
                            k=local_k,
                            arm=arm,
                            source=source,
                            rearm=(not arm and local_k == 0),
                        )
                    else:
                        d.mapper_show_pattern("clear", arm=arm, source=source)

                self._dispatch_parallel(devs, _show, raise_errors=True)
                return
        except Exception:
            if arm:
                # Release any member strand that succeeded before another rejected the session
                self._dispatch_parallel(devs, lambda _i, d: d.mapper_show_pattern("release", source=source))
            raise
        raise ValueError(f"Unsupported mapper mode: {mode}")

    def mapper_show_colors(
        self,
        leds_total: list[RGB],
        *,
        arm: bool = False,
        source: str = "mapper",
        rearm: bool = False,
        expected_members: tuple[ManagedDevice, ...] | None = None,
    ) -> None:
        """Split a beacon frame in raw address order across the original members."""
        devs = list(self.calibration_members(expected_members))
        spans = pixel_spans(tuple(d.calibration_layout().address_count for d in devs))
        if len(leds_total) != spans[-1].stop:
            raise ValueError(f"Expected {spans[-1].stop} calibration addresses")

        def _send(idx: int, d: ManagedDevice) -> None:
            d.mapper_show_colors(leds_total[spans[idx]], arm=arm, source=source, rearm=rearm)

        try:
            self._dispatch_parallel(devs, _send, raise_errors=True)
        except Exception:
            if arm:
                self._dispatch_parallel(devs, lambda _i, d: d.mapper_show_pattern("release", source=source))
            raise

    def mapper_add_capture(self, angle_deg: float, points: list[dict[str, Any]]) -> int:
        with self._state_lock:
            if self.definition.output_map is not None:
                raise ValueError("Use the layout editor to change a saved output map")
            self._captures = [c for c in self._captures if c["angle_deg"] != angle_deg]
            self._captures.append({"angle_deg": angle_deg, "points": points})
            self._calibration_revision += 1
            return len(self._captures)

    def mapper_reset(self) -> None:
        with self._state_lock:
            self._captures = []
            self._calibration_revision += 1

    def calibration_members(
        self, expected: tuple[ManagedDevice, ...] | None = None
    ) -> tuple[ManagedDevice, ...]:
        """Snapshot or verify the exact ordered strands addressed by the beacon codes."""
        with self._state_lock:
            if self._closed:
                raise ValueError("Display has been removed")
            if self.definition.output_map is not None:
                raise ValueError("Use the layout editor to change a saved output map")
            members = tuple(self.members())
            if not members or len(members) != len(self.member_ids):
                raise CalibrationConflictError("All display members must be registered to calibrate")
            if expected is not None and members != expected:
                raise ValueError("Display membership or order changed during calibration. Start a new scan.")
            for device in members:
                device.calibration_layout()
            return members

    def mapper_save_result(
        self, result: dict[str, Any], *, expected_members: tuple[ManagedDevice, ...] | None = None
    ) -> dict[str, Any]:
        """Validate the scan against current membership and commit under the same lock."""
        with self._state_lock:
            members = self.calibration_members(expected_members)
            ids = [d.id for d in members]
            if (result.get("display_id", self.display_id) != self.display_id
                    or any(key.endswith("_id") and key != "display_id" for key in result)
                    or result.get("member_ids", ids) != ids):
                raise ValueError("Camera map does not match this display and member order")
            result = {
                **result,
                "display_id": self.display_id,
                "member_ids": ids,
                "arrangement": "joint_camera_map",
                "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            layouts = tuple(d.calibration_layout() for d in members)
            result.setdefault("calibration_layouts", encode_layouts(layouts))
            count = sum(layout.pixel_count for layout in layouts)
            points, meta = decode_camera_map(result, count, member_ids=ids, layouts=layouts)
            atomic_write_json(self.map_file, result)
            with self._geometry_lock:
                self.definition = self.definition.with_camera_map(points, meta)
                self._calibration_revision += 1
            self._on_change(self)
            return result

    def mapper_solve(self) -> dict[str, Any]:
        with self._state_lock:
            devs = self.calibration_members()
            revision = self._calibration_revision
            # Captures are replaced by angle, never edited in place.
            captures = list(self._captures)
            layouts = tuple(d.calibration_layout() for d in devs)
        result = triangulate_captures(captures, count=sum(layout.pixel_count for layout in layouts), layouts=layouts)
        with self._state_lock:
            if revision != self._calibration_revision or layouts != tuple(d.calibration_layout() for d in devs):
                raise ValueError("Display calibration changed during solve. Start a new scan.")
            return self.mapper_save_result(result, expected_members=devs)

    def mapper_clear_saved(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            if self.definition.output_map is not None:
                raise ValueError("Use the layout editor to change a saved output map")
            replay_path(self.map_file).unlink(missing_ok=True)
            if self.map_file.is_file():
                self.map_file.unlink()
            with self._geometry_lock:
                self.definition = self.definition.with_camera_map(None, {})
                self._calibration_revision += 1
            self._on_change(self)

    # ---------- Config, Maps, Export, Serialization ----------

    def plan_definition(self, definition: DisplayDefinition) -> DisplayEdit:
        """Retire old output leases before a different binding can start writing."""
        current = self.definition
        rebind = (current.device_ids != definition.device_ids or current.sample_indices != definition.sample_indices)
        return DisplayEdit(definition, self.members() if rebind else None)

    def plan_edit(
        self, ids: list[str], *, name: str | None = None, arrangement: str | None = None,
        offsets: dict[str, list[float]] | None = None,
    ) -> DisplayEdit:
        """Resolve changes under the display lock without disturbing leases or captures."""
        changed = ids != self.member_ids
        current = self.definition
        if current.output_map is not None:
            if changed or arrangement is not None or offsets is not None:
                raise ValueError("Edit the saved output bindings through the display catalog")
            return self.plan_definition(replace(current, name=current.name if name is None else name))
        assembly = DisplayDefinition.build(
            current.name if name is None else name, ids,
            current.arrangement if arrangement is None else arrangement,
            current.offsets if offsets is None else offsets,
            read_joint_map(self._manager, self.id, ids) if changed else (current.joint_points, current.map_meta),
        )
        return self.plan_definition(assembly)

    def save_edit(self, edit: DisplayEdit) -> None:
        """Publish an edit only after the same registration has been persisted."""
        was_live = self.live
        self._manager._save_displays(edits={self: edit})
        self.finish_edit(edit)
        if self.live != was_live:
            self._manager.publish_inventory("assembly", self._manager.assembly_states())
        else:
            self._on_runtime_change(self)

    def commit_edit(self, edit: DisplayEdit) -> None:
        """Swap the saved definition while preference writes are still excluded."""
        with self._geometry_lock:
            if self.live != edit.definition.complete or (
                edit.previous_members is not None and self.definition.output_map is not None
            ):
                self.binding_epoch += 1
            self.definition = edit.definition
            if edit.previous_members is not None:
                self._calibration_revision += 1
                self._captures.clear()

    def finish_edit(self, edit: DisplayEdit) -> None:
        """Perform any controller work outside the file lock."""
        if edit.previous_members is not None:
            self._stop_stream()
            self._release_display_leases([d for d in edit.previous_members if not d._closed])
        if not self.live or edit.previous_members is not None:
            # A changed route needs a fresh start. Never replay by name or
            # apply the old group's level to newly bound hardware.
            self._speech_override = None
            self._restore_mode(self._manual_state)

    def update_config(
        self,
        *,
        name: str | None = None,
        member_ids: list[str] | None = None,
        arrangement: str | None = None,
        offsets: dict[str, list[float]] | None = None,
    ) -> dict[str, Any]:
        with self._state_lock:
            if self._closed:
                return self.to_dict()
            cleaned = self.name if name is None else str(name).strip()[:80]
            if not cleaned:
                raise ValueError("Display name cannot be empty")
            cleaned_ids = self.member_ids
            if member_ids is not None:
                if not isinstance(member_ids, list) or not member_ids or not all(
                    isinstance(mid, str) and mid in self._manager.devices for mid in member_ids
                ):
                    raise ValueError("Display members must be registered strands")
                cleaned_ids = list(dict.fromkeys(member_ids))
            arr = None if arrangement is None else str(arrangement).strip().lower()
            if arr is not None and arr not in VALID_ARRANGEMENTS:
                raise ValueError(f"Invalid arrangement {arr!r}. Expected one of {VALID_ARRANGEMENTS}")
            edit = self.plan_edit(cleaned_ids, name=cleaned, arrangement=arr, offsets=offsets)
            self.save_edit(edit)
            return self.to_dict()

    def get_map_info(self) -> dict[str, Any]:
        with self._state_lock:
            return self._map_info()

    def _map_info(self) -> dict[str, Any]:
        layout = self.layout_snapshot()
        pts = layout.points_3d()
        devs = layout.devices
        spans = pixel_spans(layout.sizes)
        obs = self.definition.map_meta.get("observed_views") or []
        leds = [
            {
                "index": i,
                "strand_index": strand_index,
                "x": round(x, 4),
                "y": round(y, 4),
                "z": round(z, 4),
                "observed_views": int(obs[i]) if i < len(obs) else 0,
            }
            for strand_index, span in enumerate(spans)
            for i, (x, y, z) in enumerate(pts[span], start=span.start)
        ]
        return {
            "display_id": self.display_id,
            "name": self.name,
            "arrangement": self.arrangement,
            "source": "joint_camera" if (self.arrangement == "joint_camera_map" and self.has_joint_camera_map) else self.arrangement,
            "has_joint_camera_map": self.has_joint_camera_map,
            "member_ids": list(self.member_ids),
            "member_display_types": [d.display_type for d in devs],
            "strand_count": len(devs),
            "led_count": len(leds),
            "razer_count": 0 if self.definition.output_map else _calibration_size(devs, len(self.member_ids)),
            **camera_metadata(self.definition.map_meta),
            "offsets": {key: list(value) for key, value in self.offsets.items()},
            "pending_captures": [
                {"angle_deg": c["angle_deg"], "points": len(c.get("points", []))}
                for c in self._captures
            ],
            "leds": leds,
        }

    def _xmodel_data(self) -> tuple[list[Point3D], str]:
        with self._state_lock:
            return self.points_3d, f"{self.name} Unified 3D"

    def export_xmodel(self) -> str:
        return export_xlights_xml(*self._xmodel_data())

    def to_storage_dict(self) -> dict[str, Any]:
        on, mode, effect = self._manual_state
        return {
            "id": self.id,
            **self.definition.storage_fields(),
            "state": {
                "on": on,
                "brightness": self.brightness,
                "solid_brightness": self._solid_brightness,
                "mode": mode,
                "last_solid_mode": self._last_solid_mode,
                "rgb": list(self.rgb),
                "kelvin": self.kelvin,
                "effect": effect,
                "speed": self.speed,
                "palette": self.palette,
                "custom_colors": list(self.custom_colors),
                "stream_fps": self.stream_fps,
                "front_yaw_deg": self.front_yaw_deg,
                "sync_source": self.sync_source,
                "music_visualizer": self.music_visualizer,
                "music_sensitivity": self.music_sensitivity,
                "music_smoothing": self.music_smoothing,
            },
        }

    def member_changed(self, device_id: str) -> None:
        if self.live and device_id in self.definition.device_ids:
            self._members_changed.set()

    def needs_member_refresh(self) -> bool:
        return self._members_changed.is_set()

    def publish_member_changes(self) -> None:
        # Coalesce a burst of device events. Never wait behind a display
        # command, which already publishes its own final snapshot.
        if not self._state_lock.acquire(blocking=False):
            return
        try:
            if self.live and not self._closed and self._members_changed.is_set():
                self._on_runtime_change(self)
        finally:
            self._state_lock.release()

    def light_state(self, devices: list[ManagedDevice]) -> dict[str, Any]:
        """The same compact state is used by the phone controls and live inventory."""
        return {**self._levels(devices), **effective_controls(self, self.display_id, devices)}

    @staticmethod
    def _levels(devices: list[ManagedDevice]) -> dict[str, Any]:
        if not devices:
            return {}
        powered = sum(d.on for d in devices)
        levels = [d.brightness for d in devices]
        colors = {
            (None, d.kelvin)
            if d.mode == "white"
            or (d.mode == "off" and d._last_solid_mode == "white" and d.capabilities.kelvin_range is not None)
            else (tuple(d.rgb), None)
            for d in devices
        }
        rgb, kelvin = next(iter(colors)) if len(colors) == 1 else (None, None)
        return {
            "on": powered > 0,
            "mixed_power": 0 < powered < len(devices),
            "brightness": int(sum(levels) / len(levels) + 0.5),
            "mixed_brightness": len(set(levels)) > 1,
            "rgb": list(rgb) if rgb is not None else None,
            "kelvin": kelvin,
            "mixed_color": len(colors) > 1,
        }

    def to_dict(self) -> dict[str, Any]:
        with self._geometry_lock:
            assembly = self.definition
            devs = [d for mid in assembly.device_ids if (d := self._manager.devices.get(mid)) is not None]
        member_ids = list(assembly.device_ids)
        mood = speech_mood(self._speech_override) or ""
        capabilities = DeviceCapabilities.combined([d.capabilities for d in devs])
        calibration_size = 0 if assembly.output_map else _calibration_size(devs, len(member_ids))
        if capabilities and not calibration_size:
            capabilities = replace(capabilities, calibration_pixel_count=0, calibration_layout=None)
        any_reachable = any(d.reachable for d in devs)
        all_reachable = bool(devs) and all(d.reachable for d in devs)
        levels = self._levels(devs)
        controls = effective_controls(self, self.display_id, devs)
        return {
            "id": self.id,
            "name": assembly.name,
            "display_id": self.display_id,
            "kind": "assembly",
            "geometry_source": "outputs" if assembly.output_map else "devices",
            "light_state": {**levels, **controls},
            "capabilities": capabilities.to_dict() if capabilities else None,
            "member_ids": member_ids,
            "member_names": [d.name for d in devs],
            "strand_count": len(devs),
            "led_count": capabilities.pixel_count if capabilities else 0,
            "razer_count": calibration_size,
            "calibration_counts": [d.capabilities.calibration_pixel_count for d in devs] if calibration_size else [],
            "arrangement": assembly.arrangement,
            "offsets": {k: list(v) for k, v in assembly.offsets.items()},
            "has_joint_camera_map": assembly.joint_points is not None,
            "reachable": any_reachable,
            "all_reachable": all_reachable,
            "has_saved_solid": self._solid_brightness is not None,
            "unsaved_preferences": self.unsaved_preferences,
            "on": levels.get("on", self.on),
            "brightness": self.brightness,
            **controls,
            "rgb": list(self.rgb),
            "kelvin": self.kelvin,
            "stream_fps": self.stream_fps,
            "stream_error_count": self._stream_status.errors,
            "direct_delivery": self._stream_status.delivery() if self._stream_style else {},
            "last_stream_error": self._stream_status.last_error,
            "failed_stream_members": list(self._stream_status.failed_members),
            "front_yaw_deg": self.front_yaw_deg,
            "sync_source": self.sync_source,
            "music_visualizer": self.music_visualizer,
            "music_visualizers": self.music_visualizer_names(),
            "music_sensitivity": self.music_sensitivity,
            "music_smoothing": self.music_smoothing,
            "speech_active": bool(mood),
            "speech_mood": mood,
            "effects": self._effects_for(capabilities),
            "stream_effects": self.stream_effect_names(),
            "palettes": list(PALETTES.keys()),
        }

    def close(self) -> None:
        with self._state_lock:
            self._closed = True
            self._speech_override = None
            self._stop_stream()
            self._release_display_leases()
        self._executor.shutdown(wait=False)
