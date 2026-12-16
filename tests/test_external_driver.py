"""A driver supplied from outside the package via its public contracts."""

import asyncio
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from examples.rgb_output import RGBStreamDriver, main, validate_strip
from govee_h6870.engine import DriverConfig, DriverRegistry, EngineConfig, EngineRuntime
from govee_h6870.rendering.spatial import STREAM_EFFECTS


class TestExternalRGBOutput(unittest.IsolatedAsyncioTestCase):
    def test_frame_order_dimming_and_power(self):
        with BytesIO() as stream:
            driver = RGBStreamDriver(stream, 2)
            driver.reverse = True
            driver.ensure_stream(50)
            driver.write_frame([(20, 40, 60), (80, 100, 120)])
            self.assertEqual(stream.getvalue(), bytes([40, 50, 60, 10, 20, 30]))
            driver.set_power(False)
            self.assertEqual(stream.getvalue()[-6:], bytes(6))
            before = stream.getvalue()
            driver.set_brightness(100)
            self.assertEqual(stream.getvalue(), before)
            driver.set_power(True)
            self.assertEqual(stream.getvalue()[-6:], bytes([80, 100, 120, 20, 40, 60]))
            driver.ensure_stream(100)
            with self.assertRaisesRegex(ValueError, "2 LEDs"):
                driver.write_frame([(1, 2, 3)])

    def test_validation_boundaries_and_stream_lifetime(self):
        for options in ({}, {"pixels": 0}, {"pixels": 4097}, {"pixels": 5.0}, {"pixels": True}):
            with self.assertRaises(ValueError):
                validate_strip(DriverConfig("rgb", "desk", "Desk", "RGB", options=options))
        for size in (1, 4096):
            validate_strip(DriverConfig("rgb", "desk", "Desk", "RGB", options={"pixels": size}))
        stream = BytesIO()
        driver = RGBStreamDriver(stream, 1)
        with self.assertRaises(AttributeError):
            driver.pixel_count = 2
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "Start a stream"):
                driver.write_frame([(1, 2, 3)])
            driver.ensure_stream(50)
            driver.stop_stream()
        self.assertEqual(stream.getvalue(), b"")
        driver.close()
        driver.close()
        for method, arg in ((driver.set_rgb, (1, 2, 3)), (driver.set_brightness, 20), (driver.set_power, True),
                            (driver.ensure_stream, 50), (driver.write_frame, [(1, 2, 3)])):
            with self.assertRaisesRegex(OSError, "closed"):
                method(arg)
        with self.assertRaisesRegex(OSError, "closed"):
            driver.stop_stream()

    def test_bad_channels_never_reach_stream_or_replace_saved_pixels(self):
        with BytesIO() as stream:
            driver = RGBStreamDriver(stream, 1)
            driver.ensure_stream(10)
            driver.write_frame([(10, 20, 30)])
            before = stream.getvalue()
            for pixel in ((1, 2), (1, 2, 3, 4), (300, 0, 0), (-1, 0, 0), (1, 2, True), None):
                with self.assertRaises(ValueError):
                    driver.write_frame([pixel])
                with self.assertRaises(ValueError):
                    driver.set_rgb(pixel)
            self.assertEqual(stream.getvalue(), before)
            driver.set_brightness(100)
            self.assertEqual(stream.getvalue()[-3:], bytes([10, 20, 30]))

    def test_write_and_flush_failure_preserve_last_successful_display(self):
        for method, failure in (("write", {"return_value": 2}), ("write", {"side_effect": OSError("write")}),
                                ("flush", {"side_effect": OSError("flush")})):
            with self.subTest(method=method, failure=failure), BytesIO() as stream:
                driver = RGBStreamDriver(stream, 1)
                with patch.object(stream, method, **failure), self.assertRaises(OSError):
                    driver.set_rgb((120, 80, 40))
                before = stream.tell()
                driver.set_brightness(50)
                self.assertEqual(stream.tell(), before)
                driver.set_rgb((20, 40, 60))
                driver.ensure_stream(50)
                for change in (lambda: driver.set_power(False), lambda: driver.set_brightness(75),
                               lambda: driver.write_frame([(120, 80, 40)]), lambda: driver.set_rgb((0, 0, 0))):
                    with patch.object(stream, method, **failure), self.assertRaises(OSError):
                        change()
                    driver.set_power(True)
                    self.assertEqual(stream.getvalue()[-3:], bytes([10, 20, 30]))
                driver.write_frame([(100, 80, 60)])
                self.assertEqual(stream.getvalue()[-3:], bytes([50, 40, 30]))

    async def test_factory_releases_stream_when_construction_fails(self):
        stream = BytesIO()
        with (patch("examples.rgb_output.BytesIO", return_value=stream),
              patch("examples.rgb_output.RGBStreamDriver", side_effect=ValueError("invalid strip")),
              self.assertRaisesRegex(ValueError, "invalid strip")):
            await main()
        self.assertTrue(stream.closed)

    async def test_registered_reverse_and_live_brightness(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = EngineConfig(data_dir=folder, auto_discover=False)
        stream = BytesIO()
        registry = DriverRegistry()
        registry.register("external", lambda cfg: RGBStreamDriver(stream, 2))
        frame = [(20, 40, 60), (80, 100, 120)]
        with patch.dict(STREAM_EFFECTS, {"probe": lambda *_: lambda _t: frame}):
            async with EngineRuntime(config, drivers=registry) as engine, asyncio.timeout(3):
                strip = await engine.add_device({"driver": "external", "device_id": "strip", "reverse": True})
                await strip.command({"rgb": [20, 40, 60]})
                await strip.command({"brightness": 50})
                self.assertEqual(stream.getvalue()[-6:], bytes([10, 20, 30]) * 2)
                await strip.command({"effect": "probe"})
                while stream.getvalue()[-6:] != bytes([40, 50, 60, 10, 20, 30]):
                    await asyncio.sleep(0.01)
                await strip.command({"brightness": 100})
                after = stream.tell()
                while stream.tell() == after:
                    await asyncio.sleep(0.01)
                self.assertEqual(stream.getvalue()[-6:], bytes([80, 100, 120, 20, 40, 60]))
                await strip.command({"on": False})

    async def test_independent_output_receives_commands_and_rendered_frames(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = EngineConfig(data_dir=path, auto_discover=False)
        output = BytesIO()
        registry = DriverRegistry()
        registry.register("external", lambda cfg: RGBStreamDriver(output, cfg.options["pixels"]),
                          validate=validate_strip)
        pixels = 13
        frame_size = 3 * pixels
        entry = {"device_id": "strip", "driver": "external", "options": {"pixels": pixels}}
        with patch("socket.socket", side_effect=AssertionError("Unexpected socket")):
            async with EngineRuntime(config, drivers=registry) as engine:
                with self.assertRaisesRegex(ValueError, "pixels"):
                    await engine.add_device({**entry, "options": {"pixels": False}})
                strip = await engine.add_device(entry)
                async with engine.events() as events:
                    initial = await anext(events)
                    self.assertEqual(initial["live_displays"][0]["driver"], "external")
                    await strip.command({"rgb": [20, 40, 60], "brightness": 50})
                    self.assertEqual(output.getvalue()[-frame_size:], bytes([10, 20, 30]) * pixels)
                    with self.assertRaises(ValueError):
                        await strip.command({"kelvin": 3000})
                    before = len(output.getvalue())
                    await strip.command({"effect": "3D: Double Helix"})
                    async with asyncio.timeout(3):
                        # A brightness or power change alone can only repeat the solid color.
                        while True:
                            frames = output.getvalue()[before:]
                            latest = frames[-frame_size:]
                            if len(frames) >= 2 * frame_size and latest != latest[:3] * pixels:
                                break
                            await asyncio.sleep(0.01)
                    await strip.command({"on": False})
                    data = output.getvalue()[before:]
                    self.assertEqual(len(data) % frame_size, 0)
                    self.assertTrue(any(data[:-frame_size]))
                    self.assertEqual(data[-frame_size:], bytes(frame_size))
            self.assertTrue(output.closed)
