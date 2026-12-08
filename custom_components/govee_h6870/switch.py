"""Switch platform for Govee H6870 Local (DDP / Art-Net Bridge enable toggle)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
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
                    H6870DdpSwitch(client, dev_id),
                    H6870MusicSyncSwitch(client, dev_id),
                ]
            )

    for dev_id in list(client.devices):
        _add_for_device(dev_id)

    @callback
    def _on_new_device(dev: dict[str, Any]) -> None:
        _add_for_device(dev["id"])

    entry.async_on_unload(client.add_new_device_listener(_on_new_device))


class H6870DdpSwitch(H6870BaseEntity, SwitchEntity):
    """Allow or block external DDP/Art-Net (LedFx, xLights, WLED) takeover."""

    _attr_name = "DDP / Art-Net Bridge"
    _attr_icon = "mdi:lan-connect"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_ddp_enabled"

    @property
    def is_on(self) -> bool:
        return bool(self._dev.get("ddp_enabled", True))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._client.async_send_command(self._device_id, {"ddp_enabled": True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._client.async_send_command(self._device_id, {"ddp_enabled": False})


class H6870MusicSyncSwitch(H6870BaseEntity, SwitchEntity):
    """Enable or disable Music Assistant (Sendspin) audio-reactive sync on this strand."""

    _attr_name = "Music Assistant Sync"
    _attr_icon = "mdi:music-circle"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_music_sync_enabled"

    @property
    def is_on(self) -> bool:
        return bool(self._dev.get("music_sync_enabled", True))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._client.async_send_command(self._device_id, {"music_sync_enabled": True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._client.async_send_command(self._device_id, {"music_sync_enabled": False})
