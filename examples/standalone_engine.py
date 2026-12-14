"""Feed a rendered effect into a virtual strand using the standalone packages."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from govee_h6870_engine import EngineRuntime, RuntimeConfig
from govee_h6870_rendering import generate_cone_spiral
from govee_h6870_rendering.spatial import STREAM_EFFECTS


async def main() -> None:
    with TemporaryDirectory() as directory:
        config = RuntimeConfig(
            data_dir=Path(directory), auto_discover=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 37}],
        )
        async with EngineRuntime(config) as engine:
            desk = engine.devices["desk"]
            await desk.command({"rgb": [20, 40, 60], "brightness": 100})
            manual = await desk.virtual_frame()

            async with engine.pixel_input() as pixels:
                target, = pixels.targets()
                points = generate_cone_spiral(target.pixel_count)
                render = STREAM_EFFECTS["3D: Double Helix"](points, lambda: 50, lambda: [])
                loop = asyncio.get_running_loop()
                start = loop.time()
                for index in range(30):
                    await asyncio.sleep(max(0, start + index / 30 - loop.time()))
                    await pixels.push(target, render(index / 30))
                assert (await desk.snapshot())["mode"] == "ddp"
                print(f"Rendered {target.pixel_count} pixels on {target.id}")

            assert await desk.virtual_frame() == manual
            print("Input closed and the original color returned")


if __name__ == "__main__":
    asyncio.run(main())
