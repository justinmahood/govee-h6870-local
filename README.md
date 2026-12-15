<h1><img src="docs/images/wavefront-logo.png" alt="Wavefront logo" width="42" align="absmiddle">&nbsp; Wavefront</h1>

Wavefront is a spatial lighting platform that runs on your local network. Map lights in 3D, animate a single display or send a pulse of light across a space in time with your music. Run Wavefront on its own or connect it to Home Assistant.

Start with a virtual display, Govee H6870 strands or a [Philips Hue Entertainment area](docs/HUE.md). Hue support is experimental.

[Home Assistant](#run-with-home-assistant) · [Standalone setup](#run-standalone) · [Python libraries](#embed-the-engine-in-python) · [Documentation](docs/README.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)

**Already installed?** Keep your current app and integration. [Read the upgrade notes](docs/HOME_ASSISTANT.md#upgrading-an-existing-installation) before adding a repository.

[![Add the engine app repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjustinmahood%2Fwavefront) [![Open Wavefront in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=justinmahood&repository=wavefront&category=integration) [![Add the Wavefront integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=govee_h6870)

![Wavefront previewing a wave of color on a virtual tree, with brightness and effect controls](docs/images/wavefront.png)

*You can try this preview with [a virtual strand](#run-standalone). No lights, Home Assistant, or music server required.*

## What runs where

| What you want | How it works |
| --- | --- |
| A solid color or an onboard scene | Set power, brightness, RGB or white temperature (2000–9000 K) for the whole strand. Choose from **161 scenes** that run on the controller. |
| A custom animation | The engine renders RGB frames at 30 FPS by default. Start with a cone, [map the lights with a phone](docs/USER_GUIDE.md#map-a-tree), or combine strands into a single display. |
| One effect across lights | [Build a display](docs/USER_GUIDE.md#build-a-display) from individual lights or a calibrated tree. [Preview and play a wave](docs/USER_GUIDE.md#play-on-lights) on one display or across a space with Govee strands and Hue lights. |
| Music across displays | [Sync displays to Sendspin](docs/USER_GUIDE.md#sync-a-display-or-space-to-music). Choose a display or an entire space in Music Assistant. Send bass pulses from your tree to the rest of the lights at a speed you choose. |
| Music and announcements | Use Music Assistant via Sendspin, WLED AudioSync, or [Talking Tree](docs/HOME_ASSISTANT.md#talking-tree) with a speaker and a text-to-speech voice. |
| An external sequencer | Send DDP or Art-Net frames to the engine from tools such as xLights or LedFx. [Virtual WLED](docs/USER_GUIDE.md#connect-an-external-sender) lets WLED clients control the engine. |

**Govee H6870.** Each strand’s 250 LEDs use 243 independent addresses during LAN streaming because seven pairs near the ends share colors. Send the engine **250 RGB pixels** per H6870. It handles the [mapping](docs/PROTOCOL.md#datagram-size-and-pixel-mapping).

**Philips Hue (experimental).** Pair a Bridge for the [Home Assistant app](docs/HUE.md#home-assistant-app) or [standalone server](docs/HUE.md#start-a-hue-only-test). One Entertainment area supplies the bulbs and strip segments. Start from the Bridge positions, [scan with a phone](docs/USER_GUIDE.md#scan-an-area-with-your-phone) or [place the lights yourself](docs/USER_GUIDE.md#place-individual-lights). Wavefront saves the layout locally and leaves the Hue app settings alone.

> **Network access** — Keep the engine on a trusted LAN. Direct HTTP and WebSocket connections have no built-in authentication, even when you use Home Assistant Ingress.

## Run with Home Assistant

**Wavefront Engine** runs the lights and serves the Web UI. The optional **integration** adds entities and actions to Home Assistant. Use one engine to drive a given strand and point all clients at it.

1. **Start the engine.** On Home Assistant OS, [add this repository](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjustinmahood%2Fwavefront), install **Wavefront Engine**, and select **Start → Open Web UI**. With Home Assistant Container, [run the server separately](docs/STANDALONE.md#connect-from-another-host) and continue at step 2.

2. **Check your lights.** Enable **LAN Control** in the strand's settings in Govee Home. In the Web UI, open **Setup → Add lights**. Select **Discover LAN** or [add the strand by IP](docs/USER_GUIDE.md#connect-an-h6870). Turn on the strand and try a color. You can stop here if you only need the Web UI.

3. **Install the integration** [through HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=justinmahood&repository=wavefront&category=integration), then restart Home Assistant Core.

4. **Connect the integration.** [Add Wavefront](https://my.home-assistant.io/redirect/config_flow_start/?domain=govee_h6870). Use `http://localhost:8099` for the Home Assistant OS app or the [engine address reachable from Home Assistant](docs/HOME_ASSISTANT.md#choose-the-engine-url).

[Manual installation and automation examples](docs/HOME_ASSISTANT.md) · [App settings and ports](addon_h6870_engine/DOCS.md)

## Run standalone

Try the Web UI in a fresh directory with Python 3.11+ and Git. Clear any existing `H6870_IP` and `GOVEE_H6870_IP` overrides first. These commands use a POSIX shell, bind the UI to this computer and disable startup discovery and external sync listeners.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install "govee-h6870[server] @ git+https://github.com/justinmahood/wavefront.git"
govee-h6870-server --host 127.0.0.1 --data-dir ./demo-state \
  --no-discover --no-sendspin --no-wled --ddp-port 0 --artnet-port 0
```

Open [127.0.0.1:8099](http://127.0.0.1:8099). Under **Setup → Add lights**, choose **Virtual RGB**, enter **500** pixels and select **Add Device**. Return to **Wavefront** and open **Control → Effects → Wave** to reproduce the preview above. For layered effects, try the [Designer walkthrough](docs/PRESETS.md#try-a-starter-template). Stop the server with **Ctrl+C**.

For a physical strand, follow the [standalone guide](docs/STANDALONE.md). It covers Windows, connecting by IP, virtual-only installations, storage and Music Assistant.

## Embed the engine in Python

From a checkout, install just the renderer and engine into a fresh Python environment. The example streams a double helix to 37 virtual pixels and verifies that the original color returns.

```bash
python -m pip install ./packages/rendering ./packages/engine
python examples/standalone_engine.py
```

| Choose a component | Use it to |
| --- | --- |
| [Control](packages/govee-h6870-control/README.md) | Discover an H6870, send LAN commands, encode scenes or use optional BLE. |
| [Hue area control](packages/hue-control/README.md) | Pair a Philips Hue Bridge, inspect Entertainment areas and send RGB frames. |
| [Rendering](packages/rendering/README.md) | Generate RGB frames from geometry, audio and presets using the standard library. |
| [Engine](packages/engine/README.md) | Manage devices, groups, timing, storage and [custom drivers](docs/ARCHITECTURE.md#register-an-application-driver). |
| [Bridges](packages/bridges/README.md) | Add DDP, Art-Net, WLED and Sendspin to an embedded engine. |
| [Server](apps/server/README.md) | Host the REST API, WebSockets and browser UI in the bundled application. |

[Python examples](docs/PYTHON.md) · [HTTP and WebSocket API](docs/API.md) · [CLI tools](apps/cli/README.md) · [Architecture](docs/ARCHITECTURE.md) · [Contributing](CONTRIBUTING.md)

This is an unofficial community project. Govee does not sponsor or support it. [MIT license](LICENSE).
