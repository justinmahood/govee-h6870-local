"""A driver supplied from outside the package via its public contracts."""

import asyncio
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from examples.rgb_output import RGBStreamDriver, validate_strip
from govee_h6870.engine import DriverRegistry, EngineConfig, EngineRuntime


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
            driver.set_brightness(100)
            driver.set_power(True)
            self.assertEqual(stream.getvalue()[-6:], bytes([80, 100, 120, 20, 40, 60]))
            with self.assertRaises(ValueError):
                driver.write_frame([(1, 2, 3)])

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
                    self.assertEqual(initial["devices"][0]["driver"], "external")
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
