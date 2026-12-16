"""The same RGB checks run against a bundled and an independent output."""

import asyncio
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

from examples.rgb_output import RGBStreamDriver
from wavefront.engine import DriverRegistry, EngineConfig, EngineRuntime
from wavefront.outputs import VirtualDriver

if __package__:
    from .driver_contract import Probe, check_rgb_driver
else:
    from driver_contract import Probe, check_rgb_driver


class TestDriverContract(unittest.IsolatedAsyncioTestCase):
    async def test_virtual_driver(self):
        def factory():
            driver = VirtualDriver(2)
            return Probe(driver, lambda: driver.last_frame)

        await check_rgb_driver(self, factory)

    async def test_independent_strip(self):
        def factory():
            stream = BytesIO()
            driver = RGBStreamDriver(stream, 2)

            def read():
                data = stream.getvalue()[-6:]
                return tuple(data[:3]), tuple(data[3:])

            return Probe(driver, read)

        await check_rgb_driver(self, factory)

    async def test_mixed_space_survives_strip_stall_and_releases_all_517_pixels(self):
        class Transport(BytesIO):
            def __init__(self):
                super().__init__()
                self.waiting = threading.Event()
                self.resume = threading.Event()
                self.pause = False
                self.failures = 0

            def write(self, data):
                if self.pause:
                    self.waiting.set()
                    if not self.resume.wait(5):
                        raise TimeoutError()
                if self.failures:
                    self.failures -= 1
                    raise OSError("offline")
                return super().write(data)

        stream = Transport()
        registry = DriverRegistry()
        registry.register("strip", lambda _: RGBStreamDriver(stream, 17))
        config = EngineConfig(data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False)
        async with EngineRuntime(config, drivers=registry) as engine, asyncio.timeout(10):
            for key in ("upper", "lower"):
                await engine.add_device({"driver": "virtual", "device_id": key, "pixel_count": 250})
            tree = await engine.assemble_display(name="Tree", member_ids=["upper", "lower"])
            strip = await engine.add_device({"driver": "strip", "device_id": "strip"})
            await strip.command({"rgb": [100, 50, 20], "brightness": 50})
            self.assertEqual(stream.getvalue()[-51:], bytes([50, 25, 10]) * 17)
            selection = {"display_ids": [tree.display_id, strip.display_id], "placements": {
                tree.display_id: {"position": [0, 0, 0]}, strip.display_id: {"position": [1, 0, 0]},
            }}
            plan = await engine.compile_space(selection)
            self.assertEqual(len(plan.points), 517)

            async def wait_for(predicate):
                while not predicate(status := await engine.space_playback()):
                    await asyncio.sleep(.01)
                return status

            stream.pause = True
            try:
                run = await engine.start_space(selection, revision=plan.revision)
                self.assertTrue(await asyncio.to_thread(stream.waiting.wait, 2))
                status = await wait_for(lambda s: min(s["frames"][k] for k in ("upper", "lower")) >= 5)
                self.assertEqual(status["frames"]["strip"], 0)
            finally:
                stream.resume.set()
            await wait_for(lambda s: s["state"] == "playing")
            stream.failures = 1
            status = await wait_for(lambda s: s["delivery_errors"]["strip"] == 1)
            await wait_for(lambda s: s["frames"]["strip"] > status["frames"]["strip"])
            await strip.command({"brightness": 40})
            await engine.stop_space(run["session_id"])
            self.assertEqual(stream.getvalue()[-51:], bytes([40, 20, 8]) * 17)
            for key in ("upper", "lower"):
                self.assertEqual(await engine.devices[key].virtual_frame(), ((0, 0, 0),) * 250)

            await engine.start_space(selection, revision=plan.revision)
            await wait_for(lambda s: s["state"] == "playing")
            stream.failures = 3
            failed = await wait_for(lambda s: s["state"] == "failed")
            self.assertEqual(failed["delivery_errors"]["strip"], 3)
            self.assertEqual(stream.getvalue()[-51:], bytes([40, 20, 8]) * 17)
            fresh = await engine.start_space(selection, revision=plan.revision)
            await wait_for(lambda s: s["state"] == "playing")
            await engine.stop_space(fresh["session_id"])
        self.assertTrue(stream.closed)
