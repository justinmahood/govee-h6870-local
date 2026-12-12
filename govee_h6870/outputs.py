"""Physical frame outputs for the rendering API."""

from .protocol import LED_COUNT, GoveeLanClient, map_250_to_243
from .rendering import Frame


class H6870Output:
    """Write logical frames to an already armed client. The caller owns the client."""

    pixel_count = LED_COUNT

    def __init__(self, client: GoveeLanClient, *, reverse: bool = False) -> None:
        self.client = client
        self.reverse = reverse

    def write_frame(self, frame: Frame) -> None:
        # The paired pixels differ at either end. Reverse before averaging pairs.
        pixels = map_250_to_243(frame[::-1] if self.reverse else frame)
        self.client.razer_colors(pixels)
