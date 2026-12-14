"""H6870 output and managed driver. Requires the control library."""

import threading
import time
from typing import Any

from ._legacy_calibration import LEGACY_LAYOUT as H6870_LAYOUT
from .devices import DeviceCapabilities
from .protocol import LED_COUNT, GoveeLanClient, build_scene_frames, map_250_to_243
from .rendering import Frame, RGB, check_frame_size


H6870_CAPABILITIES = DeviceCapabilities(
    pixel_count=LED_COUNT,
    calibration_layout=H6870_LAYOUT,
    kelvin_range=(2000, 9000),
    onboard_scenes=True,
    status_readback=True,
)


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
