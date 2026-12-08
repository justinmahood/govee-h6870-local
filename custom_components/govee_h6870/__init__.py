"""The Govee H6870 Local integration (thin local-push client for the H6870 Engine Add-on)."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr, entity_registry as er

from .const import (
    CONF_URL,
    DOMAIN,
    PLATFORMS,
    SERVICE_DISCOVER,
    SERVICE_PLAY_CUSTOM_SCENE,
    SERVICE_PLAY_SCENE,
)
from .coordinator import GoveeH6870Client

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Govee H6870 Local from a config entry."""
    client = GoveeH6870Client(hass, entry.data[CONF_URL])
    try:
        await client.async_fetch_initial()
    except Exception as exc:
        raise ConfigEntryNotReady(f"Could not reach H6870 Engine at {entry.data[CONF_URL]}: {exc}") from exc

    client.start_ws()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = client

    # Retire legacy per-protocol sync switches now replaced by Live Sync Priority select
    ent_reg = er.async_get(hass)
    for ent in list(er.async_entries_for_config_entry(ent_reg, entry.entry_id)):
        if ent.domain == "switch" and (
            ent.unique_id.endswith("_ddp_enabled")
            or ent.unique_id.endswith("_music_sync_enabled")
        ):
            ent_reg.async_remove(ent.entity_id)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    client: GoveeH6870Client | None = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if client:
        await client.async_stop()
    return unload_ok


def _resolve_target_devices(hass: HomeAssistant, call: ServiceCall) -> list[tuple[GoveeH6870Client, str]]:
    """Resolve explicit device_id or HA device_registry IDs (or all devices if omitted)."""
    clients: list[GoveeH6870Client] = list(hass.data.get(DOMAIN, {}).values())
    requested = call.data.get("device_id")
    if not requested:
        return [(c, dev_id) for c in clients for dev_id in c.devices]

    targets: list[tuple[GoveeH6870Client, str]] = []
    dev_reg = dr.async_get(hass)
    ids = [requested] if isinstance(requested, str) else list(requested)
    for item in ids:
        # Check direct engine device id
        matched = False
        for c in clients:
            if item in c.devices:
                targets.append((c, item))
                matched = True
        if matched:
            continue
        # Check HA Device Registry ID
        reg_entry = dev_reg.async_get(item)
        if reg_entry:
            for dom, ident in reg_entry.identifiers:
                if dom == DOMAIN:
                    for c in clients:
                        if ident in c.devices:
                            targets.append((c, ident))
    return targets


def _async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_PLAY_SCENE):
        return

    async def handle_play_scene(call: ServiceCall) -> None:
        payload: dict[str, Any] = {"scene": call.data["scene"]}
        if "brightness" in call.data:
            payload["brightness"] = int(call.data["brightness"])
        for client, dev_id in _resolve_target_devices(hass, call):
            await client.async_send_command(dev_id, payload)

    async def handle_play_custom_scene(call: ServiceCall) -> None:
        payload: dict[str, Any] = {"scene": call.data["scene"]}
        if "speed" in call.data:
            payload["speed"] = int(call.data["speed"])
        if "colors" in call.data:
            payload["custom_colors"] = list(call.data["colors"])
        if "brightness" in call.data:
            payload["brightness"] = int(call.data["brightness"])
        for client, dev_id in _resolve_target_devices(hass, call):
            await client.async_send_command(dev_id, payload)

    async def handle_discover(_call: ServiceCall) -> None:
        for client in list(hass.data.get(DOMAIN, {}).values()):
            await client.async_discover()

    hass.services.async_register(
        DOMAIN,
        SERVICE_PLAY_SCENE,
        handle_play_scene,
        schema=vol.Schema(
            {
                vol.Required("scene"): cv.string,
                vol.Optional("device_id"): vol.Any(cv.string, [cv.string]),
                vol.Optional("brightness"): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_PLAY_CUSTOM_SCENE,
        handle_play_custom_scene,
        schema=vol.Schema(
            {
                vol.Required("scene"): cv.string,
                vol.Optional("speed"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
                vol.Optional("colors"): [vol.Any(cv.string, [vol.Coerce(int)])],
                vol.Optional("brightness"): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
                vol.Optional("device_id"): vol.Any(cv.string, [cv.string]),
            }
        ),
    )

    hass.services.async_register(DOMAIN, SERVICE_DISCOVER, handle_discover)
