"""Shared base entity for Govee H6870 Local integration."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .coordinator import GoveeH6870Client

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _public_configuration_url(base_url: str) -> str | None:
    """Return configuration_url only if it is reachable from other LAN devices (non-loopback)."""
    try:
        host = (urlparse(base_url).hostname or "").strip().lower()
    except ValueError:
        return None
    if not host or host in _LOOPBACK_HOSTS:
        return None
    return base_url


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
    def engine_available(self) -> bool:
        return self._client.connected and self._device_id in self._client.devices

    @property
    def available(self) -> bool:
        return self.engine_available and self._dev.get("reachable", True)

    @property
    def device_info(self) -> DeviceInfo:
        d = self._dev
        hub_id = self._client.hub_identifier
        driver = d.get("driver", "h6870")
        metadata = (self._client.drivers or {}).get(driver, {})
        label = "Govee H6870" if driver == "h6870" else metadata.get("label", driver)
        model = d.get("sku") or ("H6870" if driver == "h6870" else label)
        kwargs: dict[str, Any] = {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": d.get("name", f"{label} ({self._device_id})"),
            "manufacturer": {"virtual": "Govee H6870 Local", "h6870": "Govee"}.get(driver),
            "model": str(label if model == driver else model),
            "sw_version": self._client.version or None,
            "configuration_url": _public_configuration_url(self._client.base_url),
        }
        if hub_id is not None:
            kwargs["via_device"] = hub_id
        return DeviceInfo(**kwargs)

    async def async_added_to_hass(self) -> None:
        @callback
        def _handle_update() -> None:
            self.async_write_ha_state()

        self._unsub = self._client.add_listener(_handle_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None


class H6870EngineEntity(H6870BaseEntity):
    """Engine-side configuration or diagnostics for a registered strand."""

    @property
    def available(self) -> bool:
        return self.engine_available


class H6870HubEntity(Entity):
    """Engine-wide entity (LAN discovery, Sendspin clock/reconnect) on the Local Engine hub device."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, client: GoveeH6870Client) -> None:
        self._client = client
        self._unsub: Any = None

    @property
    def available(self) -> bool:
        return self._client.connected

    @property
    def device_info(self) -> DeviceInfo:
        ident = self._client.hub_identifier or (DOMAIN, "engine")
        return DeviceInfo(
            identifiers={ident},
            name="Govee H6870 Local Engine",
            manufacturer="Govee H6870 Local",
            model="Local Engine",
            sw_version=self._client.version or None,
            configuration_url=_public_configuration_url(self._client.base_url),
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


class H6870GroupBaseEntity(Entity):
    """Base entity for a Unified Multi-Strand 3D Canvas Group."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, client: GoveeH6870Client, group_id: str) -> None:
        self._client = client
        self._group_id = group_id
        self._unsub: Any = None

    @property
    def _grp(self) -> dict[str, Any]:
        return self._client.groups.get(self._group_id, {})

    @property
    def engine_available(self) -> bool:
        return self._client.connected and self._group_id in self._client.groups

    @property
    def available(self) -> bool:
        return self.engine_available and self._grp.get("reachable", True)

    @property
    def device_info(self) -> DeviceInfo:
        g = self._grp
        led_count = (g.get("capabilities") or {}).get("pixel_count", g.get("led_count"))
        hub_id = self._client.hub_identifier
        kwargs: dict[str, Any] = {
            "identifiers": {(DOMAIN, f"group_{self._group_id}")},
            "name": g.get("name", f"Govee H6870 Group ({self._group_id})"),
            "manufacturer": "Govee H6870 Local",
            "model": f"Unified {led_count}-LED Canvas" if led_count else "Unified Canvas",
            "sw_version": self._client.version or None,
            "configuration_url": _public_configuration_url(self._client.base_url),
        }
        if hub_id is not None:
            kwargs["via_device"] = hub_id
        return DeviceInfo(**kwargs)

    async def async_added_to_hass(self) -> None:
        @callback
        def _handle_update() -> None:
            self.async_write_ha_state()

        self._unsub = self._client.add_listener(_handle_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
