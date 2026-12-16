"""Light platform for Wavefront (On/Off, Brightness, RGB, Kelvin, 3D/Scene Effects)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    EFFECT_OFF,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util.color import brightness_to_value, value_to_brightness

from .const import DOMAIN
from .coordinator import WavefrontClient
from .displays import device_display_id
from .entity import WavefrontControlEntity, WavefrontHubEntity, register_display_entities

BRIGHTNESS_SCALE = (1, 100)
_EXTERNAL_EFFECT_PREFIXES = ("Music:", "Music (", "WLED Sync:", "WLED Sync (", "Speaking:", "Speaking (", "Designer:", "DDP")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    client: WavefrontClient = hass.data[DOMAIN][entry.entry_id]
    register_display_entities(client, entry, async_add_entities, lambda row: [WavefrontLight(client, row["id"])])
    known: set[str] = set()

    @callback
    def add_spaces() -> None:
        added = [WavefrontSpaceLight(client, key) for key in client.spaces if key not in known]
        if added:
            known.update(client.spaces)
            async_add_entities(added)

    add_spaces()
    entry.async_on_unload(client.add_target_listener(add_spaces))


class WavefrontLight(WavefrontControlEntity, LightEntity):
    """Live display with optional hardware readback and white temperature."""

    _attr_name = None  # Use device name directly
    _attr_supported_features = LightEntityFeature.EFFECT

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_light"

    @property
    def _kelvin_range(self) -> tuple[int, int] | None:
        target = self._display
        if target and "capabilities" not in target:
            return (2000, 9000)  # Older engines only register H6870 strands.
        bounds = (target.get("capabilities") or {}).get("kelvin_range")
        return (bounds[0], bounds[1]) if bounds else None

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        return {ColorMode.RGB, ColorMode.COLOR_TEMP} if self._kelvin_range else {ColorMode.RGB}

    @property
    def min_color_temp_kelvin(self) -> int | None:
        bounds = self._kelvin_range
        return bounds[0] if bounds else None

    @property
    def max_color_temp_kelvin(self) -> int | None:
        bounds = self._kelvin_range
        return bounds[1] if bounds else None

    @property
    def _uses_readback(self) -> bool:
        caps = self._display.get("capabilities") or {}
        return not self._assembled and "reported_state" in self._display and caps.get("status_readback", True)

    @property
    def _reported(self) -> dict[str, Any]:
        if self._assembled and self._display.get("light_state"):
            return self._display["light_state"]
        # Write-only devices and older engines expose state at the top level.
        return self._display["reported_state"] if self._uses_readback else self._display

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        source = self._display.get("source") or {}
        control = self._display.get("control") or {}
        engine = {
            "engine_owner": control.get("owner_target_id"),
            "engine_health": control.get("health"),
            "engine_failed_members": list(control.get("failed_members", [])),
            "engine_actions": list(control.get("actions", [])),
            "engine_mode": self._display.get("mode"),
            "engine_source": source.get("kind"),
            "engine_target_id": source.get("target_id"),
        }
        if self._assembled:
            state = self._display.get("light_state") or {}
            return {
                **{key: state[key] for key in ("mixed_power", "mixed_brightness", "mixed_color") if key in state},
                "member_ids": list(self._display.get("member_ids") or []),
                "member_names": list(self._display.get("member_names") or []),
                "led_count": self._display.get("led_count"),
                "arrangement": self._display.get("arrangement"),
                **engine,
            }
        return {
            "last_seen": self._display.get("last_seen"),
            **engine,
            "engine_power": self._display.get("on"),
            "engine_brightness_pct": self._display.get("brightness"),
        }

    @property
    def is_on(self) -> bool | None:
        return self._reported.get("on")

    @property
    def brightness(self) -> int | None:
        pct = self._reported.get("brightness")
        return None if pct is None else value_to_brightness(BRIGHTNESS_SCALE, int(pct))

    @property
    def color_mode(self) -> ColorMode:
        if not self._kelvin_range:
            return ColorMode.RGB
        if self._uses_readback or self._display.get("light_state"):
            white = (self._reported.get("kelvin") or 0) > 0
        else:
            white = self._display.get("mode") == "white"
        return ColorMode.COLOR_TEMP if white else ColorMode.RGB

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        rgb = self._reported.get("rgb")
        if self.color_mode == ColorMode.RGB and isinstance(rgb, list) and len(rgb) == 3:
            return rgb[0], rgb[1], rgb[2]
        return None

    @property
    def color_temp_kelvin(self) -> int | None:
        if self.color_mode == ColorMode.COLOR_TEMP:
            return self._reported.get("kelvin")
        return None

    @property
    def effect(self) -> str | None:
        if not self.is_on:
            return None
        control = self._display.get("control") or {}
        eff = self._display.get("effect")
        if "stop" in control.get("actions", []) and control.get("phase") == "playing":
            eff = control.get("effect") or eff
        return str(eff) if eff else EFFECT_OFF

    @property
    def effect_list(self) -> list[str]:
        effects = [EFFECT_OFF, *self._display.get("effects", [])]
        current = self._display.get("effect")
        if current and current not in effects:
            effects.append(str(current))
        return effects

    async def async_turn_on(self, **kwargs: Any) -> None:
        payload: dict[str, Any] = {"on": True}
        if ATTR_BRIGHTNESS in kwargs:
            pct = round(brightness_to_value(BRIGHTNESS_SCALE, int(kwargs[ATTR_BRIGHTNESS])))
            payload["brightness"] = max(1, min(100, pct))
        if ATTR_EFFECT in kwargs:
            eff = str(kwargs[ATTR_EFFECT])
            if eff.lower() in (EFFECT_OFF, "none", ""):
                payload["stop_effect"] = True
            elif eff.startswith(_EXTERNAL_EFFECT_PREFIXES) or (
                eff == self.effect and eff not in self._display.get("effects", [])
            ):
                # Synthetic display label for an active external/live driver — keep current driver active
                pass
            else:
                payload["effect"] = eff
        elif ATTR_COLOR_TEMP_KELVIN in kwargs:
            payload["kelvin"] = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
        elif ATTR_RGB_COLOR in kwargs:
            r, g, b = kwargs[ATTR_RGB_COLOR]
            payload["rgb"] = [int(r), int(g), int(b)]
        await self._client.async_send_display_command(self._display_id, payload)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._client.async_send_display_command(self._display_id, {"on": False})


class WavefrontSpaceLight(WavefrontHubEntity, LightEntity):
    """Optional group light using the same whole-output controls as Wavefront."""

    _attr_entity_registry_enabled_default = False
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB

    def __init__(self, client: WavefrontClient, key: str) -> None:
        super().__init__(client)
        self._key = key
        self._attr_unique_id = f"{key}_light"
        self._attr_name = client.spaces[key]["name"]

    @property
    def name(self) -> str:
        return self._client.spaces.get(self._key, {}).get("name", self._attr_name)

    @property
    def _members(self) -> list[dict[str, Any]]:
        ids = self._client.spaces.get(self._key, {}).get("member_ids", [])
        return [self._client.displays.get(device_display_id(key), {}) for key in ids]

    @property
    def available(self) -> bool:
        members = self._members
        return (super().available and bool(members) and all(members)
                and any(d.get("reachable", True) for d in members))

    @property
    def is_on(self) -> bool:
        return any(d.get("on") for d in self._members)

    @property
    def brightness(self) -> int | None:
        levels = [d.get("brightness") for d in self._members]
        if not levels or None in levels:
            return None
        return value_to_brightness(BRIGHTNESS_SCALE, int(sum(levels) / len(levels) + 0.5))

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        colors = {tuple(d.get("rgb") or ()) if d.get("mode") != "white" else () for d in self._members}
        rgb = colors.pop() if len(colors) == 1 else ()
        return (rgb[0], rgb[1], rgb[2]) if len(rgb) == 3 else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        payload: dict[str, Any] = {"on": True}
        if ATTR_BRIGHTNESS in kwargs:
            payload["brightness"] = round(brightness_to_value(BRIGHTNESS_SCALE, int(kwargs[ATTR_BRIGHTNESS])))
        if ATTR_RGB_COLOR in kwargs:
            payload["rgb"] = list(kwargs[ATTR_RGB_COLOR])
        await self._client.async_send_space_command(self._key, payload)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._client.async_send_space_command(self._key, {"on": False})
