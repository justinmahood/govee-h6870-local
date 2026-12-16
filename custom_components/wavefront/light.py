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
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util.color import brightness_to_value, value_to_brightness

from .const import DOMAIN
from .coordinator import WavefrontClient
from .entity import WavefrontDisplayEntity, register_display_entities

BRIGHTNESS_SCALE = (1, 100)
_EXTERNAL_EFFECT_PREFIXES = ("Music:", "Music (", "WLED Sync:", "WLED Sync (", "Speaking:", "Speaking (", "Designer:", "DDP")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    client: WavefrontClient = hass.data[DOMAIN][entry.entry_id]
    register_display_entities(client, entry, async_add_entities, lambda row: [WavefrontLight(client, row["id"])])


class WavefrontLight(WavefrontDisplayEntity, LightEntity):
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
        engine = {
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
        eff = self._display.get("effect")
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
