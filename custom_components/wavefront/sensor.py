"""Sensor platform for Wavefront (Active Mode, Live Sync Status, DDP FPS, 3D Map)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import WavefrontClient
from .entity import WavefrontEngineEntity, register_display_entities

_MODE_OPTIONS = ["off", "color", "white", "scene", "stream", "music", "ddp", "designer", "mapper"]
_MODE_ICONS = {
    "off": "mdi:power-off",
    "color": "mdi:palette",
    "white": "mdi:white-balance-sunny",
    "scene": "mdi:auto-fix",
    "stream": "mdi:cube-outline",
    "music": "mdi:music",
    "ddp": "mdi:lan-connect",
    "mapper": "mdi:camera",
    "designer": "mdi:pencil-ruler",
}

_SYNC_STATUS_OPTIONS = [
    "ddp_live",
    "wled_audiosync",
    "sendspin_streaming",
    "sendspin_ready",
    "sendspin_unpaired",
    "wled_ready",
    "disconnected",
    "disabled",
]
_SYNC_STATUS_ICONS = {
    "ddp_live": "mdi:lan-connect",
    "wled_audiosync": "mdi:waveform",
    "sendspin_streaming": "mdi:music-circle",
    "sendspin_ready": "mdi:music-note",
    "sendspin_unpaired": "mdi:link-variant-off",
    "wled_ready": "mdi:access-point-network",
    "disconnected": "mdi:lan-disconnect",
    "disabled": "mdi:sync-off",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    client: WavefrontClient = hass.data[DOMAIN][entry.entry_id]

    def sensors(row: dict[str, Any]) -> list[SensorEntity]:
        if row["kind"] != "device":
            return []
        key = row["id"]
        return [
            WavefrontModeSensor(client, key),
            WavefrontDdpFpsSensor(client, key),
            WavefrontMusicStatusSensor(client, key),
            WavefrontGeometryMapSensor(client, key),
        ]

    register_display_entities(client, entry, async_add_entities, sensors)


class WavefrontModeSensor(WavefrontEngineEntity, SensorEntity):
    """Reports active engine owner/mode: off, color, white, scene, stream, music, ddp, or designer."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = _MODE_OPTIONS
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "active_mode"

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_mode"

    @property
    def icon(self) -> str:
        return _MODE_ICONS.get(self.native_value or "off", "mdi:state-machine")

    @property
    def native_value(self) -> str | None:
        mode = self._display.get("mode")
        return str(mode) if mode in _MODE_OPTIONS else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "effect": self._display.get("effect") or None,
            "ip": self._display.get("ip"),
        }


class WavefrontDdpFpsSensor(WavefrontEngineEntity, SensorEntity):
    """Reports incoming frame rate when driven externally via DDP/Art-Net."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "ddp_fps"
    _attr_icon = "mdi:chart-line"
    _attr_native_unit_of_measurement = "FPS"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_ddp_fps"

    @property
    def native_value(self) -> float:
        return float(self._display.get("ddp_fps", 0.0))


class WavefrontMusicStatusSensor(WavefrontEngineEntity, SensorEntity):
    """Reports finite live audio/external sync status with Now Playing and bridge metadata in attributes."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = _SYNC_STATUS_OPTIONS
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "live_sync_status"

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_music_status"

    @property
    def icon(self) -> str:
        return _SYNC_STATUS_ICONS.get(self.native_value or "disconnected", "mdi:waveform")

    @property
    def native_value(self) -> str:
        sync_source = str(self._display.get("sync_source") or "sendspin")
        if sync_source == "off":
            return "disabled"
        sp = self._client.sendspin
        wled = self._client.wled
        if float(self._display.get("ddp_fps", 0.0)) > 0:
            return "ddp_live"
        if self._display.get("mode") == "music" and str(self._display.get("effect", "")).startswith("Sendspin · "):
            return "sendspin_streaming"
        if sync_source == "sendspin_targets":
            return "sendspin_ready" if sp.get("enabled") else "disabled"
        if sync_source == "sendspin" and sp.get("streaming"):
            return "sendspin_streaming"
        if wled.get("audiosync_streaming") or (
            self._display.get("mode") == "music" and str(self._display.get("effect", "")).startswith("WLED Sync:")
        ):
            return "wled_audiosync"
        if sync_source == "sendspin" and sp.get("connected"):
            return "sendspin_ready" if sp.get("paired") else "sendspin_unpaired"
        if wled.get("enabled"):
            return "wled_ready"
        if sync_source == "sendspin" and not sp.get("enabled", True):
            return "disabled"
        return "disconnected"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        sp = self._client.sendspin
        wled = self._client.wled
        artist = sp.get("artist") or None
        title = sp.get("title") or None
        now_playing = " — ".join(x for x in (artist, title) if x) or None
        return {
            "now_playing": now_playing,
            "artist": artist,
            "title": title,
            "server_name": sp.get("server_name") or None,
            "paired": bool(sp.get("paired", False)),
            "client_name": sp.get("client_name") or None,
            "wled_enabled": bool(wled.get("enabled", False)),
            "wled_http_port": wled.get("http_port"),
            "audiosync_streaming": bool(wled.get("audiosync_streaming", False)),
            "ddp_fps": float(self._display.get("ddp_fps", 0.0)),
            "sync_source": self._display.get("sync_source"),
        }


class WavefrontGeometryMapSensor(WavefrontEngineEntity, SensorEntity):
    """Report the current source of the display's 3D coordinates."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["cone", "camera", "driver"]
    _attr_translation_key = "geometry_map"

    def __init__(self, client: WavefrontClient, display_id: str) -> None:
        super().__init__(client, display_id)
        self._attr_unique_id = f"{self._registry_id}_geometry_map"

    @property
    def icon(self) -> str:
        return {"camera": "mdi:camera-iris", "driver": "mdi:vector-polyline"}.get(self.native_value, "mdi:cone")

    @property
    def native_value(self) -> str:
        if self._display.get("has_camera_map"):
            return "camera"
        return "driver" if self._display.get("display_type") in ("point", "strip", "area") else "cone"
