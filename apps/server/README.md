# Lighting server

The [server package](src/server/) owns HTTP routes, WebSocket sessions and [browser assets](src/server/static/). The repository root builds it as `govee_h6870.server`. The [Home Assistant app](../../addon_h6870_engine/DOCS.md) runs this same distribution.

## Run from a checkout

Run these commands from the repository root in a Python 3.11+ environment.

```bash
python -m pip install -e ".[server]"
govee-h6870-server --help
```

Follow the [virtual tree walkthrough](../../docs/STANDALONE.md#try-a-virtual-tree) for a complete configuration. Both `python -m govee_h6870.server` and the legacy `python -m govee_h6870.engine.server` use the same application factory.

## Register a custom driver

A Python host can supply its own registry. This example registers an RGB panel that uses memory for output. The server advertises the **Panel width** field to the Web UI, validates it before opening a device and saves it with the device configuration. Use an empty data directory and stop any other server on port 8099 first.

```python
from pathlib import Path

from aiohttp import web
from govee_h6870.engine import DriverOption, DriverRegistry, EngineConfig
from govee_h6870.outputs import VirtualDriver
from govee_h6870.server import create_app


def open_panel(config):
    return VirtualDriver(config.options["width"], reverse=config.reverse)


drivers = DriverRegistry(builtins=())
drivers.register(
    "panel", open_panel, label="RGB panel",
    options=[DriverOption("width", "Panel width", "integer", minimum=1, maximum=256)],
)
config = EngineConfig(
    data_dir=Path("./panel-state"), auto_discover=False,
    sendspin_enabled=False, wled_enabled=False, ddp_port=0, artnet_port=0,
)
web.run_app(create_app(config, drivers=drivers), host="127.0.0.1", port=8099)
```

Save the example as `panel.py` and run `python panel.py`. Open [the driver catalog](http://127.0.0.1:8099/api/drivers) and look for `panel`. In [Wavefront](http://127.0.0.1:8099), choose **Setup → Add lights → RGB panel**, enter `wall` for the device ID and `64` for **Panel width**, then choose **Add Device**. You can also register the same panel with one request.

```bash
curl -fsS http://127.0.0.1:8099/api/devices -H 'Content-Type: application/json' \
  -d '{"driver":"panel","device_id":"wall","options":{"width":64}}'
```

The response includes a device with 64 pixels. Its registered driver is `panel`. The frame inspection endpoint is reserved for devices registered as `virtual`. Supply the same registry on every restart. To connect real hardware, [adapt the RGB driver](../../docs/EXTENDING.md#add-a-driver) and [give its outputs positions](../../docs/EXTENDING.md#give-the-lights-positions).

## Change the server

Keep browser URLs relative for Home Assistant Ingress. Run `node --test tests/test_*.js` and the [application checks](../../CONTRIBUTING.md) after changing assets or routes.

[REST and WebSockets](../../docs/API.md) · [Application lifecycle](../../docs/ARCHITECTURE.md#server-application) · [Driver contracts](../../docs/ARCHITECTURE.md#register-an-application-driver)
