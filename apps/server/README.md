# Lighting server

The [server package](src/server/) owns HTTP routes, WebSocket sessions and [browser assets](src/server/static/). The repository root builds it as `wavefront.server`. The [Home Assistant app](../../addon_wavefront/DOCS.md) runs this same distribution.

## Run from a checkout

Run these commands from the repository root in a Python 3.11+ environment.

```bash
python -m pip install -e ".[server]"
wavefront-server --help
```

Follow the [virtual tree walkthrough](../../docs/STANDALONE.md#try-a-virtual-tree) for a complete configuration. Both `python -m wavefront.server` and the legacy `python -m wavefront.engine.server` use the same application factory.

## Review the new Control page

Open `/next` on a running server. **Control now writes to the connected engine.** Use a separate [virtual tree](../../docs/STANDALONE.md#try-a-virtual-tree) for experiments. The launch, Home and Advanced routes are unchanged. Select a display or Space from the heading or the desktop list. Copy the URL to reopen the same full target ID, for example `/next?target=device%3Atree`.

Start an effect on a Space and open one member. **View Space** follows the current owner. Back returns to the selected display. **Take over display** reviews which playback will end before starting a separate effect. Returning to the Space offers the inverse review. **Music effects** changes the destination’s saved preferences and can also change a song’s current effect. It leaves the music transport and visibility settings alone.

Open **Effects** to play an effect immediately. Switch to **Music effects** to choose what runs when Music Assistant sends music to this display or Space. With music playing, a choice applies to this song and future music. Control opens on Music effects when the selected destination is already playing music. The tabs stay put when playback changes. Switching tabs leaves playback alone and remembers your place in each list for the selected display or Space. Choosing an effect highlights its tile in place.

The grid and search list only audio-reactive effects. **Ignore music** keeps the destination connected to Music Assistant and leaves its lights alone. Selecting it mid-song releases that destination and lets interrupted playback resume. Select a music effect to respond again, including during the current song. Each display and Space has its own choice. Ignoring a display still lets a Space containing it control those lights.

On a phone, tap the map to expand it and **Adjust** to change the selected effect’s settings. On a wide screen, the settings sit beside the catalog. A slider sends one change on release. **Undo** is available for reversible brightness and effect changes while the target and playback still match. A removed selection stays unavailable until you choose another one.

**Virtual output** uses sampled RGB frames from up to four virtual devices. **Saved layout** shows geometry only, including for physical devices and when reduced motion is enabled. The map uses the latest saved coordinates. A running program can still have earlier placements or membership.

**Facing angle** turns directional effects on the selected target. In **Music effects**, raise **Sensitivity** to react to quieter passages or raise **Smoothing** to soften changes in level. These controls save on release. A Space has its own tuning. Editing it keeps the song and playback session running.

**Edit a copy** opens Library. Pick a palette and speed, rotate the private preview and save a look. Only **Use on** changes the named target. The separate Designer tool has an explicit live output switch for testing layered presets. Changing its destination turns that switch off.

**Maps & devices** contains discovery, registration, camera mapping, display building, Space placement, diagnostics, music destinations and input settings. Inspecting another device here leaves the Control selection intact. A [separate Home Assistant panel](../panel/README.md) can host the same client while the original app continues running.

Run `node --test tests/test_current*.js tests/test_device_ui.js` for ownership, writes, reconnect, geometry and ingress checks. Install Chrome or set `CHROME_BIN` to include the browser journeys. See [the migration checklist](../../docs/UI_MIGRATION.md) for coverage and remaining work.

## Register a custom driver

A Python host can supply its own registry. This example registers an RGB panel that uses memory for output. The server advertises the **Panel width** field to the Web UI, validates it before opening a device and saves it with the device configuration. Use an empty data directory and stop any other server on port 8099 first.

```python
from pathlib import Path

from aiohttp import web
from wavefront.engine import DriverOption, DriverRegistry, EngineConfig
from wavefront.outputs import VirtualDriver
from wavefront.server import create_app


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
