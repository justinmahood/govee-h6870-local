"""Button platform for Govee H6870 Local (Stop Effect, LAN Discovery, Reconnect Sendspin)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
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
                    H6870StopEffectButton(client, dev_id),
                    H6870DiscoverButton(client, dev_id),
                    H6870ReconnectSendspinButton(client, dev_id),
                ]
            )

    for dev_id in list(client.devices):
        _add_for_device(dev_id)

    @callback
    def _on_new_device(dev: dict[str, Any]) -> None:
        _add_for_device(dev["id"])

    entry.async_on_unload(client.add_new_device_listener(_on_new_device))


class H6870StopEffectButton(H6870BaseEntity, ButtonEntity):
    """Stop any active onboard scene or 3D stream and return to solid color."""

    _attr_translation_key = "stop_effect"
    _attr_icon = "mdi:stop-circle-outline"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_stop_effect"

    async def async_press(self) -> None:
        await self._client.async_send_command(self._device_id, {"stop_effect": True})


class H6870DiscoverButton(H6870BaseEntity, ButtonEntity):
    """Trigger a LAN UDP discovery scan on the Govee H6870 Local Engine."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "discover_lan"
    _attr_icon = "mdi:radar"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_discover"

    @property
    def available(self) -> bool:
        return self.engine_available

    async def async_press(self) -> None:
        await self._client.async_discover()


class H6870ReconnectSendspinButton(H6870BaseEntity, ButtonEntity):
    """Force a fresh Sendspin handshake with Music Assistant."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "reconnect_sendspin"
    _attr_icon = "mdi:connection"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_reconnect_sendspin"

    @property
    def available(self) -> bool:
        return self.engine_available and self._client.sendspin.get("enabled", True) is not False

    async def async_press(self) -> None:
        await self._client.async_reconnect_sendspin()
