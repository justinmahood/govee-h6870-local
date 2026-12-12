"""Physical frame outputs for the rendering API."""

from .devices import DeviceCapabilities
from .protocol import LED_COUNT, RAZER_COUNT, GoveeLanClient, map_250_to_243
from .rendering import Frame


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
