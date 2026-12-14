"""Physical and in-memory outputs for logical frames and managed strands."""

import threading
import time
from typing import Any

from .devices import CalibrationLayout, DeviceCapabilities
from .protocol import (
    LED_COUNT, RAZER_COUNT, GoveeLanClient, build_scene_frames, map_250_to_243, razer_index_to_physical_250,
)
from .rendering import Frame, RGB, VirtualOutput, check_frame_size


H6870_LAYOUT = CalibrationLayout(
    LED_COUNT, tuple(tuple(razer_index_to_physical_250(i)) for i in range(RAZER_COUNT))
)
H6870_CAPABILITIES = DeviceCapabilities(
    pixel_count=LED_COUNT,
    calibration_layout=H6870_LAYOUT,
    kelvin_range=(2000, 9000),
    onboard_scenes=True,
    status_readback=True,
)


def calibration_layout_for(capabilities: DeviceCapabilities) -> CalibrationLayout | None:
    """Preserve the original count-only H6870 contract for existing drivers."""
    if capabilities.calibration_layout is not None:
        return capabilities.calibration_layout
    if capabilities.pixel_count == LED_COUNT and capabilities.calibration_pixel_count == RAZER_COUNT:
        return H6870_LAYOUT
    return None


def supports_h6870_calibration(capabilities: DeviceCapabilities) -> bool:
    return calibration_layout_for(capabilities) == H6870_LAYOUT


class H6870Output:
    """Write logical frames to an already armed client. The caller owns the client."""

    capabilities = H6870_CAPABILITIES

    @property
    def pixel_count(self) -> int:
        return LED_COUNT

    def __init__(self, client: GoveeLanClient, *, reverse: bool = False) -> None:
        self.client = client
        self.reverse = reverse

    @property
    def reverse(self) -> bool:
        return self._reverse

    @reverse.setter
    def reverse(self, value: bool) -> None:
        self._reverse = bool(value)

    def write_frame(self, frame: Frame) -> None:
        check_frame_size(self, frame)
        # The paired pixels differ at either end. Reverse before averaging pairs.
        pixels = map_250_to_243(frame[::-1] if self.reverse else frame)
        self.client.razer_colors(pixels)


class H6870Driver(H6870Output):
    """Own a LAN client and the controller's stream mode for one strand."""

    # A strand waking from off can accept power and brightness but ignore
    # colorwc during startup. Leave normal, already-on edits on the fast path.
    _SOLID_WAKE_DELAY = 0.45

    def __init__(self, client: GoveeLanClient, *, reverse: bool = False) -> None:
        super().__init__(client, reverse=reverse)
        self._armed = False
        self._power_lock = threading.Lock()
        self._power_seq = 0
        self._commanded_on: bool | None = None
        self._observed_on: bool | None = None
        self._solid_ready_at = float("-inf")

    def read_status(self) -> dict[str, Any]:
        with self._power_lock:
            seq = self._power_seq
        raw = self.client.get_status(timeout=1.0)
        if not isinstance(raw, dict) or type(raw.get("onOff")) is not int or raw["onOff"] not in (0, 1):
            raise ValueError("missing power status")
        reported: dict[str, Any] = {"on": bool(raw["onOff"])}
        # A coerced value (e.g. 20.9 -> 20) must not count as evidence for a resend.
        if "brightness" in raw:
            if type(raw["brightness"]) is not int or not 1 <= raw["brightness"] <= 100:
                raise ValueError("invalid brightness")
            reported["brightness"] = raw["brightness"]
        if "colorTemInKelvin" in raw:
            if type(raw["colorTemInKelvin"]) is not int or raw["colorTemInKelvin"] < 0:
                raise ValueError("invalid white temperature")
            reported["kelvin"] = raw["colorTemInKelvin"]
        color = raw.get("color")
        if color is not None:
            if not isinstance(color, dict) or any(
                type(color.get(c)) is not int or not 0 <= color[c] <= 255 for c in "rgb"
            ):
                raise ValueError("invalid color")
            reported["rgb"] = [color[c] for c in "rgb"]
        with self._power_lock:
            # A poll can still report on just after a power-off. Wait for
            # confirmation before trusting on again for solid color timing.
            pending_off = self._commanded_on is False and self._observed_on is None
            if seq == self._power_seq and not (pending_off and reported["on"]):
                self._observed_on = reported["on"]
        return reported

    def update_address(self, address: str) -> None:
        with self._power_lock:
            self.client.ip = address
            self._power_seq += 1
            self._commanded_on = None
            self._observed_on = None
            self._solid_ready_at = float("-inf")

    def set_power(self, on: bool) -> None:
        self.client.set_power(on)
        with self._power_lock:
            self._power_seq += 1
            # The newest observation since the last successful write takes
            # precedence. A confirmed wake keeps its original deadline.
            was_on = self._observed_on if self._observed_on is not None else self._commanded_on
            if not on:
                self._armed = False
                self._solid_ready_at = float("-inf")
            elif not was_on:
                self._solid_ready_at = time.monotonic() + self._SOLID_WAKE_DELAY
            self._commanded_on = bool(on)
            self._observed_on = None

    def set_brightness(self, brightness: int) -> None:
        self.client.set_brightness(brightness)

    def _prepare_solid(self, brightness: int | None) -> None:
        self.stop_stream()
        self.set_power(True)
        with self._power_lock:
            delay = max(0.03, self._solid_ready_at - time.monotonic())
        time.sleep(delay)
        if brightness is not None:
            self.client.set_brightness(brightness)
            time.sleep(0.02)

    def set_rgb(self, rgb: RGB, *, brightness: int | None = None) -> None:
        self._prepare_solid(brightness)
        self.client.set_color(*rgb, kelvin=0)

    def set_white(self, kelvin: int, *, brightness: int | None = None) -> None:
        self._prepare_solid(brightness)
        self.client.set_color(0, 0, 0, kelvin=kelvin)

    def resend_color(self, rgb: RGB, *, kelvin: int) -> bool:
        """Repeat only colorwc on an awake strand, without changing power or stream mode."""
        with self._power_lock:
            if self._armed or self._observed_on is not True:
                return False
        self.client.set_color(*rgb, kelvin=kelvin)
        return True

    def play_scene(self, scene: dict[str, Any], *, speed: int, colors: list[RGB]) -> None:
        customizable = scene.get("customizable")
        frames = build_scene_frames(
            scene, speed=speed if customizable else None, colors=colors if customizable and colors else None,
        )
        self.stop_stream()
        self.set_power(True)
        time.sleep(0.03)
        self.client.send_pt_real(frames)

    def ensure_stream(self, brightness: int, *, force: bool = False) -> None:
        if self._armed and not force:
            return
        self._armed = False
        self.set_power(True)
        time.sleep(0.03)
        self.client.set_brightness(brightness)
        time.sleep(0.03)
        self.client.razer_arm(True)
        self._armed = True
        time.sleep(0.05)

    def stop_stream(self) -> None:
        if self._armed:
            self.client.razer_arm(False)
            self._armed = False
            time.sleep(0.05)

    def prepare_calibration(self, brightness: int) -> None:
        self.set_power(True)
        time.sleep(0.05)
        self.client.set_brightness(brightness)

    def write_calibration(self, frame: Frame, *, arm: bool, rearm: bool, pattern: bool) -> None:
        if len(frame) != self.capabilities.calibration_pixel_count:
            raise ValueError("Expected one color per calibration address")
        if arm:
            time.sleep(0.05)
            self.client.razer_arm(True)
            self._armed = True
            time.sleep(0.05)
            self.client.razer_arm(True)
            time.sleep(0.06)
        elif rearm:
            self.client.razer_arm(True)
            self._armed = True
            time.sleep(0.04 if pattern else 0.03)
        # Calibration already addresses controller pixels in wire order.
        self.client.razer_colors(frame)
        if pattern:
            time.sleep(0.012)
            self.client.razer_colors(frame)

    def close(self) -> None:
        self.client.close()


def _normalize_rgb(color: Any) -> RGB:
    if not isinstance(color, (list, tuple)) or len(color) != 3:
        raise ValueError("Expected three RGB channels")
    r, g, b = color
    if (type(r) is not int or type(g) is not int or type(b) is not int
            or not (0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255)):
        raise ValueError("Expected integer RGB channels between 0 and 255")
    return r, g, b


def _validate_brightness(brightness: int) -> None:
    if type(brightness) is not int or not 1 <= brightness <= 100:
        raise ValueError("Expected brightness between 1 and 100")


class VirtualDriver:
    """An RGB strand with no socket, hardware calibration or onboard effects.

    Retain the unscaled logical frame so brightness adjustments never compound.
    last_frame exposes an immutable snapshot in display order, including power.
    Readers can sample the display concurrently with stream and control writes.
    """

    def __init__(self, pixel_count: int, *, reverse: bool = False) -> None:
        self._lock = threading.Lock()
        self._capabilities = DeviceCapabilities(pixel_count)
        self._reverse = bool(reverse)
        self._output = VirtualOutput(pixel_count)
        self._on = False
        self._brightness = 100
        self._streaming = False
        self._closed = False

    @property
    def capabilities(self) -> DeviceCapabilities:
        return self._capabilities

    @property
    def pixel_count(self) -> int:
        return self._capabilities.pixel_count

    @property
    def reverse(self) -> bool:
        with self._lock:
            return self._reverse

    @reverse.setter
    def reverse(self, value: bool) -> None:
        with self._lock:
            self._check_open()
            self._reverse = bool(value)

    @property
    def last_frame(self) -> tuple[RGB, ...]:
        with self._lock:
            frame = self._output.last_frame
            on, reverse, level = self._on, self._reverse, self._brightness
        if not on or frame is None:
            return ((0, 0, 0),) * self.pixel_count
        if reverse:
            frame = frame[::-1]
        if level == 100:
            return frame
        return tuple(((r * level + 50) // 100, (g * level + 50) // 100, (b * level + 50) // 100)
                     for r, g, b in frame)

    def _check_open(self) -> None:
        if self._closed:
            raise OSError("Virtual device is closed")

    def set_power(self, on: bool) -> None:
        with self._lock:
            self._check_open()
            self._on = bool(on)
            if not self._on:
                self._streaming = False

    def set_brightness(self, brightness: int) -> None:
        with self._lock:
            self._check_open()
            _validate_brightness(brightness)
            self._brightness = brightness

    def set_rgb(self, rgb: RGB, *, brightness: int | None = None) -> None:
        with self._lock:
            self._check_open()
            pixel = _normalize_rgb(rgb)
            if brightness is not None:
                _validate_brightness(brightness)
            self._output.write_frame((pixel,) * self.pixel_count)
            if brightness is not None:
                self._brightness = brightness
            self._streaming = False
            self._on = True

    def ensure_stream(self, brightness: int, *, force: bool = False) -> None:
        with self._lock:
            self._check_open()
            _validate_brightness(brightness)
            if force or not self._streaming:
                self._brightness = brightness
                self._streaming = self._on = True

    def write_frame(self, frame: Frame) -> None:
        with self._lock:
            self._check_open()
            if not self._streaming:
                raise ValueError("Start a stream before writing frames")
            check_frame_size(self, frame)
            self._output.write_frame(tuple(_normalize_rgb(pixel) for pixel in frame))

    def stop_stream(self) -> None:
        with self._lock:
            self._check_open()
            self._streaming = False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._on = self._streaming = False

    def read_status(self) -> dict[str, Any]:
        raise ValueError("Virtual devices have no status readback")

    def update_address(self, address: str) -> None:
        raise ValueError("Virtual devices have no network address")

    def set_white(self, kelvin: int, *, brightness: int | None = None) -> None:
        raise ValueError("Virtual devices do not support white temperature")

    def play_scene(self, scene: dict[str, Any], *, speed: int, colors: list[RGB]) -> None:
        raise ValueError("Virtual devices do not support onboard scenes")

    def prepare_calibration(self, brightness: int) -> None:
        raise ValueError("Virtual devices do not support camera calibration")

    def write_calibration(self, frame: Frame, *, arm: bool, rearm: bool, pattern: bool) -> None:
        raise ValueError("Virtual devices do not support camera calibration")
