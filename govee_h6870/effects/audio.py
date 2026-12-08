"""Audio-reactive 2D & 3D visualizers rendering 250-LED RGB frames from audio features."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import random
from typing import Any

from ..protocol.lan import RGB
from ..scenes.catalog import PALETTES
from .spatial import LED_COUNT, Point3D, clamp8, lerp_palette, scale_rgb

MUSIC_VISUALIZERS = [
    "Beat Scroll",
    "3D Bass VU",
    "3D Spectrum",
    "3D Beat Fireworks",
    "Album Pulse",
]

DEFAULT_VISUALIZER = "Beat Scroll"
SPECTRUM_BINS = 16


@dataclass
class AudioState:
    """Clock-aligned real-time audio feature snapshot."""

    loudness: float = 0.0          # 0..1 (AGC normalized)
    bass: float = 0.0              # 0..1
    mids: float = 0.0              # 0..1
    highs: float = 0.0             # 0..1
    spectrum: list[float] = field(default_factory=lambda: [0.0] * SPECTRUM_BINS)
    peak_flash: float = 0.0        # decays smoothly after onset/beat
    downbeat_flash: float = 0.0    # decays smoothly after downbeat
    album_colors: list[RGB] = field(default_factory=list)
    title: str = ""
    artist: str = ""
    playing: bool = False


class MusicEffectEngine:
    """Stateful per-effect audio-reactive renderer producing 250-LED RGB frames."""

    def __init__(self) -> None:
        self._scroll_buf: list[RGB] = [(0, 0, 0)] * LED_COUNT
        self._bursts: list[dict[str, Any]] = []
        self._rng = random.Random(2026)
        self._last_beat_burst_t: float = 0.0
        self._vu_peak: float = 0.0

    def render(
        self,
        effect_name: str,
        audio: AudioState,
        points: list[Point3D],
        palette: list[RGB],
        now: float,
    ) -> list[RGB]:
        eff_pal = palette or audio.album_colors or PALETTES["Christmas Classic"]
        if effect_name == "3D Bass VU":
            return self._render_bass_vu(audio, points, eff_pal)
        if effect_name == "3D Spectrum":
            return self._render_spectrum(audio, points, eff_pal)
        if effect_name == "3D Beat Fireworks":
            return self._render_fireworks(audio, points, eff_pal, now)
        if effect_name == "Album Pulse":
            return self._render_album_pulse(audio, points, eff_pal, now)
        return self._render_beat_scroll(audio, eff_pal)

    def _render_beat_scroll(self, audio: AudioState, pal: list[RGB]) -> list[RGB]:
        """Bass/mid/high color waves launching from the base and spiraling up the tree."""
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
        head: RGB = (clamp8(r), clamp8(g), clamp8(b))

        shift = 3
        buf = self._scroll_buf
        for i in range(LED_COUNT - 1, shift - 1, -1):
            pr, pg, pb = buf[i - shift]
            buf[i] = (int(pr * 0.975), int(pg * 0.975), int(pb * 0.975))
        for i in range(shift):
            buf[i] = head
        return list(buf)

    def _render_bass_vu(self, audio: AudioState, points: list[Point3D], pal: list[RGB]) -> list[RGB]:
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

    def _render_spectrum(self, audio: AudioState, points: list[Point3D], pal: list[RGB]) -> list[RGB]:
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

    def _render_fireworks(
        self, audio: AudioState, points: list[Point3D], pal: list[RGB], now: float
    ) -> list[RGB]:
        """Detonates 3D spherical shockwaves inside the tree on detected beats/peaks."""
        trigger = audio.downbeat_flash > 0.65 or audio.peak_flash > 0.55 or audio.bass > 0.75
        if trigger and (now - self._last_beat_burst_t) > 0.28:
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
                    "color": (255, 225, 140) if audio.downbeat_flash > 0.6 else self._rng.choice(pal),
                    "speed": 1.15 if audio.downbeat_flash > 0.6 else 0.9,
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

    def _render_album_pulse(
        self, audio: AudioState, points: list[Point3D], pal: list[RGB], now: float
    ) -> list[RGB]:
        """Classy ambient glow using live album-art colors pulsing gently with loudness."""
        pulse = 0.25 + 0.75 * min(1.0, audio.loudness * 0.8 + audio.bass * 0.4)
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
