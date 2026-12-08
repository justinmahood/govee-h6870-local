"""Select platform for Govee H6870 Local (Palette presets & full 161-scene catalog)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import GoveeH6870Client
from .entity import H6870BaseEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    client: GoveeH6870Client = hass.data[DOMAIN][entry.entry_id]
    known: set[str] = set()

    def _add_for_device(dev_id: str) -> None:
        if dev_id not in known:
            known.add(dev_id)
            async_add_entities(
                [
                    H6870PaletteSelect(client, dev_id),
                    H6870AllScenesSelect(client, dev_id),
                    H6870SyncSourceSelect(client, dev_id),
                    H6870MusicVisualizerSelect(client, dev_id),
                ]
            )

    for dev_id in list(client.devices):
        _add_for_device(dev_id)

    @callback
    def _on_new_device(dev: dict[str, Any]) -> None:
        _add_for_device(dev["id"])

    entry.async_on_unload(client.add_new_device_listener(_on_new_device))


class H6870PaletteSelect(H6870BaseEntity, SelectEntity):
    """Selects a color palette for 3D streams and customizable type=5 onboard scenes."""

    _attr_name = "Palette"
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

    async def async_select_option(self, option: str) -> None:
        await self._client.async_send_command(self._device_id, {"palette": option})


class H6870AllScenesSelect(H6870BaseEntity, SelectEntity):
    """Browse and trigger any of all 161 offline H6870 built-in scenes."""

    _attr_name = "Built-in Scene (All 161)"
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


_SYNC_LABELS = {
    "off": "Off (Manual)",
    "sendspin": "Sendspin (3D Tree)",
    "wled_ddp": "WLED / DDP (External)",
}
_SYNC_BY_LABEL = {v: k for k, v in _SYNC_LABELS.items()}


class H6870SyncSourceSelect(H6870BaseEntity, SelectEntity):
    """Live audio/pixel sync priority (Off, Sendspin 3D Tree, or exclusive WLED/DDP)."""

    _attr_name = "Live Sync Priority"
    _attr_icon = "mdi:swap-horizontal-circle"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_sync_source"

    @property
    def options(self) -> list[str]:
        return list(_SYNC_LABELS.values())

    @property
    def current_option(self) -> str | None:
        src = str(self._dev.get("sync_source") or "sendspin")
        return _SYNC_LABELS.get(src, "Off (Manual)")

    async def async_select_option(self, option: str) -> None:
        src = _SYNC_BY_LABEL.get(option, "off")
        await self._client.async_send_command(self._device_id, {"sync_source": src})


class H6870MusicVisualizerSelect(H6870BaseEntity, SelectEntity):
    """Selects which audio-reactive visualizer renders during Music Assistant playback."""

    _attr_name = "Music Visualizer"
    _attr_icon = "mdi:music-note"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_music_visualizer"

    @property
    def options(self) -> list[str]:
        return list(
            self._dev.get("music_visualizers")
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
