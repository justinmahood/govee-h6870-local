"""Audio-reactive 2D & 3D visualizers rendering RGB frames from audio features."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass
import math
import random
from typing import Any, Sequence

from .audio_features import AudioState, SPECTRUM_BINS
from .colors import PALETTES, RGB
from .composer import ComposedEffectRenderer, EffectPreset
from .geometry import Point3D, effect_coordinates, rotate_points_z
from .spatial import (
    clamp8,
    compute_face_frame,
    density_scale,
    lerp_palette,
    render_3d_face,
    scale_rgb,
)

__all__ = [
    "AudioState", "DEFAULT_VISUALIZER", "MUSIC_VISUALIZERS", "MusicEffectEngine", "SPECTRUM_BINS", "SPEECH_MOODS",
    "SpatialMusicRenderer", "AudioEnvelope", "RenderTuning",
]

MUSIC_VISUALIZERS = [
    "3D Singing Tree",
    "Beat Scroll",
    "Center Burst",
    "3D Bass VU",
    "3D Bass Ripples",
    "3D Spectrum",
    "3D Frequency Bands",
    "3D Beat Fireworks",
    "3D Candy Spin",
    "3D Rotating Radar",
    "3D Sparkle Twinkle",
    "Beat Strobe & Glow",
    "Album Pulse",
]

DEFAULT_VISUALIZER = "Beat Scroll"
SPEECH_MOODS: tuple[str, ...] = ("cheerful", "santa", "mischievous", "surprised", "sleepy")


@dataclass(frozen=True, slots=True)
class RenderTuning:
    """Target preferences in degrees and percentages, independent of the effect."""
    front_yaw_deg: int = 0
    music_sensitivity: int = 100
    music_smoothing: int = 35

    @property
    def gain(self) -> float:
        return self.music_sensitivity / 100

    @property
    def smoothing(self) -> float:
        return self.music_smoothing / 100


def _apply_gain(level: float, gain: float) -> float:
    """Boost quiet input without flattening everything above 1 / gain."""
    if gain <= 1.0:
        return min(1.0, max(0.0, level * gain))
    level = min(1.0, max(0.0, level))
    # Slope at silence is gain. The curve rises strictly up to full scale.
    return level * gain / (1.0 + (gain - 1.0) * level)


class AudioEnvelope:
    """Continuous levels belong to one renderer, never to the shared input."""

    def __init__(self) -> None:
        # Smoothed per-device audio envelope state
        self._env_loud: float = 0.0
        self._env_bass: float = 0.0
        self._env_mids: float = 0.0
        self._env_highs: float = 0.0
        self._env_spec: list[float] = [0.0] * SPECTRUM_BINS

    def shape(
        self,
        raw: AudioState,
        sensitivity: float,
        smoothing: float,
    ) -> AudioState:
        """Apply sensitivity gain (0.1..3.0) and temporal smoothing (0.0..0.95)."""
        gain = max(0.1, min(3.0, float(sensitivity)))
        alpha = max(0.0, min(0.95, float(smoothing)))
        # Asymmetric envelope: fast attack on hits, smooth configurable decay
        def _env(prev: float, target: float) -> float:
            scaled = _apply_gain(target, gain)
            if scaled >= prev:
                att = alpha * 0.35
                return prev * att + scaled * (1.0 - att)
            return prev * alpha + scaled * (1.0 - alpha)

        self._env_loud = _env(self._env_loud, raw.loudness)
        self._env_bass = _env(self._env_bass, raw.bass)
        self._env_mids = _env(self._env_mids, raw.mids)
        self._env_highs = _env(self._env_highs, raw.highs)
        spec_in = raw.spectrum if len(raw.spectrum) == SPECTRUM_BINS else [0.0] * SPECTRUM_BINS
        self._env_spec = [_env(self._env_spec[i], spec_in[i]) for i in range(SPECTRUM_BINS)]

        flash_gain = 0.65 + 0.35 * gain
        return AudioState(
            loudness=self._env_loud,
            bass=self._env_bass,
            mids=self._env_mids,
            highs=self._env_highs,
            spectrum=list(self._env_spec),
            peak_flash=_apply_gain(raw.peak_flash, flash_gain),
            downbeat_flash=_apply_gain(raw.downbeat_flash, flash_gain),
            album_colors=raw.album_colors,
            title=raw.title,
            artist=raw.artist,
            playing=raw.playing,
        )


class MusicEffectEngine:
    """Stateful per-device or per-display audio-reactive renderer producing N-LED RGB frames."""

    def __init__(self, led_count: int = 0) -> None:
        n = max(0, int(led_count))
        self._scroll_buf: list[RGB] = [(0, 0, 0)] * n
        self._center_buf: list[RGB] = [(0, 0, 0)] * (n // 2 + 1)
        self._bursts: list[dict[str, Any]] = []
        self._ripples: list[dict[str, Any]] = []
        self._sparkles: list[float] = [0.0] * n
        self._rng = random.Random(2026)
        self._last_beat_burst_t: float = 0.0
        self._last_ripple_t: float = 0.0
        self._last_dir_flip_t: float = 0.0
        self._last_render_t: float = 0.0
        self._spin_phase: float = 0.0
        self._spin_dir: float = 1.0
        self._radar_angle: float = 0.0
        self._vu_peak: float = 0.0

        self._envelope = AudioEnvelope()
        self._custom_renderers: dict[str, ComposedEffectRenderer] = {}
        # 3D Singing Tree animation state
        self._face_frame_key: tuple[int, float, float] | None = None
        self._face_frame: tuple[float, float, float] = (0.0, 0.35, 1.0)
        self._mouth_env: float = 0.0
        self._vocal_floor: float = 0.08
        self._next_blink_t: float = 0.0
        self._blink_start_t: float = -10.0

    def _ensure_led_count(self, n: int) -> int:
        n = max(1, int(n))
        if len(self._scroll_buf) != n:
            if len(self._scroll_buf) < n:
                self._scroll_buf.extend([(0, 0, 0)] * (n - len(self._scroll_buf)))
            else:
                self._scroll_buf = self._scroll_buf[:n]
        half = n // 2 + 1
        if len(self._center_buf) != half:
            if len(self._center_buf) < half:
                self._center_buf.extend([(0, 0, 0)] * (half - len(self._center_buf)))
            else:
                self._center_buf = self._center_buf[:half]
        if len(self._sparkles) != n:
            if len(self._sparkles) < n:
                self._sparkles.extend([0.0] * (n - len(self._sparkles)))
            else:
                self._sparkles = self._sparkles[:n]
        return n

    def render(
        self,
        effect_name: str,
        audio: AudioState,
        points: list[Point3D],
        palette: Sequence[RGB],
        now: float,
        sensitivity: float = 1.0,
        smoothing: float = 0.35,
        speed: float = 50.0,
        custom_preset: EffectPreset | None = None,
        speech_mode: bool = False,
        speech_mood: str = "cheerful",
    ) -> list[RGB]:
        if not points:
            return []
        dt = 0.03 if self._last_render_t <= 0 else min(0.15, max(0.005, now - self._last_render_t))
        self._last_render_t = now
        shaped = self._envelope.shape(audio, sensitivity, smoothing)
        if custom_preset is not None and not speech_mode:
            rend = self._custom_renderers.get(custom_preset.id)
            if rend is None:
                rend = ComposedEffectRenderer(custom_preset)
                self._custom_renderers[custom_preset.id] = rend
            else:
                rend.update_preset(custom_preset)
            return rend.render(points, now, palette=palette, audio=shaped, speed_pct=float(speed))

        eff_pal = palette or audio.album_colors or PALETTES["Christmas Classic"]
        spd = max(0.25, min(2.5, 0.35 + (float(speed) / 100.0) * 1.65))

        if speech_mode or effect_name == "3D Singing Tree":
            return self._render_singing_tree(
                shaped,
                points,
                eff_pal,
                now,
                dt,
                spd,
                speech_mode=speech_mode,
                speech_mood=speech_mood,
            )
        if effect_name == "Center Burst":
            return self._render_center_burst(shaped, len(points), eff_pal, spd)
        if effect_name == "3D Bass VU":
            return self._render_bass_vu(shaped, points, eff_pal)
        if effect_name == "3D Bass Ripples":
            return self._render_bass_ripples(shaped, points, eff_pal, now, spd)
        if effect_name == "3D Spectrum":
            return self._render_spectrum(shaped, points, eff_pal)
        if effect_name == "3D Frequency Bands":
            return self._render_frequency_bands(shaped, points, eff_pal, now)
        if effect_name == "3D Beat Fireworks":
            return self._render_fireworks(shaped, points, eff_pal, now)
        if effect_name == "3D Candy Spin":
            return self._render_candy_spin(shaped, points, eff_pal, now, dt, spd)
        if effect_name == "3D Rotating Radar":
            return self._render_radar(shaped, points, eff_pal, dt, spd)
        if effect_name == "3D Sparkle Twinkle":
            return self._render_sparkle_twinkle(shaped, points, eff_pal, now)
        if effect_name == "Beat Strobe & Glow":
            return self._render_beat_strobe(shaped, points, eff_pal, now, spd)
        if effect_name == "Album Pulse":
            return self._render_album_pulse(shaped, points, eff_pal, now)
        return self._render_beat_scroll(shaped, len(points), eff_pal, spd)

    def _mix_energy_pixel(self, audio: AudioState, pal: Sequence[RGB]) -> RGB:
        c_low = pal[0] if len(pal) >= 1 else (255, 20, 15)
        c_mid = pal[1] if len(pal) >= 2 else (15, 230, 45)
        c_hi = pal[2] if len(pal) >= 3 else (255, 225, 140)
        r = c_low[0] * audio.bass + c_mid[0] * audio.mids * 0.85 + c_hi[0] * audio.highs * 0.9
        g = c_low[1] * audio.bass + c_mid[1] * audio.mids * 0.85 + c_hi[1] * audio.highs * 0.9
        b = c_low[2] * audio.bass + c_mid[2] * audio.mids * 0.85 + c_hi[2] * audio.highs * 0.9
        if audio.downbeat_flash > 0.45:
            r += 220 * audio.downbeat_flash
            g += 200 * audio.downbeat_flash
            b += 140 * audio.downbeat_flash
        return (clamp8(r), clamp8(g), clamp8(b))

    def _render_beat_scroll(self, audio: AudioState, count: int, pal: Sequence[RGB], spd: float) -> list[RGB]:
        """Bass/mid/high color waves launching from the base and spiraling up the canvas."""
        n = self._ensure_led_count(count)
        head = self._mix_energy_pixel(audio, pal)
        scale = density_scale(n)
        shift = max(1, min(n, int(round(2.5 * spd * scale))))
        buf = self._scroll_buf
        for i in range(n - 1, shift - 1, -1):
            pr, pg, pb = buf[i - shift]
            buf[i] = (int(pr * 0.975), int(pg * 0.975), int(pb * 0.975))
        for i in range(shift):
            buf[i] = head
        return list(buf)

    def _render_center_burst(self, audio: AudioState, count: int, pal: Sequence[RGB], spd: float) -> list[RGB]:
        """Symmetrical energy waves radiating outward from the middle to both ends."""
        n = self._ensure_led_count(count)
        head = self._mix_energy_pixel(audio, pal)
        half = len(self._center_buf)
        scale = density_scale(n)
        shift = max(1, min(half, int(round(2.0 * spd * scale))))
        cb = self._center_buf
        for i in range(half - 1, shift - 1, -1):
            pr, pg, pb = cb[i - shift]
            cb[i] = (int(pr * 0.968), int(pg * 0.968), int(pb * 0.968))
        for i in range(shift):
            cb[i] = head
        mid = n // 2
        out: list[RGB] = [(0, 0, 0)] * n
        for i in range(n):
            d = min(half - 1, abs(i - mid))
            out[i] = cb[d]
        return out

    def _render_bass_vu(self, audio: AudioState, points: list[Point3D], pal: Sequence[RGB]) -> list[RGB]:
        """Vertical 3D VU meter filling from bottom (z=0) to treetop (z=1)."""
        level = min(1.0, max(0.0, audio.bass * 0.65 + audio.loudness * 0.55))
        self._vu_peak = max(level, self._vu_peak * 0.94)
        out: list[RGB] = []
        for _x, _y, z in points:
            if z <= level:
                c = lerp_palette(pal, z * 0.85)
                boost = 0.75 + 0.25 * audio.peak_flash
                out.append(scale_rgb(c, boost))
            elif abs(z - self._vu_peak) < 0.045 and self._vu_peak > 0.12:
                out.append((255, 240, 200))
            else:
                if audio.highs > 0.45 and self._rng.random() < audio.highs * 0.12:
                    out.append((255, 245, 220))
                else:
                    out.append((4, 8, 14))
        return out

    def _render_bass_ripples(
        self, audio: AudioState, points: list[Point3D], pal: Sequence[RGB], now: float, spd: float
    ) -> list[RGB]:
        """Horizontal 3D shockwave rings shooting upward from base to treetop on bass & beats."""
        trigger = audio.downbeat_flash > 0.55 or audio.peak_flash > 0.50 or audio.bass > 0.62
        if trigger and (now - self._last_ripple_t) > 0.22:
            self._last_ripple_t = now
            self._ripples.append(
                {
                    "t0": now,
                    "color": (255, 235, 175) if audio.downbeat_flash > 0.55 else self._rng.choice(pal),
                    "speed": (0.75 + 0.45 * audio.bass) * spd,
                    "width": 0.07 + 0.04 * audio.bass,
                }
            )
            if len(self._ripples) > 8:
                self._ripples.pop(0)

        self._ripples = [r for r in self._ripples if (now - r["t0"]) * r["speed"] < 1.35]
        ambient = scale_rgb(pal[0], 0.04 + 0.12 * audio.loudness)
        out: list[RGB] = []
        for _x, _y, z in points:
            tr, tg, tb = float(ambient[0]), float(ambient[1]), float(ambient[2])
            for rp in self._ripples:
                z_pos = (now - rp["t0"]) * rp["speed"]
                fade = max(0.0, 1.0 - z_pos / 1.25)
                ring = math.exp(-((z - z_pos) / rp["width"]) ** 2) * fade
                if ring > 0.01:
                    c = rp["color"]
                    tr += c[0] * ring
                    tg += c[1] * ring
                    tb += c[2] * ring
            out.append((clamp8(tr), clamp8(tg), clamp8(tb)))
        return out

    def _render_spectrum(self, audio: AudioState, points: list[Point3D], pal: Sequence[RGB]) -> list[RGB]:
        """Maps 16 mel-scale FFT frequency bins smoothly along tree height z."""
        spec = audio.spectrum
        n_bins = len(spec)
        out: list[RGB] = []
        for _x, _y, z in points:
            f_idx = min(n_bins - 1.001, max(0.0, z * (n_bins - 1)))
            b0 = int(f_idx)
            b1 = min(n_bins - 1, b0 + 1)
            frac = f_idx - b0
            mag = spec[b0] * (1.0 - frac) + spec[b1] * frac
            val = min(1.0, (mag ** 1.15) * 1.15)
            base = lerp_palette(pal, z)
            out.append(scale_rgb(base, 0.06 + 0.94 * val))
        return out

    def _render_frequency_bands(
        self, audio: AudioState, points: list[Point3D], pal: Sequence[RGB], now: float
    ) -> list[RGB]:
        """Three independent 3D horizontal zones: Bottom=Bass, Middle=Mids, Top=Highs."""
        c_bass = pal[0] if len(pal) >= 1 else (255, 25, 20)
        c_mids = pal[1] if len(pal) >= 2 else (20, 225, 65)
        c_high = pal[2] if len(pal) >= 3 else (120, 210, 255)

        out: list[RGB] = []
        for x, y, z in points:
            # Smooth Gaussian-like zone weights along z
            w_bass = math.exp(-((z - 0.16) / 0.22) ** 2)
            w_mids = math.exp(-((z - 0.52) / 0.22) ** 2)
            w_high = math.exp(-((z - 0.86) / 0.22) ** 2)

            e_b = (0.08 + 0.92 * audio.bass) * w_bass
            e_m = (0.08 + 0.92 * audio.mids) * w_mids
            e_h = (0.08 + 0.92 * audio.highs) * w_high
            shimmer = 0.85 + 0.15 * math.sin(math.atan2(y, x) * 2.0 + now * 2.0)

            r = (c_bass[0] * e_b + c_mids[0] * e_m + c_high[0] * e_h) * shimmer
            g = (c_bass[1] * e_b + c_mids[1] * e_m + c_high[1] * e_h) * shimmer
            b = (c_bass[2] * e_b + c_mids[2] * e_m + c_high[2] * e_h) * shimmer
            out.append((clamp8(r), clamp8(g), clamp8(b)))
        return out

    def _render_fireworks(
        self, audio: AudioState, points: list[Point3D], pal: Sequence[RGB], now: float
    ) -> list[RGB]:
        """Detonates 3D spherical shockwaves inside the tree on detected beats/peaks."""
        trigger = audio.downbeat_flash > 0.60 or audio.peak_flash > 0.50 or audio.bass > 0.70
        if trigger and (now - self._last_beat_burst_t) > 0.25:
            self._last_beat_burst_t = now
            z0 = self._rng.uniform(0.15, 0.88)
            rmax = max(0.12, 0.85 * (1.0 - 0.85 * z0))
            ang = self._rng.uniform(0.0, math.tau)
            rr = self._rng.uniform(0.0, rmax)
            self._bursts.append(
                {
                    "t0": now,
                    "x": rr * math.cos(ang),
                    "y": rr * math.sin(ang),
                    "z": z0,
                    "color": (255, 225, 140) if audio.downbeat_flash > 0.55 else self._rng.choice(pal),
                    "speed": 1.15 if audio.downbeat_flash > 0.55 else 0.9,
                }
            )
            if len(self._bursts) > 6:
                self._bursts.pop(0)

        self._bursts = [b for b in self._bursts if (now - b["t0"]) < 1.6]
        ambient = scale_rgb(pal[0], 0.05 + 0.12 * audio.loudness)
        out: list[RGB] = []
        for x, y, z in points:
            tr, tg, tb = float(ambient[0]), float(ambient[1]), float(ambient[2])
            for b in self._bursts:
                age = now - b["t0"]
                radius = age * b["speed"]
                fade = max(0.0, 1.0 - age / 1.5) ** 1.5
                dist = math.sqrt((x - b["x"]) ** 2 + (y - b["y"]) ** 2 + (z - b["z"]) ** 2)
                shell = math.exp(-((dist - radius) / 0.13) ** 2) * fade
                if shell > 0.01:
                    c = b["color"]
                    tr += c[0] * shell
                    tg += c[1] * shell
                    tb += c[2] * shell
            out.append((clamp8(tr), clamp8(tg), clamp8(tb)))
        return out

    def _render_candy_spin(
        self, audio: AudioState, points: list[Point3D], pal: Sequence[RGB], now: float, dt: float, spd: float
    ) -> list[RGB]:
        """Rotating 3D barber-pole spiral whose spin velocity & brightness surge on bass/beats."""
        if audio.downbeat_flash > 0.70 and (now - self._last_dir_flip_t) > 1.2:
            self._spin_dir = -self._spin_dir
            self._last_dir_flip_t = now
        self._spin_phase += self._spin_dir * dt * spd * (0.45 + 2.4 * audio.bass + 1.2 * audio.peak_flash)
        bri = 0.22 + 0.78 * min(1.0, audio.loudness * 0.75 + audio.bass * 0.45)
        out: list[RGB] = []
        for x, y, z in points:
            theta = math.atan2(y, x) / math.tau
            u = (theta * 2.0 + z * 2.2 + self._spin_phase) % 1.0
            c = lerp_palette(pal, u)
            if audio.downbeat_flash > 0.55:
                c = (
                    clamp8(c[0] + 100 * audio.downbeat_flash),
                    clamp8(c[1] + 90 * audio.downbeat_flash),
                    clamp8(c[2] + 70 * audio.downbeat_flash),
                )
            out.append(scale_rgb(c, bri))
        return out

    def _render_radar(
        self, audio: AudioState, points: list[Point3D], pal: Sequence[RGB], dt: float, spd: float
    ) -> list[RGB]:
        """3D vertical light beam sweeping around the tree, widening & flaring on bass hits."""
        self._radar_angle = (self._radar_angle + dt * spd * (1.5 + 3.2 * audio.bass)) % math.tau
        beam_w = 0.45 + 0.75 * audio.bass + 0.35 * audio.peak_flash
        out: list[RGB] = []
        for x, y, z in points:
            ang = math.atan2(y, x) % math.tau
            diff = (self._radar_angle - ang) % math.tau
            # Leading edge bright + trailing exponential afterglow
            if diff < beam_w:
                glow = 1.0 - (diff / beam_w) * 0.35
            else:
                glow = math.exp(-(diff - beam_w) * 1.4) * (0.45 + 0.55 * audio.loudness)
            c = lerp_palette(pal, (z * 0.65 + self._radar_angle / math.tau) % 1.0)
            out.append(scale_rgb(c, 0.06 + 0.94 * min(1.0, glow)))
        return out

    def _render_sparkle_twinkle(
        self, audio: AudioState, points: list[Point3D], pal: Sequence[RGB], now: float
    ) -> list[RGB]:
        """Cozy glowing backdrop with audio-triggered treble/beat starlight sparkles."""
        n = self._ensure_led_count(len(points))
        scale = density_scale(n)
        # Decay existing sparkles
        for i in range(n):
            self._sparkles[i] *= 0.84
        # Spawn new sparkles proportional to highs, peak, and downbeats
        spawn_n = int(round((audio.highs * 14 + audio.peak_flash * 12 + audio.downbeat_flash * 22) * scale))
        for _ in range(min(int(35 * scale), spawn_n)):
            idx = self._rng.randrange(n)
            self._sparkles[idx] = min(1.0, 0.65 + 0.35 * max(audio.highs, audio.peak_flash))

        bg_level = 0.14 + 0.36 * audio.loudness
        out: list[RGB] = []
        for i, (_x, _y, z) in enumerate(points):
            base = scale_rgb(lerp_palette(pal, (z * 0.8 + now * 0.03) % 1.0), bg_level)
            sp = self._sparkles[i]
            if sp > 0.05:
                out.append(
                    (
                        clamp8(base[0] + 255 * sp),
                        clamp8(base[1] + 240 * sp),
                        clamp8(base[2] + 205 * sp),
                    )
                )
            else:
                out.append(base)
        return out

    def _render_beat_strobe(
        self, audio: AudioState, points: list[Point3D], pal: Sequence[RGB], now: float, spd: float
    ) -> list[RGB]:
        """Smooth drifting holiday gradient that punches with crisp beat & downbeat flashes."""
        flash = max(audio.downbeat_flash, audio.peak_flash * 0.75)
        base_bri = 0.18 + 0.42 * audio.loudness
        out: list[RGB] = []
        for x, y, z in points:
            u = (z * 0.6 + math.atan2(y, x) / math.tau * 0.25 + now * 0.08 * spd) % 1.0
            c = scale_rgb(lerp_palette(pal, u), base_bri)
            if flash > 0.2:
                accent = lerp_palette(pal, (u + 0.5) % 1.0)
                mix = min(1.0, flash * 1.15)
                out.append(
                    (
                        clamp8(c[0] + (accent[0] * 0.6 + 150) * mix),
                        clamp8(c[1] + (accent[1] * 0.6 + 140) * mix),
                        clamp8(c[2] + (accent[2] * 0.6 + 120) * mix),
                    )
                )
            else:
                out.append(c)
        return out

    def _render_album_pulse(
        self, audio: AudioState, points: list[Point3D], pal: Sequence[RGB], now: float
    ) -> list[RGB]:
        """Classy ambient glow using live album-art colors pulsing gently with loudness."""
        pulse = 0.22 + 0.78 * min(1.0, audio.loudness * 0.8 + audio.bass * 0.4)
        out: list[RGB] = []
        for x, y, z in points:
            theta = math.atan2(y, x) / math.tau
            u = (z * 0.7 + theta * 0.3 + now * 0.06) % 1.0
            c = lerp_palette(pal, u)
            sparkle = 1.0 if (audio.highs > 0.55 and self._rng.random() < 0.06) else 0.0
            if sparkle:
                out.append((255, 245, 225))
            else:
                out.append(scale_rgb(c, pulse))
        return out

    def _render_singing_tree(
        self,
        audio: AudioState,
        points: list[Point3D],
        pal: Sequence[RGB],
        now: float,
        dt: float,
        spd: float,
        *,
        speech_mode: bool = False,
        speech_mood: str = "cheerful",
    ) -> list[RGB]:
        """Expressive 3D singing/talking tree face synchronized to live vocals or TTS speech."""
        key = (len(points), round(points[0][0], 4), round(points[0][1], 4)) if points else (0, 0.0, 0.0)
        if self._face_frame_key != key:
            self._face_frame = compute_face_frame(points)
            self._face_frame_key = key

        mood = speech_mood.strip().lower() if isinstance(speech_mood, str) else "cheerful"
        if mood not in SPEECH_MOODS:
            mood = "cheerful"

        # Extract vocal-band energy (mid frequencies ~250 Hz - 3.5 kHz + loudness)
        spec_vocal = 0.0
        if len(audio.spectrum) >= 11:
            bins = audio.spectrum[2:11] if speech_mode else audio.spectrum[3:10]
            spec_vocal = sum(bins) / len(bins)
        raw_vocal = max(
            audio.mids * 0.65 + audio.loudness * 0.35,
            spec_vocal * 0.78 + audio.loudness * 0.22,
        )
        if not audio.playing and raw_vocal < 0.05:
            raw_vocal = 0.0

        if speech_mode:
            # Speech-tuned envelope: crisp word pauses and snappy syllable articulation
            if raw_vocal < 0.055:
                target_open = 0.0
            else:
                norm_v = max(0.0, (raw_vocal - 0.055) / 0.62)
                boost = 1.25 if mood == "surprised" else 1.05
                target_open = min(1.0, (norm_v ** 0.78) * boost + audio.peak_flash * 0.16)
            att = min(1.0, dt * 36.0)
            rel = min(1.0, dt * 19.0)
        else:
            # Music-tuned envelope: adaptive quiet floor so vocals stand out over backing tracks
            floor_rate = min(1.0, dt * (0.45 if raw_vocal > self._vocal_floor else 2.2))
            self._vocal_floor += (min(0.45, raw_vocal * 0.58) - self._vocal_floor) * floor_rate
            artic = max(0.0, (raw_vocal - self._vocal_floor * 0.65) / max(0.22, 1.0 - self._vocal_floor * 0.65))
            target_open = min(1.0, (artic ** 0.85) * 1.18 + audio.peak_flash * 0.22)
            att = min(1.0, dt * 26.0 * max(0.6, spd * 0.7))
            rel = min(1.0, dt * 11.0 * max(0.6, spd * 0.7))

        rate = att if target_open >= self._mouth_env else rel
        self._mouth_env += (target_open - self._mouth_env) * rate

        # Natural periodic blinking every 3.0 - 5.4s
        if self._next_blink_t <= 0.0 or now - self._next_blink_t > 10.0:
            self._next_blink_t = now + self._rng.uniform(2.5, 4.5)
        if now >= self._next_blink_t:
            self._blink_start_t = now
            self._next_blink_t = now + self._rng.uniform(3.0, 5.4)
        blink_age = now - self._blink_start_t
        blink = math.sin((blink_age / 0.19) * math.pi) if 0.0 <= blink_age <= 0.19 else 0.0
        blink_l = blink
        blink_r = blink

        # Subtle curious gaze & mood-driven expression styling
        look_x = 0.045 * math.sin(now * 0.48 * max(0.5, spd * 0.6))
        look_z = 0.015 * math.sin(now * 0.68 + 0.6) + 0.014 * audio.downbeat_flash
        brow_lift = min(0.052, audio.downbeat_flash * 0.042 + self._mouth_env * 0.025)
        blush = min(1.0, 0.15 + self._mouth_env * 0.65 + audio.bass * 0.25)
        bg_pulse = min(1.0, audio.bass * 0.7 + audio.downbeat_flash * 0.35)
        smile = 0.75

        eye_rgb: RGB = (115, 245, 255)
        mouth_rgb: RGB = pal[0] if (pal and not speech_mode) else (255, 190, 28)
        inner_rgb: RGB = (255, 65, 115)
        brow_rgb: RGB = pal[1] if (len(pal) >= 2 and not speech_mode) else (90, 215, 255)

        if speech_mode:
            if mood == "santa":
                eye_rgb = (255, 248, 225)
                mouth_rgb = (255, 210, 45)
                inner_rgb = (255, 45, 45)
                brow_rgb = (255, 240, 200)
                smile = 0.95
                brow_lift = min(0.055, 0.020 + self._mouth_env * 0.032)
            elif mood == "mischievous":
                eye_rgb = (90, 255, 210)
                mouth_rgb = (255, 40, 175)
                inner_rgb = (255, 205, 40)
                brow_rgb = (180, 110, 255)
                wink_cyc = now % 4.2
                if 2.1 <= wink_cyc <= 2.52:
                    blink_r = max(blink_r, math.sin(((wink_cyc - 2.1) / 0.42) * math.pi))
            elif mood == "surprised":
                eye_rgb = (165, 250, 255)
                mouth_rgb = (255, 215, 40)
                inner_rgb = (255, 85, 60)
                brow_rgb = (130, 235, 255)
                brow_lift = max(0.042, brow_lift)
                smile = 0.25
            elif mood == "sleepy":
                eye_rgb = (255, 205, 115)
                mouth_rgb = (255, 135, 55)
                inner_rgb = (220, 75, 40)
                brow_rgb = (255, 180, 90)
                blink_l = max(0.45, blink_l)
                blink_r = max(0.45, blink_r)
                smile = 0.55

        return render_3d_face(
            points,
            face_frame=self._face_frame,
            mouth_open=self._mouth_env,
            smile=smile,
            blink_l=blink_l,
            blink_r=blink_r,
            look_x=look_x,
            look_z=look_z,
            brow_lift=brow_lift,
            blush=blush,
            bg_pulse=bg_pulse,
            eye_rgb=eye_rgb,
            mouth_rgb=mouth_rgb,
            inner_mouth_rgb=inner_rgb,
            brow_rgb=brow_rgb,
        )


class SpatialMusicRenderer:
    """One audio visualizer for a collection of points in meters, in sample order."""

    PULSE = "Bass Pulse"
    EFFECTS = tuple(dict.fromkeys((PULSE, "3D Spectrum", "Album Pulse", *MUSIC_VISUALIZERS)))

    def __init__(self, points: Sequence[Point3D], effect: str, *, origin: Point3D | None = None,
                 speed_mps: float | None = None, palette: Sequence[RGB] = (), speed: int = 50,
                 tuning: Callable[[], RenderTuning] = RenderTuning) -> None:
        self._tuning = tuning
        self._base = tuple(points)
        self._yaw = 0
        self._palette = tuple(palette)
        self._speed = speed
        if not points or effect not in self.EFFECTS:
            raise ValueError("Choose a supported spatial music effect and at least one light")
        self.effect = effect
        self.speed_mps = speed_mps
        self._points = list(points)
        if effect == self.PULSE:
            speed = 3.0 if speed_mps is None else speed_mps
            if type(speed) not in (int, float) or not 0 < speed <= 100:
                raise ValueError("Pulse speed must be positive and at most 100 m/s")
            self.speed_mps = speed
            self._delays = tuple(math.dist(p, origin if origin is not None else points[0]) / speed for p in points)
            if not all(map(math.isfinite, self._delays)):
                raise ValueError("Pulse travel time must be finite")
        elif speed_mps is not None or origin is not None:
            raise ValueError("Only Bass Pulse takes a music origin or speed")
        else:
            self._orient(0)
        self.reset()

    def _orient(self, yaw: int) -> None:
        self._yaw = yaw
        points = rotate_points_z(list(self._base), yaw)
        self._points = points
        if self.effect == "3D Spectrum" or (self.effect == "3D Bass VU" and len({p[2] for p in points}) == 1):
            # The existing visualizer expects frequency on [0, 1]. Use the
            # widest axis of the whole installation, including flat paths.
            spans = [max(axis) - min(axis) for axis in zip(*points)]
            axis = spans.index(max(spans))
            low = min(p[axis] for p in points)
            self._points = [(p[0], p[1], (p[axis] - low) / (spans[axis] or 1.0)) for p in points]
        elif self.effect != "Album Pulse":
            self._points = effect_coordinates(points)

    def reset(self) -> None:
        """Forget the previous song's envelope and any pulses still in flight."""
        self._engine = MusicEffectEngine(len(self._points))
        self._pulse_envelope = AudioEnvelope()
        self._last_input: AudioState | None = None
        self._pulse_audio = AudioState()
        self._times: list[float] = []
        self._colors: list[RGB] = []
        self._high = self._peak = False
        self._beat = 0

    def observe(self, audio: AudioState, now: float) -> None:
        """Record short beats at input time, even between two output frames."""
        if self.effect != self.PULSE:
            return
        tuning = self._tuning()
        self._last_input = audio
        audio = self._pulse_audio = self._pulse_envelope.shape(audio, tuning.gain, tuning.smoothing)
        palette = self._palette or audio.album_colors or PALETTES["Christmas Classic"]
        high = audio.bass >= 0.62
        peak = audio.peak_flash >= 0.5 or audio.downbeat_flash >= 0.55
        edge = (high and not self._high) or (peak and not self._peak)
        if edge and (not self._times or now - self._times[-1] >= 0.16):
            self._times.append(now)
            self._colors.append(palette[self._beat % len(palette)])
            self._beat += 1
            # Bound history independently of the physical extent and track length.
            if len(self._times) > 512:
                del self._times[:128]
                del self._colors[:128]
        self._high, self._peak = high, peak

    def render(self, audio: AudioState, now: float) -> list[RGB]:
        if self.effect != self.PULSE:
            tuning = self._tuning()
            if self._yaw != tuning.front_yaw_deg:
                self._orient(tuning.front_yaw_deg)
            return self._engine.render(self.effect, audio, self._points, self._palette, now,
                                       sensitivity=tuning.gain, smoothing=tuning.smoothing, speed=self._speed)
        # Input handlers already observed this packet before the output tick.
        # A preview without an input subscription arrives directly in render().
        if audio is not self._last_input:
            self.observe(audio, now)
        audio = self._pulse_audio
        palette = self._palette or audio.album_colors or PALETTES["Christmas Classic"]
        ambient = scale_rgb(palette[0], 0.035 + 0.1 * audio.loudness)
        frame = []
        for delay in self._delays:
            at = now - delay
            i = bisect_right(self._times, at) - 1
            if i < 0 or at - self._times[i] >= 0.4:
                frame.append(ambient)
            else:
                fade = 1 - (at - self._times[i]) / 0.4
                frame.append(scale_rgb(self._colors[i], 0.15 + 0.85 * fade * fade))
        return frame
