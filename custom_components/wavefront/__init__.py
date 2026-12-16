"""Home Assistant integration for Wavefront."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
import logging
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import config_validation as cv, device_registry as dr, entity_registry as er

from .const import (
    CONF_URL,
    DOMAIN,
    PLATFORMS,
    SERVICE_DISCOVER,
    SERVICE_PLAY_CUSTOM_SCENE,
    SERVICE_PLAY_SCENE,
    SERVICE_SPEAK,
    SERVICE_STOP_EFFECT,
    SERVICE_TAKE_CONTROL,
)
from .coordinator import WavefrontClient, supports_onboard_scenes
from .displays import device_display_id, registry_id, resolve_display_id, valid_display
from .entity import hub_device_fields

_LOGGER = logging.getLogger(__name__)

_TARGET_SCHEMA_FIELDS = {
    vol.Optional("entity_id"): vol.Any(cv.string, [cv.string]),
    vol.Optional("device_id"): vol.Any(cv.string, [cv.string]),
    vol.Optional("area_id"): vol.Any(cv.string, [cv.string]),
    vol.Optional("label_id"): vol.Any(cv.string, [cv.string]),
}

_RGB_COLOR_VALIDATOR = vol.All(
    [vol.All(vol.Coerce(int), vol.Range(min=0, max=255))],
    vol.Length(min=3, max=3),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Wavefront from a config entry."""
    client = WavefrontClient(hass, entry.data[CONF_URL], entry_id=entry.entry_id)
    try:
        await client.async_fetch_initial()
    except Exception as exc:
        raise ConfigEntryNotReady(f"Could not reach Wavefront Engine at {entry.data[CONF_URL]}: {exc}") from exc

    # Platforms load concurrently. Every display needs the registry ID even
    # if it is added before the first engine-wide control.
    hub = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **hub_device_fields(client)
    )
    client.hub_device_id = hub.id
    client.start_ws()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = client

    # Retire legacy per-protocol sync switches and per-strand copies of engine-wide controls
    ent_reg = er.async_get(hass)
    hub_prefix = f"{entry.entry_id}_"
    for ent in list(er.async_entries_for_config_entry(ent_reg, entry.entry_id)):
        if ent.domain == "switch" and (
            ent.unique_id.endswith("_ddp_enabled")
            or ent.unique_id.endswith("_music_sync_enabled")
        ):
            ent_reg.async_remove(ent.entity_id)
        elif (
            ent.domain == "button"
            and (ent.unique_id.endswith("_discover") or ent.unique_id.endswith("_reconnect_sendspin"))
            and not ent.unique_id.startswith(hub_prefix)
        ):
            ent_reg.async_remove(ent.entity_id)
        elif (
            ent.domain == "number"
            and ent.unique_id.endswith("_music_latency_ms")
            and not ent.unique_id.startswith(hub_prefix)
        ):
            ent_reg.async_remove(ent.entity_id)

    # Core applies enabled_default only on first registration. When a complete
    # layout is created or removed, follow the change for existing controls too.
    # Ordinary snapshots and user-disabled entries must keep their settings.
    previous = client.primary_ids

    @callback
    def update_primary_controls() -> None:
        nonlocal previous
        old, previous = previous, client.primary_ids
        if old is None or previous is None:
            return
        for key in (old ^ previous) & client.displays.keys():
            prefix = registry_id(client.displays[key])
            for domain, suffix in (("light", "light"), ("number", "speed"), ("select", "palette")):
                eid = ent_reg.async_get_entity_id(domain, DOMAIN, f"{prefix}_{suffix}")
                if not eid or not (row := ent_reg.async_get(eid)) or row.config_entry_id != entry.entry_id:
                    continue
                if key in previous and row.disabled_by == er.RegistryEntryDisabler.INTEGRATION:
                    ent_reg.async_update_entity(eid, disabled_by=None)
                elif key in old and row.disabled_by is None:
                    ent_reg.async_update_entity(eid, disabled_by=er.RegistryEntryDisabler.INTEGRATION)

    entry.async_on_unload(client.add_target_listener(update_primary_controls))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_register_services(hass)
    return True


def _devices(registry: dr.DeviceRegistry) -> Iterable[dr.DeviceEntry]:
    """Core now iterates devices directly. Earlier registries mapped IDs to entries."""
    entries = registry.devices
    return entries.values() if isinstance(entries, Mapping) else entries


def _has_dependents(hass: HomeAssistant, device_id: str) -> bool:
    """Core can cascade device removal to children, including disabled entities."""
    if er.async_entries_for_device(er.async_get(hass), device_id, include_disabled_entities=True):
        return True
    devices = dr.async_get(hass)
    if hasattr(dr, "async_entries_for_parent_device") and dr.async_entries_for_parent_device(devices, device_id):
        return True
    return any(device.via_device_id == device_id for device in _devices(devices))


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device_entry: dr.DeviceEntry,
) -> bool:
    """Let Core remove an empty, retired registry device on explicit request."""
    client = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if not client or not client.connected or not isinstance(device_entry, dr.DeviceEntry):
        return False
    if hasattr(device_entry, "config_entry_id"):
        if device_entry.config_entry_id != entry.entry_id:
            return False
    elif device_entry.config_entries != {entry.entry_id}:
        return False
    if len(device_entry.identifiers) != 1 or device_entry.connections:
        return False
    domain, identifier = next(iter(device_entry.identifiers))
    if (
        domain != DOMAIN
        or not identifier
        or device_entry.id == client.hub_device_id
        or client.hub_identifier in device_entry.identifiers
        or resolve_display_id(client.displays, identifier, registry=True) is not None
        or _has_dependents(hass, device_entry.id)
    ):
        return False

    # A missed push or a reconnect must not allow removal of a real device.
    # Read without publishing a potentially older snapshot to the coordinator.
    try:
        info = await client.async_read_info()
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return False
    rows = info.get("live_displays") if isinstance(info, dict) else None
    if not isinstance(rows, list) or any(
        not valid_display(row) or registry_id(row) == identifier for row in rows
    ):
        return False

    # Recheck ownership, live updates and dependents after the network await.
    return (
        hass.data.get(DOMAIN, {}).get(entry.entry_id) is client
        and client.connected
        and dr.async_get(hass).async_get(device_entry.id) is device_entry
        and resolve_display_id(client.displays, identifier, registry=True) is None
        and not _has_dependents(hass, device_entry.id)
    )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    client: WavefrontClient | None = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if client:
        await client.async_stop()
    if unload_ok and not hass.data.get(DOMAIN):
        for svc in (
            SERVICE_PLAY_SCENE,
            SERVICE_PLAY_CUSTOM_SCENE,
            SERVICE_STOP_EFFECT,
            SERVICE_TAKE_CONTROL,
            SERVICE_DISCOVER,
            SERVICE_SPEAK,
        ):
            if hass.services.has_service(DOMAIN, svc):
                hass.services.async_remove(DOMAIN, svc)
    return unload_ok


def _as_str_list(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        return [raw]
    return [str(x) for x in raw if x]


def _resolve_targets(
    hass: HomeAssistant, call: ServiceCall, *, require_scenes: bool = False, stopping: bool = False,
) -> list[tuple[WavefrontClient, str]]:
    """Resolve the complete call before dispatching a command to any display."""
    clients: list[WavefrontClient] = list(hass.data.get(DOMAIN, {}).values())
    req_devices = _as_str_list(call.data.get("device_id"))
    req_entities = _as_str_list(call.data.get("entity_id"))
    req_areas = set(_as_str_list(call.data.get("area_id")))
    req_labels = set(_as_str_list(call.data.get("label_id")))

    results: dict[tuple[WavefrontClient, str], None] = {}

    def add(client: WavefrontClient, key: str, *, explicit: bool) -> None:
        row = client.displays[key]
        if stopping:
            control = row.get("control") or {}
            if "stop" not in control.get("actions", ()) or control.get("owner_target_id") != key:
                if explicit and control.get("owner_target_id") not in (None, key):
                    raise HomeAssistantError(f"Stop playback on {control['owner_target_id']}")
                return
        elif not explicit and client.primary_ids is not None and key not in client.primary_ids:
            if not (require_scenes and row["kind"] == "device"):
                return
        if require_scenes and not supports_onboard_scenes(row):
            if explicit:
                raise HomeAssistantError(f"{key} does not support onboard scenes")
            return
        results[client, key] = None

    def selected() -> list[tuple[WavefrontClient, str]]:
        # Filter capabilities first so a mixed display cannot hide eligible members.
        covered = {
            (client, device_display_id(member))
            for client, key in results
            for member in client.displays[key].get("member_ids") or []
        }
        return [target for target in results if target not in covered]

    if not (req_devices or req_entities or req_areas or req_labels):
        if stopping and call.data.keys() & {"device_id", "entity_id", "area_id", "label_id"}:
            return []
        for client in clients:
            for key in client.displays:
                add(client, key, explicit=False)
        return selected()

    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    matched_ha_dev_ids: set[str] = set()

    # 1. Direct engine display IDs or HA Device Registry IDs
    for item in req_devices:
        direct_hit = False
        for client in clients:
            key = resolve_display_id(client.displays, item)
            if key is not None:
                add(client, key, explicit=True)
                direct_hit = True
        if not direct_hit:
            matched_ha_dev_ids.add(item)

    # 2. Entities -> parent HA device IDs
    for eid in req_entities:
        ent = ent_reg.async_get(eid)
        if ent and ent.device_id:
            matched_ha_dev_ids.add(ent.device_id)

    explicit_ids = matched_ha_dev_ids.copy()

    # 3. Areas & Labels -> matching HA devices and entities
    if req_areas or req_labels:
        for reg_dev in _devices(dev_reg):
            if not any(dom == DOMAIN for dom, _ in reg_dev.identifiers):
                continue
            if req_areas and reg_dev.area_id in req_areas:
                matched_ha_dev_ids.add(reg_dev.id)
            if req_labels and (getattr(reg_dev, "labels", set()) & req_labels):
                matched_ha_dev_ids.add(reg_dev.id)
        for ent in ent_reg.entities.values():
            if ent.platform != DOMAIN or not ent.device_id:
                continue
            if req_areas and ent.area_id in req_areas:
                matched_ha_dev_ids.add(ent.device_id)
            if req_labels and (getattr(ent, "labels", set()) & req_labels):
                matched_ha_dev_ids.add(ent.device_id)

    for ha_dev_id in matched_ha_dev_ids:
        reg_entry = dev_reg.async_get(ha_dev_id)
        if not reg_entry:
            continue
        for dom, ident in reg_entry.identifiers:
            if dom == DOMAIN:
                for client in clients:
                    key = resolve_display_id(client.displays, ident, registry=True)
                    if key is not None:
                        add(client, key, explicit=ha_dev_id in explicit_ids)

    return selected()


async def _async_dispatch_targets(
    hass: HomeAssistant,
    call: ServiceCall,
    payload: dict[str, Any],
) -> None:
    targets = _resolve_targets(hass, call, require_scenes="scene" in payload, stopping=bool(payload.get("stop_effect")))
    if payload.get("stop_effect"):
        # Freeze every observed handle before the first await. A socket update
        # during a slow request must never retarget Stop to a replacement.
        batches: dict[WavefrontClient, list[dict[str, str]]] = {}
        for client, key in targets:
            guard = client.displays[key]["control"].get("guard")
            if guard:
                batches.setdefault(client, []).append({"target_id": key, "if_control": guard})
        outcomes = await asyncio.gather(*(c.async_stop_effects(rows) for c, rows in batches.items()),
                                        return_exceptions=True)
        errors = [str(outcome) for outcome in outcomes if isinstance(outcome, Exception)]
        if errors:
            raise HomeAssistantError("; ".join(errors))
        return
    for client, display_id in targets:
        await client.async_send_display_command(display_id, payload)


async def _async_take_control(hass: HomeAssistant, call: ServiceCall) -> None:
    """Unlike Stop, leave always requires one explicitly selected destination."""
    entities = _as_str_list(call.data.get("entity_id"))
    devices = _as_str_list(call.data.get("device_id"))
    if len(entities) + len(devices) != 1 or call.data.keys() & {"area_id", "label_id"}:
        raise HomeAssistantError("Choose one Wavefront light or device to take control")
    if entities:
        entry = er.async_get(hass).async_get(entities[0])
        if not entry or entry.platform != DOMAIN:
            raise HomeAssistantError("Choose a Wavefront light")
        client = hass.data[DOMAIN].get(entry.config_entry_id)
        space = entry.unique_id.removesuffix("_light")
        if client and space in client.spaces:
            await client.async_take_control(space)
            return
    targets = _resolve_targets(hass, call)
    if entities:
        targets = [(c, k) for c, k in targets if c is client]
    if len(targets) != 1:
        raise HomeAssistantError("Choose one unambiguous Wavefront destination")
    selected, key = targets[0]
    await selected.async_take_control(key)


def _async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_PLAY_SCENE):
        return

    async def handle_play_scene(call: ServiceCall) -> None:
        payload: dict[str, Any] = {"scene": call.data["scene"]}
        if "brightness" in call.data:
            payload["brightness"] = int(call.data["brightness"])
        await _async_dispatch_targets(hass, call, payload)

    async def handle_play_custom_scene(call: ServiceCall) -> None:
        payload: dict[str, Any] = {"scene": call.data["scene"]}
        if "speed" in call.data:
            payload["speed"] = int(call.data["speed"])
        if "colors" in call.data:
            payload["custom_colors"] = list(call.data["colors"])
        else:
            picked = [
                list(call.data[k])
                for k in ("color_1", "color_2", "color_3")
                if k in call.data
            ]
            if picked:
                payload["custom_colors"] = picked
        if "brightness" in call.data:
            payload["brightness"] = int(call.data["brightness"])
        await _async_dispatch_targets(hass, call, payload)

    async def handle_stop_effect(call: ServiceCall) -> None:
        await _async_dispatch_targets(hass, call, {"stop_effect": True})

    async def handle_discover(_call: ServiceCall) -> None:
        for client in list(hass.data.get(DOMAIN, {}).values()):
            await client.async_discover()

    async def handle_speak(call: ServiceCall) -> None:
        message = str(call.data["message"]).strip()
        if not message:
            return
        media_player = str(call.data["media_player_entity_id"]).strip()
        mood = str(call.data.get("mood", "cheerful")).strip().lower()
        use_pre_announce = bool(call.data.get("use_pre_announce", False))
        announce_volume = call.data.get("announcement_volume")

        tts_entity = str(call.data.get("tts_entity_id") or "").strip()
        if not tts_entity:
            tts_states = [s.entity_id for s in hass.states.async_all("tts")]
            if not tts_states:
                raise HomeAssistantError("No tts.* entity found in Home Assistant")
            tts_entity = tts_states[0]

        targets = _resolve_targets(hass, call)
        ttl_s = max(18.0, min(90.0, len(message) * 0.14 + 14.0))
        armed: list[tuple[WavefrontClient, str, str | None]] = []

        async def disarm() -> None:
            for client, key, token in armed:
                try:
                    await client.async_arm_speech(key, disarm=True, token=token)
                except Exception as exc:
                    _LOGGER.debug("Could not disarm speech on %s (%s)", key, exc)

        try:
            for client, key in targets:
                result = await client.async_arm_speech(key, mood=mood, ttl_s=ttl_s)
                armed.append((client, key, result.get("token")))

            played_via_ma = False
            if hass.services.has_service("music_assistant", "play_announcement"):
                try:
                    from homeassistant.components import media_source, tts as ha_tts
                    from homeassistant.components.media_player import async_process_play_media_url

                    gen_ms_id = getattr(ha_tts, "generate_media_source_id", None)
                    if gen_ms_id is None:
                        from homeassistant.components.tts.media_source import generate_media_source_id as gen_ms_id

                    ms_id = gen_ms_id(hass, message, engine=tts_entity)
                    resolved = await media_source.async_resolve_media(hass, ms_id, media_player)
                    tts_url = async_process_play_media_url(hass, resolved.url)
                    ma_data: dict[str, Any] = {
                        "entity_id": media_player,
                        "url": tts_url,
                        "use_pre_announce": use_pre_announce,
                    }
                    if announce_volume is not None:
                        ma_data["announce_volume"] = int(announce_volume)
                    await hass.services.async_call(
                        "music_assistant",
                        "play_announcement",
                        ma_data,
                        blocking=True,
                    )
                    played_via_ma = True
                except Exception as exc:
                    _LOGGER.warning("music_assistant.play_announcement failed (%s); falling back to tts.speak", exc)

            if not played_via_ma:
                await hass.services.async_call(
                    "tts",
                    "speak",
                    {
                        "entity_id": tts_entity,
                        "media_player_entity_id": media_player,
                        "message": message,
                    },
                    blocking=True,
                )
        except (Exception, asyncio.CancelledError):
            await disarm()
            raise

        if played_via_ma and armed:
            async def _delayed_disarm() -> None:
                await asyncio.sleep(1.2)
                await disarm()

            hass.async_create_task(_delayed_disarm())

    hass.services.async_register(
        DOMAIN,
        SERVICE_PLAY_SCENE,
        handle_play_scene,
        schema=vol.Schema(
            {
                **_TARGET_SCHEMA_FIELDS,
                vol.Required("scene"): cv.string,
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
                **_TARGET_SCHEMA_FIELDS,
                vol.Required("scene"): cv.string,
                vol.Optional("speed"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
                vol.Optional("color_1"): _RGB_COLOR_VALIDATOR,
                vol.Optional("color_2"): _RGB_COLOR_VALIDATOR,
                vol.Optional("color_3"): _RGB_COLOR_VALIDATOR,
                vol.Optional("colors"): [vol.Any(cv.string, [vol.Coerce(int)])],
                vol.Optional("brightness"): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_STOP_EFFECT,
        handle_stop_effect,
        schema=vol.Schema({**_TARGET_SCHEMA_FIELDS}),
    )

    async def handle_take_control(call: ServiceCall) -> None:
        await _async_take_control(hass, call)

    hass.services.async_register(
        DOMAIN, SERVICE_TAKE_CONTROL, handle_take_control, schema=vol.Schema({**_TARGET_SCHEMA_FIELDS}),
    )
    hass.services.async_register(DOMAIN, SERVICE_DISCOVER, handle_discover)

    hass.services.async_register(
        DOMAIN,
        SERVICE_SPEAK,
        handle_speak,
        schema=vol.Schema(
            {
                **_TARGET_SCHEMA_FIELDS,
                vol.Required("message"): cv.string,
                vol.Required("media_player_entity_id"): cv.entity_id,
                vol.Optional("tts_entity_id"): cv.entity_id,
                vol.Optional("mood", default="cheerful"): vol.In(
                    ("cheerful", "santa", "mischievous", "surprised", "sleepy")
                ),
                vol.Optional("use_pre_announce", default=False): cv.boolean,
                vol.Optional("announcement_volume"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
            }
        ),
    )
