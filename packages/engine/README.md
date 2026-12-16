# Wavefront Engine

Embed the lighting runtime in a Python 3.11+ application. The base installation
includes virtual outputs, custom drivers, multi-device displays, presets, mapping, events and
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
in-memory outputs. The [driver walkthrough](https://github.com/justinmahood/wavefront/blob/main/docs/EXTENDING.md#add-a-driver)
shows how to adapt the transport, register the factory and map individual outputs.

## Run a virtual strand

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

## Driver selection

`DriverRegistry().enabled_builtins` lists the defaults for this installation.
The virtual driver is always available. The engine also enables `h6870` when
it finds the control library. Without it, a request for that driver or a saved
LAN device fails with an installation hint before startup opens any devices
or rewrites the inventory. Pass an iterable of enabled names to `builtins`.
Mappings of names to flags are rejected.

Use `RuntimeConfig(builtin_drivers=["virtual"])` to narrow the built-ins
for one runtime, or `builtin_drivers=[]` for application drivers only.
Omitting the setting keeps the host registry's selection. A runtime cannot
enable a built-in excluded by the host or change the host's registry.

To use only your own drivers, create `registry = DriverRegistry(builtins=())`,
register your factories and pass `drivers=registry` to the runtime.
Use `builtins=("virtual",)` to keep virtual outputs as well. Discovery then
runs only your own registered providers. Both choices skip the H6870
scene catalog. The engine returns empty onboard scenes and favorites while
retaining rendered effects and palettes.

## Describe registration options

A host can declare public fields when registering a factory. This example
uses an in-memory driver so you can test the registration without hardware.

```python
from govee_h6870_engine import DriverOption, DriverRegistry
from govee_h6870_engine.outputs import VirtualDriver


def open_panel(config):
    return VirtualDriver(config.options["width"], reverse=config.reverse)


drivers = DriverRegistry(builtins=())
drivers.register(
    "panel", open_panel, label="RGB panel",
    options=[DriverOption("width", "Panel width", "integer", minimum=1, maximum=256)],
)
```

Pass `drivers=drivers` to `EngineRuntime` with a fresh data directory and
`devices=[{"driver":"panel","device_id":"wall","options":{"width":64}}]`
in `RuntimeConfig`. To use this example with a browser, follow the
[server walkthrough](https://github.com/justinmahood/wavefront/blob/main/apps/server/README.md#register-a-custom-driver).

The running engine exposes immutable `runtime.drivers` descriptions without
calling factories or discovery providers. Each declared option accepts a
nonblank string, integer or boolean. The engine rejects unknown fields,
missing required fields and invalid values before calling the driver validator.
Use `options=[]` for a driver with no settings. Omit the declaration for drivers
that accept arbitrary JSON objects, including nested data. Keep private credentials
in the host. Persisted options are plain text.

## Display layouts

Use `DisplayLayout` to describe what a frame illuminates. A `point` has one
position, a `strip` connects positions in order and an `area` can contain
independent lights anywhere in a room. Pass one position per logical
pixel in frame order. The renderer uses x and y from −1 to 1 and height z
from 0 to 1. A strand without an explicit layout keeps the cone default.

```python
from govee_h6870_engine import DisplayLayout
from govee_h6870_engine.outputs import VirtualDriver

room = DisplayLayout("area", ((-1, 0, 0.3), (0, 1, 0.8), (1, 0, 0.3)))
output = VirtualDriver(3, display_layout=room)
```

Other drivers supply the layout in `DeviceCapabilities(display_layout=...,
pixel_count=...)`. The driver provides it again at startup. A saved camera
map on a calibration-capable driver takes priority. Clearing that map
restores the driver's positions. Snapshots expose `display_type` and the
map endpoint returns coordinates. Displays compose these same points and
preserve the frame ranges of the members.

## Camera support

A driver that supports camera scans can declare its address order with
`DeviceCapabilities(60, calibration_layout=CalibrationLayout.one_to_one(60))`.
Import both types from `govee_h6870_engine`. Implement `prepare_calibration`
and `write_calibration` to display raw scan frames before reversal. For paired
LEDs, supply one tuple of logical indices per address. For example,
`CalibrationLayout(3, ((0, 1), (2,)))` describes two addresses lighting three LEDs.
Displays can combine different layouts and lengths.

## Network inputs and HTTP

For network inputs, install `govee-h6870-bridges` alongside the standalone engine.
Starting with bridges 0.2, virtual and custom outputs need only the engine,
renderer and bridges. Keep the engine's `h6870` extra for Govee LAN devices.
For the HTTP server and browser UI, install the full
`govee-h6870[server]` distribution and use its `govee_h6870.engine` API.
Keep engine classes and their input types together within one installation.
See the [Python guide](https://github.com/justinmahood/wavefront/blob/main/docs/PYTHON.md)
for more examples.
