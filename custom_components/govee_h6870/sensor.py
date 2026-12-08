"""Sensor platform for Govee H6870 Local (Active Mode & DDP Incoming FPS)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import GoveeH6870Client
from .entity import H6870BaseEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    client: GoveeH6870Client = hass.data[DOMAIN][entry.entry_id]
    known: set[str] = set()

    def _add_for_device(dev_id: str) -> None:
        if dev_id not in known:
            known.add(dev_id)
            async_add_entities(
                [
                    H6870ModeSensor(client, dev_id),
                    H6870DdpFpsSensor(client, dev_id),
                    H6870MusicStatusSensor(client, dev_id),
                ]
            )

    for dev_id in list(client.devices):
        _add_for_device(dev_id)

    @callback
    def _on_new_device(dev: dict[str, Any]) -> None:
        _add_for_device(dev["id"])

    entry.async_on_unload(client.add_new_device_listener(_on_new_device))


class H6870ModeSensor(H6870BaseEntity, SensorEntity):
    """Reports active engine mode: off, color, white, scene, stream, or ddp."""

    _attr_name = "Active Mode"
    _attr_icon = "mdi:state-machine"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_mode"

    @property
    def native_value(self) -> str | None:
        return self._dev.get("mode")


class H6870DdpFpsSensor(H6870BaseEntity, SensorEntity):
    """Reports incoming frame rate when driven externally via DDP/Art-Net."""

    _attr_name = "DDP Stream FPS"
    _attr_icon = "mdi:chart-line"
    _attr_native_unit_of_measurement = "FPS"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_ddp_fps"

    @property
    def native_value(self) -> float:
        return float(self._dev.get("ddp_fps", 0.0))


class H6870MusicStatusSensor(H6870BaseEntity, SensorEntity):
    """Reports live audio/external sync status (Sendspin, WLED AudioSync V2, or DDP)."""

    _attr_name = "Music Assistant Sync"
    _attr_icon = "mdi:waveform"

    def __init__(self, client: GoveeH6870Client, device_id: str) -> None:
        super().__init__(client, device_id)
        self._attr_unique_id = f"{device_id}_music_status"

    @property
    def native_value(self) -> str:
        sp = self._client.sendspin
        wled = self._client.wled
        if float(self._dev.get("ddp_fps", 0.0)) > 0:
            return "DDP Pixels (Streaming)"
        if sp.get("streaming"):
            np = " — ".join(x for x in (sp.get("artist"), sp.get("title")) if x)
            return np or "Sendspin (Streaming)"
        if wled.get("audiosync_streaming") or (
            self._dev.get("mode") == "music" and str(self._dev.get("effect", "")).startswith("WLED Sync:")
        ):
            return "WLED AudioSync (Streaming)"
        if sp.get("connected"):
            return "Connected (Idle)" if sp.get("paired") else "Connected (Unpaired)"
        if wled.get("enabled"):
            return "WLED Ready (Idle)"
        if not sp.get("enabled", True):
            return "Disabled"
        return "Disconnected"
