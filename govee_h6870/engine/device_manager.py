"""Multi-strand Govee H6870 controller, 30-50 FPS stream engine, and mode arbitrator."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import threading
import time
from typing import Any, Callable

from ..effects.audio import DEFAULT_VISUALIZER, MUSIC_VISUALIZERS
from ..effects.composer import ComposedEffectRenderer
from ..effects.spatial import (
    LED_COUNT,
    RAZER_COUNT,
    STREAM_EFFECTS,
    Point3D,
    export_xlights_xml,
    generate_cone_spiral,
    triangulate_captures,
)
from ..protocol.lan import GoveeLanClient, RGB, discover, map_250_to_243
from ..scenes.catalog import PALETTES, SceneCatalog, build_scene_frames
from .arbiter import SYNC_POLICIES, FrameArbiter
from .config import atomic_write_json
from .presets import PresetStore

_LOGGER = logging.getLogger(__name__)


def slugify_id(raw: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "_" for ch in raw).strip("_")


class H6870Device:
    """Authoritative state machine & streaming worker for one Govee H6870 strand."""

    def __init__(
        self,
        device_id: str,
        ip: str,
        name: str,
        catalog: SceneCatalog,
        data_dir: Path,
        on_change: Callable[[H6870Device], None],
        sku: str = "H6870",
        reverse: bool = False,
        turns: float = 11.0,
        top_down: bool = False,
        default_fps: int = 30,
        max_fps: int = 50,
        preset_store: PresetStore | None = None,
    ) -> None:
        self.id = device_id
        self.ip = ip
        self.name = name
        self.sku = sku
        self.catalog = catalog
        self.data_dir = data_dir
        self._on_change = on_change
        self.preset_store = preset_store or PresetStore(data_dir)
        self.reverse = reverse
        self.turns = turns
        self.top_down = top_down
        self.max_fps = max(10, min(50, int(max_fps)))

        self._client = GoveeLanClient(ip)
        self._io_lock = threading.Lock()
        self._stream_stop = threading.Event()
        self._stream_thread: threading.Thread | None = None
        self._razer_armed = False

        # Authoritative state exposed to Home Assistant & Ingress UI
        self.on: bool = True
        self.brightness: int = 100
        self.mode: str = "color"  # off | color | white | scene | stream | ddp | music
        self.rgb: list[int] = [255, 180, 100]
        self.kelvin: int = 2700
        self.effect: str = ""
        self._last_solid_mode: str = "color"  # color | white (target when stopping an effect)
        self._pre_off_mode: str = "color"
        self._pre_off_effect: str = ""
        self.speed: int = 50
        self.palette: str = "Default"
        self.custom_colors: list[list[int]] = []
        self.stream_fps: int = max(5, min(self.max_fps, int(default_fps)))
        # Live audio/pixel sync priority: "off" | "sendspin" | "wled_ddp"
        #   - sendspin: Sendspin 3D visualizers win during music; DDP/WLED still allowed when idle
        #   - wled_ddp: Sendspin paused; external WLED/DDP/Art-Net has exclusive control
        #   - off:      blocks both automatic Sendspin and DDP/WLED takeover
        self.sync_source: str = "sendspin"
        self.ddp_enabled: bool = True
        self._arbiter = FrameArbiter(SYNC_POLICIES[self.sync_source])
        self.ddp_fps: float = 0.0
        self._ddp_last_rx: float = 0.0
        self._ddp_last_tx: float = 0.0
        self._ddp_frame_times: list[float] = []

        # Music Assistant (Sendspin) audio-reactive sync
        self.music_sync_enabled: bool = True
        self.music_visualizer: str = DEFAULT_VISUALIZER
        self.music_sensitivity: int = 100   # 10..300%
        self.music_smoothing: int = 35      # 0..95%
        self._pre_music_state: dict[str, Any] | None = None
        self._pre_designer_state: dict[str, Any] | None = None
        self._music_last_tx: float = 0.0
        self._designer_last_tx: float = 0.0

        # 3D coordinates (camera map if present, else parametric cone spiral)
        self._captures: list[dict[str, Any]] = []
        self._map_meta: dict[str, Any] = {}
        self.has_camera_map: bool = False
        self.points_3d: list[Point3D] = self._load_points_3d()

        # Sync initial state from device if reachable
        self.poll_status_once()

    @property
    def map_file(self) -> Path:
        return self.data_dir / f"map_{self.id}.json"

    def _load_points_3d(self) -> list[Point3D]:
        if self.map_file.is_file():
            try:
                data = json.loads(self.map_file.read_text(encoding="utf-8"))
                leds = data.get("leds", [])
                if len(leds) == LED_COUNT:
                    self.has_camera_map = True
                    self._map_meta = {
                        "saved_at": data.get("saved_at"),
                        "captures_used": data.get("captures_used"),
                        "stats": data.get("stats"),
                        "observed_views": [int(p.get("observed_views", 0)) for p in leds],
                    }
                    return [(float(p["x"]), float(p["y"]), float(p["z"])) for p in leds]
            except Exception as exc:
                _LOGGER.warning("Failed loading camera map %s: %s", self.map_file, exc)
        self.has_camera_map = False
        self._map_meta = {}
        return generate_cone_spiral(LED_COUNT, turns=self.turns, top_down=self.top_down)

    def poll_status_once(self) -> None:
        try:
            st = self._client.get_status(timeout=1.0)
            if st:
                self.on = bool(st.get("onOff", 1))
                self.brightness = max(1, min(100, int(st.get("brightness", 100))))
                col = st.get("color") or {}
                if col:
                    self.rgb = [int(col.get("r", 255)), int(col.get("g", 255)), int(col.get("b", 255))]
                k = int(st.get("colorTemInKelvin", 0))
                if k > 0:
                    self.kelvin = k
                    self._last_solid_mode = "white"
                    self.mode = "white" if self.on else "off"
                elif not self.on:
                    self.mode = "off"
                if self.mode in ("color", "white"):
                    self._pre_off_mode = self.mode
        except Exception:
            pass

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
        return [*self.stream_effect_names(), *self.catalog.favorite_labels()]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "ip": self.ip,
            "sku": self.sku,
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
            "sync_source": self.sync_source,
            "ddp_enabled": self.ddp_enabled,
            "ddp_fps": round(self.ddp_fps, 1),
            "music_sync_enabled": self.music_sync_enabled,
            "music_visualizer": self.music_visualizer,
            "music_visualizers": self.music_visualizer_names(),
            "music_sensitivity": self.music_sensitivity,
            "music_smoothing": self.music_smoothing,
            "has_camera_map": self.has_camera_map,
            "reverse": self.reverse,
            "effects": self.effect_list(),
            "stream_effects": self.stream_effect_names(),
            "palettes": list(PALETTES.keys()),
        }

    # ---------- Stream Lifecycle ----------

    def _stop_stream(self) -> None:
        if self._stream_thread and self._stream_thread.is_alive():
            self._stream_stop.set()
            self._stream_thread.join(timeout=1.5)
        self._stream_thread = None
        self._stream_stop.clear()

    def _disarm_razer_locked(self) -> None:
        if self._razer_armed:
            self._client.razer_arm(False)
            self._razer_armed = False
            time.sleep(0.05)

    def _arm_razer_locked(self) -> None:
        if not self._razer_armed:
            self._client.set_power(True)
            time.sleep(0.03)
            self._client.set_brightness(self.brightness)
            time.sleep(0.03)
            self._client.razer_arm(True)
            self._razer_armed = True
            time.sleep(0.05)

    def _start_stream(self, effect_name: str) -> None:
        self._stop_stream()
        if effect_name in STREAM_EFFECTS:
            builder = STREAM_EFFECTS[effect_name]
            renderer = builder(self.points_3d, lambda: float(self.speed), self.active_palette_rgb)
        else:
            preset = self.preset_store.find_by_name(effect_name)
            if preset is None:
                raise ValueError(f"Unknown stream effect: {effect_name!r}")
            comp = ComposedEffectRenderer(preset)

            def renderer(elapsed: float) -> list[RGB]:
                latest = self.preset_store.get(preset.id)
                if latest is not None:
                    comp.update_preset(latest)
                return comp.render(
                    self.points_3d,
                    elapsed,
                    palette=self.active_palette_rgb(),
                    speed_pct=float(self.speed),
                )

        self._stream_stop.clear()

        def worker() -> None:
            with self._io_lock:
                self._arm_razer_locked()
            t0 = time.monotonic()
            frames = 0
            while not self._stream_stop.is_set():
                interval = 1.0 / max(5, min(self.max_fps, self.stream_fps))
                elapsed = time.monotonic() - t0
                leds = renderer(elapsed)
                if self.reverse:
                    leds = list(reversed(leds))
                mapped = map_250_to_243(leds)
                with self._io_lock:
                    if not self._stream_stop.is_set():
                        self._client.razer_colors(mapped)
                frames += 1
                next_t = t0 + frames * interval
                wait_s = next_t - time.monotonic()
                if wait_s > 0:
                    self._stream_stop.wait(wait_s)
                elif wait_s < -0.5:
                    # Resync clock if FPS changed dramatically
                    t0 = time.monotonic()
                    frames = 0

        self._stream_thread = threading.Thread(target=worker, name=f"stream-{self.id}", daemon=True)
        self._stream_thread.start()

    # ---------- High-Level Commands ----------

    def _set_sync_source(self, source: str) -> None:
        src = str(source).strip().lower()
        if src not in SYNC_POLICIES:
            return
        self.sync_source = src
        self.music_sync_enabled = src == "sendspin"
        self.ddp_enabled = src in ("sendspin", "wled_ddp")
        revoked = self._arbiter.set_policy(SYNC_POLICIES[src])
        if not self.ddp_enabled:
            self.ddp_fps = 0.0
        if (revoked or src == "off") and self.mode == "music":
            self.restore_after_music()

    def apply_command(self, cmd: dict[str, Any]) -> dict[str, Any]:
        """Apply a unified state/control command dict from HA or Ingress UI."""
        if "sync_source" in cmd:
            self._set_sync_source(str(cmd["sync_source"]))
        else:
            if "ddp_enabled" in cmd:
                if bool(cmd["ddp_enabled"]):
                    self._set_sync_source("wled_ddp")
                elif self.sync_source == "wled_ddp":
                    self._set_sync_source("off")
            if "music_sync_enabled" in cmd:
                if bool(cmd["music_sync_enabled"]):
                    self._set_sync_source("sendspin")
                elif self.sync_source == "sendspin":
                    self._set_sync_source("off")

        if "music_visualizer" in cmd and cmd["music_visualizer"] in self.music_visualizer_names():
            self.music_visualizer = str(cmd["music_visualizer"])
            if self.mode == "music":
                prefix = "WLED Sync" if self.effect.startswith("WLED Sync:") else "Music"
                self.effect = f"{prefix}: {self.music_visualizer}"

        if "music_sensitivity" in cmd:
            self.music_sensitivity = max(10, min(300, int(cmd["music_sensitivity"])))

        if "music_smoothing" in cmd:
            self.music_smoothing = max(0, min(95, int(cmd["music_smoothing"])))

        if "stream_fps" in cmd:
            self.stream_fps = max(5, min(self.max_fps, int(cmd["stream_fps"])))

        if "speed" in cmd:
            self.speed = max(0, min(100, int(cmd["speed"])))

        if "palette" in cmd and cmd["palette"] in PALETTES:
            self.palette = str(cmd["palette"])
            self.custom_colors = []

        if "custom_colors" in cmd and isinstance(cmd["custom_colors"], list):
            parsed: list[list[int]] = []
            for c in cmd["custom_colors"]:
                if isinstance(c, (list, tuple)) and len(c) == 3:
                    parsed.append([int(c[0]) & 0xFF, int(c[1]) & 0xFF, int(c[2]) & 0xFF])
                elif isinstance(c, str):
                    h = c.strip().lstrip("#")
                    if len(h) == 6:
                        parsed.append([int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)])
            self.custom_colors = parsed

        # Power OFF takes immediate priority
        if "on" in cmd and not bool(cmd["on"]):
            if self.on and self.mode in ("color", "white", "scene", "stream"):
                self._pre_off_mode = self.mode
                self._pre_off_effect = self.effect
            self._stop_stream()
            with self._io_lock:
                self._disarm_razer_locked()
                self._client.set_power(False)
            self.on = False
            self.mode = "off"
            self.effect = ""
            self.ddp_fps = 0.0
            self._notify()
            return self.to_dict()

        # Brightness scales in hardware across BOTH razer streaming and onboard scenes!
        if "brightness" in cmd:
            self.brightness = max(1, min(100, int(cmd["brightness"])))
            with self._io_lock:
                self._client.set_brightness(self.brightness)

        def _is_off_effect(val: Any) -> bool:
            return val is None or (isinstance(val, str) and val.strip().lower() in ("", "none", "off"))

        wants_stop_effect = bool(cmd.get("stop_effect")) or (
            ("effect" in cmd and _is_off_effect(cmd.get("effect")))
            or ("scene" in cmd and _is_off_effect(cmd.get("scene")))
        )

        # Effect or explicit scene trigger
        target_effect = None if wants_stop_effect else (cmd.get("effect") or cmd.get("scene"))
        if target_effect:
            eff_str = str(target_effect)
            if eff_str in STREAM_EFFECTS or (
                self.preset_store.find_by_name(eff_str) is not None
                and self.preset_store.find_by_name(eff_str).category in ("stream", "both")  # type: ignore[union-attr]
            ):
                self.on = True
                self.mode = "stream"
                self.effect = eff_str
                self._start_stream(eff_str)
            else:
                scene = self.catalog.find(eff_str)
                if not scene:
                    raise ValueError(f"Unknown effect or scene: {eff_str!r}")
                self._play_onboard_scene(scene)
        elif "kelvin" in cmd and cmd["kelvin"]:
            k = max(2000, min(9000, int(cmd["kelvin"])))
            self._stop_stream()
            with self._io_lock:
                self._disarm_razer_locked()
                self._client.set_power(True)
                time.sleep(0.03)
                self._client.set_color(0, 0, 0, kelvin=k)
            self.on = True
            self.kelvin = k
            self._last_solid_mode = "white"
            self.mode = "white"
            self.effect = ""
        elif "rgb" in cmd and isinstance(cmd["rgb"], (list, tuple)) and len(cmd["rgb"]) == 3:
            r, g, b = int(cmd["rgb"][0]) & 0xFF, int(cmd["rgb"][1]) & 0xFF, int(cmd["rgb"][2]) & 0xFF
            self._stop_stream()
            with self._io_lock:
                self._disarm_razer_locked()
                self._client.set_power(True)
                time.sleep(0.03)
                self._client.set_color(r, g, b, kelvin=0)
            self.on = True
            self.rgb = [r, g, b]
            self._last_solid_mode = "color"
            self.mode = "color"
            self.effect = ""
        elif wants_stop_effect:
            self._apply_solid_color()
        elif "on" in cmd and bool(cmd["on"]) and not self.on:
            if self._pre_off_mode == "stream" and self._pre_off_effect in self.stream_effect_names():
                self.on = True
                self.mode = "stream"
                self.effect = self._pre_off_effect
                self._start_stream(self._pre_off_effect)
            elif self._pre_off_mode == "scene" and self._pre_off_effect:
                scene = self.catalog.find(self._pre_off_effect)
                if scene:
                    self._play_onboard_scene(scene)
                else:
                    self._apply_solid_color()
            else:
                if self._pre_off_mode in ("color", "white"):
                    self._last_solid_mode = self._pre_off_mode
                self._apply_solid_color()
        elif self.mode == "scene" and self.effect and (
            "speed" in cmd or "palette" in cmd or "custom_colors" in cmd
        ):
            # Re-push type=5 scene immediately when user adjusts speed/palette live!
            scene = self.catalog.find(self.effect)
            if scene and scene.get("customizable"):
                self._play_onboard_scene(scene)

        self._notify()
        return self.to_dict()

    def _apply_solid_color(self) -> None:
        """Exit any scene or stream and push the saved solid RGB or Kelvin white to hardware."""
        self._stop_stream()
        with self._io_lock:
            self._disarm_razer_locked()
            self._client.set_power(True)
            time.sleep(0.03)
            self._client.set_brightness(self.brightness)
            time.sleep(0.02)
            if self._last_solid_mode == "white":
                self._client.set_color(0, 0, 0, kelvin=self.kelvin)
            else:
                self._client.set_color(self.rgb[0], self.rgb[1], self.rgb[2], kelvin=0)
        self.on = True
        self.mode = "white" if self._last_solid_mode == "white" else "color"
        self.effect = ""

    def _play_onboard_scene(self, scene: dict[str, Any]) -> None:
        self._stop_stream()
        override_colors = self.active_palette_rgb() if scene.get("customizable") else None
        override_speed = self.speed if scene.get("customizable") else None
        frames = build_scene_frames(scene, speed=override_speed, colors=override_colors or None)
        with self._io_lock:
            self._disarm_razer_locked()
            self._client.set_power(True)
            time.sleep(0.03)
            self._client.send_pt_real(frames)
        self.on = True
        self.mode = "scene"
        self.effect = scene["label"]

    # ---------- Real-Time Input Arbitration & External Takeover ----------

    @staticmethod
    def _normalize_source_id(source: str) -> str:
        return "wled_audiosync" if source == "wled" else source

    def can_accept_source(self, source: str, *, priority: int | None = None) -> bool:
        """Read-only check whether ``source`` is currently permitted to drive this strand."""
        return self._arbiter.can_accept(self._normalize_source_id(source), custom_priority=priority)

    def release_realtime_source(self, source: str) -> None:
        """Release an active bridge's lease and restore prior state if no other source holds one."""
        src_id = self._normalize_source_id(source)
        released_last = self._arbiter.release(src_id)
        if src_id == "designer" and self.mode == "designer":
            self._restore_saved_state(self._pre_designer_state)
            self._pre_designer_state = None
            return
        if released_last and self.mode == "music":
            self.restore_after_music()

    def push_designer_frame(self, leds_250: list[RGB], label: str = "Designer Preview") -> None:
        """Live interactive preview from the Visualizer Designer (highest priority lease)."""
        now = time.monotonic()
        if not self._arbiter.try_acquire(
            "designer", ttl_s=2.0, now=now, custom_priority=30, allow_when_off=True
        ):
            return
        if now - self._designer_last_tx < (1.0 / self.max_fps):
            return
        if self.mode != "designer":
            self._pre_designer_state = {
                "on": self.on,
                "mode": self.mode,
                "effect": self.effect,
                "rgb": list(self.rgb),
                "kelvin": self.kelvin,
            }
        if self._stream_thread and self._stream_thread.is_alive():
            self._stop_stream()
        if self.reverse:
            leds_250 = list(reversed(leds_250))
        mapped = map_250_to_243(leds_250)
        with self._io_lock:
            self._arm_razer_locked()
            self._client.razer_colors(mapped)
        self._designer_last_tx = now

        changed = (not self.on) or (self.mode != "designer") or (self.effect != label)
        self.on = True
        self.mode = "designer"
        self.effect = label
        if changed:
            self._notify()

    def push_external_ddp_frame(self, leds_250: list[RGB]) -> None:
        now = time.monotonic()
        if not self._arbiter.try_acquire("ddp", ttl_s=3.0, now=now):
            return
        min_dt = 1.0 / self.max_fps
        if now - self._ddp_last_tx < min_dt:
            return
        # Seamlessly pause internal animation loop if running
        if self._stream_thread and self._stream_thread.is_alive():
            self._stop_stream()
        if self.reverse:
            leds_250 = list(reversed(leds_250))
        mapped = map_250_to_243(leds_250)
        with self._io_lock:
            self._arm_razer_locked()
            self._client.razer_colors(mapped)
        self._ddp_last_rx = now
        self._ddp_last_tx = now
        self._ddp_frame_times.append(now)
        cutoff = now - 2.0
        self._ddp_frame_times = [t for t in self._ddp_frame_times if t >= cutoff]
        self.ddp_fps = len(self._ddp_frame_times) / 2.0

        changed = (not self.on) or (self.mode != "ddp") or (self.effect != "External DDP")
        self.on = True
        self.mode = "ddp"
        self.effect = "External DDP"
        if changed:
            self._notify()

    def tick_ddp_idle(self) -> None:
        if self.mode == "ddp" and (time.monotonic() - self._ddp_last_rx) > 3.0 and self.ddp_fps > 0.0:
            self._arbiter.release("ddp")
            self.ddp_fps = 0.0
            self._notify()

    # ---------- Audio-Reactive Visualizer Mode (Sendspin, WLED AudioSync, or Custom) ----------

    def push_music_frame(
        self,
        leds_250: list[RGB],
        source: str = "sendspin",
        *,
        priority: int | None = None,
    ) -> None:
        now = time.monotonic()
        src_id = self._normalize_source_id(source)
        if not self._arbiter.try_acquire(src_id, ttl_s=2.5, now=now, custom_priority=priority):
            return
        if now - self._music_last_tx < (1.0 / self.max_fps):
            return
        # Save previous state once on entering music mode so we can restore when playback stops
        if self.mode != "music":
            self._pre_music_state = {
                "on": self.on,
                "mode": self.mode,
                "effect": self.effect,
                "rgb": list(self.rgb),
                "kelvin": self.kelvin,
            }
        if self._stream_thread and self._stream_thread.is_alive():
            self._stop_stream()
        if self.reverse:
            leds_250 = list(reversed(leds_250))
        mapped = map_250_to_243(leds_250)
        with self._io_lock:
            self._arm_razer_locked()
            self._client.razer_colors(mapped)
        self._music_last_tx = now

        prefix = "WLED Sync" if src_id == "wled_audiosync" else ("Music" if src_id == "sendspin" else src_id)
        target_eff = f"{prefix}: {self.music_visualizer}"
        changed = (not self.on) or (self.mode != "music") or (self.effect != target_eff)
        self.on = True
        self.mode = "music"
        self.effect = target_eff
        if changed:
            self._notify()

    def _restore_saved_state(self, prev: dict[str, Any] | None) -> None:
        if not prev:
            return
        if not prev.get("on"):
            self.apply_command({"on": False})
        elif prev.get("mode") == "scene" and prev.get("effect"):
            self.apply_command({"scene": prev["effect"]})
        elif prev.get("mode") == "stream" and prev.get("effect"):
            if prev["effect"] in self.stream_effect_names():
                self.apply_command({"effect": prev["effect"]})
            else:
                self._apply_solid_color()
        elif prev.get("mode") == "white" and prev.get("kelvin"):
            self.apply_command({"kelvin": prev["kelvin"]})
        elif prev.get("rgb"):
            self.apply_command({"rgb": prev["rgb"]})

    def restore_after_music(self) -> None:
        if self.mode != "music":
            return
        prev = self._pre_music_state
        self._pre_music_state = None
        self._restore_saved_state(prev)

    # ---------- 3D Camera Mapper Helpers ----------

    def mapper_show_pattern(self, mode: str, k: int = 0, arm: bool = False) -> None:
        self._stop_stream()
        leds: list[RGB] = [(0, 0, 0)] * RAZER_COUNT
        if mode == "all":
            leds = [(180, 180, 180)] * RAZER_COUNT
        elif mode == "single" and 0 <= k < RAZER_COUNT:
            leds[k] = (255, 255, 255)
        with self._io_lock:
            if arm:
                self._client.set_power(True)
                self._client.set_brightness(80)
                time.sleep(0.04)
                self._client.razer_arm(True)
                self._razer_armed = True
                time.sleep(0.05)
            self._client.razer_colors(leds)
            time.sleep(0.012)
            self._client.razer_colors(leds)

    def mapper_add_capture(self, angle_deg: float, points: list[dict[str, Any]]) -> int:
        self._captures = [c for c in self._captures if c["angle_deg"] != angle_deg]
        self._captures.append({"angle_deg": angle_deg, "points": points})
        return len(self._captures)

    def mapper_reset(self) -> None:
        self._captures = []

    def mapper_solve(self) -> dict[str, Any]:
        result = triangulate_captures(self._captures, LED_COUNT)
        result["saved_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        atomic_write_json(self.map_file, result)
        self.points_3d = [(p["x"], p["y"], p["z"]) for p in result["leds"]]
        self._map_meta = {
            "saved_at": result["saved_at"],
            "captures_used": result.get("captures_used"),
            "stats": result.get("stats"),
            "observed_views": [int(p.get("observed_views", 0)) for p in result["leds"]],
        }
        self.has_camera_map = True
        self._notify()
        return result

    def mapper_clear_saved(self) -> None:
        if self.map_file.is_file():
            self.map_file.unlink()
        self.points_3d = generate_cone_spiral(LED_COUNT, turns=self.turns, top_down=self.top_down)
        self._map_meta = {}
        self.has_camera_map = False
        self._notify()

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
            "saved_at": self._map_meta.get("saved_at"),
            "captures_used": self._map_meta.get("captures_used"),
            "stats": self._map_meta.get("stats"),
            "turns": self.turns,
            "top_down": self.top_down,
            "pending_captures": [
                {"angle_deg": c["angle_deg"], "points": len(c.get("points", []))}
                for c in self._captures
            ],
            "leds": leds,
        }

    def export_xmodel(self) -> str:
        return export_xlights_xml(self.points_3d, name=f"{self.name} 3D")

    def close(self) -> None:
        self._stop_stream()
        self._client.close()


class DeviceManager:
    """Manages one or more H6870 strands and broadcasts state changes to async listeners."""

    def __init__(self, options: dict[str, Any], data_dir: Path) -> None:
        self.options = options
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.catalog = SceneCatalog()
        self.preset_store = PresetStore(self.data_dir)
        self.devices: dict[str, H6870Device] = {}
        self.ordered_ids: list[str] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        """Thread-safe generic event fan-out to all WebSocket subscribers."""
        if self._loop is None or not self._subscribers:
            return
        event = {"type": event_type, **payload}

        def _put() -> None:
            for q in list(self._subscribers):
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:
                    pass

        self._loop.call_soon_threadsafe(_put)

    def _broadcast_device(self, dev: H6870Device) -> None:
        self.broadcast("device_update", {"device": dev.to_dict()})

    def broadcast_sendspin_status(self, status: dict[str, Any]) -> None:
        self.broadcast("sendspin_status", {"sendspin": status})

    def broadcast_wled_status(self, status: dict[str, Any]) -> None:
        self.broadcast("wled_status", {"wled": status})

    def release_source(self, source_id: str) -> None:
        """Release ``source_id``'s real-time lease across all managed devices."""
        for dev in self.ordered_devices():
            dev.release_realtime_source(source_id)

    def broadcast_all_devices(self) -> None:
        for dev in self.ordered_devices():
            self._broadcast_device(dev)

    def on_preset_deleted(self, preset_name: str) -> None:
        """Reset any device referencing a deleted custom preset."""
        for dev in self.ordered_devices():
            changed = False
            if dev.music_visualizer == preset_name:
                dev.music_visualizer = DEFAULT_VISUALIZER
                changed = True
            if dev.mode == "stream" and dev.effect == preset_name:
                dev.apply_command({"stop_effect": True})
                changed = False  # apply_command already notified
            if changed:
                self._broadcast_device(dev)

    def on_music_stream_ended(self) -> None:
        """Backwards-compatible alias releasing Sendspin's lease."""
        self.release_source("sendspin")

    def _devices_file(self) -> Path:
        return self.data_dir / "devices.json"

    def _save_persisted_devices(self) -> None:
        try:
            payload = [
                {
                    "ip": d.ip,
                    "name": d.name,
                    "sku": d.sku,
                    "reverse": d.reverse,
                    "turns": d.turns,
                    "top_down": d.top_down,
                }
                for d in self.ordered_devices()
            ]
            atomic_write_json(self._devices_file(), payload)
        except Exception as exc:
            _LOGGER.warning("Failed saving devices.json: %s", exc)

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
    ) -> H6870Device:
        # Match existing by IP
        for existing in self.devices.values():
            if existing.ip == ip:
                return existing
        suffix = (device_id or ip).replace(":", "").replace(".", "")[-4:].lower()
        dev_id = slugify_id(device_id or f"h6870_{suffix}")
        if dev_id in self.devices:
            dev_id = f"{dev_id}_{suffix}"
        dev_name = name or f"Govee {sku} ({suffix.upper()})"
        dev = H6870Device(
            device_id=dev_id,
            ip=ip,
            name=dev_name,
            catalog=self.catalog,
            data_dir=self.data_dir,
            on_change=self._broadcast_device,
            sku=sku,
            reverse=reverse,
            turns=turns,
            top_down=top_down,
            default_fps=int(self.options.get("default_fps", 30)),
            max_fps=int(self.options.get("max_fps", 50)),
            preset_store=self.preset_store,
        )
        self.devices[dev.id] = dev
        self.ordered_ids.append(dev.id)
        if persist:
            self._save_persisted_devices()
        self._broadcast_device(dev)
        _LOGGER.info("Registered %s at %s (id=%s)", dev.name, dev.ip, dev.id)
        return dev

    def initialize_devices(self) -> list[dict[str, Any]]:
        for cfg in self.options.get("devices") or []:
            ip = cfg.get("ip")
            if ip:
                self._add_device(
                    ip=ip,
                    name=cfg.get("name"),
                    reverse=bool(cfg.get("reverse", False)),
                    turns=float(cfg.get("turns", 11.0)),
                    top_down=bool(cfg.get("top_down", False)),
                    persist=False,
                )
        if self._devices_file().is_file():
            try:
                saved = json.loads(self._devices_file().read_text(encoding="utf-8"))
                for cfg in saved if isinstance(saved, list) else []:
                    ip = cfg.get("ip")
                    if ip:
                        self._add_device(
                            ip=ip,
                            name=cfg.get("name"),
                            sku=cfg.get("sku", "H6870"),
                            reverse=bool(cfg.get("reverse", False)),
                            turns=float(cfg.get("turns", 11.0)),
                            top_down=bool(cfg.get("top_down", False)),
                            persist=False,
                        )
            except Exception as exc:
                _LOGGER.warning("Failed loading saved devices.json: %s", exc)
        if self.options.get("auto_discover", True):
            self.run_discovery()
        return self.list_devices()

    def run_discovery(self, timeout: float = 2.5) -> list[dict[str, Any]]:
        try:
            found = discover(timeout=timeout)
        except OSError as exc:
            _LOGGER.warning("LAN discovery failed: %s", exc)
            return self.list_devices()
        for d in found:
            if not d.sku or d.sku.upper().startswith("H687") or not self.devices:
                self._add_device(ip=d.ip, device_id=d.device_id, sku=d.sku or "H6870")
        return self.list_devices()

    def ordered_devices(self) -> list[H6870Device]:
        return [self.devices[i] for i in self.ordered_ids if i in self.devices]

    def list_devices(self) -> list[dict[str, Any]]:
        return [d.to_dict() for d in self.ordered_devices()]

    def close_all(self) -> None:
        for d in self.devices.values():
            d.close()
