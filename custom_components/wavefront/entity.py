"""Shared base entity for the Wavefront integration."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlparse

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import WavefrontClient
from .displays import registry_id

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


def register_display_entities(
    client: WavefrontClient,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[dict[str, Any]], Iterable[Entity]],
) -> None:
    """Register once per platform. Existing entities follow removals and reconnects."""
    known: set[str] = set()

    @callback
    def add(display: dict[str, Any]) -> None:
        if display["id"] in known:
            return
        entities = list(factory(display))
        if entities:
            async_add_entities(entities)
        known.add(display["id"])

    for row in list(client.displays.values()):
        add(row)
    entry.async_on_unload(client.add_new_display_listener(add))


def hub_device_fields(client: WavefrontClient) -> dict[str, Any]:
    """Use the same hub at entry setup and on every hub entity."""
    return {
        "identifiers": {client.hub_identifier or (DOMAIN, "engine")},
        "name": "Wavefront Engine",
        "manufacturer": "Wavefront",
        "model": "Engine",
        "sw_version": client.version or None,
        "configuration_url": _public_configuration_url(client.base_url),
    }


class _WavefrontEntity(Entity):
    """Subscribe to the engine for the lifetime of this entity."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, client: WavefrontClient) -> None:
        self._client = client

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._client.add_listener(self.async_write_ha_state))

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Allow in-place renames. Our subscription follows the entity instance."""
        super().async_entity_id_changed(old_entity_id)


class WavefrontDisplayEntity(_WavefrontEntity):
    """One live display with stable HA registry identifiers."""

    # Advanced settings, duplicate controls and diagnostics are opt-in.
    _attr_entity_registry_enabled_default = False

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client)
        self._display_id = display_id
        row = client.displays[display_id]
        self._registry_id = registry_id(row)
        self._local_id = row["local_id"]
        self._assembled = row["kind"] == "assembly"

    @property
    def _display(self) -> dict[str, Any]:
        return self._client.displays.get(self._display_id, {})

    @property
    def engine_available(self) -> bool:
        return self._client.connected and self._display_id in self._client.displays

    @property
    def available(self) -> bool:
        return self.engine_available and self._display.get("reachable", True)

    @property
    def device_info(self) -> DeviceInfo:
        row = self._display
        if self._assembled:
            count = (row.get("capabilities") or {}).get("pixel_count", row.get("led_count"))
            label = "Display"
            manufacturer = "Wavefront"
            model = f"Unified {count}-LED Canvas" if count else "Unified Canvas"
        else:
            driver = row.get("driver", "h6870")
            metadata = (self._client.drivers or {}).get(driver, {})
            label = "Govee H6870" if driver == "h6870" else metadata.get("label", driver)
            manufacturer = {"virtual": "Wavefront", "h6870": "Govee"}.get(driver)
            model = row.get("sku") or ("H6870" if driver == "h6870" else label)
            if model == driver:
                model = label
        kwargs: dict[str, Any] = {
            "identifiers": {(DOMAIN, self._registry_id)},
            "name": row.get("name") or f"{label} ({self._local_id})",
            "manufacturer": manufacturer,
            "model": str(model),
            "sw_version": self._client.version or None,
            "configuration_url": _public_configuration_url(self._client.base_url),
        }
        if hasattr(DeviceInfo, "via_device_id"):
            if self._client.hub_device_id is not None:
                kwargs["via_device_id"] = self._client.hub_device_id
        elif self._client.hub_identifier is not None:
            # Earlier Core releases accept only the identifier tuple.
            kwargs["via_device"] = self._client.hub_identifier
        return DeviceInfo(**kwargs)


class WavefrontControlEntity(WavefrontDisplayEntity):
    """The three everyday controls follow the engine's primary display list."""

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_entity_registry_enabled_default = client.primary_ids is None or display_id in client.primary_ids


class WavefrontEngineEntity(WavefrontDisplayEntity):
    """Engine-side configuration or diagnostics for a live display."""

    @property
    def available(self) -> bool:
        return self.engine_available


class WavefrontHubEntity(_WavefrontEntity):
    """Engine-wide entity (LAN discovery, Sendspin clock/reconnect) on the Wavefront Engine hub."""

    @property
    def available(self) -> bool:
        return self._client.connected

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(**hub_device_fields(self._client))
