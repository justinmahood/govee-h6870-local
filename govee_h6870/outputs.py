"""Physical and in-memory outputs for logical frames and managed strands."""

import time
from typing import Any

from .devices import DeviceCapabilities
from .protocol import LED_COUNT, RAZER_COUNT, GoveeLanClient, build_scene_frames, map_250_to_243
from .rendering import Frame, RGB, VirtualOutput


H6870_CAPABILITIES = DeviceCapabilities(
    pixel_count=LED_COUNT,
    calibration_pixel_count=RAZER_COUNT,
    kelvin_range=(2000, 9000),
    onboard_scenes=True,
    status_readback=True,
)


def supports_h6870_calibration(capabilities: DeviceCapabilities) -> bool:
    """Both camera solvers map 243 raw addresses to 250 logical LEDs per strand."""
    return capabilities.pixel_count == LED_COUNT and capabilities.calibration_pixel_count == RAZER_COUNT


class H6870Output:
    """Write logical frames to an already armed client. The caller owns the client."""

    capabilities = H6870_CAPABILITIES
    pixel_count = capabilities.pixel_count

    def __init__(self, client: GoveeLanClient, *, reverse: bool = False) -> None:
        self.client = client
        self.reverse = reverse

    def write_frame(self, frame: Frame) -> None:
        # The paired pixels differ at either end. Reverse before averaging pairs.
        pixels = map_250_to_243(frame[::-1] if self.reverse else frame)
        self.client.razer_colors(pixels)


class H6870Driver(H6870Output):
    """Own a LAN client and the controller's stream mode for one strand."""

    def __init__(self, client: GoveeLanClient, *, reverse: bool = False) -> None:
        super().__init__(client, reverse=reverse)
        self._armed = False

    def read_status(self) -> dict[str, Any]:
        raw = self.client.get_status(timeout=1.0)
        if not isinstance(raw, dict) or raw.get("onOff") not in (0, 1):
            raise ValueError("missing power status")
        reported: dict[str, Any] = {"on": bool(raw["onOff"])}
        if "brightness" in raw:
            reported["brightness"] = max(1, min(100, int(raw["brightness"])))
        if "colorTemInKelvin" in raw:
            reported["kelvin"] = int(raw["colorTemInKelvin"])
        if raw.get("color"):
            reported["rgb"] = [int(raw["color"][c]) for c in ("r", "g", "b")]
        return reported

    def update_address(self, address: str) -> None:
        self.client.ip = address

    def set_power(self, on: bool) -> None:
        self.client.set_power(on)
        if not on:
            self._armed = False

    def set_brightness(self, brightness: int) -> None:
        self.client.set_brightness(brightness)

    def _prepare_solid(self, brightness: int | None) -> None:
        self.stop_stream()
        self.client.set_power(True)
        time.sleep(0.03)
        if brightness is not None:
            self.client.set_brightness(brightness)
            time.sleep(0.02)

    def set_rgb(self, rgb: RGB, *, brightness: int | None = None) -> None:
        self._prepare_solid(brightness)
        self.client.set_color(*rgb, kelvin=0)

    def set_white(self, kelvin: int, *, brightness: int | None = None) -> None:
        self._prepare_solid(brightness)
        self.client.set_color(0, 0, 0, kelvin=kelvin)

    def play_scene(self, scene: dict[str, Any], *, speed: int, colors: list[RGB]) -> None:
        customizable = scene.get("customizable")
        frames = build_scene_frames(
            scene, speed=speed if customizable else None, colors=colors if customizable and colors else None,
        )
        self.stop_stream()
        self.client.set_power(True)
        time.sleep(0.03)
        self.client.send_pt_real(frames)

    def ensure_stream(self, brightness: int, *, force: bool = False) -> None:
        if self._armed and not force:
            return
        self._armed = False
        self.client.set_power(True)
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
        self.client.set_power(True)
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


class VirtualDriver:
    """An RGB strand with no socket, hardware calibration or onboard effects.

    Retain the unscaled logical frame so brightness adjustments never compound.
    last_frame exposes an immutable snapshot in display order, including power.
    The strand serializes writes just as it does for a physical driver.
    """

    def __init__(self, pixel_count: int, *, reverse: bool = False) -> None:
        self.capabilities = DeviceCapabilities(pixel_count)
        self.reverse = reverse
        self._output = VirtualOutput(pixel_count)
        self._on = False
        self._brightness = 100
        self._streaming = False
        self._closed = False

    @property
    def pixel_count(self) -> int:
        return self.capabilities.pixel_count

    @property
    def last_frame(self) -> tuple[RGB, ...]:
        frame = self._output.last_frame
        if not self._on or frame is None:
            return ((0, 0, 0),) * self.pixel_count
        if self.reverse:
            frame = frame[::-1]
        level = self._brightness
        if level == 100:
            return frame
        return tuple(((r * level + 50) // 100, (g * level + 50) // 100, (b * level + 50) // 100)
                     for r, g, b in frame)

    def _check_open(self) -> None:
        if self._closed:
            raise OSError("Virtual device is closed")

    def set_power(self, on: bool) -> None:
        self._check_open()
        self._on = on
        if not on:
            self._streaming = False

    def set_brightness(self, brightness: int) -> None:
        self._check_open()
        if type(brightness) is not int or not 1 <= brightness <= 100:
            raise ValueError("Expected brightness between 1 and 100")
        self._brightness = brightness

    def set_rgb(self, rgb: RGB, *, brightness: int | None = None) -> None:
        self._check_open()
        if brightness is not None:
            self.set_brightness(brightness)
        self._output.write_frame((rgb,) * self.pixel_count)
        self._streaming = False
        self._on = True

    def ensure_stream(self, brightness: int, *, force: bool = False) -> None:
        self._check_open()
        if force or not self._streaming:
            self.set_brightness(brightness)
            self._streaming = self._on = True

    def write_frame(self, frame: Frame) -> None:
        self._check_open()
        if not self._streaming:
            raise ValueError("Start a stream before writing frames")
        self._output.write_frame(frame)

    def stop_stream(self) -> None:
        self._check_open()
        self._streaming = False

    def close(self) -> None:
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
