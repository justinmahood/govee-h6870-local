"""Number platform for Govee H6870 Local (Effect Speed, Stream FPS, and Audio Reactivity Tuning)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import GoveeH6870Client
from .entity import H6870BaseEntity, H6870GroupBaseEntity, H6870HubEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    client: GoveeH6870Client = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([H6870MusicLatencyNumber(client, entry.entry_id)])

    known: set[str] = set()
    known_groups: set[str] = set()

    def _add_for_device(dev_id: str) -> None:
        if dev_id not in known:
            known.add(dev_id)
            async_add_entities(
                [
                    H6870SpeedNumber(client, dev_id),
                    H6870FpsNumber(client, dev_id),
                    H6870MusicSensitivityNumber(client, dev_id),
                    H6870MusicSmoothingNumber(client, dev_id),
                ]
            )

    def _add_for_group(grp_id: str) -> None:
        if grp_id not in known_groups:
            known_groups.add(grp_id)
            async_add_entities([H6870GroupSpeedNumber(client, grp_id)])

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


class H6870SpeedNumber(H6870BaseEntity, NumberEntity):
    """Controls animation speed (0-100) for both 3D streams and type=5 onboard scenes."""

    _attr_translation_key = "effect_speed"
    _attr_icon = "mdi:speedometer"
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_speed"

    @property
    def native_value(self) -> float:
        return float(self._dev.get("speed", 50))

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_send_command(self._device_id, {"speed": int(value)})


class H6870FpsNumber(H6870BaseEntity, NumberEntity):
    """Controls real-time razer streaming frame rate (10-50 FPS)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "stream_fps"
    _attr_icon = "mdi:sine-wave"
    _attr_native_min_value = 10
    _attr_native_max_value = 50
    _attr_native_step = 1
    _attr_native_unit_of_measurement = "FPS"
    _attr_mode = NumberMode.SLIDER

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_stream_fps"

    @property
    def native_value(self) -> float:
        return float(self._dev.get("stream_fps", 30))

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_send_command(self._device_id, {"stream_fps": int(value)})


class H6870MusicSensitivityNumber(H6870BaseEntity, NumberEntity):
    """Audio reactivity gain (10-300%) for Sendspin & WLED AudioSync visualizers."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "sensitivity"
    _attr_icon = "mdi:equalizer"
    _attr_native_min_value = 10
    _attr_native_max_value = 300
    _attr_native_step = 5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_music_sensitivity"

    @property
    def native_value(self) -> float:
        return float(self._dev.get("music_sensitivity", 100))

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_send_command(self._device_id, {"music_sensitivity": int(value)})


class H6870MusicSmoothingNumber(H6870BaseEntity, NumberEntity):
    """Temporal envelope smoothing (0-95%) for Sendspin & WLED AudioSync visualizers."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "smoothing"
    _attr_icon = "mdi:chart-bell-curve"
    _attr_native_min_value = 0
    _attr_native_max_value = 95
    _attr_native_step = 5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_music_smoothing"

    @property
    def native_value(self) -> float:
        return float(self._dev.get("music_smoothing", 35))

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_send_command(self._device_id, {"music_smoothing": int(value)})


class H6870MusicLatencyNumber(H6870HubEntity, NumberEntity):
    """Clock offset (ms) to align Sendspin visual flashes with room speakers."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "sendspin_sync_offset"
    _attr_icon = "mdi:timer-sync"
    _attr_native_min_value = -500
    _attr_native_max_value = 2000
    _attr_native_step = 25
    _attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS
    _attr_mode = NumberMode.SLIDER

    def __init__(self, client: GoveeH6870Client, entry_id: str | None = None) -> None:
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


class H6870GroupSpeedNumber(H6870GroupBaseEntity, NumberEntity):
    """Controls animation speed (0-100) for a unified multi-strand group."""

    _attr_translation_key = "effect_speed"
    _attr_icon = "mdi:speedometer"
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, client: GoveeH6870Client, group_id: str) -> None:
        super().__init__(client, group_id)
        self._attr_unique_id = f"group_{group_id}_speed"

    @property
    def native_value(self) -> float:
        return float(self._grp.get("speed", 50))

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_send_group_command(self._group_id, {"speed": int(value)})
