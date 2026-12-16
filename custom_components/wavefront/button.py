"""Button platform for Wavefront (Stop Effect, LAN Discovery, Reconnect Sendspin)."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import WavefrontClient
from .entity import WavefrontDisplayEntity, WavefrontHubEntity, register_display_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    client: WavefrontClient = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            WavefrontDiscoverButton(client, entry.entry_id),
            WavefrontReconnectSendspinButton(client, entry.entry_id),
        ]
    )
    register_display_entities(
        client, entry, async_add_entities, lambda row: [WavefrontStopEffectButton(client, row["id"])]
    )


class WavefrontStopEffectButton(WavefrontDisplayEntity, ButtonEntity):
    """Stop any active onboard scene or 3D stream and return to solid color."""

    _attr_translation_key = "stop_effect"
    _attr_icon = "mdi:stop-circle-outline"

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_stop_effect"

    async def async_press(self) -> None:
        await self._client.async_send_display_command(self._display_id, {"stop_effect": True})


class WavefrontDiscoverButton(WavefrontHubEntity, ButtonEntity):
    """Scan with the engine's enabled discovery providers."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "discover_lan"
    _attr_icon = "mdi:radar"

    def __init__(self, client: WavefrontClient, entry_id: str | None = None) -> None:
        super().__init__(client)
        prefix = entry_id or client.entry_id or "engine"
        self._attr_unique_id = f"{prefix}_discover"

    @property
    def available(self) -> bool:
        return super().available and self._client.supports_discovery

    async def async_press(self) -> None:
        await self._client.async_discover()


class WavefrontReconnectSendspinButton(WavefrontHubEntity, ButtonEntity):
    """Force a fresh Sendspin handshake with Music Assistant."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "reconnect_sendspin"
    _attr_icon = "mdi:connection"

    def __init__(self, client: WavefrontClient, entry_id: str | None = None) -> None:
        super().__init__(client)
        prefix = entry_id or client.entry_id or "engine"
        self._attr_unique_id = f"{prefix}_reconnect_sendspin"

    @property
    def available(self) -> bool:
        return self._client.connected and self._client.sendspin.get("enabled", True) is not False

    async def async_press(self) -> None:
        await self._client.async_reconnect_sendspin()
