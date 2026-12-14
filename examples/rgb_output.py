"""A custom RGB driver for the standalone engine or the full application."""

from __future__ import annotations

import asyncio
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, BinaryIO

if find_spec("govee_h6870") is None:
    from govee_h6870_engine import (
        DeviceCapabilities, DeviceDriver, DriverConfig, DriverRegistry, EngineRuntime, RuntimeConfig,
        Frame, RGB, check_frame_size,
    )
else:
    from govee_h6870.engine import (
        DeviceCapabilities, DeviceDriver, DriverConfig, DriverRegistry, EngineRuntime, RuntimeConfig,
        Frame, RGB, check_frame_size,
    )


def _pixel(rgb: RGB) -> RGB:
    if not isinstance(rgb, (tuple, list)) or len(rgb) != 3 or any(
        type(channel) is not int or not 0 <= channel <= 255 for channel in rgb
    ):
        raise ValueError("Expected three RGB bytes per pixel")
    return rgb[0], rgb[1], rgb[2]


def _brightness(value: int) -> int:
    if type(value) is not int or not 1 <= value <= 100:
        raise ValueError("Expected brightness between 1 and 100")
    return value


class RGBStreamDriver:
    """Send fixed-size, headerless RGB frames to an owned binary stream."""

    def __init__(self, stream: BinaryIO, count: int) -> None:
        self.capabilities = DeviceCapabilities(pixel_count=count)
        self._stream_level: int | None = None
        self.reverse = False
        self._stream = stream
        self._on = False
        self._level = 100
        self._pixels: tuple[RGB, ...] = ((0, 0, 0),) * count

    @property
    def pixel_count(self) -> int:
        return self.capabilities.pixel_count

    def _check_open(self) -> None:
        if self._stream.closed:
            raise OSError("RGB stream is closed")

    def _display(self, pixels: tuple[RGB, ...], *, on: bool, level: int) -> None:
        ordered = pixels[::-1] if self.reverse else pixels
        scale = level if on else 0
        data = bytes((channel * scale + 50) // 100 for rgb in ordered for channel in rgb)
        if self._stream.write(data) != len(data):
            raise OSError("Incomplete RGB frame")
        self._stream.flush()
        # Only remember a successful display. Retain the unscaled logical pixels.
        self._pixels, self._on, self._level = pixels, on, level

    def set_power(self, on: bool) -> None:
        self._check_open()
        self._display(self._pixels, on=on, level=self._level)
        if not on:
            self._stream_level = None

    def set_brightness(self, brightness: int) -> None:
        self._check_open()
        level = _brightness(brightness)
        if self._on:
            self._display(self._pixels, on=True, level=level)
        else:
            self._level = level
        if self._stream_level is not None:
            self._stream_level = level

    def set_rgb(self, rgb: RGB, *, brightness: int | None = None) -> None:
        self._check_open()
        level = self._level if brightness is None else _brightness(brightness)
        self._display((_pixel(rgb),) * self.pixel_count, on=True, level=level)
        self._stream_level = None

    def ensure_stream(self, brightness: int, *, force: bool = False) -> None:
        self._check_open()
        if force or self._stream_level is None:
            self._stream_level = _brightness(brightness)

    def write_frame(self, frame: Frame) -> None:
        self._check_open()
        if self._stream_level is None:
            raise ValueError("Start a stream before writing frames")
        check_frame_size(self, frame)
        pixels = tuple(_pixel(rgb) for rgb in frame)
        self._display(pixels, on=True, level=self._stream_level)

    def stop_stream(self) -> None:
        self._check_open()
        self._stream_level = None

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
        try:
            driver = RGBStreamDriver(stream, config.options["pixels"])
        except BaseException:
            stream.close()
            raise
        streams[config.device_id] = stream
        return driver

    registry = DriverRegistry(builtins=())
    registry.register("rgb_stream", create_strip, validate=validate_strip)
    with TemporaryDirectory() as directory:
        config = RuntimeConfig(data_dir=Path(directory), auto_discover=False)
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
