"""Atomic JSON persistence for custom 3D stream & audio-visualizer presets."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import threading
from typing import Any, Mapping

from ..rendering.audio import MUSIC_VISUALIZERS
from ..rendering.composer import EffectPreset
from ..rendering.spatial import STREAM_EFFECTS
from .config import atomic_write_json

_LOGGER = logging.getLogger(__name__)

_RESERVED_NAMES: set[str] = {n.lower() for n in (*STREAM_EFFECTS.keys(), *MUSIC_VISUALIZERS, "off", "none")}


class PresetStore:
    """Thread-safe CRUD store for user-designed `EffectPreset` objects."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self._lock = threading.Lock()
        self._presets: dict[str, EffectPreset] = {}
        self._load()

    @property
    def file_path(self) -> Path:
        return self.data_dir / "custom_effects.json"

    def _load(self) -> None:
        if not self.file_path.is_file():
            return
        try:
            raw = json.loads(self.file_path.read_text(encoding="utf-8"))
            items = raw.get("presets", raw) if isinstance(raw, dict) else raw
            if not isinstance(items, list):
                return
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                try:
                    preset = EffectPreset.from_dict(item)
                    self._presets[preset.id] = preset
                except Exception as exc:
                    _LOGGER.warning("Skipping invalid custom preset entry: %s", exc)
        except Exception as exc:
            _LOGGER.warning("Failed loading %s: %s", self.file_path, exc)

    def _save_locked(self) -> None:
        payload = {"version": 1, "presets": [p.to_dict() for p in self._presets.values()]}
        atomic_write_json(self.file_path, payload)

    def list_presets(self) -> list[EffectPreset]:
        with self._lock:
            return list(self._presets.values())

    def list_dicts(self) -> list[dict[str, Any]]:
        return [p.to_dict() for p in self.list_presets()]

    def get(self, preset_id: str) -> EffectPreset | None:
        with self._lock:
            return self._presets.get(preset_id)

    def find_by_name(self, name: str) -> EffectPreset | None:
        key = str(name).strip().lower()
        if not key:
            return None
        with self._lock:
            for p in self._presets.values():
                if p.name.lower() == key or p.id.lower() == key:
                    return p
        return None

    def stream_names(self) -> list[str]:
        with self._lock:
            return [p.name for p in self._presets.values() if p.category in ("stream", "both")]

    def music_names(self) -> list[str]:
        with self._lock:
            return [p.name for p in self._presets.values() if p.category in ("music", "both")]

    def save(self, raw: Mapping[str, Any]) -> EffectPreset:
        preset = EffectPreset.from_dict(raw)
        if preset.name.lower() in _RESERVED_NAMES:
            raise ValueError(f"Preset name {preset.name!r} conflicts with a built-in effect")
        with self._lock:
            # Ensure no duplicate display name on a different preset ID
            for existing_id, existing in self._presets.items():
                if existing_id != preset.id and existing.name.lower() == preset.name.lower():
                    raise ValueError(f"A custom preset named {preset.name!r} already exists")
            self._presets[preset.id] = preset
            self._save_locked()
        return preset

    def delete(self, preset_id: str) -> EffectPreset | None:
        with self._lock:
            removed = self._presets.pop(preset_id, None)
            if removed is not None:
                self._save_locked()
            return removed
