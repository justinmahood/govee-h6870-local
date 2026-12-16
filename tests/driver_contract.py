"""Reusable checks for independently supplied, whole-frame RGB outputs."""

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from wavefront.devices import DeviceDriver
from wavefront.engine import DriverRegistry, EngineConfig, EngineRuntime
from wavefront.rendering import RGB
from wavefront.rendering.spatial import STREAM_EFFECTS


@dataclass(frozen=True)
class Probe:
    driver: DeviceDriver
    read: Callable[[], tuple[RGB, ...]]


async def check_rgb_driver(case: unittest.TestCase, factory: Callable[[], Probe]) -> None:
    """A fixture supplies fresh two-pixel devices and observes actual transport order."""
    pixels = [(20, 40, 60), (80, 100, 120)]
    dark = ((0, 0, 0),) * 2
    probe = factory()
    driver = probe.driver
    try:
        case.assertEqual((driver.pixel_count, driver.capabilities.pixel_count), (2, 2))
        driver.reverse = True
        driver.ensure_stream(50)
        driver.write_frame(pixels)
        case.assertEqual(probe.read(), ((40, 50, 60), (10, 20, 30)))
        with case.assertRaises(ValueError):
            driver.write_frame(pixels[:1])
        driver.set_brightness(100)
        case.assertEqual(probe.read(), tuple(reversed(pixels)))
        driver.stop_stream()
        with case.assertRaises(ValueError):
            driver.write_frame(pixels)
        driver.set_rgb((40, 80, 20), brightness=75)
        case.assertEqual(probe.read(), ((30, 60, 15),) * 2)
        driver.set_power(False)
        case.assertEqual(probe.read(), dark)
        driver.set_power(True)
        case.assertEqual(probe.read(), ((30, 60, 15),) * 2)
    finally:
        driver.close()
    with case.assertRaises(OSError):
        driver.ensure_stream(100)

    with TemporaryDirectory() as folder, ExitStack() as stack:
        registry = DriverRegistry()
        first, other = factory(), factory()
        probes = iter((first, other))
        registry.register("strip", lambda cfg: next(probes).driver)
        config = EngineConfig(data_dir=Path(folder), auto_discover=False)
        entry = {"driver": "strip", "device_id": "test", "reverse": True}
        wrote = threading.Event()
        write = first.driver.write_frame

        def deliver(frame):
            if not started.is_set():
                write(frame)
                started.set()
                return
            if not failed.is_set():
                failed.set()
                raise OSError("temporary loss")
            write(frame)
            wrote.set()

        started, failed = threading.Event(), threading.Event()
        stack.enter_context(patch.dict(STREAM_EFFECTS, {"probe": lambda *_: lambda t: pixels}))
        stack.enter_context(patch.object(first.driver, "write_frame", side_effect=deliver))
        close = stack.enter_context(patch.object(first.driver, "close", wraps=first.driver.close))
        for name in ("read_status", "set_white", "play_scene"):
            stack.enter_context(patch.object(first.driver, name, side_effect=AssertionError(name)))
        async with EngineRuntime(config, drivers=registry) as runtime:
            light = await runtime.add_device(entry)
            await light.command({"rgb": [20, 40, 60], "brightness": 50})
            await light.command({"effect": "probe"})
            case.assertTrue(await asyncio.to_thread(wrote.wait, 2))
            case.assertTrue(failed.is_set())
            case.assertEqual(first.read(), ((40, 50, 60), (10, 20, 30)))
            await light.command({"stop_effect": True})
            case.assertEqual(first.read(), ((10, 20, 30),) * 2)
            await light.remove()
            close.assert_called_once()
            await runtime.add_device(entry)
            with case.assertRaises(KeyError):
                await light.command({"brightness": 100})
            close.assert_called_once()
