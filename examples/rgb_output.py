"""Run with python -m examples.rgb_output from a checkout, or with the base wheel."""

from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, BinaryIO

from govee_h6870.devices import DeviceCapabilities, DeviceDriver
from govee_h6870.engine import DriverConfig, DriverRegistry, EngineConfig, EngineRuntime
from govee_h6870.rendering import Frame, RGB, check_frame_size


class RGBStreamDriver:
    """Send fixed-size, headerless RGB frames to an owned binary stream."""

    def __init__(self, stream: BinaryIO, count: int) -> None:
        self.capabilities = DeviceCapabilities(pixel_count=count)
        self.pixel_count = count
        self.reverse = False
        self._stream = stream
        self._on = False
        self._level = 100
        self._pixels: tuple[RGB, ...] = ((0, 0, 0),) * count

    def _display(self) -> None:
        # Keep the logical frame unscaled so repeated dimming never loses detail.
        pixels = self._pixels[::-1] if self.reverse else self._pixels
        level = self._level if self._on else 0
        data = bytes((channel * level + 50) // 100 for rgb in pixels for channel in rgb)
        if self._stream.write(data) != len(data):
            raise OSError("Incomplete RGB frame")
        self._stream.flush()

    def set_power(self, on: bool) -> None:
        self._on = on
        self._display()

    def set_brightness(self, brightness: int) -> None:
        self._level = brightness
        if self._on:
            self._display()

    def set_rgb(self, rgb: RGB, *, brightness: int | None = None) -> None:
        self._on = True
        if brightness is not None:
            self._level = brightness
        self._pixels = (rgb,) * self.pixel_count
        self._display()

    def ensure_stream(self, brightness: int, *, force: bool = False) -> None:
        self._on = True
        self._level = brightness

    def write_frame(self, frame: Frame) -> None:
        check_frame_size(self, frame)
        self._pixels = tuple(frame)
        self._display()

    def stop_stream(self) -> None:
        # The engine owns scheduling. This output has no background worker.
        pass

    def close(self) -> None:
        self._stream.close()

    # The engine skips the following controls based on the declared capabilities.
    def read_status(self) -> dict[str, Any]:
        raise NotImplementedError

    def update_address(self, address: str) -> None:
        raise NotImplementedError

    def set_white(self, kelvin: int, *, brightness: int | None = None) -> None:
        raise NotImplementedError

    def play_scene(self, scene: dict[str, Any], *, speed: int, colors: list[RGB]) -> None:
        raise NotImplementedError

    def prepare_calibration(self, brightness: int) -> None:
        raise NotImplementedError

    def write_calibration(self, frame: Frame, *, arm: bool, rearm: bool, pattern: bool) -> None:
        raise NotImplementedError


def validate_strip(config: DriverConfig) -> None:
    count = config.options.get("pixels")
    if type(count) is not int or not 1 <= count <= 4096:
        raise ValueError("Expected 1 to 4096 pixels")


async def main() -> None:
    streams: dict[str, BytesIO] = {}

    def create_strip(config: DriverConfig) -> DeviceDriver:
        # An application can open a controller's binary transport here.
        stream = BytesIO()
        streams[config.device_id] = stream
        return RGBStreamDriver(stream, config.options["pixels"])

    registry = DriverRegistry()
    registry.register("rgb_stream", create_strip, validate=validate_strip)
    with TemporaryDirectory() as directory:
        config = EngineConfig(data_dir=Path(directory), auto_discover=False)
        async with EngineRuntime(config, drivers=registry) as engine:
            strip = await engine.add_device({
                "driver": "rgb_stream", "device_id": "desk", "options": {"pixels": 5},
            })
            await strip.command({"rgb": [20, 40, 60], "brightness": 50})
            output = streams[strip.id]
            frame = output.getvalue()
            assert frame == bytes([10, 20, 30]) * 5
            print(f"{strip.id} displayed {len(frame) // 3} pixels with RGB {tuple(frame[:3])}")
        assert output.closed


if __name__ == "__main__":
    asyncio.run(main())
