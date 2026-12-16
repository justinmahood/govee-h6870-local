"""Bind individual Philips Hue lights to the engine."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
import hashlib
import logging
import math
import re
from threading import Event, Lock
import time
from uuid import UUID

from .engine import DeviceCapabilities, DisplayLayout, DriverConfig, DriverRegistry, Frame, RGB, StreamUnavailableError
from .hue_control import Fixture, HueBridge, HueError, HueStream, LightState
from ._hue_session import FixtureStream, HueSession


# A Bridge can accept the first static command while the lamp is still
# leaving Entertainment. Its cached white can look correct for over a minute.
_WHITE_SETTLE_DELAY = 7.0
_WHITE_SETTLE_LIMIT = 15.0


def _uv(x: float, y: float) -> tuple[float, float]:
    """CIE 1976 u′v′ chromaticity, independent of brightness."""
    scale = 3 - 2 * x + 12 * y
    return 4 * x / scale, 9 * y / scale


@dataclass
class _WhiteRestore:
    sent: float
    mirek: int
    expected: LightState
    edited_brightness: bool
    confirm_level: bool = False

    def matches(self, observed: LightState) -> bool:
        # Only a new brightness edit can be quantized by the Bridge.
        level = round(observed.brightness) if self.edited_brightness else observed.brightness
        if not observed.on or level != self.expected.brightness:
            return False
        if observed.mirek == self.expected.mirek:
            return observed.xy == self.expected.xy
        # A lamp may report the last Entertainment frame before we settle.
        # Allow a single switch from temperature to virtually the same xy
        # white. Never follow a moving color or a different temperature.
        return (observed.mirek is None
                and math.dist(_uv(*observed.xy), _uv(*self.expected.xy)) <= .003)


def _status(state: LightState) -> dict:
    # CIE xy to sRGB (D65). Normalize before encoding so the swatch
    # describes chromaticity and brightness stays a separate control.
    x, y = state.xy
    z = 1 - x - y
    linear = (3.2406 * x - 1.5372 * y - 0.4986 * z,
              -0.9689 * x + 1.8758 * y + 0.0415 * z,
              0.0557 * x - 0.2040 * y + 1.0570 * z)
    peak = max(linear)

    def encode(channel: float) -> int:
        v = max(0, channel / peak)
        return round(255 * (12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055))

    result = {"on": state.on, "brightness": max(1, round(state.brightness)), "rgb": list(map(encode, linear))}
    if state.mirek is not None:
        result["kelvin"] = round(1_000_000 / state.mirek)
    return result


class _BridgeReadback:
    """One short-lived observation per bridge, including when it is offline."""

    def __init__(self, bridge: HueBridge):
        self.bridge = bridge
        self.lock = Lock()  # Held by the engine while reading, never by the frame path.
        self.invalid = Event()
        self._expires = 0.0
        self._states: dict[str, LightState] = {}

    def read(self, device_id: str) -> LightState:
        if self.invalid.is_set() or time.monotonic() >= self._expires:
            self.invalid.clear()
            try:
                self._states = {_device_id(key): value for key, value in self.bridge.light_states().items()}
            except OSError:
                self._states = {}
                self._expires = time.monotonic() + 1
                raise
            self._expires = time.monotonic() + 0.15
        if device_id not in self._states:
            raise HueError("No idle Hue light state available")
        return self._states[device_id]


class _HueDriver:
    """Common power, color and brightness semantics across both transports."""

    def __init__(self, stream: HueStream | FixtureStream, set_lights: Callable[..., None],
                 layout: DisplayLayout, reverse: bool, *, readback: _BridgeReadback | None = None):
        self._stream = stream
        self._set_lights = set_lights
        self._brightness = 100
        self._restore_brightness: int | None = None
        self._pending_white: _WhiteRestore | None = None
        self._observed: LightState | None = None
        self._solid_value = 1.0
        self._closed = False
        self.reverse = reverse
        self.pixel_count = len(layout.points)
        self._readback = readback
        self.readback_lock = readback.lock if readback else None
        self.capabilities = DeviceCapabilities(
            self.pixel_count, display_layout=layout,
            status_readback=readback is not None, follow_external_state=readback is not None,
        )

    def read_status(self) -> dict:
        self._check_open()
        if self._readback is None:
            raise HueError("This Hue output has no individual light state")
        self._observed = self._readback.read(self.capabilities.display_layout.output_ids[0])
        return _status(self._observed)

    def _check_open(self) -> None:
        if self._closed:
            raise OSError("Hue driver is closed")

    def set_power(self, on: bool) -> None:
        self._check_open()
        self.stop_stream()
        self._set_lights(on=on)

    def set_brightness(self, brightness: int) -> None:
        self._check_open()
        pending, self._pending_white = self._pending_white, None
        # A peer leaving can disconnect the shared transport before this
        # fixture closes. Its final RGB restore already includes brightness.
        streaming = self._stream.joined if isinstance(self._stream, FixtureStream) else self._stream.connected
        if streaming:
            self._restore_brightness = brightness
        else:
            level = brightness if self._readback else brightness * self._solid_value
            self._set_lights(brightness=min(100.0, max(0.1, level)))
            # A dim just after Stop can also be swallowed by Entertainment.
            # Only a changed level gives us a new value to verify. Keep the
            # original deadline and require the next idle read to match.
            if pending and (pending.confirm_level or round(pending.expected.brightness) != brightness):
                pending.expected = replace(pending.expected, brightness=brightness)
                pending.edited_brightness = pending.confirm_level = True
                self._pending_white = pending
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
            bri = level if self._readback else level * value
            self._set_lights(
                on=True, brightness=min(100.0, max(0.1, bri)), xy=(x, y),
            )
        self._solid_value = value
        self._brightness = level

    def ensure_stream(self, brightness: int, *, force: bool = False) -> None:
        self._check_open()
        if force or not self._stream.connected:
            self._pending_white = None
            try:
                self._stream.open(force=force)
            except OSError as exc:
                raise StreamUnavailableError("Could not acquire Hue Entertainment area") from exc
            self._brightness = brightness

    def write_frame(self, frame: Frame) -> None:
        self._check_open()
        self._stream.write(frame[::-1] if self.reverse else frame, self._brightness)

    def stop_stream(self) -> None:
        # Explicit power/color commands replace the old state unconditionally.
        self._pending_white = None
        self._restore_brightness = None
        self._stream.close()

    def restore_stream_state(self) -> dict | None:
        """Release first, then restore native settings without delaying the next stream."""
        if not isinstance(self._stream, FixtureStream):
            return None
        brightness, self._restore_brightness = self._restore_brightness, None
        state = self._stream.close(restore=True, brightness=brightness)
        if state is None:
            return None
        if not state.on:
            # CLIP v2 rejects dimming/color attributes on a "soft off" light.
            self._set_lights(on=False)
        elif state.mirek is not None:
            self._set_lights(on=True, brightness=state.brightness, mirek=state.mirek)
            if not self._closed:
                self._pending_white = _WhiteRestore(time.monotonic(), state.mirek, state, brightness is not None)
        else:
            self._set_lights(on=True, brightness=state.brightness, xy=state.xy)
        restored = _status(state)
        self._brightness = restored["brightness"]
        return restored

    def settle_stream_restore(self, reported: dict | None) -> None:
        """Confirm native white once, only while the last requested state still holds."""
        pending = self._pending_white
        if pending is None:
            return
        elapsed = time.monotonic() - pending.sent
        observed = self._observed
        if reported is None or observed is None or elapsed > _WHITE_SETTLE_LIMIT or not pending.matches(observed):
            self._pending_white = None
            return
        if elapsed < _WHITE_SETTLE_DELAY:
            pending.expected = observed
            pending.edited_brightness = False
            return
        self._pending_white = None
        try:
            if pending.confirm_level:
                self._set_lights(mirek=pending.mirek, brightness=observed.brightness, expected=observed)
            else:
                self._set_lights(mirek=pending.mirek, expected=observed)
        except OSError:
            logging.getLogger(__name__).warning("Could not confirm Hue white temperature after playback")

    def close(self) -> None:
        self._closed = True
        self._pending_white = None
        if isinstance(self._stream, FixtureStream):
            self.restore_stream_state()
        else:
            self.stop_stream()


def parse_light_ids(value: str) -> tuple[str, ...]:
    """Validate the host's explicit selection, including one UUID per line."""
    try:
        ids = tuple(str(UUID(item.strip())) for item in value.strip().replace("\n", ",").split(","))
    except ValueError:
        raise ValueError("Expected a list of Hue light UUIDs") from None
    if len(set(ids)) != len(ids):
        raise ValueError("Expected distinct Hue light UUIDs")
    return ids


def _device_id(light_id: str) -> str:
    return "hue_light_" + hashlib.sha256(light_id.encode()).hexdigest()[:32]


def register_hue_fixtures(
    registry: DriverRegistry, bridge: HueBridge, light_ids: Sequence[str] | None = None,
) -> None:
    """Offer a picker by default. Explicit host lists also support headless discovery."""
    if isinstance(light_ids, str):
        raise ValueError("Expected a sequence of Hue light UUIDs")
    allowed = None if light_ids is None else {_device_id(k) for k in parse_light_ids(",".join(light_ids))}
    session = HueSession(bridge)
    readback = _BridgeReadback(bridge)
    lock = Lock()
    inventory: dict[str, Fixture] = {}

    def refresh() -> None:
        found = {_device_id(f.id): f for f in bridge.fixtures() if f.streamable}
        inventory.clear()
        inventory.update({key: f for key, f in found.items() if allowed is None or key in allowed})

    def validate(config: DriverConfig) -> None:
        if (not re.fullmatch(r"hue_light_[0-9a-f]{32}", config.device_id)
                or (allowed is not None and config.device_id not in allowed)):
            raise ValueError("Choose a light from the paired Hue Bridge")

    def candidates(_timeout: float) -> list[dict[str, str]]:
        with lock:
            refresh()
            return [{"device_id": key, "name": light.name} for key, light in inventory.items()]

    def create(config: DriverConfig) -> _HueDriver:
        def resolve() -> Fixture:
            with lock:
                if config.device_id not in inventory:
                    refresh()
                light = inventory.get(config.device_id)
                if light is None:
                    raise HueError("Selected Hue light has no verified single-channel color renderer")
                return light

        def invalidate() -> None:
            with lock:
                inventory.pop(config.device_id, None)

        def set_light(**settings) -> None:
            try:
                bridge.set_light(resolve(), **settings)
            finally:
                readback.invalid.set()

        # A disconnected Bridge must not prevent unrelated displays starting.
        # Check new registrations immediately and saved bindings on first use.
        if not config.restored:
            resolve()
        layout = DisplayLayout("point", ((0, 0, 0.5),), output_ids=(config.device_id,), labels=(config.name,))
        return _HueDriver(FixtureStream(session, resolve, invalidate=invalidate), set_light, layout,
                          config.reverse, readback=readback)

    registry.register("hue_light", create, label="Philips Hue", validate=validate, candidates=candidates,
                      default_sync_source="sendspin_targets",
                      discover=candidates if allowed is not None else None, options=())
