"""Bind one operator-selected Hue Entertainment area to the application engine."""

from __future__ import annotations

import hashlib
import json
from uuid import UUID

from .engine import DeviceCapabilities, DisplayLayout, DriverConfig, DriverRegistry, Frame, RGB, StreamUnavailableError
from .hue_control import Area, HueBridge, HueStream


class HueAreaDriver:
    """Synchronous engine output. The engine serializes access to the session."""

    def __init__(self, bridge: HueBridge, area: Area, *, reverse: bool = False):
        self._bridge = bridge
        self._area = area
        self._stream = HueStream(bridge, area)
        self._brightness = 100
        self._solid_value = 1.0
        self._closed = False
        self.reverse = reverse
        self.pixel_count = len(area.channels)
        # Hue positions are centered on the room. Engine height starts at zero.
        points = tuple((x, y, (z + 1) / 2) for x, y, z in (ch.position for ch in area.channels))
        ids: tuple[str, ...] = ()
        labels: tuple[str, ...] = ()
        # Channel numbers route frames, but can be reassigned when an area
        # changes. Only offer editing if every segment has an unambiguous ID.
        members = [ch.members for ch in area.channels]
        if all(members) and len(set(members)) == len(members):
            ids = tuple(hashlib.sha256(json.dumps(group).encode()).hexdigest() for group in members)
            try:
                labels = bridge.channel_labels(area)
            except (OSError, AttributeError, KeyError, TypeError):
                labels = tuple(f"Channel {ch.id}" for ch in area.channels)
        self.capabilities = DeviceCapabilities(
            self.pixel_count, display_layout=DisplayLayout("area", points, output_ids=ids, labels=labels),
        )

    def _check_open(self) -> None:
        if self._closed:
            raise OSError("Hue area driver is closed")

    def set_power(self, on: bool) -> None:
        self._check_open()
        self.stop_stream()
        self._bridge.set_lights(self._area, on=on)

    def set_brightness(self, brightness: int) -> None:
        self._check_open()
        if not self._stream.connected:
            self._bridge.set_lights(self._area, brightness=min(100.0, max(0.1, brightness * self._solid_value)))
        self._brightness = brightness

    def set_rgb(self, rgb: RGB, *, brightness: int | None = None) -> None:
        from hue_entertainment.color import rgb_to_xy

        self._check_open()
        self.stop_stream()
        level = self._brightness if brightness is None else brightness
        red, green, blue = rgb
        x, y, value = rgb_to_xy(red / 255, green / 255, blue / 255)
        if value == 0:
            self._bridge.set_lights(self._area, on=False)
        else:
            self._bridge.set_lights(
                self._area, on=True, brightness=min(100.0, max(0.1, level * value)), xy=(x, y),
            )
        self._solid_value = value
        self._brightness = level

    def ensure_stream(self, brightness: int, *, force: bool = False) -> None:
        self._check_open()
        if force or not self._stream.connected:
            try:
                self._stream.open(force=force)
            except OSError as exc:
                raise StreamUnavailableError("Could not acquire Hue Entertainment area") from exc
            self._brightness = brightness

    def write_frame(self, frame: Frame) -> None:
        self._check_open()
        self._stream.write(frame[::-1] if self.reverse else frame, self._brightness)

    def stop_stream(self) -> None:
        self._stream.close()

    def close(self) -> None:
        self._closed = True
        self.stop_stream()


def register_hue_area(registry: DriverRegistry, bridge: HueBridge, area_id: str) -> None:
    """Register a fixed area. Neither credentials nor bridge addresses are registration inputs."""
    try:
        uid = UUID(area_id)
    except ValueError:
        raise ValueError("Expected a Hue Entertainment area UUID") from None

    device_id = f"hue_{uid.hex}"

    def validate(config: DriverConfig) -> None:
        if config.device_id != device_id:
            raise ValueError("Use discovery to add the configured Hue Entertainment area")

    def discover(_timeout: float) -> list[dict[str, str]]:
        area = bridge.area(str(uid))
        return [{"device_id": device_id, "name": area.name.strip() or "Hue Entertainment"}]

    def create(config: DriverConfig) -> HueAreaDriver:
        return HueAreaDriver(bridge, bridge.area(str(uid)), reverse=config.reverse)

    registry.register("hue_area", create, label="Philips Hue Entertainment", validate=validate,
                      discover=discover, options=())
