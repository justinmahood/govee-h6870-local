"""Measure DDP frame spacing at a virtual driver under loopback WLED HTTP load."""

import argparse
import asyncio
from importlib.util import find_spec
import json
from pathlib import Path
import socket
from statistics import quantiles
import struct
import tempfile
import time
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

if find_spec("govee_h6870") is None:
    from govee_h6870_bridges import BridgeConfig, BridgeServices, ddp
    from govee_h6870_engine import DriverRegistry, EngineRuntime, RuntimeConfig
    from govee_h6870_engine.outputs import VirtualDriver
else:
    from govee_h6870.bridges import BridgeConfig, BridgeServices, ddp
    from govee_h6870.engine import DriverRegistry, EngineRuntime, RuntimeConfig
    from govee_h6870.outputs import VirtualDriver


class TimedDriver(VirtualDriver):
    def __init__(self):
        super().__init__(250)
        self.timestamps = []

    def write_frame(self, frame):
        super().write_frame(frame)
        self.timestamps.append(time.monotonic())


def send_frames(address, start, fps, count):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        for i in range(count):
            packet = struct.pack("!BBBBIH", 0x41, 1 + i % 15, 1, 1, 0, 750) + bytes([i % 256, 40, 90]) * 250
            time.sleep(max(0, start + i / fps - time.monotonic()))
            sender.sendto(packet, address)


async def requests(client, start, seconds, write):
    rate = 10 if write else 100
    timings = []
    for i in range(seconds * rate):
        await asyncio.sleep(max(0, start + i / rate - time.monotonic()))
        if time.monotonic() >= start + seconds:
            break
        t0 = time.monotonic()
        req = (client.post("/json/state", json={"bri": 100 + i % 30}) if write
               else client.get("/json/state"))
        async with req as response:
            response.raise_for_status()
            await response.read()
        timings.append((time.monotonic() - t0) * 1000)
    return timings


def p95(samples):
    return round(quantiles(samples, n=100, method="inclusive")[94], 3) if len(samples) >= 2 else None


async def measure(fps, seconds, loaded):
    with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
        receiver.bind(("127.0.0.1", 0))
        receiver.setblocking(False)
        address = receiver.getsockname()
        cfg = RuntimeConfig(data_dir=Path(tmp), auto_discover=False)
        driver = TimedDriver()
        registry = DriverRegistry(builtins=())
        registry.register("timed", lambda config: driver)
        async with EngineRuntime(cfg, drivers=registry) as engine:
            target = await engine.add_device({"driver": "timed", "device_id": "bench"})
            await target.command({"rgb": [10, 20, 30]})
            services = BridgeServices(engine, BridgeConfig(ddp_port=address[1], wled_enabled=True))
            app = web.Application()
            services.attach_routes(app)
            # Keep the real packet receiver and HTTP routes confined to loopback.
            with patch.object(ddp, "_make_udp_socket", return_value=receiver):
                async with services.running(), TestClient(TestServer(app)) as client:
                    start = time.monotonic() + 0.1
                    count = fps * seconds
                    async with asyncio.TaskGroup() as tasks:
                        tasks.create_task(asyncio.to_thread(send_frames, address, start, fps, count))
                        if loaded:
                            gets = tasks.create_task(requests(client, start, seconds, False))
                            posts = tasks.create_task(requests(client, start, seconds, True))
                    await asyncio.sleep(0.1)
                    if (await target.snapshot())["mode"] != "ddp":
                        raise RuntimeError("DDP did not retain ownership")
        times = driver.timestamps
        if len(times) < 2:
            raise RuntimeError("Too few frames received")
        intervals = [1000 * (b - a) for a, b in zip(times, times[1:])]
        result = dict(sent=count, delivered=len(times), fps=round(len(times) / seconds, 2),
                      jitter_p95_ms=p95([abs(t - 1000 / fps) for t in intervals]),
                      longest_interval_ms=round(max(intervals), 3))
        if loaded:
            result.update(gets=len(gets.result()), posts=len(posts.result()),
                          get_p95_ms=p95(gets.result()), post_p95_ms=p95(posts.result()))
        return result


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fps", type=int, default=40)
    parser.add_argument("--seconds", type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.fps <= 50 or args.seconds < 2:
        parser.error("Use 1–50 FPS and at least two seconds")
    for loaded in (False, True):
        print(json.dumps({"http_load": loaded, **await measure(args.fps, args.seconds, loaded)}))


if __name__ == "__main__":
    asyncio.run(main())
