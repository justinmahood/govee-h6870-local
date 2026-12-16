<h1><img src="docs/images/wavefront-logo.png" alt="" width="42" align="absmiddle">&nbsp; Wavefront</h1>

**Wavefront is a hardware-independent lighting platform that runs on your local network.** Combine lights from different brands into **virtual displays**, arrange those displays in **3D spaces**, and play a single effect across them all. You can extend Wavefront with your own hardware drivers and 2D or 3D effects.

[Mix Govee and Hue](docs/USER_GUIDE.md#combine-govee-and-hue) · [Try the demo](#run-standalone) · [Home Assistant](#run-with-home-assistant) · [Supported lights](#supported-lights) · [Add drivers and effects](docs/EXTENDING.md) · [API and Python](#build-with-wavefront) · [Docs](docs/README.md)

**Using Home Assistant?** Run Wavefront Engine as an app on Home Assistant OS or on a separate host. The optional [HACS integration][wavefront-hacs] lets you control a whole display as one light in dashboards and automations. [Upgrade notes](docs/HOME_ASSISTANT.md#upgrading-an-existing-installation)

[![Add the engine app repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)][wavefront-app] [![Add the Wavefront integration](https://my.home-assistant.io/badges/config_flow_start.svg)][wavefront-integration]

**Using Music Assistant?** [Link a display or 3D space to a speaker or playback group](docs/USER_GUIDE.md#choose-lights-from-music-assistant) through Sendspin. Choose **Bass Pulse** to send each beat across the room or **Album Pulse** to light it in colors from the album cover.

## The Wavefront stack

![The Wavefront UI, Home Assistant and WLED JSON clients control lights and select effects. WLED AudioSync and Music Assistant feed visualizers. Rendered effects and external frames from xLights or LedFx share per-device frame delivery. Power, brightness and solid color use separate driver commands.](docs/images/wavefront-stack.svg)

Your own apps can use the same [documented REST and WebSocket API](docs/API.md) as the Wavefront UI and the Home Assistant integration.

For an xLights show, [export the layout from Wavefront](docs/MAPPING.md#export-or-reset-a-map), build your sequence in xLights and [send the finished frames back](docs/USER_GUIDE.md#connect-an-external-sender) over DDP. The same drivers handle incoming frames and Wavefront’s own effects.

[Explore the connections](docs/ARCHITECTURE.md#the-wavefront-stack) · [Open the full-size diagram](docs/images/wavefront-stack.svg)

## One set of lights, two ways to use it

Line a bookcase with a Govee H6870 strand and put a [Philips Hue lamp](docs/HUE.md) on either side. A wave of color can travel from the left lamp, across the LEDs on the shelves, to the right lamp. Wavefront renders the whole effect on one clock. Its drivers send the right colors to the Govee controller and the Hue Bridge.

- **One virtual display.** Save the strand’s 250 logical pixels and the two Hue bulbs as **Bookcase**. All 252 points share one layout. Choose one effect, palette and speed for the whole bookcase.
- **Three displays in a space.** Keep the lamps and strand separate. Place them in **Living room** at their actual distances in meters. Run a room-wide music visualizer, then switch to a slow animation on the shelves while the lamps stay warm white.

You can [save both arrangements](docs/USER_GUIDE.md#combine-govee-and-hue) and switch between them without rewiring or pairing the lights again. **Bookcase** can also join other displays in a larger space. Philips Hue support is experimental.

## What you can do with Wavefront

Design effects on your phone, sync a room to music or trigger scenes from Home Assistant. The engine keeps playing when you close the browser. You can also control it over HTTP or embed it in a Python application.

| Use case | How it works |
| --- | --- |
| **Make a room follow the music** | Link the room to a [Music Assistant speaker](docs/USER_GUIDE.md#choose-lights-from-music-assistant) through Sendspin. Send bass pulses outward from the speaker, spread low to high frequencies across the room, or use colors from the album cover. |
| **Light a garden path** | Place the porch lights and path lamps in a [shared space](docs/USER_GUIDE.md#arrange-a-space). Set Wave to 1 m/s. A lamp three meters to the right picks up the same color three seconds later. |
| **Automate the evening lights** | Have [Home Assistant](docs/HOME_ASSISTANT.md#entities) set a strand to warm white at sunset. Start a custom effect when guests arrive and [stop it](docs/HOME_ASSISTANT.md#actions) to return to warm white. |
| **Design a custom effect** | In [Effect Designer](docs/PRESETS.md), layer sparkles over a slow gradient and make them brighter on each bass hit. Try it with a sample beat, then export the preset to share it. |
| **Map a holiday display** | Wrap two strands around a tree and [scan them together with a phone](docs/MAPPING.md#map-a-tree). Rings can climb the tree by height even where the strands cross. Add a [spoken announcement](docs/HOME_ASSISTANT.md#talking-tree) that animates a face on the tree. |
| **Run an existing light show** | [Export the map to xLights](docs/MAPPING.md#export-or-reset-a-map) and send RGB frames to Wavefront over DDP. The engine also accepts [Art-Net, WLED AudioSync and WLED JSON commands](docs/USER_GUIDE.md#connect-an-external-sender). |

## Run standalone

Try the [listening room](examples/listening_room.py) without hardware, Home Assistant or a music server.

![Wavefront’s Control screen showing one continuous teal, violet and pink wave across two speaker outlines and a wall of LEDs shaped like a sound wave](docs/images/listening-room.png)

*The listening room demo simulates three controllers and 1,089 pixels. One wave travels across the left speaker, the LED wall and the right speaker.*

These commands use Git and Python 3.11+ on macOS or Linux. On [Windows](docs/STANDALONE.md#install-from-a-checkout), follow the PowerShell installation steps and run the last command below. If you already have a checkout, start at the `venv` step in its root directory.

```bash
git clone https://github.com/justinmahood/wavefront.git
cd wavefront
python3 -m venv .venv
source .venv/bin/activate
python -m pip install ".[server]"
python examples/listening_room.py
```

1. Open [Wavefront](http://127.0.0.1:8099). Tap the display name at the top of **Control** and choose **Listening room** under **Spaces**.
2. Choose **Wave**. For the colors in the screenshot, open the sliders beside **Play on lights**, tap the palette and choose **Aurora**. Press **Play on lights**, then **Stop**.
3. Open **Music → 3D Spectrum** to preview a sample beat. Switch to **LED wall** and select **3D Spectrum** again to see how the frequencies fit a smaller area. The demo uses sample audio even with Sendspin disabled.
4. Return to **Control** and play **Rings** on **LED wall**. Switch to **Left speaker** and play **Spin**. [Stop either animation](docs/USER_GUIDE.md#play-on-lights) and the other keeps running.

The demo uses virtual lights on this computer. **Ctrl+C** stops the server and discards the temporary room. Next, try the [500-pixel virtual tree](docs/STANDALONE.md#try-a-virtual-tree) with the [API walkthrough](docs/API.md#try-the-api-without-hardware), or connect [Govee](docs/STANDALONE.md#connect-a-physical-strand) or [Hue](docs/HUE.md) lights.

## Run with Home Assistant

**Wavefront Engine** runs the lights and serves the Web UI. The optional **Wavefront integration** adds Home Assistant entities and actions. Run one engine for the lights you want to coordinate.

**Already using Govee H6870 Local or Wavefront?** [Check the upgrade notes](docs/HOME_ASSISTANT.md#upgrading-an-existing-installation) before adding a repository or replacing a display.

1. On Home Assistant OS, [add the app repository][wavefront-app], install **Wavefront Engine** and choose **Start → Open Web UI**. With Home Assistant Container, [run the engine separately](docs/STANDALONE.md#connect-from-another-host).
2. In **Setup → Add lights**, [connect an H6870](docs/USER_GUIDE.md#connect-an-h6870), [select paired Hue lights](docs/HUE.md#choose-individual-lights) or [add a virtual tree](docs/USER_GUIDE.md#add-a-virtual-tree). Try **Control → Color → Set color**.
3. For automations, [download Wavefront through HACS][wavefront-hacs] and restart Home Assistant Core. [Add the integration][wavefront-integration] using `http://localhost:8099` for the same-host app or [the engine URL reachable from Core](docs/HOME_ASSISTANT.md#choose-the-engine-url).

[wavefront-app]: https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjustinmahood%2Fwavefront
[wavefront-hacs]: https://my.home-assistant.io/redirect/hacs_repository/?owner=justinmahood&repository=wavefront&category=integration
[wavefront-integration]: https://my.home-assistant.io/redirect/config_flow_start/?domain=govee_h6870

[Installation and automations](docs/HOME_ASSISTANT.md) · [App settings and ports](addon_h6870_engine/DOCS.md)

> **Network access** — Keep the engine on a trusted LAN. Its direct HTTP and WebSocket endpoints accept commands without authentication, including when you use Home Assistant Ingress.

## Supported lights

Wavefront’s drivers translate the same RGB effects for each lighting platform. [Add a driver](docs/EXTENDING.md#add-a-driver) to bring another controller into a space. Give its outputs stable IDs to mix individual pixels with other lights in a virtual display. Hardware-specific features such as onboard scenes stay with the devices that support them.

| Lights | Capabilities |
| --- | --- |
| [Govee H6870](docs/USER_GUIDE.md#connect-an-h6870) | Set RGB or 2000–9000 K white, play 161 scenes on the controller or stream effects over LAN. Send 250 RGB pixels per strand. Wavefront handles the [seven shared pairs](docs/PROTOCOL.md#datagram-size-and-pixel-mapping). |
| [Philips Hue](docs/HUE.md) (experimental) | Choose compatible color bulbs and single-channel strips by name. Each light is one point. Wavefront manages Entertainment streaming on the Bridge. |
| [Virtual RGB](docs/USER_GUIDE.md#add-a-virtual-tree) | Try layouts, effects and integrations with 1–4096 pixels per device. |

## Build with Wavefront

### Add drivers and effects

An effect chooses a color for each point. A driver knows how to send those colors to a controller. You can [extend either side independently](docs/EXTENDING.md). A new panel can play the existing effects, and a new effect can travel across that panel, a Govee strand and Hue lamps in the same space.

- **Connect new hardware.** [Register a Python driver](docs/EXTENDING.md#add-a-driver), describe its layout and expose its settings in **Add lights**. The [RGB driver example](examples/rgb_output.py) checks the bytes it sends without a physical controller.
- **Create a shareable effect.** [Import a preset](docs/EXTENDING.md#build-an-effect-in-designer) in Effect Designer, change how it moves and save it on the engine. No code required.
- **Write a 2D or 3D effect.** [Compare a diagonal sweep with a spherical ripple](docs/EXTENDING.md#write-a-2d-or-3d-effect) on the same four lights. Run the [Python example](examples/custom_effects.py) and learn how to [add both to the effect picker](docs/EXTENDING.md#add-an-effect-to-the-picker).

### Control a running engine

Use the [REST API](docs/API.md#try-the-api-without-hardware) to register lights, arrange a space, preview frames and start playback. Subscribe to [WebSocket events](docs/API.md#websocket-events) to keep a dashboard up to date.

### Embed the engine in Python

Run the engine inside your own program and feed it [audio features](docs/PYTHON.md#supply-live-audio) or [raw RGB frames](docs/PYTHON.md#supply-rgb-frames). To try it, install the renderer and engine in a fresh environment from the checkout.

```bash
python -m pip install ./packages/rendering ./packages/engine
python examples/standalone_engine.py
```

The example renders a double helix on 37 virtual pixels and verifies that the original color returns. Continue with the [Python guide](docs/PYTHON.md), [package overview](docs/ARCHITECTURE.md#component-boundaries) or [spatial rendering guide](docs/SPATIAL.md).

[Troubleshooting](docs/TROUBLESHOOTING.md) · [CLI tools](apps/cli/README.md) · [Roadmap](docs/ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)

Wavefront is an unofficial community project. Govee does not sponsor or support it.
