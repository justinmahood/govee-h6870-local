# Govee H6870 engine

Embed the lighting runtime in a Python 3.11+ application. The base installation
includes virtual outputs, custom drivers, groups, presets, mapping, events and
live audio and RGB inputs. It requires only the rendering library. The host
owns the event loop and any listeners.

## Installation

For virtual and custom drivers, install these two projects from the checkout.

```bash
python -m pip install ./packages/rendering ./packages/engine
```

For a Govee strand, include the control library and the `h6870` extra.

```bash
python -m pip install ./packages/govee-h6870-control ./packages/rendering "./packages/engine[h6870]"
```

**Upgrading from 0.1** — Use `govee-h6870-engine[h6870]` in requirements
for hosts that need LAN control. Starting in 0.2, a fresh installation of the
engine alone omits the control library. If the library is already installed,
the engine still enables the driver by default. Restart the Python process
after installing it. The bundled application and Home Assistant add-on
continue to include the driver.

Run `python examples/standalone_engine.py` from the checkout to render and
stream a double helix. Run `python -E -P examples/rgb_output.py` to register a
custom driver and check the bytes it writes. Both examples use virtual or
in-memory outputs.

## Driver selection

`DriverRegistry().enabled_builtins` lists the defaults for this installation.
The virtual driver is always available. The engine also enables `h6870` when
it finds the control library. Without it, a request for that driver or a saved
LAN device fails with an installation hint before startup opens any devices
or rewrites the inventory. Pass an iterable of enabled names to `builtins`.
Mappings of names to flags are rejected.

To use only your own drivers, create `registry = DriverRegistry(builtins=())`,
register your factories and pass `drivers=registry` to the runtime.
Use `builtins=("virtual",)` to keep virtual outputs as well. Discovery then
runs only your own registered providers. Both choices skip the H6870
scene catalog. The engine returns empty onboard scenes and favorites while
retaining rendered effects and palettes.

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
Starting with bridges 0.2, virtual and custom outputs need only the engine,
renderer and bridges. Keep the engine's `h6870` extra for Govee LAN devices.
For the HTTP server and browser UI, install the full
`govee-h6870[server]` distribution and use its `govee_h6870.engine` API.
Keep engine classes and their input types together within one installation.
See the [architecture and API guide](https://github.com/justinmahood/govee-h6870-local/blob/main/docs/ARCHITECTURE.md)
for more examples.
