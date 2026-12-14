"""Normalized audio inputs shared by visualizers, preset layers and audio sources."""

from dataclasses import dataclass, field

from .colors import RGB

SPECTRUM_BINS = 16


@dataclass
class AudioState:
    """Clock-aligned real-time audio feature snapshot (pre-sensitivity, 0..1 normalized)."""

    loudness: float = 0.0
    bass: float = 0.0
    mids: float = 0.0
    highs: float = 0.0
    spectrum: list[float] = field(default_factory=lambda: [0.0] * SPECTRUM_BINS)
    peak_flash: float = 0.0
    downbeat_flash: float = 0.0
    album_colors: list[RGB] = field(default_factory=list)
    title: str = ""
    artist: str = ""
    playing: bool = False
