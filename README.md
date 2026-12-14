# govee-h6870-local

Control Govee H6870 Christmas Sparkle String Lights over your LAN using the stock controller. Set power, brightness, RGB, and white temperature on *each bulb individually*, or choose from 161 bundled scenes that run on the strand. The engine can also stream its own animations, react to Music Assistant, or accept frames from tools such as LedFx and xLights.

Enable **LAN Control** in the Govee Home app under the device settings before you start. The engine uses the local network for subsequent control. This is an unofficial project.

## Run with Home Assistant

1. [Add the engine repository](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjustinmahood%2Fgovee-h6870-local), then install and start **Govee H6870 Local Engine**.
2. Open the add-on's Web UI. If your strand is missing, enter its IP under **3D Map & Setup** or in the add-on's [device configuration](addon_h6870_engine/DOCS.md#static-devices-example).
3. To use the strand in Home Assistant automations, [install Govee H6870 Local through HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=justinmahood&repository=govee-h6870-local&category=integration), then restart Home Assistant Core.
4. [Add the integration](https://my.home-assistant.io/redirect/config_flow_start/?domain=govee_h6870). Use `http://localhost:8099` if the add-on runs on the same host, or the engine's LAN address and port if it runs elsewhere.

The engine add-on includes the Web UI. The HACS integration adds [Home Assistant entities and actions](docs/HOME_ASSISTANT.md).

## Run standalone

Requires Python 3.11 or newer. The following starts the Web UI on the local machine with external sync listeners disabled.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install "govee-h6870[server] @ git+https://github.com/justinmahood/govee-h6870-local.git"
govee-h6870-server --host 127.0.0.1 --data-dir ./state \
  --no-sendspin --no-wled --ddp-port 0 --artnet-port 0
```

Open [localhost:8099](http://localhost:8099). If discovery fails, add the strand by IP in the Web UI or start the engine with `--ip 192.168.1.50` using your strand's address. Run `govee-h6870-server --help` for bind addresses and bridge options. Install `[server,sendspin]` and omit `--no-sendspin` to use Music Assistant's Sendspin connection.

The same options work with `python -m govee_h6870.server`. To host the [aiohttp application](docs/ARCHITECTURE.md#server-application) yourself, import `create_app` from `govee_h6870.server`. The previous `govee_h6870.engine.server` module still works for existing launch scripts and imports.

For a virtual-only server, use a fresh data directory and add `--builtin-drivers virtual`
to the command above. This disables Govee LAN registration, discovery and the
onboard catalog. The bridges have their own settings. See
[driver selection](docs/ARCHITECTURE.md#select-built-in-drivers) for other configurations.

Virtual WLED keeps its MAC in `wled_identity.json` across strand changes. If you already paired a client, [save the previous MAC before upgrading](docs/ARCHITECTURE.md#virtual-wled) to avoid rediscovery.

Keep engine and bridge ports on a trusted network. The engine's direct HTTP and WebSocket listeners have no built-in authentication, including when the Home Assistant sidebar uses Ingress.

## Use the Web UI

| Tab | What you can do |
| --- | --- |
| **Control** | Set color or white temperature, choose a streaming effect, or select which live inputs can take over. |
| **Scenes** | Browse the offline catalog and adjust speed or colors on supported scenes. |
| **Designer** | Build and preview layered effects, test them with synthetic or live audio, and import or export presets. |
| **3D Map & Setup** | Register a device, inspect the default cone model, capture a camera map, or export an xLights model. |

To try an effect without hardware, open **3D Map & Setup**, choose **Virtual RGB**, enter a pixel count (1–4096) and click **Add Device**. Under **Control**, turn the strand on and choose a color or stream. The preview strip shows its displayed pixels. You can add it to a group with physical strands and select it again to inspect its part of the running effect.

The **Add a device** form lists the drivers enabled by the server. For an
[application driver](docs/ARCHITECTURE.md#register-an-application-driver), enter
a stable device ID and the requested settings. Drivers without a field declaration
accept a JSON object. The server stores these settings in plain text, so keep
credentials out of the form.

For camera capture from a phone, open the Web UI over HTTPS, for example through Home Assistant Ingress on an HTTPS Home Assistant instance. To prevent automatic takeover while mapping, select **Off (Manual)** under **Live Sync Priority** on each strand. Turning Live Sync off on a group only pauses unified music for that group. Its members can still follow other groups or direct inputs.

See [Music Assistant and external sync](addon_h6870_engine/DOCS.md#music-assistant-and-external-sync) for source selection, pairing, and ports.

## Use the Python library or CLI

For direct device control, install the [standalone library](packages/govee-h6870-control/README.md) from a checkout. It includes LAN discovery, Razer streaming and the onboard scene catalog. Bluetooth support is available with `"./packages/govee-h6870-control[ble]"`.

```bash
python -m pip install ./packages/govee-h6870-control
```

To play a scene on a strand with a known IP, use the following Python code.

```python
from govee_h6870_control import GoveeLanClient, SceneCatalog, build_scene_frames

scene = SceneCatalog().find("Classic Christmas")
if scene is None:
    raise LookupError("Scene unavailable")
with GoveeLanClient("192.168.1.50") as client:
    client.set_power(True)
    client.send_pt_real(build_scene_frames(scene))
```

The full `govee-h6870` package still provides these functions through `from govee_h6870 import ...` alongside the renderers. Existing users can keep their installation. The CLI scripts run directly from a checkout. Existing `python3 cli/…` commands still work.

```bash
python3 apps/cli/probes/probe_lan.py discover
python3 apps/cli/scenes.py list --category Festival
python3 apps/cli/scenes.py --ip 192.168.1.50 play "Classic Christmas"
python3 apps/cli/tree_3d.py export-xlights --out ./tree.xmodel
```

See the [CLI scripts](apps/cli/) for animation, DDP, and BLE commands. The direct-control scripts send commands to the strand themselves. Stop any engine stream to that strand before using them.

## Embed the engine in Python

With Python 3.11 or later, you can install the [standalone engine](packages/engine/README.md) with just the rendering library for virtual and custom drivers. This gives an application device management, effects, groups, calibration and live inputs without the web server, browser assets or network bridges.

```bash
python -m pip install ./packages/rendering ./packages/engine
python examples/standalone_engine.py
```

For Govee LAN control, use `govee-h6870-engine[h6870]` in your requirements. From a checkout, run `python -m pip install ./packages/govee-h6870-control ./packages/rendering "./packages/engine[h6870]"`. The engine detects an existing control installation at import time. The full application and Home Assistant add-on continue to include it.

The [standalone example](examples/standalone_engine.py) feeds a double helix into a virtual strand, then releases the input and checks that the manual color returns. For a minimal offline setup, use a fresh directory and disable discovery.

```python
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from govee_h6870_engine import EngineRuntime, RuntimeConfig


async def main() -> None:
    with TemporaryDirectory() as directory:
        config = RuntimeConfig(
            data_dir=Path(directory),
            auto_discover=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 37}],
        )
        async with EngineRuntime(config) as engine:
            desk = engine.devices["desk"]
            await desk.command({"rgb": [20, 40, 60], "brightness": 50})
            print((await desk.virtual_frame())[0])  # (10, 20, 30)


asyncio.run(main())
```

The full application (`python -m pip install .`) provides the same API through `from govee_h6870.engine import EngineRuntime, RuntimeConfig`. Existing applications can keep that import. See [component boundaries](docs/ARCHITECTURE.md#component-boundaries) when using both distributions in one environment.

Discovery is enabled by default. A reused data directory can also contain physical devices. See the [headless Python API](docs/ARCHITECTURE.md#headless-python-api) for effects, saved groups, [state subscriptions](docs/ARCHITECTURE.md#subscribe-to-state-updates) and shutdown behavior.

Applications can [supply live audio features](docs/ARCHITECTURE.md#supply-live-audio) or [send logical RGB frames](docs/ARCHITECTURE.md#supply-rgb-frames) through the runtime. The engine applies the same priorities and output limits used by its network bridges.

To build a camera mapper outside the Web UI, use [fixed-angle captures](docs/ARCHITECTURE.md#calibrate-from-fixed-camera-angles) or [live video](docs/ARCHITECTURE.md#calibrate-from-live-video). Your application supplies detected pixel positions. The engine controls the lights, reconstructs the layout and saves the map.

### Add network inputs to an embedded engine

The [standalone bridges](packages/bridges/README.md) add DDP, Art-Net, WLED and Sendspin without the application server or Home Assistant. Install them alongside the standalone engine from the repository root.

```bash
python -m pip install ./packages/rendering ./packages/engine ./packages/bridges
```

From bridges 0.2 onward, this installation supports virtual and custom drivers. For Govee LAN devices, include `./packages/govee-h6870-control` and use `"./packages/engine[h6870]"` for the engine as shown above. The bundled application and Home Assistant add-on continue to include the driver.

Use `BridgeServices(engine, BridgeConfig(ddp_port=4048))` from `govee_h6870_bridges` for DDP alone. A new `BridgeConfig()` leaves listeners disabled. Enter the service's `running()` context inside the engine context. See the [bridge example and optional dependencies](packages/bridges/README.md).

### Connect another RGB output

The [external driver example](examples/rgb_output.py) registers a five-pixel RGB strip through the public [driver registry](docs/ARCHITECTURE.md#register-an-application-driver). Run `python -E -P examples/rgb_output.py` with either wheel installed. It uses the bundled engine if both are installed. It writes to an in-memory binary stream and checks the exact pixel bytes after dimming.

## Render without a controller

Install the [standalone renderer](packages/rendering/README.md) from a checkout to use spatial effects, audio visualizers, Designer presets and xLights export in your own Python program. It runs on the standard library and accepts layouts of any positive size.

```bash
python -m pip install ./packages/rendering
```

Import `govee_h6870_rendering` in that installation. The full package includes the same code as `govee_h6870.rendering`. The [offline example](docs/ARCHITECTURE.md#rendering-and-outputs) renders a 37-pixel double helix into memory and shows how to supply your own output.

## More documentation

- [Home Assistant entities and actions](docs/HOME_ASSISTANT.md)
- [Add-on configuration, ports, and sync setup](addon_h6870_engine/DOCS.md)
- [Designer and preset reference](docs/PRESETS.md)
- [Engine architecture and API](docs/ARCHITECTURE.md)
- [LAN and BLE protocol notes](docs/PROTOCOL.md)
- [Development and testing](CONTRIBUTING.md)
