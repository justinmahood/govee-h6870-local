"""In-memory output and the hardware adapters available in this installation."""

import threading
from typing import Any

from ._installation import CONTROL_AVAILABLE
from ._legacy_calibration import calibration_layout_for as calibration_layout_for
from .devices import DeviceCapabilities, DisplayLayout
from .rendering import Frame, RGB, VirtualOutput, check_frame_size

if CONTROL_AVAILABLE:
    from ._h6870_output import (
        H6870_CAPABILITIES as H6870_CAPABILITIES,
        H6870_LAYOUT as H6870_LAYOUT,
        H6870Driver as H6870Driver,
        H6870Output as H6870Output,
    )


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

    def __init__(
        self, pixel_count: int, *, reverse: bool = False, display_layout: DisplayLayout | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._capabilities = DeviceCapabilities(pixel_count, display_layout=display_layout)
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
