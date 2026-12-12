"""Light platform for Govee H6870 Local (On/Off, Brightness, RGB, Kelvin, 3D/Scene Effects)."""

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
from .coordinator import GoveeH6870Client
from .entity import H6870BaseEntity, H6870GroupBaseEntity

BRIGHTNESS_SCALE = (1, 100)
_EXTERNAL_EFFECT_PREFIXES = ("Music:", "Music (", "WLED Sync:", "WLED Sync (", "Speaking:", "Speaking (", "Designer:", "DDP")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    client: GoveeH6870Client = hass.data[DOMAIN][entry.entry_id]
    known: set[str] = set()
    known_groups: set[str] = set()

    def _add_for_device(dev_id: str) -> None:
        if dev_id not in known:
            known.add(dev_id)
            async_add_entities([H6870Light(client, dev_id)])

    def _add_for_group(grp_id: str) -> None:
        if grp_id not in known_groups:
            known_groups.add(grp_id)
            async_add_entities([H6870GroupLight(client, grp_id)])

    for dev_id in list(client.devices):
        _add_for_device(dev_id)
    for grp_id in list(client.groups):
        _add_for_group(grp_id)

    @callback
    def _on_new_device(dev: dict[str, Any]) -> None:
        _add_for_device(dev["id"])

    @callback
    def _on_new_group(grp: dict[str, Any]) -> None:
        _add_for_group(grp["id"])

    entry.async_on_unload(client.add_new_device_listener(_on_new_device))
    entry.async_on_unload(client.add_new_group_listener(_on_new_group))


class _LightCapabilities:
    """Use each snapshot so a membership edit can change group controls."""

    @property
    def _target(self) -> dict[str, Any]:
        raise NotImplementedError

    @property
    def _kelvin_range(self) -> tuple[int, int] | None:
        target = self._target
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


class H6870Light(_LightCapabilities, H6870BaseEntity, LightEntity):
    """Strand light with optional hardware readback and white temperature."""

    _attr_name = None  # Use device name directly
    _attr_supported_features = LightEntityFeature.EFFECT

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_light"

    @property
    def _target(self) -> dict[str, Any]:
        return self._dev

    @property
    def _uses_readback(self) -> bool:
        caps = self._dev.get("capabilities") or {}
        return "reported_state" in self._dev and caps.get("status_readback", True)

    @property
    def _reported(self) -> dict[str, Any]:
        # Write-only devices and older engines expose state at the top level.
        return self._dev["reported_state"] if self._uses_readback else self._dev

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "last_seen": self._dev.get("last_seen"),
            "engine_mode": self._dev.get("mode"),
            "engine_power": self._dev.get("on"),
            "engine_brightness_pct": self._dev.get("brightness"),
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
        if self._uses_readback:
            white = self._reported.get("kelvin", 0) > 0
        else:
            white = self._dev.get("mode") == "white"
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
        eff = self._dev.get("effect")
        return str(eff) if eff else EFFECT_OFF

    @property
    def effect_list(self) -> list[str]:
        effects = [EFFECT_OFF, *self._dev.get("effects", [])]
        current = self._dev.get("effect")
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
            elif eff.startswith(_EXTERNAL_EFFECT_PREFIXES):
                # Synthetic display label for an active external/live driver — keep current driver active
                pass
            else:
                payload["effect"] = eff
        elif ATTR_COLOR_TEMP_KELVIN in kwargs:
            payload["kelvin"] = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
        elif ATTR_RGB_COLOR in kwargs:
            r, g, b = kwargs[ATTR_RGB_COLOR]
            payload["rgb"] = [int(r), int(g), int(b)]
        await self._client.async_send_command(self._device_id, payload)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._client.async_send_command(self._device_id, {"on": False})


class H6870GroupLight(_LightCapabilities, H6870GroupBaseEntity, LightEntity):
    """Unified multi-strand 3D canvas light entity."""

    @property
    def _target(self) -> dict[str, Any]:
        return self._grp

    _attr_name = None
    _attr_supported_features = LightEntityFeature.EFFECT

    def __init__(self, client: GoveeH6870Client, group_id: str) -> None:
        super().__init__(client, group_id)
        self._attr_unique_id = f"group_{group_id}_light"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        g = self._grp
        return {
            "member_ids": list(g.get("member_ids") or []),
            "member_names": list(g.get("member_names") or []),
            "led_count": g.get("led_count"),
            "arrangement": g.get("arrangement"),
            "engine_mode": g.get("mode"),
        }

    @property
    def is_on(self) -> bool | None:
        return bool(self._grp.get("on", False))

    @property
    def brightness(self) -> int | None:
        pct = self._grp.get("brightness")
        return None if pct is None else value_to_brightness(BRIGHTNESS_SCALE, int(pct))

    @property
    def color_mode(self) -> ColorMode:
        return ColorMode.COLOR_TEMP if self._kelvin_range and self._grp.get("mode") == "white" else ColorMode.RGB

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        rgb = self._grp.get("rgb")
        if self.color_mode == ColorMode.RGB and isinstance(rgb, list) and len(rgb) == 3:
            return rgb[0], rgb[1], rgb[2]
        return None

    @property
    def color_temp_kelvin(self) -> int | None:
        if self.color_mode == ColorMode.COLOR_TEMP:
            return self._grp.get("kelvin")
        return None

    @property
    def effect(self) -> str | None:
        if not self.is_on:
            return None
        eff = self._grp.get("effect")
        return str(eff) if eff else EFFECT_OFF

    @property
    def effect_list(self) -> list[str]:
        effects = [EFFECT_OFF, *self._grp.get("effects", [])]
        current = self._grp.get("effect")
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
            elif eff.startswith(_EXTERNAL_EFFECT_PREFIXES):
                pass
            else:
                payload["effect"] = eff
        elif ATTR_COLOR_TEMP_KELVIN in kwargs:
            payload["kelvin"] = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
        elif ATTR_RGB_COLOR in kwargs:
            r, g, b = kwargs[ATTR_RGB_COLOR]
            payload["rgb"] = [int(r), int(g), int(b)]
        await self._client.async_send_group_command(self._group_id, payload)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._client.async_send_group_command(self._group_id, {"on": False})
