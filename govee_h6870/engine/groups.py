"""Unified multi-strand 3D canvas groups (single-pass N*250-LED rendering & joint calibration)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import logging
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING, Any, Callable

from ..effects.audio import DEFAULT_VISUALIZER, MUSIC_VISUALIZERS, SPEECH_MOODS, AudioState, MusicEffectEngine
from ..effects.calibration import triangulate_captures
from ..effects.composer import ComposedEffectRenderer
from ..effects.spatial import STREAM_EFFECTS, export_xlights_xml
from ..protocol import LED_COUNT, PALETTES, RAZER_COUNT, SceneCatalog
from ..rendering import Point3D, RGB
from ..rendering.geometry import (
    compose_unified_points,
    deinterleave as _scatter_interleaved,
    interleave as _gather_interleaved,
    normalize_yaw_deg,
    rotate_points_z,
)
from .arbiter import SYNC_POLICIES, FrameSource
from .camera_map import decode_camera_map
from .config import atomic_write_json
from .pacing import FramePacer
from .presets import PresetStore
from .streaming import FrameDeliveryError, StreamRunner, StreamStatus

if TYPE_CHECKING:
    from .device_manager import DeviceManager, H6870Device

_LOGGER = logging.getLogger(__name__)

VALID_ARRANGEMENTS = ("stacked", "interleaved", "side_by_side", "joint_camera_map")


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _saved_int(raw: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        return max(minimum, min(maximum, int(raw)))
    except (TypeError, ValueError, OverflowError):
        return default


def _saved_rgb(raw: Any) -> list[int] | None:
    if not isinstance(raw, list) or len(raw) != 3:
        return None
    try:
        return [max(0, min(255, int(c))) for c in raw]
    except (TypeError, ValueError, OverflowError):
        return None


def _sanitize_offsets(raw: Any) -> dict[str, list[float]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[float]] = {}
    for k, val in raw.items():
        if isinstance(val, (list, tuple)) and len(val) >= 3:
            try:
                out[str(k)] = [
                    round(_clamp(float(val[0]), -20.0, 20.0), 3),
                    round(_clamp(float(val[1]), -20.0, 20.0), 3),
                    round(_clamp(float(val[2]), -20.0, 20.0), 3),
                ]
            except (TypeError, ValueError, OverflowError):
                continue
    return out


class StrandGroup:
    """Treats 2+ H6870 strands as one unified N*250-LED 3D lighting canvas."""

    def __init__(
        self,
        group_id: str,
        name: str,
        member_ids: list[str],
        *,
        manager: DeviceManager,
        catalog: SceneCatalog,
        preset_store: PresetStore,
        data_dir: Path,
        on_change: Callable[[StrandGroup], None],
        on_runtime_change: Callable[[StrandGroup], None] | None = None,
        arrangement: str = "stacked",
        offsets: dict[str, list[float]] | None = None,
        state: dict[str, Any] | None = None,
    ) -> None:
        self.id = group_id
        self.name = name
        self.member_ids: list[str] = list(dict.fromkeys(str(m) for m in member_ids if m))
        self._manager = manager
        self.catalog = catalog
        self.preset_store = preset_store
        self.data_dir = data_dir
        self._on_change = on_change
        self._on_runtime_change = on_runtime_change or on_change
        self.arrangement = arrangement if arrangement in VALID_ARRANGEMENTS else "stacked"
        self.offsets: dict[str, list[float]] = _sanitize_offsets(offsets or {})
        self.map_file = self.data_dir / f"map_group_{self.id}.json"

        self._state_lock = threading.RLock()
        self._closed: bool = False
        self._stream_thread: threading.Thread | None = None
        self._stream_status = StreamStatus()
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix=f"grp-{self.id[:8]}")
        self._music_engine = MusicEffectEngine(led_count=max(1, len(self.member_ids)) * LED_COUNT)

        st = state or {}
        # Older files may have captured a worker or lease mid-frame. Loading
        # preferences never starts a worker or sends a command to a strand.
        mode = st.get("mode")
        self.on = st.get("on") is True and mode in ("color", "white", "scene")
        self.mode = mode if self.on else "off"
        self.effect = str(st.get("effect", "")) if self.mode == "scene" else ""
        self._manual_state = (self.on, self.mode, self.effect)
        self.brightness = _saved_int(st.get("brightness"), 100, 1, 100)
        self.rgb = _saved_rgb(st.get("rgb")) or [255, 180, 100]
        self.kelvin = _saved_int(st.get("kelvin"), 2700, 2000, 9000)
        self.speed = _saved_int(st.get("speed"), 50, 0, 100)
        pal = str(st.get("palette", "Default"))
        self.palette: str = pal if pal in PALETTES else "Default"
        colors = st.get("custom_colors")
        self.custom_colors: list[list[int]] = []
        if isinstance(colors, list):
            self.custom_colors = [rgb for c in colors[:6] if (rgb := _saved_rgb(c)) is not None]
        self._stream_pacer = FramePacer(_saved_int(st.get("stream_fps"), 30, 10, 50))
        self.front_yaw_deg: int = self._normalize_yaw_deg(st.get("front_yaw_deg", 0))
        src = str(st.get("sync_source", "sendspin")).strip().lower()
        self.sync_source: str = src if src in ("off", "sendspin", "wled_ddp") else "sendspin"
        self.music_visualizer: str = str(st.get("music_visualizer", DEFAULT_VISUALIZER))
        self.music_sensitivity: int = _saved_int(st.get("music_sensitivity"), 100, 10, 300)
        self.music_smoothing: int = _saved_int(st.get("music_smoothing"), 35, 0, 95)
        self._music_sessions: dict[str, tuple[FrameSource, str]] = {}
        self._music_baseline: tuple[bool, str, str] | None = None
        self._speech_override: dict[str, Any] | None = None

        self._captures: list[dict[str, Any]] = []
        self._joint_points: list[Point3D] | None = None
        self._map_meta: dict[str, Any] = {}
        self.has_joint_camera_map: bool = False
        self._load_joint_map()

    def _load_joint_map(self) -> None:
        self._joint_points = None
        self._map_meta = {}
        self.has_joint_camera_map = False
        if self.map_file.is_file():
            try:
                data = json.loads(self.map_file.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or data.get("group_id", self.id) != self.id:
                    raise ValueError("Camera map belongs to a different group")
                self._joint_points, self._map_meta = decode_camera_map(
                    data, self.led_count, member_ids=self.member_ids
                )
                self.has_joint_camera_map = True
            except (OSError, ValueError) as exc:
                _LOGGER.warning("Ignoring joint 3D map %s: %s", self.map_file, exc)
        if not self.has_joint_camera_map and self.arrangement == "joint_camera_map":
            self.arrangement = "stacked"

    def members(self) -> list[H6870Device]:
        return [self._manager.devices[mid] for mid in self.member_ids if mid in self._manager.devices]

    @property
    def led_count(self) -> int:
        return len(self.members()) * LED_COUNT

    @property
    def points_3d(self) -> list[Point3D]:
        devs = self.members()
        if not devs:
            return []
        expected = len(devs) * LED_COUNT
        if self.arrangement == "joint_camera_map" and self._joint_points and len(self._joint_points) == expected:
            return list(self._joint_points)
        offsets_list: list[Point3D] | None = None
        if self.offsets:
            offsets_list = []
            m = len(devs)
            for i, d in enumerate(devs):
                raw = self.offsets.get(d.id)
                if raw and len(raw) >= 3:
                    offsets_list.append((float(raw[0]), float(raw[1]), float(raw[2])))
                elif self.arrangement == "side_by_side":
                    offsets_list.append(((i - (m - 1) / 2.0) * 2.2, 0.0, 0.0))
                else:
                    offsets_list.append((0.0, 0.0, 0.0))
        eff_arr = "stacked" if self.arrangement == "joint_camera_map" else self.arrangement
        return compose_unified_points([d.points_3d for d in devs], arrangement=eff_arr, offsets=offsets_list)

    @staticmethod
    def _normalize_yaw_deg(raw: Any) -> int:
        return normalize_yaw_deg(raw)

    def _base_render_points(self) -> list[Point3D]:
        pts = self.points_3d
        devs = self.members()
        if self.arrangement == "interleaved" and len(devs) > 1 and len(pts) == len(devs) * LED_COUNT:
            return _gather_interleaved(pts, len(devs))
        return pts

    def render_points(self) -> list[Point3D]:
        """Return 3D points in logical render order rotated by ``front_yaw_deg``."""
        return rotate_points_z(self._base_render_points(), self.front_yaw_deg)

    def to_physical_frame(self, frame: list[RGB]) -> list[RGB]:
        """Convert logical render frame back to physical [Strand 0, Strand 1, ...] order."""
        devs = self.members()
        if self.arrangement == "interleaved" and len(devs) > 1 and len(frame) == len(devs) * LED_COUNT:
            return _scatter_interleaved(frame, len(devs))
        return frame

    def active_palette_rgb(self) -> list[RGB]:
        if self.custom_colors:
            return [(c[0], c[1], c[2]) for c in self.custom_colors]
        return list(PALETTES.get(self.palette, []))

    def stream_effect_names(self) -> list[str]:
        return [*STREAM_EFFECTS.keys(), *self.preset_store.stream_names()]

    def music_visualizer_names(self) -> list[str]:
        return [*MUSIC_VISUALIZERS, *self.preset_store.music_names()]

    def effect_list(self) -> list[str]:
        return [*self.stream_effect_names(), *self.catalog.favorite_labels()]

    def _source_id(self) -> str:
        return f"group:{self.id}"

    def _dispatch_parallel(
        self,
        devs: list[H6870Device],
        fn: Callable[[int, H6870Device], Any],
        *,
        raise_errors: bool = False,
    ) -> list[Any]:
        if not devs:
            return []
        if len(devs) == 1 or self._closed:
            results_seq: list[Any] = []
            first_err: Exception | None = None
            for i, d in enumerate(devs):
                try:
                    results_seq.append(fn(i, d))
                except Exception as exc:
                    if raise_errors and first_err is None:
                        first_err = exc
                    else:
                        _LOGGER.debug("Group %s member dispatch error: %s", self.id, exc)
                    results_seq.append(None)
            if first_err is not None:
                raise first_err
            return results_seq
        try:
            futs = [self._executor.submit(fn, i, d) for i, d in enumerate(devs)]
        except RuntimeError:
            # Executor was shut down concurrently during close(); fall back sequentially.
            results_fb: list[Any] = []
            first_err = None
            for i, d in enumerate(devs):
                try:
                    results_fb.append(fn(i, d))
                except Exception as exc:
                    if raise_errors and first_err is None:
                        first_err = exc
                    else:
                        _LOGGER.debug("Group %s fallback dispatch error: %s", self.id, exc)
                    results_fb.append(None)
            if first_err is not None:
                raise first_err
            return results_fb
        results: list[Any] = []
        first_err: Exception | None = None
        for f in futs:
            try:
                results.append(f.result(timeout=3.0))
            except Exception as exc:
                if raise_errors and first_err is None:
                    first_err = exc
                else:
                    _LOGGER.debug("Group %s parallel member dispatch error: %s", self.id, exc)
                results.append(None)
        if first_err is not None:
            raise first_err
        return results

    @property
    def stream_fps(self) -> int:
        return self._stream_pacer.fps

    @stream_fps.setter
    def stream_fps(self, value: int) -> None:
        self._stream_pacer.fps = max(10, min(50, int(value)))

    def _stop_stream(self) -> None:
        if self._stream_thread and self._stream_thread.is_alive():
            self._stream_pacer.stop()
            self._stream_thread.join(timeout=1.5)
        self._stream_thread = None

    def _release_group_leases(self, devs: list[H6870Device] | None = None) -> None:
        targets = devs if devs is not None else self.members()
        src = self._source_id()
        sessions = list(self._music_sessions.values())
        self._music_sessions.clear()
        self._restore_music_baseline()

        def _rel(_i: int, d: H6870Device) -> None:
            d.release_realtime_source(src)
            for request, _label in sessions:
                d.release_realtime_source(request.session_id)

        self._dispatch_parallel(targets, _rel)

    def _start_stream(self, effect_name: str) -> None:
        self._stop_stream()
        devs = self.members()
        if not devs:
            return
        base_pts = self._base_render_points()
        last_yaw = self.front_yaw_deg
        pts = rotate_points_z(base_pts, last_yaw)
        if effect_name in STREAM_EFFECTS:
            renderer = STREAM_EFFECTS[effect_name](pts, lambda: float(self.speed), self.active_palette_rgb)
        else:
            preset = self.preset_store.find_by_name(effect_name)
            if preset is None:
                raise ValueError(f"Unknown stream effect or custom preset: {effect_name}")
            composed = ComposedEffectRenderer(preset)

            def renderer(t: float) -> list[RGB]:
                return composed.render(pts, t, palette=self.active_palette_rgb(), speed_pct=float(self.speed))

        pacer = self._stream_pacer = FramePacer(self.stream_fps)
        request = FrameSource("stream", self._source_id(), self.id, override="stream")
        label = f"{self.name}: {effect_name}"

        def publish(ended: bool) -> None:
            if self._closed or self._stream_pacer is not pacer:
                return
            if ended:
                # Only retire this stream. A live source may still be driving
                # the same group and must keep its independent lease.
                self.release_realtime_source(request.session_id)
                if self.mode == "music":
                    self._music_baseline = self._manual_state
                elif self.mode == "stream":
                    if runner.status.last_error:
                        self.on, self.mode, self.effect = self._manual_state
                    else:
                        self.on = any(d.on for d in self.members())
                        self.mode = "color" if self.on else "off"
                        self.effect = ""
            self._on_runtime_change(self)

        retry_after: dict[str, float] = {}

        def step(elapsed: float) -> float | None:
            nonlocal last_yaw
            cur_devs = self.members()
            if self._closed or not cur_devs or len(cur_devs) * LED_COUNT != len(pts):
                return None
            cur_yaw = self.front_yaw_deg
            if cur_yaw != last_yaw:
                pts[:] = rotate_points_z(base_pts, cur_yaw)
                last_yaw = cur_yaw
            frame = self.to_physical_frame(renderer(elapsed))
            if pacer.stopped or self._closed:
                return None
            if len(frame) != len(pts):
                raise ValueError(f"Expected {len(pts)} pixels, got {len(frame)}")
            now = time.monotonic()

            def _send(idx: int, d: H6870Device) -> bool:
                if pacer.stopped or self._closed or now < retry_after.get(d.id, 0):
                    return False
                chunk = frame[idx * LED_COUNT : (idx + 1) * LED_COUNT]
                return d.push_group_frame(chunk, source=request, mode="stream", label=label)

            # False means preemption or backoff. Dispatch returns None for a
            # failed call. A failed member never shifts another member's slice.
            accepted = self._dispatch_parallel(cur_devs, _send)
            failed = tuple(
                d.id for d, ok in zip(cur_devs, accepted)
                if ok is None or now < retry_after.get(d.id, 0)
            )
            if not any(accepted):
                if any(d.id not in failed and not d._closed and not d._manual_off and d._owner is not None
                       for d in cur_devs):
                    runner.report_members(failed)
                    return time.monotonic() + 0.15
                if failed:
                    retry_after.clear()
                    raise FrameDeliveryError(failed)
                return None
            for dev, ok in zip(cur_devs, accepted):
                if ok is None:
                    retry_after[dev.id] = now + 0.15
                elif ok:
                    retry_after.pop(dev.id, None)
            runner.report_members(failed)
            # Wait for the last member to be ready to avoid partial frames.
            return max(d.next_frame_time(request.session_id) for d in cur_devs)

        runner = StreamRunner(pacer, self._state_lock, publish)
        self._stream_status = runner.status
        self._stream_thread = threading.Thread(target=runner.run, args=(step,), name=f"group-stream-{self.id}", daemon=True)
        self._stream_thread.start()

    def apply_command(self, cmd: dict[str, Any]) -> dict[str, Any]:
        """Apply a lighting or config command across the unified group."""
        with self._state_lock:
            if self._closed:
                return self.to_dict()
            devs = self.members()
            if "speed" in cmd:
                self.speed = max(0, min(100, int(cmd["speed"])))
            if "front_yaw_deg" in cmd:
                self.front_yaw_deg = self._normalize_yaw_deg(cmd["front_yaw_deg"])
            if "stream_fps" in cmd:
                self.stream_fps = cmd["stream_fps"]
            if "palette" in cmd:
                pal = str(cmd["palette"])
                if pal in PALETTES:
                    self.palette = pal
                    self.custom_colors = []
            if "custom_colors" in cmd and isinstance(cmd["custom_colors"], list):
                parsed_colors: list[list[int]] = []
                for c in cmd["custom_colors"]:
                    if isinstance(c, (list, tuple)) and len(c) == 3:
                        parsed_colors.append([int(c[0]) & 0xFF, int(c[1]) & 0xFF, int(c[2]) & 0xFF])
                    elif isinstance(c, str):
                        h = c.strip().lstrip("#")
                        if len(h) == 6:
                            try:
                                parsed_colors.append([int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)])
                            except ValueError:
                                continue
                self.custom_colors = parsed_colors[:6]
            if "music_visualizer" in cmd:
                vis = str(cmd["music_visualizer"])
                if vis in self.music_visualizer_names():
                    self.music_visualizer = vis
            if "music_sensitivity" in cmd:
                self.music_sensitivity = max(10, min(300, int(cmd["music_sensitivity"])))
            if "music_smoothing" in cmd:
                self.music_smoothing = max(0, min(95, int(cmd["music_smoothing"])))
            if "sync_source" in cmd:
                src = str(cmd["sync_source"]).strip().lower()
                if src in SYNC_POLICIES:
                    self.sync_source = src
                    for request, _label in list(self._music_sessions.values()):
                        if request.priority_for(SYNC_POLICIES[src]) is None:
                            self._release_music_session(request.kind)

            if "brightness" in cmd:
                self.brightness = max(1, min(100, int(cmd["brightness"])))
                if not any(k in cmd for k in ("on", "rgb", "kelvin", "scene", "effect", "stop_effect")):
                    bri = self.brightness
                    self._dispatch_parallel(devs, lambda _i, d: d.apply_command({"brightness": bri}))

            if cmd.get("on") is False:
                self._stop_stream()
                self._release_group_leases(devs)
                self.on = False
                self.mode = "off"
                self.effect = ""
                self._dispatch_parallel(devs, lambda _i, d: d.apply_command({"on": False}))
            elif cmd.get("stop_effect"):
                self._stop_stream()
                self._release_group_leases(devs)
                self.on = True
                self.mode = "color"
                self.effect = ""
                rgb = list(self.rgb)
                bri = self.brightness
                self._dispatch_parallel(devs, lambda _i, d: d.apply_command({"on": True, "brightness": bri, "rgb": rgb}))
            elif "effect" in cmd and cmd["effect"]:
                eff = str(cmd["effect"])
                if eff in self.stream_effect_names():
                    self._release_group_leases(devs)
                    self.on = True
                    self.mode = "stream"
                    self.effect = eff
                    bri = self.brightness
                    # Ensure members are powered on and at group brightness so they accept group frames
                    self._dispatch_parallel(devs, lambda _i, d: d.apply_command({"on": True, "brightness": bri}))
                    self._start_stream(eff)
                else:
                    sc = self.catalog.find(eff)
                    if sc is None:
                        raise ValueError(f"Unknown effect or scene: {eff}")
                    self._stop_stream()
                    self._release_group_leases(devs)
                    self.on = True
                    self.mode = "scene"
                    self.effect = sc["label"]
                    payload = {"scene": sc["label"], "brightness": self.brightness, "speed": self.speed}
                    if self.custom_colors:
                        payload["custom_colors"] = list(self.custom_colors)
                    else:
                        payload["palette"] = self.palette
                    self._dispatch_parallel(devs, lambda _i, d: d.apply_command(payload))
            elif "scene" in cmd and cmd["scene"]:
                sc = self.catalog.find(str(cmd["scene"]))
                if sc is None:
                    raise ValueError(f"Unknown scene: {cmd['scene']}")
                self._stop_stream()
                self._release_group_leases(devs)
                self.on = True
                self.mode = "scene"
                self.effect = sc["label"]
                payload = {"scene": sc["label"], "brightness": self.brightness, "speed": self.speed}
                if self.custom_colors:
                    payload["custom_colors"] = list(self.custom_colors)
                else:
                    payload["palette"] = self.palette
                self._dispatch_parallel(devs, lambda _i, d: d.apply_command(payload))
            elif "kelvin" in cmd:
                self._stop_stream()
                self._release_group_leases(devs)
                self.kelvin = max(2000, min(9000, int(cmd["kelvin"])))
                self.on = True
                self.mode = "white"
                self.effect = ""
                k_val, bri = self.kelvin, self.brightness
                self._dispatch_parallel(devs, lambda _i, d: d.apply_command({"on": True, "brightness": bri, "kelvin": k_val}))
            elif "rgb" in cmd and isinstance(cmd["rgb"], (list, tuple)) and len(cmd["rgb"]) == 3:
                self._stop_stream()
                self._release_group_leases(devs)
                self.rgb = [int(cmd["rgb"][0]) & 0xFF, int(cmd["rgb"][1]) & 0xFF, int(cmd["rgb"][2]) & 0xFF]
                self.on = True
                self.mode = "color"
                self.effect = ""
                rgb, bri = list(self.rgb), self.brightness
                self._dispatch_parallel(devs, lambda _i, d: d.apply_command({"on": True, "brightness": bri, "rgb": rgb}))
            elif cmd.get("on") is True:
                self.on = True
                if self.mode == "off":
                    self.mode = "color"
                bri = self.brightness
                self._dispatch_parallel(devs, lambda _i, d: d.apply_command({"on": True, "brightness": bri}))
                if (self.mode == "stream" and self.effect in self.stream_effect_names()
                        and not (self._stream_thread and self._stream_thread.is_alive())):
                    self._start_stream(self.effect)
            elif self.mode == "scene" and self.effect and {"speed", "palette", "custom_colors"}.intersection(cmd):
                sc = self.catalog.find(self.effect)
                if sc and sc.get("customizable"):
                    payload: dict[str, Any] = {"scene": sc["label"], "brightness": self.brightness, "speed": self.speed}
                    if self.custom_colors:
                        payload["custom_colors"] = list(self.custom_colors)
                    else:
                        payload["palette"] = self.palette
                    self._dispatch_parallel(devs, lambda _i, d: d.apply_command(payload))

            if self.mode in ("off", "color", "white", "scene"):
                self._manual_state = (self.on, self.mode, self.effect)
            self._on_change(self)
            return self.to_dict()

    # ---------- Single-Pass Unified Music, Speech & Designer ----------

    def active_speech_mood(self, now: float | None = None) -> str | None:
        with self._state_lock:
            ov = self._speech_override
            if not ov:
                return None
            t = time.monotonic() if now is None else now
            if t > float(ov.get("expires_at", 0.0)) or t > float(ov.get("hard_expires_at", float("inf"))):
                self._speech_override = None
                return None
            return str(ov.get("mood", "cheerful"))

    def arm_speech(self, mood: str = "cheerful", ttl_s: float = 25.0) -> dict[str, Any]:
        """Temporarily override this group's visualizer to speech-tuned 3D Singing Tree."""
        clean_mood = str(mood or "cheerful").strip().lower()
        if clean_mood not in SPEECH_MOODS:
            clean_mood = "cheerful"
        ttl = max(5.0, min(120.0, float(ttl_s)))
        with self._state_lock:
            if self._closed:
                return self.to_dict()
            now = time.monotonic()
            seq = int(getattr(self, "_speech_seq", 0)) + 1
            self._speech_seq = seq
            self._speech_override = {
                "mood": clean_mood,
                "expires_at": now + ttl,
                "hard_expires_at": now + ttl,
                "token": str(seq),
            }
            self._on_runtime_change(self)
            return self.to_dict()

    def disarm_speech(self, *, token: str | None = None) -> dict[str, Any]:
        with self._state_lock:
            ov = self._speech_override
            if ov is not None:
                if token is not None and ov.get("token") != token:
                    return self.to_dict()
                self._speech_override = None
                self._release_speech_session()
                self._on_runtime_change(self)
            return self.to_dict()

    def _release_speech_session(self) -> None:
        current = self._music_sessions.get("sendspin")
        if current and current[0].override == "speech":
            self._release_music_session("sendspin")

    def prepare_speech(self, now: float) -> str | None:
        """Release an expired speech lease before resolving overlapping groups."""
        with self._state_lock:
            mood = self.active_speech_mood(now)
            if mood is None:
                self._release_speech_session()
            return mood

    def render_and_push_music(
        self, audio: AudioState, source: str, now: float, *, exclude: set[str] | None = None
    ) -> set[str]:
        """Render the complete canvas, returning only members that accepted their slice."""
        with self._state_lock:
            if self._closed:
                return set()
            speech_mood = self.prepare_speech(now) if source == "sendspin" else None
            is_speech = speech_mood is not None
            request = FrameSource.music(source, self.id, speech=is_speech)
            if request.priority_for(SYNC_POLICIES[self.sync_source]) is None:
                return set()
            devs = self.members()
            # Do not compact the canvas when a member is ineligible or already claimed.
            positions = {
                d.id: idx for idx, d in enumerate(devs)
                if (not exclude or d.id not in exclude) and d.can_accept_source(request)
            }
            if not positions:
                if request.kind in self._music_sessions and not any(d.has_lease(request.session_id) for d in devs):
                    self._release_music_session(request.kind)
                return set()
            pts = self.render_points()
            if len(pts) != len(devs) * LED_COUNT:
                return set()

            if is_speech and self._speech_override is not None:
                # Keep soft TTL alive up to non-extendable hard_expires_at cap
                hard_cap = float(self._speech_override.get("hard_expires_at", self._speech_override["expires_at"]))
                self._speech_override["expires_at"] = min(
                    hard_cap,
                    max(float(self._speech_override["expires_at"]), time.monotonic() + 3.5),
                )

            if is_speech:
                viz_name = "3D Singing Tree"
                label = f"Speaking ({self.name}): {speech_mood}"
                custom_preset = None
            else:
                viz_name = self.music_visualizer
                prefix = "Music" if request.kind == "sendspin" else "WLED Sync"
                label = f"{prefix} ({self.name}): {viz_name}"
                custom_preset = self.preset_store.find_by_name(viz_name)

            frame = self.to_physical_frame(
                self._music_engine.render(
                    viz_name,
                    audio,
                    pts,
                    self.active_palette_rgb(),
                    now,
                    sensitivity=self.music_sensitivity / 100.0,
                    smoothing=self.music_smoothing / 100.0,
                    speed=float(self.speed),
                    custom_preset=custom_preset,
                    speech_mode=is_speech,
                    speech_mood=speech_mood or "cheerful",
                )
            )

            def _push(_idx: int, d: H6870Device) -> bool:
                start = positions[d.id] * LED_COUNT
                return d.push_group_frame(frame[start : start + LED_COUNT], source=request, mode="music", label=label)

            targets = [d for d in devs if d.id in positions]
            results = self._dispatch_parallel(targets, _push)
            accepted = {d.id for d, ok in zip(targets, results) if ok}
            if not accepted:
                return set()
            if self._music_baseline is None:
                self._music_baseline = (self.on, self.mode, self.effect)
            self._music_sessions[request.kind] = (request, label)
            self._show_music_session()
            return accepted

    def _show_music_session(self) -> None:
        # Different members can accept different inputs on the same tick.
        # Report the highest priority so the status stays stable between ticks.
        policy = SYNC_POLICIES[self.sync_source]
        _, label = max(self._music_sessions.values(), key=lambda item: item[0].priority_for(policy) or 0)
        if self.mode != "music" or self.effect != label:
            self.on = True
            self.mode = "music"
            self.effect = label
            self._on_runtime_change(self)

    def release_music_source(self, source: str) -> None:
        with self._state_lock:
            if source in ("sendspin", "speech") and self._speech_override is not None:
                self._speech_override = None
                self._on_runtime_change(self)
            self._release_music_session(FrameSource.music(source).kind)

    def _release_music_session(self, kind: str) -> None:
        session = self._music_sessions.pop(kind, None)
        if session is None:
            return
        request, _label = session
        self._dispatch_parallel(self.members(), lambda _i, d: d.release_realtime_source(request.session_id))
        if self._music_sessions:
            self._show_music_session()
            return
        self._restore_music_baseline()
        if self.mode == "stream" and not self._closed and not (self._stream_thread and self._stream_thread.is_alive()):
            self._start_stream(self.effect)
        self._on_runtime_change(self)

    def _restore_music_baseline(self) -> None:
        if self._music_baseline is None:
            return
        self.on, self.mode, self.effect = self._music_baseline
        self._music_baseline = None
        if not self.on:
            self.mode, self.effect = "off", ""
        elif self.mode == "music" or (self.mode == "stream" and self.effect not in self.stream_effect_names()):
            self.mode, self.effect = "color", ""

    def push_designer_frame(self, leds: list[RGB], label: str = "Designer Preview", source: str = "designer") -> None:
        if self._closed:
            return
        devs = self.members()
        if not devs:
            return

        def _push(idx: int, d: H6870Device) -> None:
            chunk = leds[idx * LED_COUNT : (idx + 1) * LED_COUNT]
            if len(chunk) < LED_COUNT:
                chunk = [*chunk, *((0, 0, 0),) * (LED_COUNT - len(chunk))]
            d.push_designer_frame(chunk, label=label, source=source)

        self._dispatch_parallel(devs, _push)

    def release_realtime_source(self, source: str) -> None:
        devs = self.members()
        self._dispatch_parallel(devs, lambda _i, d: d.release_realtime_source(source))

    # ---------- Joint Multi-Strand Camera Calibration ----------

    def mapper_show_pattern(self, mode: str, k: int = 0, arm: bool = False, source: str = "mapper") -> None:
        if self._closed:
            return
        devs = self.members()
        if not devs:
            raise ValueError("Group has no registered member strands")
        if mode == "release":
            self._dispatch_parallel(devs, lambda _i, d: d.mapper_show_pattern("release", source=source))
            return
        if arm:
            self._stop_stream()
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
                total_r = len(devs) * RAZER_COUNT
                if not (0 <= k < total_r):
                    raise ValueError(f"k={k} out of range (0..{total_r - 1})")
                target_idx = k // RAZER_COUNT
                local_k = k % RAZER_COUNT

                def _show(idx: int, d: H6870Device) -> None:
                    if idx == target_idx:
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
        expected_members: tuple[H6870Device, ...] | None = None,
    ) -> None:
        """Display an arbitrary N*243-LED Razer frame across the original scan members."""
        devs = list(self.calibration_members(expected_members))
        if arm:
            self._stop_stream()

        def _send(idx: int, d: H6870Device) -> None:
            chunk = leds_total[idx * RAZER_COUNT : (idx + 1) * RAZER_COUNT]
            d.mapper_show_colors(chunk, arm=arm, source=source, rearm=rearm)

        try:
            self._dispatch_parallel(devs, _send, raise_errors=True)
        except Exception:
            if arm:
                self._dispatch_parallel(devs, lambda _i, d: d.mapper_show_pattern("release", source=source))
            raise

    def mapper_add_capture(self, angle_deg: float, points: list[dict[str, Any]]) -> int:
        with self._state_lock:
            self._captures = [c for c in self._captures if c["angle_deg"] != angle_deg]
            self._captures.append({"angle_deg": angle_deg, "points": points})
            return len(self._captures)

    def mapper_reset(self) -> None:
        with self._state_lock:
            self._captures = []

    def calibration_members(
        self, expected: tuple[H6870Device, ...] | None = None
    ) -> tuple[H6870Device, ...]:
        """Snapshot or verify the exact ordered strands addressed by the beacon codes."""
        with self._state_lock:
            if self._closed:
                raise ValueError("Group has been removed")
            members = tuple(self.members())
            if not members or len(members) != len(self.member_ids):
                raise ValueError("All group members must be registered to calibrate")
            if expected is not None and members != expected:
                raise ValueError("Group membership or order changed during calibration. Start a new scan.")
            return members

    def mapper_save_result(
        self, result: dict[str, Any], *, expected_members: tuple[H6870Device, ...] | None = None
    ) -> dict[str, Any]:
        """Validate the scan against current membership and commit under the same lock."""
        with self._state_lock:
            members = self.calibration_members(expected_members)
            ids = [d.id for d in members]
            if result.get("group_id", self.id) != self.id or result.get("member_ids", ids) != ids:
                raise ValueError("Camera map does not match this group and member order")
            result = {
                **result,
                "group_id": self.id,
                "member_ids": ids,
                "arrangement": "joint_camera_map",
                "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            points, meta = decode_camera_map(result, len(ids) * LED_COUNT, member_ids=ids)
            atomic_write_json(self.map_file, result)
            self._joint_points, self._map_meta = points, meta
            self.has_joint_camera_map = True
            self.arrangement = "joint_camera_map"
            if self.mode == "stream" and self.effect:
                self._start_stream(self.effect)
            self._on_change(self)
            return result

    def mapper_solve(self) -> dict[str, Any]:
        with self._state_lock:
            devs = self.calibration_members()
            count = len(devs) * LED_COUNT
            result = triangulate_captures(self._captures, count=count, strand_count=len(devs))
            return self.mapper_save_result(result)

    def mapper_clear_saved(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            if self.map_file.is_file():
                self.map_file.unlink()
            self._joint_points = None
            self._map_meta = {}
            self.has_joint_camera_map = False
            if self.arrangement == "joint_camera_map":
                self.arrangement = "stacked"
            if self.mode == "stream" and self.effect:
                self._start_stream(self.effect)
            self._on_change(self)

    # ---------- Config, Maps, Export, Serialization ----------

    def _replace_members(self, ids: list[str]) -> None:
        self._stop_stream()
        self._release_group_leases()
        self.member_ids = ids
        self.offsets = {mid: self.offsets[mid] for mid in ids if mid in self.offsets}
        self._captures.clear()
        self._load_joint_map()

    def remove_member(self, device_id: str) -> bool:
        """Also handle removal of the last strand from the device registry."""
        with self._state_lock:
            if device_id not in self.member_ids:
                return False
            self._replace_members([mid for mid in self.member_ids if mid != device_id])
            if self.member_ids and self.mode == "stream" and self.effect:
                self._start_stream(self.effect)
            return True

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
            geometry_changed = False
            if name is not None:
                cleaned = str(name).strip()
                if not cleaned:
                    raise ValueError("Group name cannot be empty")
                self.name = cleaned[:80]
            if member_ids is not None:
                cleaned_ids = list(dict.fromkeys(str(m) for m in member_ids if m in self._manager.devices))
                if len(cleaned_ids) < 1:
                    raise ValueError("Group must contain at least one registered strand")
                if cleaned_ids != self.member_ids:
                    self._replace_members(cleaned_ids)
                    geometry_changed = True
            if arrangement is not None:
                arr = str(arrangement).strip().lower()
                if arr not in VALID_ARRANGEMENTS:
                    raise ValueError(f"Invalid arrangement {arr!r}; expected one of {VALID_ARRANGEMENTS}")
                if arr == "joint_camera_map" and not self.has_joint_camera_map:
                    arr = "stacked"
                if arr != self.arrangement:
                    self.arrangement = arr
                    geometry_changed = True
            if offsets is not None:
                self.offsets = _sanitize_offsets(offsets)
                geometry_changed = True
            if geometry_changed and self.mode == "stream" and self.effect:
                self._start_stream(self.effect)
            self._on_change(self)
            return self.to_dict()

    def get_map_info(self) -> dict[str, Any]:
        with self._state_lock:
            return self._map_info()

    def _map_info(self) -> dict[str, Any]:
        pts = self.points_3d
        obs = self._map_meta.get("observed_views") or []
        leds = [
            {
                "index": i,
                "strand_index": i // LED_COUNT,
                "x": round(x, 4),
                "y": round(y, 4),
                "z": round(z, 4),
                "observed_views": int(obs[i]) if i < len(obs) else 0,
            }
            for i, (x, y, z) in enumerate(pts)
        ]
        return {
            "group_id": self.id,
            "name": self.name,
            "arrangement": self.arrangement,
            "source": "joint_camera" if (self.arrangement == "joint_camera_map" and self.has_joint_camera_map) else self.arrangement,
            "has_joint_camera_map": self.has_joint_camera_map,
            "member_ids": list(self.member_ids),
            "strand_count": len(self.members()),
            "led_count": len(leds),
            "razer_count": len(self.members()) * RAZER_COUNT,
            "saved_at": self._map_meta.get("saved_at"),
            "captures_used": self._map_meta.get("captures_used"),
            "stats": self._map_meta.get("stats"),
            "method": self._map_meta.get("method"),
            "cameras": self._map_meta.get("cameras"),
            "offsets": self.offsets,
            "pending_captures": [
                {"angle_deg": c["angle_deg"], "points": len(c.get("points", []))}
                for c in self._captures
            ],
            "leds": leds,
        }

    def export_xmodel(self) -> str:
        return export_xlights_xml(self.points_3d, name=f"{self.name} Unified 3D")

    def to_storage_dict(self) -> dict[str, Any]:
        on, mode, effect = self._manual_state
        return {
            "id": self.id,
            "name": self.name,
            "member_ids": list(self.member_ids),
            "arrangement": self.arrangement,
            "offsets": self.offsets,
            "state": {
                "on": on,
                "brightness": self.brightness,
                "mode": mode,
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

    def to_dict(self) -> dict[str, Any]:
        devs = self.members()
        any_reachable = any(d.reachable for d in devs)
        all_reachable = bool(devs) and all(d.reachable for d in devs)
        any_on = any(d.on for d in devs) if devs else self.on
        return {
            "id": self.id,
            "name": self.name,
            "kind": "unified_group",
            "member_ids": list(self.member_ids),
            "member_names": [d.name for d in devs],
            "strand_count": len(devs),
            "led_count": len(devs) * LED_COUNT,
            "razer_count": len(devs) * RAZER_COUNT,
            "arrangement": self.arrangement,
            "offsets": self.offsets,
            "has_joint_camera_map": self.has_joint_camera_map,
            "reachable": any_reachable,
            "all_reachable": all_reachable,
            "on": self.on and any_on if devs else self.on,
            "brightness": self.brightness,
            "mode": self.mode,
            "rgb": list(self.rgb),
            "kelvin": self.kelvin,
            "effect": self.effect,
            "speed": self.speed,
            "palette": self.palette,
            "custom_colors": list(self.custom_colors),
            "stream_fps": self.stream_fps,
            "stream_error_count": self._stream_status.errors,
            "last_stream_error": self._stream_status.last_error,
            "failed_stream_members": list(self._stream_status.failed_members),
            "front_yaw_deg": self.front_yaw_deg,
            "sync_source": self.sync_source,
            "music_visualizer": self.music_visualizer,
            "music_visualizers": self.music_visualizer_names(),
            "music_sensitivity": self.music_sensitivity,
            "music_smoothing": self.music_smoothing,
            "speech_active": self.active_speech_mood() is not None,
            "speech_mood": self.active_speech_mood() or "",
            "effects": self.effect_list(),
            "stream_effects": self.stream_effect_names(),
            "palettes": list(PALETTES.keys()),
        }

    def close(self) -> None:
        with self._state_lock:
            self._closed = True
            self._stop_stream()
            self._release_group_leases()
        self._executor.shutdown(wait=False)
