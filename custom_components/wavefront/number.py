"""Number platform for Wavefront (Effect Speed, Stream FPS, and Audio Reactivity Tuning)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import WavefrontClient
from .entity import WavefrontControlEntity, WavefrontDisplayEntity, WavefrontHubEntity, register_display_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    client: WavefrontClient = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([WavefrontMusicLatencyNumber(client, entry.entry_id)])

    def numbers(row: dict[str, Any]) -> list[NumberEntity]:
        key = row["id"]
        entities: list[NumberEntity] = [WavefrontSpeedNumber(client, key)]
        if row["kind"] == "device":
            entities.extend([
                WavefrontFpsNumber(client, key),
                WavefrontMusicSensitivityNumber(client, key),
                WavefrontMusicSmoothingNumber(client, key),
            ])
        return entities

    register_display_entities(client, entry, async_add_entities, numbers)


class WavefrontSpeedNumber(WavefrontControlEntity, NumberEntity):
    """Controls animation speed (0-100) for both 3D streams and type=5 onboard scenes."""

    _attr_translation_key = "effect_speed"
    _attr_icon = "mdi:speedometer"
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_speed"

    @property
    def native_value(self) -> float:
        return float(self._display.get("speed", 50))

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_send_display_command(self._display_id, {"speed": int(value)})


class WavefrontFpsNumber(WavefrontDisplayEntity, NumberEntity):
    """Controls real-time razer streaming frame rate (10-50 FPS)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "stream_fps"
    _attr_icon = "mdi:sine-wave"
    _attr_native_min_value = 10
    _attr_native_max_value = 50
    _attr_native_step = 1
    _attr_native_unit_of_measurement = "FPS"
    _attr_mode = NumberMode.SLIDER

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_stream_fps"

    @property
    def native_value(self) -> float:
        return float(self._display.get("stream_fps", 30))

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_send_display_command(self._display_id, {"stream_fps": int(value)})


class WavefrontMusicSensitivityNumber(WavefrontDisplayEntity, NumberEntity):
    """Audio reactivity gain (10-300%) for Sendspin & WLED AudioSync visualizers."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "sensitivity"
    _attr_icon = "mdi:equalizer"
    _attr_native_min_value = 10
    _attr_native_max_value = 300
    _attr_native_step = 5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_music_sensitivity"

    @property
    def native_value(self) -> float:
        return float(self._display.get("music_sensitivity", 100))

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_send_display_command(self._display_id, {"music_sensitivity": int(value)})


class WavefrontMusicSmoothingNumber(WavefrontDisplayEntity, NumberEntity):
    """Temporal envelope smoothing (0-95%) for Sendspin & WLED AudioSync visualizers."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "smoothing"
    _attr_icon = "mdi:chart-bell-curve"
    _attr_native_min_value = 0
    _attr_native_max_value = 95
    _attr_native_step = 5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_music_smoothing"

    @property
    def native_value(self) -> float:
        return float(self._display.get("music_smoothing", 35))

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_send_display_command(self._display_id, {"music_smoothing": int(value)})


class WavefrontMusicLatencyNumber(WavefrontHubEntity, NumberEntity):
    """Clock offset (ms) to align Sendspin visual flashes with room speakers."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "sendspin_sync_offset"
    _attr_icon = "mdi:timer-sync"
    _attr_native_min_value = -500
    _attr_native_max_value = 2000
    _attr_native_step = 25
    _attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS
    _attr_mode = NumberMode.SLIDER

    def __init__(self, client: WavefrontClient, entry_id: str | None = None) -> None:
        super().__init__(client)
        prefix = entry_id or client.entry_id or "engine"
        self._attr_unique_id = f"{prefix}_music_latency_ms"

    @property
    def available(self) -> bool:
        return self._client.connected and self._client.sendspin.get("enabled", True) is not False

    @property
    def native_value(self) -> float:
        return float(self._client.sendspin.get("latency_ms", 0))

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_set_sendspin_latency(int(value))
