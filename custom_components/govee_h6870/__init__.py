"""The Govee H6870 Local integration (thin local-push client for the H6870 Engine Add-on)."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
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
)
from .coordinator import GoveeH6870Client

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
    """Set up Govee H6870 Local from a config entry."""
    client = GoveeH6870Client(hass, entry.data[CONF_URL], entry_id=entry.entry_id)
    try:
        await client.async_fetch_initial()
    except Exception as exc:
        raise ConfigEntryNotReady(f"Could not reach H6870 Engine at {entry.data[CONF_URL]}: {exc}") from exc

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

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    client: GoveeH6870Client | None = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if client:
        await client.async_stop()
    if unload_ok and not hass.data.get(DOMAIN):
        for svc in (
            SERVICE_PLAY_SCENE,
            SERVICE_PLAY_CUSTOM_SCENE,
            SERVICE_STOP_EFFECT,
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


def _resolve_targets(hass: HomeAssistant, call: ServiceCall) -> list[tuple[GoveeH6870Client, str, str]]:
    """Resolve HA service targets to ``(client, kind, target_id)`` where kind is ``device`` or ``group``."""
    clients: list[GoveeH6870Client] = list(hass.data.get(DOMAIN, {}).values())
    req_devices = _as_str_list(call.data.get("device_id"))
    req_entities = _as_str_list(call.data.get("entity_id"))
    req_areas = set(_as_str_list(call.data.get("area_id")))
    req_labels = set(_as_str_list(call.data.get("label_id")))

    if not (req_devices or req_entities or req_areas or req_labels):
        results_all: list[tuple[GoveeH6870Client, str, str]] = []
        for c in clients:
            grouped_members: set[str] = set()
            for gid, grp in c.groups.items():
                results_all.append((c, "group", gid))
                grouped_members.update(str(m) for m in (grp.get("member_ids") or []))
            for dev_id in c.devices:
                if dev_id not in grouped_members:
                    results_all.append((c, "device", dev_id))
        return results_all

    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    matched_ha_dev_ids: set[str] = set()
    results: list[tuple[GoveeH6870Client, str, str]] = []
    seen: set[tuple[int, str, str]] = set()

    def _add(client: GoveeH6870Client, kind: str, target_id: str) -> None:
        key = (id(client), kind, target_id)
        if key not in seen:
            seen.add(key)
            results.append((client, kind, target_id))

    # 1. Direct engine IDs (device or group) or HA Device Registry IDs
    for item in req_devices:
        direct_hit = False
        for c in clients:
            if item in c.devices:
                _add(c, "device", item)
                direct_hit = True
            elif item in c.groups:
                _add(c, "group", item)
                direct_hit = True
            elif item.startswith(("group_", "group:")) and item[6:] in c.groups:
                _add(c, "group", item[6:])
                direct_hit = True
        if not direct_hit:
            matched_ha_dev_ids.add(item)

    # 2. Entities -> parent HA device IDs
    for eid in req_entities:
        ent = ent_reg.async_get(eid)
        if ent and ent.device_id:
            matched_ha_dev_ids.add(ent.device_id)

    # 3. Areas & Labels -> matching HA devices and entities
    if req_areas or req_labels:
        for reg_dev in dev_reg.devices.values():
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
                for c in clients:
                    if ident in c.devices:
                        _add(c, "device", ident)
                    elif ident.startswith("group_") and ident[6:] in c.groups:
                        _add(c, "group", ident[6:])

    # Avoid double-dispatching to a member strand when its parent group is also targeted in the same call.
    targeted_group_members: set[tuple[int, str]] = set()
    for client, kind, target_id in results:
        if kind == "group":
            grp = client.groups.get(target_id) or {}
            for mid in grp.get("member_ids") or []:
                targeted_group_members.add((id(client), str(mid)))
    return [
        (client, kind, target_id)
        for client, kind, target_id in results
        if not (kind == "device" and (id(client), target_id) in targeted_group_members)
    ]


async def _async_dispatch_targets(
    hass: HomeAssistant,
    call: ServiceCall,
    payload: dict[str, Any],
) -> None:
    for client, kind, target_id in _resolve_targets(hass, call):
        if kind == "group":
            await client.async_send_group_command(target_id, payload)
        else:
            await client.async_send_command(target_id, payload)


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

        # Resolve target unified groups / single strands (defaulting to groups if present)
        targets: list[tuple[GoveeH6870Client, str, bool]] = []
        clients: list[GoveeH6870Client] = list(hass.data.get(DOMAIN, {}).values())
        req_entities = _as_str_list(call.data.get("entity_id"))
        req_devices = _as_str_list(call.data.get("device_id"))
        if not req_entities and not req_devices and not call.data.get("area_id") and not call.data.get("label_id"):
            for c in clients:
                if c.groups:
                    for gid in c.groups:
                        targets.append((c, gid, True))
                else:
                    for did in c.devices:
                        targets.append((c, did, False))
        else:
            ent_reg = er.async_get(hass)
            dev_reg = dr.async_get(hass)
            seen: set[tuple[int, str, bool]] = set()
            matched_ha_dev_ids: set[str] = set()
            for eid in req_entities:
                ent = ent_reg.async_get(eid)
                if ent and ent.device_id:
                    matched_ha_dev_ids.add(ent.device_id)
            for item in req_devices:
                matched_ha_dev_ids.add(item)
            for ha_dev_id in matched_ha_dev_ids:
                reg_entry = dev_reg.async_get(ha_dev_id)
                if not reg_entry:
                    continue
                for dom, ident in reg_entry.identifiers:
                    if dom != DOMAIN:
                        continue
                    for c in clients:
                        if ident.startswith("group:") and ident[6:] in c.groups:
                            key = (id(c), ident[6:], True)
                            if key not in seen:
                                seen.add(key)
                                targets.append((c, ident[6:], True))
                        elif ident in c.groups:
                            key = (id(c), ident, True)
                            if key not in seen:
                                seen.add(key)
                                targets.append((c, ident, True))
                        elif ident in c.devices:
                            key = (id(c), ident, False)
                            if key not in seen:
                                seen.add(key)
                                targets.append((c, ident, False))
            if not targets:
                for c, did in _resolve_target_devices(hass, call):
                    targets.append((c, did, False))

        ttl_s = max(18.0, min(90.0, len(message) * 0.14 + 14.0))
        for c, tid, is_grp in targets:
            await c.async_arm_speech(tid, is_group=is_grp, mood=mood, ttl_s=ttl_s)

        try:
            played_via_ma = False
            if hass.services.has_service("music_assistant", "play_announcement"):
                try:
                    from homeassistant.components import media_source, tts as ha_tts
                    from homeassistant.components.media_player import async_process_play_media_url

                    ms_id = ha_tts.async_generate_media_source_id(hass, message, engine=tts_entity)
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
        except Exception:
            for c, tid, is_grp in targets:
                try:
                    await c.async_arm_speech(tid, is_group=is_grp, disarm=True)
                except Exception:
                    pass
            raise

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
