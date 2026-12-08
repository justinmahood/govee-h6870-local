"""Shared base entity for Govee H6870 Local integration."""

from __future__ import annotations

from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .coordinator import GoveeH6870Client


class H6870BaseEntity(Entity):
    """Base entity wired to WebSocket local-push updates from the Add-on engine."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        self._client = client
        self._device_id = device_id
        self._unsub: Any = None

    @property
    def _dev(self) -> dict[str, Any]:
        return self._client.devices.get(self._device_id, {})

    @property
    def available(self) -> bool:
        return self._client.connected and self._device_id in self._client.devices

    @property
    def device_info(self) -> DeviceInfo:
        d = self._dev
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            name=d.get("name", f"Govee H6870 ({self._device_id})"),
            manufacturer="Govee",
            model=f"{d.get('sku', 'H6870')} (Local Engine)",
            sw_version=self._client.version or None,
            configuration_url=self._client.base_url,
        )

    async def async_added_to_hass(self) -> None:
        @callback
        def _handle_update() -> None:
            self.async_write_ha_state()

        self._unsub = self._client.add_listener(_handle_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
