"""Persistence and runtime changes for custom stream and audio presets."""

from __future__ import annotations

from copy import deepcopy
import json
import logging
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Any, Mapping, TypedDict

from ..rendering.audio import MUSIC_VISUALIZERS
from ..rendering.composer import EffectPreset
from ..rendering.spatial import STREAM_EFFECTS
from .config import atomic_write_json

if TYPE_CHECKING:
    from .device_manager import DeviceManager

_LOGGER = logging.getLogger(__name__)

_RESERVED_NAMES: set[str] = {n.lower() for n in (*STREAM_EFFECTS.keys(), *MUSIC_VISUALIZERS, "off", "none")}


class PresetCatalog(TypedDict):
    """Custom definitions and all selectable names from the same revision."""

    presets: list[dict[str, Any]]
    stream_effects: list[str]
    music_visualizers: list[str]


class PresetChange(TypedDict):
    """Saved or deleted definition and the resulting custom preset list."""

    preset: dict[str, Any]
    presets: list[dict[str, Any]]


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

    def _commit_locked(self, updated: dict[str, EffectPreset]) -> None:
        payload = {"version": 1, "presets": [p.to_dict() for p in updated.values()]}
        atomic_write_json(self.file_path, payload)
        self._presets = updated

    def catalog(self) -> PresetCatalog:
        presets = self.list_presets()
        return {
            "presets": [p.to_dict() for p in presets],
            "stream_effects": [*STREAM_EFFECTS, *(p.name for p in presets if p.category in ("stream", "both"))],
            "music_visualizers": [*MUSIC_VISUALIZERS, *(p.name for p in presets if p.category in ("music", "both"))],
        }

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
            # A name can be reused after a rename while the old ID survives.
            for p in self._presets.values():
                if p.name.lower() == key:
                    return p
            return self._presets.get(key)

    def stream_names(self) -> list[str]:
        with self._lock:
            return [p.name for p in self._presets.values() if p.category in ("stream", "both")]

    def music_names(self) -> list[str]:
        with self._lock:
            return [p.name for p in self._presets.values() if p.category in ("music", "both")]

    def save(self, raw: Mapping[str, Any]) -> EffectPreset:
        return self._replace(raw)[0]

    def _replace(self, raw: Mapping[str, Any]) -> tuple[EffectPreset, EffectPreset | None]:
        if not isinstance(raw.get("name"), str) or not isinstance(raw.get("id", ""), str):
            raise ValueError("Expected a preset name and optional string ID")
        explicit_id = raw.get("id", "")
        if explicit_id and not any(c.isascii() and c.isalnum() for c in explicit_id):
            raise ValueError("Preset ID must contain an ASCII letter or digit")
        try:
            json.dumps(dict(raw), allow_nan=False)
            preset = EffectPreset.from_dict(raw)
            # String inputs can also convert to non-finite floats in the composer.
            json.dumps(preset.to_dict(), allow_nan=False)
        except (TypeError, OverflowError, RecursionError) as exc:
            raise ValueError("Invalid preset fields") from exc
        if preset.name.lower() in _RESERVED_NAMES:
            raise ValueError(f"Preset name {preset.name!r} conflicts with a built-in effect")
        with self._lock:
            for existing_id, existing in self._presets.items():
                if explicit_id and existing_id == preset.id:
                    continue
                if existing.name.casefold() == preset.name.casefold():
                    raise ValueError(f"A custom preset named {preset.name!r} already exists")
            if not explicit_id:
                stem = preset.id
                index = 2
                while preset.id in self._presets:
                    suffix = f"_{index}"
                    preset.id = stem[:48 - len(suffix)].rstrip("_") + suffix
                    index += 1
            previous = self._presets.get(preset.id)
            self._commit_locked({**self._presets, preset.id: preset})
        return preset, previous

    def delete(self, preset_id: str) -> EffectPreset | None:
        with self._lock:
            removed = self._presets.get(preset_id)
            if removed is not None:
                updated = self._presets.copy()
                del updated[preset_id]
                self._commit_locked(updated)
            return removed


class PresetService:
    """Serialize persistence, live target cleanup and notifications for runtime edits."""

    def __init__(self, manager: DeviceManager) -> None:
        self._manager = manager
        self._store = manager.preset_store
        # Commands consult the store while holding a target lock. Release the
        # store lock before waiting for any targets or publishing their state.
        self._writes = threading.Lock()

    def save(self, values: Mapping[str, Any]) -> PresetChange:
        with self._writes:
            saved, previous = self._store._replace(values)
            if previous and (previous.name != saved.name or previous.category != saved.category):
                self._manager.reset_preset_references(previous.name, replacement=saved)
            return self._publish(saved)

    def delete(self, preset_id: str) -> PresetChange:
        with self._writes:
            removed = self._store.delete(preset_id)
            if removed is None:
                raise KeyError(preset_id)
            self._manager.on_preset_deleted(removed.name)
            return self._publish(removed)

    def _publish(self, changed: EffectPreset) -> PresetChange:
        catalog = self._store.catalog()
        manager = self._manager
        manager.broadcast("presets_update", deepcopy(dict(catalog)))
        with manager._state_lock:
            manager.broadcast_all_devices()
            if manager.displays:
                manager.broadcast("groups_update", {"groups": manager.assembly_states()})
        return {"preset": changed.to_dict(), "presets": catalog["presets"]}
