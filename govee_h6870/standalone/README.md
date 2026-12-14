# Govee H6870 engine

Embed the lighting runtime in a Python 3.11+ application. The engine uses the
standalone control and rendering libraries. It includes H6870 and virtual
drivers, custom driver registration, groups, presets, mapping, events and live
audio and RGB inputs. Your application owns the event loop and any listeners.

From the repository root, install all three local projects together.

```bash
python -m pip install ./govee_h6870/protocol ./govee_h6870/rendering ./govee_h6870
```

Run `python examples/standalone_engine.py` from the checkout to render and
stream a double helix. Run `python -E -P examples/rgb_output.py` to register a
custom driver and check the bytes it writes. Both examples use virtual or
in-memory outputs.

By default the engine includes both built-in drivers. Pass an iterable of
enabled names to `builtins`. Mappings of names to flags are rejected.

To use only your own drivers, create `registry = DriverRegistry(builtins=())`,
register your factories and pass `drivers=registry` to the runtime.
Use `builtins=("virtual",)` to keep virtual outputs as well. Discovery then
runs only your own registered providers. Both choices skip the H6870
scene catalog. The engine returns
empty onboard scenes and favorites while retaining rendered effects and
palettes. The control library remains an installation dependency.

This minimal example uses a temporary directory for settings.

```python
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from govee_h6870_engine import EngineRuntime, RuntimeConfig


async def main():
    with TemporaryDirectory() as directory:
        config = RuntimeConfig(
            data_dir=Path(directory),
            auto_discover=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 5}],
        )
        async with EngineRuntime(config) as engine:
            desk = engine.devices["desk"]
            await desk.command({"rgb": [20, 40, 60], "brightness": 100})
            assert await desk.virtual_frame() == ((20, 40, 60),) * 5


asyncio.run(main())
```

A driver that supports camera scans can declare its address order with
`DeviceCapabilities(60, calibration_layout=CalibrationLayout.one_to_one(60))`.
Import both types from `govee_h6870_engine`. Implement `prepare_calibration`
and `write_calibration` to display raw scan frames before reversal. For paired
LEDs, supply one tuple of logical indices per address. For example,
`CalibrationLayout(3, ((0, 1), (2,)))` describes two addresses lighting three LEDs.
Groups can combine different layouts and lengths.

For network inputs, install `govee-h6870-bridges` alongside the standalone engine.
For the HTTP server and browser UI, install the full
`govee-h6870[server]` distribution and use its `govee_h6870.engine` API.
Keep engine classes and their input types together within one installation.
See the [architecture and API guide](https://github.com/justinmahood/govee-h6870-local/blob/main/docs/ARCHITECTURE.md)
for more examples.
