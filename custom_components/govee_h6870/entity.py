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
from .coordinator import GoveeH6870Client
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
    client: GoveeH6870Client,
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


class H6870BaseEntity(Entity):
    """One live display with stable HA registry identifiers."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, client: GoveeH6870Client, display_id: str) -> None:
        self._client = client
        self._display_id = display_id
        row = client.displays[display_id]
        self._registry_id = registry_id(row)
        self._local_id = row["local_id"]
        self._assembled = row["kind"] == "assembly"
        self._unsub: Any = None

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
        if self._client.hub_identifier is not None:
            kwargs["via_device"] = self._client.hub_identifier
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
    """Engine-side configuration or diagnostics for a live display."""

    @property
    def available(self) -> bool:
        return self.engine_available


class H6870HubEntity(Entity):
    """Engine-wide entity (LAN discovery, Sendspin clock/reconnect) on the Wavefront Engine hub."""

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
            name="Wavefront Engine",
            manufacturer="Wavefront",
            model="Engine",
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
