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
from ..effects.composer import ComposedEffectRenderer
from ..effects.spatial import (
    LED_COUNT,
    RAZER_COUNT,
    STREAM_EFFECTS,
    Point3D,
    compose_unified_points,
    export_xlights_xml,
    normalize_yaw_deg,
    rotate_points_z,
    triangulate_captures,
)
from ..protocol.lan import RGB
from ..scenes.catalog import PALETTES, SceneCatalog
from .config import atomic_write_json
from .presets import PresetStore

if TYPE_CHECKING:
    from .device_manager import DeviceManager, H6870Device

_LOGGER = logging.getLogger(__name__)

VALID_ARRANGEMENTS = ("stacked", "interleaved", "side_by_side", "joint_camera_map")


def _gather_interleaved(items: list[Any], strand_count: int) -> list[Any]:
    """Reorder physical [S0[0..249], S1[0..249], ...] into interleaved [S0[0], S1[0], S0[1], S1[1], ...]."""
    out: list[Any] = []
    for k in range(LED_COUNT):
        for s in range(strand_count):
            idx = s * LED_COUNT + k
            if idx < len(items):
                out.append(items[idx])
    return out


def _scatter_interleaved(items: list[Any], strand_count: int) -> list[Any]:
    """Map interleaved render output back to physical [S0[0..249], S1[0..249], ...]."""
    out: list[Any] = []
    for s in range(strand_count):
        out.extend(items[s::strand_count][:LED_COUNT])
    return out


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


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
            except (TypeError, ValueError):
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
        self.arrangement = arrangement if arrangement in VALID_ARRANGEMENTS else "stacked"
        self.offsets: dict[str, list[float]] = _sanitize_offsets(offsets or {})
        self.map_file = self.data_dir / f"map_group_{self.id}.json"

        self._state_lock = threading.RLock()
        self._closed: bool = False
        self._stream_thread: threading.Thread | None = None
        self._stream_stop = threading.Event()
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix=f"grp-{self.id[:8]}")
        self._music_engine = MusicEffectEngine(led_count=max(1, len(self.member_ids)) * LED_COUNT)
        self._pre_music_mode: str | None = None
        self._pre_music_effect: str = ""

        st = state or {}
        self.on: bool = bool(st.get("on", False))
        self.brightness: int = max(1, min(100, int(st.get("brightness", 100))))
        self.mode: str = str(st.get("mode", "off"))
        rgb = st.get("rgb")
        self.rgb: list[int] = [int(rgb[0]), int(rgb[1]), int(rgb[2])] if isinstance(rgb, list) and len(rgb) == 3 else [255, 180, 100]
        self.kelvin: int = max(2000, min(9000, int(st.get("kelvin", 2700))))
        self.effect: str = str(st.get("effect", ""))
        self.speed: int = max(0, min(100, int(st.get("speed", 50))))
        pal = str(st.get("palette", "Default"))
        self.palette: str = pal if pal in PALETTES else "Default"
        self.custom_colors: list[list[int]] = [
            [int(c[0]) & 0xFF, int(c[1]) & 0xFF, int(c[2]) & 0xFF]
            for c in (st.get("custom_colors") or [])
            if isinstance(c, (list, tuple)) and len(c) == 3
        ][:6]
        self.stream_fps: int = max(10, min(50, int(st.get("stream_fps", 30))))
        self.front_yaw_deg: int = self._normalize_yaw_deg(st.get("front_yaw_deg", 0))
        src = str(st.get("sync_source", "sendspin")).strip().lower()
        self.sync_source: str = src if src in ("off", "sendspin", "wled_ddp") else "sendspin"
        self.music_visualizer: str = str(st.get("music_visualizer", DEFAULT_VISUALIZER))
        self.music_sensitivity: int = max(10, min(300, int(st.get("music_sensitivity", 100))))
        self.music_smoothing: int = max(0, min(95, int(st.get("music_smoothing", 35))))
        self._active_music_source: str | None = None
        self._music_baseline: dict[str, Any] | None = None
        self._speech_override: dict[str, Any] | None = None

        self._captures: list[dict[str, Any]] = []
        self._joint_points: list[Point3D] | None = None
        self._map_meta: dict[str, Any] = {}
        self.has_joint_camera_map: bool = False
        self._load_joint_map()

    def _load_joint_map(self) -> None:
        if not self.map_file.is_file():
            self._joint_points = None
            self._map_meta = {}
            self.has_joint_camera_map = False
            return
        try:
            data = json.loads(self.map_file.read_text(encoding="utf-8"))
            leds = data.get("leds", [])
            if leds and len(leds) % LED_COUNT == 0:
                self._joint_points = [(float(p["x"]), float(p["y"]), float(p["z"])) for p in leds]
                self._map_meta = {
                    "saved_at": data.get("saved_at"),
                    "captures_used": data.get("captures_used"),
                    "stats": data.get("stats"),
                    "cameras": data.get("cameras"),
                    "method": data.get("method"),
                    "observed_views": [int(p.get("observed_views", 0)) for p in leds],
                }
                self.has_joint_camera_map = True
                return
        except Exception as exc:
            _LOGGER.warning("Failed to load joint 3D map %s: %s", self.map_file, exc)
        self._joint_points = None
        self._map_meta = {}
        self.has_joint_camera_map = False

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

    def _music_source_id(self, source: str) -> str:
        norm = "wled_audiosync" if source == "wled" else source
        return f"group_music:{self.id}:{norm}"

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

    def _stop_stream(self) -> None:
        if self._stream_thread and self._stream_thread.is_alive():
            self._stream_stop.set()
            self._stream_thread.join(timeout=1.5)
        self._stream_thread = None

    def _release_group_leases(self, devs: list[H6870Device] | None = None) -> None:
        targets = devs if devs is not None else self.members()
        src = self._source_id()
        msrc = self._active_music_source
        self._active_music_source = None
        self._music_baseline = None

        def _rel(_i: int, d: H6870Device) -> None:
            d.release_realtime_source(src)
            if msrc:
                d.release_realtime_source(msrc)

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

        stop_ev = threading.Event()
        self._stream_stop = stop_ev
        src_id = self._source_id()
        label = f"{self.name}: {effect_name}"

        def worker() -> None:
            nonlocal last_yaw
            t_start = time.monotonic()
            ended_by_override = False
            try:
                while not stop_ev.is_set() and not self._closed:
                    loop_t0 = time.monotonic()
                    cur_devs = self.members()
                    if not cur_devs or len(cur_devs) * LED_COUNT != len(pts):
                        break
                    cur_yaw = self.front_yaw_deg
                    if cur_yaw != last_yaw:
                        pts[:] = rotate_points_z(base_pts, cur_yaw)
                        last_yaw = cur_yaw
                    frame = self.to_physical_frame(renderer(loop_t0 - t_start))

                    def _send(idx: int, d: H6870Device) -> bool:
                        chunk = frame[idx * LED_COUNT : (idx + 1) * LED_COUNT]
                        if len(chunk) < LED_COUNT:
                            return False
                        return d.push_group_frame(
                            chunk,
                            source=src_id,
                            mode="stream",
                            label=label,
                            ttl=2.5,
                            priority=5,
                            interactive=True,
                        )

                    accepted = self._dispatch_parallel(cur_devs, _send)
                    if not any(bool(a) for a in accepted):
                        # Yield while a higher-priority live source (Sendspin/WLED/DDP/Designer/Mapper)
                        # transiently preempts members; only exit when all members are manually off/overridden.
                        preempted = any(
                            not getattr(d, "_closed", False)
                            and not getattr(d, "_manual_off", False)
                            and getattr(d, "_owner", None) is not None
                            for d in cur_devs
                        )
                        if preempted:
                            stop_ev.wait(0.15)
                            continue
                        ended_by_override = True
                        break
                    fps = max(10, min(50, self.stream_fps))
                    sleep_s = (1.0 / fps) - (time.monotonic() - loop_t0)
                    if sleep_s > 0.002:
                        stop_ev.wait(sleep_s)
            finally:
                if ended_by_override and not stop_ev.is_set() and not self._closed:
                    with self._state_lock:
                        if self._stream_stop is stop_ev and not self._closed and self.mode == "stream":
                            cur_devs = self.members()
                            any_on = any(d.on for d in cur_devs)
                            self.on = any_on
                            self.mode = "color" if any_on else "off"
                            self.effect = ""
                            self._on_change(self)

        self._stream_thread = threading.Thread(target=worker, name=f"group-stream-{self.id}", daemon=True)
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
                self.stream_fps = max(10, min(50, int(cmd["stream_fps"])))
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
                if src in ("off", "sendspin", "wled_ddp"):
                    self.sync_source = src
                    if src == "off" and self._active_music_source:
                        self.release_music_source("sendspin")
                        self.release_music_source("wled_audiosync")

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
                if self.mode == "stream" and self.effect in self.stream_effect_names():
                    self._dispatch_parallel(devs, lambda _i, d: d.apply_command({"on": True, "brightness": bri}))
                    self._start_stream(self.effect)
                else:
                    self._dispatch_parallel(devs, lambda _i, d: d.apply_command({"on": True, "brightness": bri}))
            elif self.mode == "scene" and self.effect and {"speed", "palette", "custom_colors"}.intersection(cmd):
                sc = self.catalog.find(self.effect)
                if sc and sc.get("customizable"):
                    payload: dict[str, Any] = {"scene": sc["label"], "brightness": self.brightness, "speed": self.speed}
                    if self.custom_colors:
                        payload["custom_colors"] = list(self.custom_colors)
                    else:
                        payload["palette"] = self.palette
                    self._dispatch_parallel(devs, lambda _i, d: d.apply_command(payload))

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
            self._on_change(self)
            return self.to_dict()

    def disarm_speech(self, *, token: str | None = None) -> dict[str, Any]:
        with self._state_lock:
            ov = self._speech_override
            if ov is not None:
                if token is not None and ov.get("token") != token:
                    return self.to_dict()
                self._speech_override = None
                msrc = self._music_source_id("sendspin")
                if self._active_music_source == msrc and (
                    self.sync_source != "sendspin"
                    or (self._music_baseline is not None and not self._music_baseline.get("on"))
                ):
                    self.release_music_source("sendspin")
                else:
                    self._on_change(self)
            return self.to_dict()

    def accepts_music_source(self, source: str) -> bool:
        norm = "wled_audiosync" if source == "wled" else source
        speech_armed = norm == "sendspin" and self.active_speech_mood() is not None
        if not speech_armed:
            if self.sync_source == "off":
                return False
            if norm == "sendspin" and self.sync_source != "sendspin":
                return False
        devs = self.members()
        if not devs:
            return False
        if speech_armed:
            return True
        # Require at least one member not manually off
        return any(not getattr(d, "_manual_off", False) for d in devs)

    def render_and_push_music(self, audio: AudioState, source: str, now: float) -> bool:
        """Render one unified N*250-LED audio-reactive frame and slice to all members."""
        with self._state_lock:
            if self._closed or not self.accepts_music_source(source):
                return False
            devs = self.members()
            if not devs:
                return False
            pts = self.render_points()
            if len(pts) != len(devs) * LED_COUNT:
                return False

            norm = "wled_audiosync" if source == "wled" else source
            speech_mood = self.active_speech_mood(now) if norm == "sendspin" else None
            is_speech = speech_mood is not None
            if is_speech and self._speech_override is not None:
                # Keep soft TTL alive up to non-extendable hard_expires_at cap
                hard_cap = float(self._speech_override.get("hard_expires_at", self._speech_override["expires_at"]))
                self._speech_override["expires_at"] = min(
                    hard_cap,
                    max(float(self._speech_override["expires_at"]), time.monotonic() + 3.5),
                )

            # Save previous non-music group baseline once when music/speech takes over.
            if self._active_music_source is None and self._music_baseline is None:
                self._music_baseline = {
                    "on": self.on,
                    "mode": self.mode,
                    "effect": self.effect,
                    "brightness": self.brightness,
                    "rgb": list(self.rgb),
                    "kelvin": self.kelvin,
                }

            msrc = self._music_source_id(norm)
            if is_speech:
                viz_name = "3D Singing Tree"
                label = f"Speaking ({self.name}): {speech_mood}"
                custom_preset = None
                prio = 32
            else:
                viz_name = self.music_visualizer
                prefix = {"wled_audiosync": "WLED Sync", "sendspin": "Music"}.get(norm, norm)
                label = f"{prefix} ({self.name}): {viz_name}"
                custom_preset = self.preset_store.find_by_name(viz_name)
                prio = 25 if norm == "sendspin" else 14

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

            def _push(idx: int, d: H6870Device) -> bool:
                chunk = frame[idx * LED_COUNT : (idx + 1) * LED_COUNT]
                return d.push_group_frame(
                    chunk,
                    source=msrc,
                    mode="music",
                    label=label,
                    ttl=2.5,
                    priority=prio,
                    interactive=True,
                    allow_when_off=is_speech,
                )

            accepted = self._dispatch_parallel(devs, _push)
            if any(bool(a) for a in accepted):
                if self.mode != "music":
                    self._pre_music_mode = self.mode
                    self._pre_music_effect = self.effect
                changed = self._active_music_source != msrc or self.mode != "music" or self.effect != label
                self._active_music_source = msrc
                self.on = True
                self.mode = "music"
                self.effect = label
                if changed:
                    self._on_change(self)
                return True
            return False

    def release_music_source(self, source: str) -> None:
        with self._state_lock:
            msrc = self._music_source_id(source)
            devs = self.members()
            self._dispatch_parallel(devs, lambda _i, d: d.release_realtime_source(msrc))
            had_speech = self._speech_override is not None
            if source in ("sendspin", "speech"):
                self._speech_override = None
            if self._active_music_source == msrc:
                self._active_music_source = None
                baseline = self._music_baseline
                self._music_baseline = None
                if self.mode == "music":
                    if baseline is not None:
                        if not baseline.get("on"):
                            self.on = False
                            self.mode = "off"
                            self.effect = ""
                        elif baseline.get("mode") == "stream" and baseline.get("effect") in self.stream_effect_names():
                            self.on = True
                            self.mode = "stream"
                            self.effect = str(baseline["effect"])
                            if not self._closed and (self._stream_thread is None or not self._stream_thread.is_alive()):
                                self._start_stream(self.effect)
                        elif baseline.get("mode") == "scene" and baseline.get("effect"):
                            self.on = True
                            self.mode = "scene"
                            self.effect = str(baseline["effect"])
                        elif baseline.get("mode") == "white":
                            self.on = True
                            self.mode = "white"
                            self.effect = ""
                        else:
                            self.on = True
                            self.mode = "color"
                            self.effect = ""
                    else:
                        self.mode = "color" if self.on else "off"
                        self.effect = ""
                    self._pre_music_mode = None
                    self._pre_music_effect = ""
                    self._on_change(self)
            elif had_speech:
                self._on_change(self)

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
    ) -> None:
        """Display an arbitrary N*243-LED Razer frame across all member strands simultaneously."""
        if self._closed:
            raise ValueError("Group has been removed")
        devs = self.members()
        if not devs:
            raise ValueError("Group has no registered member strands")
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
        self._captures = [c for c in self._captures if c["angle_deg"] != angle_deg]
        self._captures.append({"angle_deg": angle_deg, "points": points})
        return len(self._captures)

    def mapper_reset(self) -> None:
        self._captures = []

    def mapper_save_result(self, result: dict[str, Any]) -> dict[str, Any]:
        """Persist a solved multi-strand 3D map dict and activate joint_camera_map."""
        with self._state_lock:
            if self._closed:
                raise ValueError("Group has been removed")
            devs = self.members()
            result["group_id"] = self.id
            result["member_ids"] = [d.id for d in devs]
            result["arrangement"] = "joint_camera_map"
            result["saved_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            atomic_write_json(self.map_file, result)
            self._joint_points = [(p["x"], p["y"], p["z"]) for p in result["leds"]]
            self._map_meta = {
                "saved_at": result["saved_at"],
                "captures_used": result.get("captures_used"),
                "stats": result.get("stats"),
                "cameras": result.get("cameras"),
                "method": result.get("method"),
                "observed_views": [int(p.get("observed_views", 0)) for p in result["leds"]],
            }
            self.has_joint_camera_map = True
            self.arrangement = "joint_camera_map"
            if self.mode == "stream" and self.effect:
                self._start_stream(self.effect)
            self._on_change(self)
            return result

    def mapper_solve(self) -> dict[str, Any]:
        with self._state_lock:
            if self._closed:
                raise ValueError("Group has been removed")
            devs = self.members()
            if not devs:
                raise ValueError("Group has no registered member strands")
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
                    self._stop_stream()
                    self._release_group_leases()
                    self.member_ids = cleaned_ids
                    geometry_changed = True
            if arrangement is not None:
                arr = str(arrangement).strip().lower()
                if arr not in VALID_ARRANGEMENTS:
                    raise ValueError(f"Invalid arrangement {arr!r}; expected one of {VALID_ARRANGEMENTS}")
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
        return {
            "id": self.id,
            "name": self.name,
            "member_ids": list(self.member_ids),
            "arrangement": self.arrangement,
            "offsets": self.offsets,
            "state": {
                "on": self.on,
                "brightness": self.brightness,
                "mode": self.mode,
                "rgb": list(self.rgb),
                "kelvin": self.kelvin,
                "effect": self.effect,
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
