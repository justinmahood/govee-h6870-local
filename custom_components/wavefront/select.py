"""Select platform for Wavefront (Palette, 161 Onboard Scenes, Sync Priority, Visualizers)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import WavefrontClient, supports_onboard_scenes
from .entity import WavefrontControlEntity, WavefrontDisplayEntity, WavefrontEngineEntity, register_display_entities

_SYNC_OPTIONS = ["off", "sendspin", "sendspin_targets", "wled_ddp"]
_LEGACY_SYNC_ALIASES = {
    "off (manual)": "off",
    "sendspin (clock + art)": "sendspin",
    "wled sync / ddp": "wled_ddp",
}
_SYNC_ICONS = {
    "off": "mdi:sync-off",
    "sendspin": "mdi:music-circle",
    "sendspin_targets": "mdi:music-box-multiple",
    "wled_ddp": "mdi:lan-connect",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    client: WavefrontClient = hass.data[DOMAIN][entry.entry_id]

    def selectors(row: dict[str, Any]) -> list[SelectEntity]:
        key = row["id"]
        entities: list[SelectEntity] = [
            WavefrontPaletteSelect(client, key),
            WavefrontSyncSourceSelect(client, key),
            WavefrontMusicVisualizerSelect(client, key),
        ]
        if row["kind"] == "device" and supports_onboard_scenes(row):
            entities.insert(1, WavefrontAllScenesSelect(client, key))
        return entities

    register_display_entities(client, entry, async_add_entities, selectors)


class WavefrontPaletteSelect(WavefrontControlEntity, SelectEntity):
    """Selects a color palette for 3D streams and customizable type=5 onboard scenes."""

    _attr_translation_key = "palette"
    _attr_icon = "mdi:palette"

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_palette"

    @property
    def options(self) -> list[str]:
        return list(self._display.get("palettes") or self._client.palettes or ["Default"])

    @property
    def current_option(self) -> str | None:
        pal = self._display.get("palette", "Default")
        return pal if pal in self.options else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        raw_cols = self._display.get("custom_colors") or []
        hex_cols = [
            f"#{int(c[0]):02X}{int(c[1]):02X}{int(c[2]):02X}"
            for c in raw_cols
            if isinstance(c, (list, tuple)) and len(c) == 3
        ]
        return {
            "custom_colors_active": bool(hex_cols),
            "custom_colors": hex_cols,
        }

    async def async_select_option(self, option: str) -> None:
        await self._client.async_send_display_command(self._display_id, {"palette": option})


class WavefrontAllScenesSelect(WavefrontDisplayEntity, SelectEntity):
    """Browse and trigger any of all 161 offline H6870 built-in scenes."""

    _attr_translation_key = "all_scenes"
    _attr_icon = "mdi:sparkles"

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_all_scenes"

    @property
    def options(self) -> list[str]:
        return ["None", *self._client.all_scenes]

    @property
    def current_option(self) -> str | None:
        if self._display.get("mode") == "scene":
            eff = self._display.get("effect")
            if eff in self._client.all_scenes:
                return str(eff)
        return "None"

    async def async_select_option(self, option: str) -> None:
        if option == "None":
            await self._client.async_send_display_command(self._display_id, {"stop_effect": True})
        else:
            await self._client.async_send_display_command(self._display_id, {"scene": option})


class WavefrontSyncSourceSelect(WavefrontEngineEntity, SelectEntity):
    """Live audio/pixel sync priority (Off, Sendspin 3D Tree, or exclusive WLED/DDP)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "sync_source"
    _attr_options = _SYNC_OPTIONS

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_sync_source"

    @property
    def icon(self) -> str:
        return _SYNC_ICONS.get(self.current_option or "off", "mdi:swap-horizontal-circle")

    @property
    def current_option(self) -> str | None:
        src = str(self._display.get("sync_source") or "sendspin")
        return src if src in _SYNC_OPTIONS else "off"

    async def async_select_option(self, option: str) -> None:
        normalized = option.strip().lower()
        src = normalized if normalized in _SYNC_OPTIONS else _LEGACY_SYNC_ALIASES.get(normalized, "off")
        await self._client.async_send_display_command(self._display_id, {"sync_source": src})


class WavefrontMusicVisualizerSelect(WavefrontDisplayEntity, SelectEntity):
    """Selects which audio-reactive visualizer renders during Sendspin or WLED AudioSync playback."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "music_visualizer"
    _attr_icon = "mdi:music-note"

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_music_visualizer"

    @property
    def options(self) -> list[str]:
        return list(
            self._display.get("music_visualizers")
            or self._client.music_visualizers
            or self._client.sendspin.get("visualizers")
            or [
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
        )

    @property
    def current_option(self) -> str | None:
        vis = self._display.get("music_visualizer", "Beat Scroll")
        return vis if vis in self.options else None

    async def async_select_option(self, option: str) -> None:
        await self._client.async_send_display_command(self._display_id, {"music_visualizer": option})
