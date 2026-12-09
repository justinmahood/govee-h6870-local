# govee-h6870-local

> Unofficial community project; not affiliated with or supported by Govee.

[![Add Add-on Repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjustinmahood%2Fgovee-h6870-local)
[![Open repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=justinmahood&repository=govee-h6870-local&category=integration)
[![Add Integration in Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=govee_h6870)

Local LAN and BLE control for the Govee H6870 (*Christmas Sparkle String Lights*, 250 RGBWIC UNI-IC LEDs) using the stock controller, with no cloud or Govee app required.

Docs: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | [docs/PRESETS.md](docs/PRESETS.md) | [docs/PROTOCOL.md](docs/PROTOCOL.md)

## Quickstart

Before starting, enable **LAN Control** once for your H6870 in the Govee app (or via `cli/ble.py`).

### Home Assistant (Add-on + HACS)

1. **Add the add-on repository** using the first button above (or **Settings -> Apps (Add-ons) -> Store -> Repositories** -> `https://github.com/justinmahood/govee-h6870-local`), then install and start **Govee H6870 Local Engine** with **Start on boot** and **Show in sidebar** enabled.
   - If another Govee integration binds UDP `4002`, set a static device IP under **Configuration**:
     ```yaml
     devices:
       - ip: <DEVICE_IP>
         name: Christmas Tree
     ```
2. **Install the integration** using the HACS button above (or copy `custom_components/govee_h6870` to `/config/custom_components/govee_h6870`) and restart Home Assistant.
3. **Add the integration** using the third button above (or **Settings -> Devices & Services -> Add Integration -> Govee H6870 Local**) with the default URL `http://localhost:8099`.
4. *(Optional)* **Pair Music Assistant:** copy the `SP:0...` pairing token from the sidebar panel into Music Assistant, then group `Christmas Tree Lights` with your active speaker(s).

### Standalone Server (macOS, Linux, Raspberry Pi, Docker)

```bash
pip install "govee-h6870[server] @ git+https://github.com/justinmahood/govee-h6870-local.git"
govee-h6870-server --port 8099 --data-dir ./state --no-sendspin
```

Or with Docker:

```bash
docker build -f addon_h6870_engine/Dockerfile -t govee-h6870-engine .
docker run --network host -v h6870_data:/data govee-h6870-engine
```

Open `http://localhost:8099` for the Web UI, 3D Camera Mapper, and Virtual WLED (`:80/json` + mDNS) / DDP (`4048`) endpoints.

### Python Library Only (No Server, No Home Assistant)

```bash
pip install "git+https://github.com/justinmahood/govee-h6870-local.git"
```

```python
from govee_h6870 import GoveeLanClient, SceneCatalog, build_scene_frames, discover

devices = discover()
client = GoveeLanClient(devices[0].ip)
scene = SceneCatalog().find("Classic Christmas")
client.set_power(True)
client.send_pt_real(build_scene_frames(scene))
```

## Features

- Real-time streaming up to 50 FPS over LAN UDP (`razer` protocol with 250-to-243 physical LED mapping)
- All 161 built-in H6870 scenes offline over LAN UDP (`ptReal`), including custom palette and speed patching for `type=5` scenes
- Native RGBWIC white temperature (`2000K-9000K`) and hardware brightness scaling during streaming
- Music Assistant audio sync via Sendspin (`visualizer@v1` + `color@v1`, dB-linear 16-band log spectrum, pink-noise EQ, beats/downbeats, album colors) or WLED AudioSync V2 (`UDP 11988`), driving 12 built-in 3D/2D visualizers
- Virtual WLED controller (`:80/json` + mDNS) and DDP (`4048`) / Art-Net (`6454`) receiver for LedFx, xLights, Hyperion, and WLED apps
- Interactive **Visualizer Designer** (layered JSON presets with 10 generators, 5 blend modes, audio/LFO modulators, live 3D preview, and synthetic beat test bench)
- 3D cone spiral, multi-angle phone camera mapper, interactive 3D preview, and xLights `.xmodel` / `.json` export
- Direct encrypted BLE support (`e7 01`/`e7 02` AES-ECB+RC4 handshake, 250-LED `a4` DIY uploads, capture decryptor)

## Architecture

`govee_h6870` separates the stdlib-only core library from the optional server, protocol bridges, and Home Assistant packaging:

```mermaid
flowchart TB
    C["Consumers: Python/CLI, Web UI, Home Assistant, Music Assistant, LedFx / xLights"]
    B["Bridges: HTTP/WS (:8099), Sendspin (:8927), Virtual WLED (:80 / 11988), DDP/Art-Net (4048 / 6454)"]
    E["Engine: EngineConfig/CLI, FrameArbiter (priority leases), DeviceManager (pub/sub + atomic /data)"]
    L["Core Library (stdlib only): protocol/ (LAN + BLE), scenes/ (161 offline), effects/ (3D + 12 audio visualizers)"]
    H["Hardware: Govee H6870 (250 RGBWIC LEDs, LAN UDP :4001 / :4003)"]
    C --> B --> E --> L --> H
    C -. "direct Python import" .-> L
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full diagram, dependency table, and source arbitration rules.

## Repository Layout

```text
govee-h6870-local/
├── pyproject.toml                  # Python package `govee-h6870` (extras: server, sendspin, ble)
├── repository.yaml                 # Home Assistant Add-on repository manifest
├── hacs.json                       # HACS integration manifest
├── govee_h6870/                    # Standalone Python library (no HA imports, PEP 561 typed)
│   ├── py.typed
│   ├── protocol/                   # lan.py (stdlib LAN/razer/ptReal), ble.py (optional BLE)
│   ├── scenes/                     # catalog.py + scenes_h6870_raw.json (161 offline scenes)
│   ├── effects/                    # spatial.py (3D map/xmodel/11 streams), audio.py (12 visualizers), composer.py
│   ├── bridges/                    # ddp.py, wled.py (:80 + mDNS + AudioSync V2), sendspin.py
│   └── engine/                     # config.py, arbiter.py, presets.py, device_manager.py, server.py, static/
├── addon_h6870_engine/             # HA Add-on Docker wrapper (config.yaml, build.yaml, Dockerfile)
├── custom_components/govee_h6870/  # Thin HACS integration (REST + WebSocket push)
├── cli/                            # Standalone CLI scripts importing `govee_h6870`
├── scripts/                        # deploy_ha.sh, start_ledfx.sh
├── docs/                           # ARCHITECTURE.md, PRESETS.md, PROTOCOL.md
├── exports/                        # Govee_H6870_Tree_3D.xmodel
└── tests/                          # test_addon.py, test_architecture.py, test_composer.py
```

## Home Assistant Details

Each configured H6870 strand exposes:

- `light.*`: power, brightness, RGB, Kelvin (`2000K-9000K`), and effect picker (`Off`, 3D/2D streams, built-in scenes)
- `select.*`: `Palette`, `Built-in Scene (All 161)`, `Live Sync Priority`, `Music Visualizer`
- `number.*`: `Effect Speed` (`0-100`), `Stream FPS` (`10-50`), `Music Sensitivity` (`10-300%`), `Music Smoothing` (`0-95%`), `Music Sync Latency` (`-500..2000 ms`)
- `sensor.*`: `Active Mode`, `DDP Stream FPS`, `Music Assistant Sync`
- Services: `govee_h6870.play_scene`, `govee_h6870.play_custom_scene`, `govee_h6870.discover`

**Music Assistant modes:**
- **Sendspin (Clock + Art)** (default): connects to `ws://localhost:8927/sendspin`, renders 12 visualizers at 40 FPS with beats/downbeats and live album art colors (when Palette is `Default`), and restores the prior scene/color/power state when stopped.
- **WLED Sync / DDP**: pauses Sendspin so Music Assistant's WLED Audio Sync (`UDP 11988`) or external DDP/Art-Net pixel apps (`UDP 4048`/`6454`) have exclusive control. Virtual WLED HTTP (`:80/json`) stays online in all modes.

## CLI Examples

```bash
# Optional: set GOVEE_H6870_IP=<DEVICE_IP> (or put it in .env) to omit --ip
python3 cli/probes/probe_lan.py discover

# Offline built-in scenes (161) and type=5 palette/speed overrides
python3 cli/scenes.py list --category Festival
python3 cli/scenes.py play "Classic Christmas"
python3 cli/scenes.py play "Christmas Stripe B" --colors 0080FF,FF00C0,FFFFFF --speed 50
python3 cli/scenes.py white 2700 --brightness 80

# 2D & 3D animations (243 px @ 30-50 FPS)
python3 cli/animations.py fire --ip <DEVICE_IP> --fps 30 --duration 15
python3 cli/tree_3d.py run barber --ip <DEVICE_IP> --fps 30 --duration 15
python3 cli/tree_3d.py export-xlights

# DDP (4048) & Art-Net (6454) bridge
python3 cli/ddp_bridge.py --ip <DEVICE_IP>
./scripts/start_ledfx.sh <DEVICE_IP>

# Direct BLE
.venv/bin/python cli/ble.py handshake <BLE_UUID>
```

## Development

```bash
pip install -e ".[server,sendspin]"

# Run tests
python3 -m unittest discover -s tests -v

# Run standalone server locally
govee-h6870-server --port 8099 --data-dir ./state --no-sendspin

# Deploy add-on + integration to Home Assistant OS over SSH
./scripts/deploy_ha.sh
```
