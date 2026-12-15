"""Select platform for Govee H6870 Local (Palette, 161 Onboard Scenes, Sync Priority, Visualizers)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import GoveeH6870Client, supports_onboard_scenes
from .entity import H6870BaseEntity, H6870EngineEntity, H6870GroupBaseEntity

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
    client: GoveeH6870Client = hass.data[DOMAIN][entry.entry_id]
    known: set[str] = set()
    known_groups: set[str] = set()

    def _add_for_device(dev_id: str) -> None:
        if dev_id not in known:
            known.add(dev_id)
            entities = [
                H6870PaletteSelect(client, dev_id),
                H6870SyncSourceSelect(client, dev_id),
                H6870MusicVisualizerSelect(client, dev_id),
            ]
            if supports_onboard_scenes(client.devices[dev_id]):
                entities.insert(1, H6870AllScenesSelect(client, dev_id))
            async_add_entities(entities)

    def _add_for_group(grp_id: str) -> None:
        if grp_id not in known_groups:
            known_groups.add(grp_id)
            async_add_entities(
                [
                    H6870GroupPaletteSelect(client, grp_id),
                    H6870GroupSyncSourceSelect(client, grp_id),
                    H6870GroupMusicVisualizerSelect(client, grp_id),
                ]
            )

    for dev_id in list(client.devices):
        _add_for_device(dev_id)
    for grp_id in list(client.groups):
        _add_for_group(grp_id)

    @callback
    def _on_new_device(dev: dict[str, Any]) -> None:
        _add_for_device(dev["id"])

    @callback
    def _on_new_group(grp: dict[str, Any]) -> None:
        _add_for_group(grp["id"])

    entry.async_on_unload(client.add_new_device_listener(_on_new_device))
    entry.async_on_unload(client.add_new_group_listener(_on_new_group))


class H6870PaletteSelect(H6870BaseEntity, SelectEntity):
    """Selects a color palette for 3D streams and customizable type=5 onboard scenes."""

    _attr_translation_key = "palette"
    _attr_icon = "mdi:palette"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_palette"

    @property
    def options(self) -> list[str]:
        return list(self._dev.get("palettes") or self._client.palettes or ["Default"])

    @property
    def current_option(self) -> str | None:
        pal = self._dev.get("palette", "Default")
        return pal if pal in self.options else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        raw_cols = self._dev.get("custom_colors") or []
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
        await self._client.async_send_command(self._device_id, {"palette": option})


class H6870AllScenesSelect(H6870BaseEntity, SelectEntity):
    """Browse and trigger any of all 161 offline H6870 built-in scenes."""

    _attr_translation_key = "all_scenes"
    _attr_icon = "mdi:sparkles"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_all_scenes"

    @property
    def options(self) -> list[str]:
        return ["None", *self._client.all_scenes]

    @property
    def current_option(self) -> str | None:
        if self._dev.get("mode") == "scene":
            eff = self._dev.get("effect")
            if eff in self._client.all_scenes:
                return str(eff)
        return "None"

    async def async_select_option(self, option: str) -> None:
        if option == "None":
            await self._client.async_send_command(self._device_id, {"stop_effect": True})
        else:
            await self._client.async_send_command(self._device_id, {"scene": option})


class H6870SyncSourceSelect(H6870EngineEntity, SelectEntity):
    """Live audio/pixel sync priority (Off, Sendspin 3D Tree, or exclusive WLED/DDP)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "sync_source"
    _attr_options = _SYNC_OPTIONS

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_sync_source"

    @property
    def icon(self) -> str:
        return _SYNC_ICONS.get(self.current_option or "off", "mdi:swap-horizontal-circle")

    @property
    def current_option(self) -> str | None:
        src = str(self._dev.get("sync_source") or "sendspin")
        return src if src in _SYNC_OPTIONS else "off"

    async def async_select_option(self, option: str) -> None:
        normalized = option.strip().lower()
        src = normalized if normalized in _SYNC_OPTIONS else _LEGACY_SYNC_ALIASES.get(normalized, "off")
        await self._client.async_send_command(self._device_id, {"sync_source": src})


class H6870MusicVisualizerSelect(H6870BaseEntity, SelectEntity):
    """Selects which audio-reactive visualizer renders during Sendspin or WLED AudioSync playback."""

    _attr_translation_key = "music_visualizer"
    _attr_icon = "mdi:music-note"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_music_visualizer"

    @property
    def options(self) -> list[str]:
        return list(
            self._dev.get("music_visualizers")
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
        vis = self._dev.get("music_visualizer", "Beat Scroll")
        return vis if vis in self.options else None

    async def async_select_option(self, option: str) -> None:
        await self._client.async_send_command(self._device_id, {"music_visualizer": option})


class H6870GroupPaletteSelect(H6870GroupBaseEntity, SelectEntity):
    """Selects a color palette for a unified multi-strand canvas group."""

    _attr_translation_key = "palette"
    _attr_icon = "mdi:palette"

    def __init__(self, client: GoveeH6870Client, group_id: str) -> None:
        super().__init__(client, group_id)
        self._attr_unique_id = f"group_{group_id}_palette"

    @property
    def options(self) -> list[str]:
        return list(self._grp.get("palettes") or self._client.palettes or ["Default"])

    @property
    def current_option(self) -> str | None:
        pal = self._grp.get("palette", "Default")
        return pal if pal in self.options else None

    async def async_select_option(self, option: str) -> None:
        await self._client.async_send_group_command(self._group_id, {"palette": option})


class H6870GroupSyncSourceSelect(H6870GroupBaseEntity, SelectEntity):
    """Live audio sync priority for a unified multi-strand canvas group."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "sync_source"
    _attr_options = _SYNC_OPTIONS

    def __init__(self, client: GoveeH6870Client, group_id: str) -> None:
        super().__init__(client, group_id)
        self._attr_unique_id = f"group_{group_id}_sync_source"

    @property
    def available(self) -> bool:
        return self.engine_available

    @property
    def icon(self) -> str:
        return _SYNC_ICONS.get(self.current_option or "off", "mdi:swap-horizontal-circle")

    @property
    def current_option(self) -> str | None:
        src = str(self._grp.get("sync_source") or "sendspin")
        return src if src in _SYNC_OPTIONS else "off"

    async def async_select_option(self, option: str) -> None:
        normalized = option.strip().lower()
        src = normalized if normalized in _SYNC_OPTIONS else _LEGACY_SYNC_ALIASES.get(normalized, "off")
        await self._client.async_send_group_command(self._group_id, {"sync_source": src})


class H6870GroupMusicVisualizerSelect(H6870GroupBaseEntity, SelectEntity):
    """Selects the audio-reactive visualizer for a unified multi-strand canvas group."""

    _attr_translation_key = "music_visualizer"
    _attr_icon = "mdi:music-note"

    def __init__(self, client: GoveeH6870Client, group_id: str) -> None:
        super().__init__(client, group_id)
        self._attr_unique_id = f"group_{group_id}_music_visualizer"

    @property
    def options(self) -> list[str]:
        return list(
            self._grp.get("music_visualizers")
            or self._client.music_visualizers
            or ["Beat Scroll"]
        )

    @property
    def current_option(self) -> str | None:
        vis = self._grp.get("music_visualizer", "Beat Scroll")
        return vis if vis in self.options else None

    async def async_select_option(self, option: str) -> None:
        await self._client.async_send_group_command(self._group_id, {"music_visualizer": option})
