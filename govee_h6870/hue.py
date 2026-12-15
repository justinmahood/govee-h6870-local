"""Bind selected Hue fixtures or a legacy Entertainment area to the engine."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
import hashlib
import json
from threading import Lock
from uuid import UUID

from .engine import DeviceCapabilities, DisplayLayout, DriverConfig, DriverRegistry, Frame, RGB, StreamUnavailableError
from .hue_control import Area, Fixture, HueBridge, HueError, HueStream
from ._hue_session import FixtureStream, HueSession


class _HueDriver:
    """Common power, color and brightness semantics across both transports."""

    def __init__(self, stream: HueStream | FixtureStream, set_lights: Callable[..., None],
                 layout: DisplayLayout, reverse: bool):
        self._stream = stream
        self._set_lights = set_lights
        self._brightness = 100
        self._solid_value = 1.0
        self._closed = False
        self.reverse = reverse
        self.pixel_count = len(layout.points)
        self.capabilities = DeviceCapabilities(self.pixel_count, display_layout=layout)

    def _check_open(self) -> None:
        if self._closed:
            raise OSError("Hue driver is closed")

    def set_power(self, on: bool) -> None:
        self._check_open()
        self.stop_stream()
        self._set_lights(on=on)

    def set_brightness(self, brightness: int) -> None:
        self._check_open()
        if not self._stream.connected:
            self._set_lights(brightness=min(100.0, max(0.1, brightness * self._solid_value)))
        self._brightness = brightness

    def set_rgb(self, rgb: RGB, *, brightness: int | None = None) -> None:
        from hue_entertainment.color import rgb_to_xy

        self._check_open()
        self.stop_stream()
        level = self._brightness if brightness is None else brightness
        red, green, blue = rgb
        x, y, value = rgb_to_xy(red / 255, green / 255, blue / 255)
        if value == 0:
            self._set_lights(on=False)
        else:
            self._set_lights(
                on=True, brightness=min(100.0, max(0.1, level * value)), xy=(x, y),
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


class HueAreaDriver(_HueDriver):
    """Compatibility driver for deployments that selected a whole area."""

    def __init__(self, bridge: HueBridge, area: Area, *, reverse: bool = False):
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
        super().__init__(HueStream(bridge, area), partial(bridge.set_lights, area),
                         DisplayLayout("area", points, output_ids=ids, labels=labels), reverse)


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


def parse_light_ids(value: str) -> tuple[str, ...]:
    """Validate the host's explicit selection, including one UUID per line."""
    try:
        ids = tuple(str(UUID(item.strip())) for item in value.strip().replace("\n", ",").split(","))
    except ValueError:
        raise ValueError("Expected a list of Hue light UUIDs") from None
    if len(set(ids)) != len(ids):
        raise ValueError("Expected distinct Hue light UUIDs")
    return ids


def register_hue_fixtures(registry: DriverRegistry, bridge: HueBridge, light_ids: Sequence[str]) -> None:
    """Expose selected lights as point displays. All outputs share one bridge session."""
    if isinstance(light_ids, str):
        raise ValueError("Expected a sequence of Hue light UUIDs")
    selected = parse_light_ids(",".join(light_ids))
    allowed = {"hue_light_" + hashlib.sha256(key.encode()).hexdigest()[:32]: key for key in selected}
    session = HueSession(bridge)
    lock = Lock()
    inventory: dict[str, Fixture] = {}

    def refresh() -> None:
        found = {f.id: f for f in bridge.fixtures() if f.streamable}
        inventory.clear()
        inventory.update({device_id: found[key] for device_id, key in allowed.items() if key in found})

    def validate(config: DriverConfig) -> None:
        if config.device_id not in allowed:
            raise ValueError("Use discovery to add a selected Hue light")

    def discover(_timeout: float) -> list[dict[str, str]]:
        with lock:
            refresh()
            return [{"device_id": key, "name": light.name} for key, light in inventory.items()]

    def create(config: DriverConfig) -> _HueDriver:
        with lock:
            if config.device_id not in inventory:
                refresh()
            light = inventory.get(config.device_id)
            if light is None:
                raise HueError("Selected Hue light has no verified single-channel color renderer")
        layout = DisplayLayout("point", ((0, 0, 0.5),), output_ids=(config.device_id,), labels=(light.name,))
        return _HueDriver(FixtureStream(session, light), partial(bridge.set_light, light), layout, config.reverse)

    registry.register("hue_light", create, label="Philips Hue light", validate=validate,
                      discover=discover, options=())
