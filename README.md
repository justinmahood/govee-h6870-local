# Govee H6870 Local Control Library & Home Assistant Suite

100% local programmatic control for the **Govee H6870** (*Christmas Sparkle String Lights* — 250 RGBWIC UNI-IC LEDs) using the **stock controller** with zero cloud or app dependency:

- **243-pixel @ 50 FPS real-time streaming** over local LAN UDP (`razer` protocol + exact 250→243 physical LED mapper)
- **All 161 built-in H6870 scenes offline** (`ptReal` over LAN UDP — 0% host CPU once triggered) + **live custom palette & speed synthesis** on `type=5` scenes
- **Native RGBWIC Kelvin white** (`2000K–9000K`) + **hardware brightness scaling** even during live streaming
- **Built-in Music Assistant (Sendspin) Audio Visualizer** (`visualizer@v1` + `color@v1` + `metadata@v1`): clock-synchronized 16-band mel spectrum, bass/beat detection, live album-art palette sync, and 5 real-time 3D/2D visualizers (`Beat Scroll`, `3D Bass VU`, `3D Spectrum`, `3D Beat Fireworks`, `Album Pulse`) with automatic prior-state restoration when music pauses/stops
- **Built-in DDP (`4048`) & Art-Net (`6454`) bridge** so **LedFx**, **xLights**, and **WLED Sync** can drive the stock H6870 directly
- **3D Tree Volumetric Engine & Camera Mapper** + **xLights `.xmodel` export**
- **Home Assistant Add-on (with Ingress Web UI) + thin Local-Push Custom Integration** — all in this single repo, zero MQTT required
- **Encrypted Direct BLE** (`e7 01`/`e7 02` AES-ECB+RC4 handshake, 250/250-LED `a4` DIY uploads, capture decryptor)

> Deep technical details & verified wire formats live in [docs/PROTOCOL.md](docs/PROTOCOL.md).

---

## Repository Structure

```text
govee-h6870-local/
├── pyproject.toml                  # Installable Python package `govee-h6870` (extras: server, sendspin, ble)
├── repository.yaml                 # Home Assistant Add-on / App Store repository manifest
├── hacs.json                       # HACS Custom Integration manifest
│
├── govee_h6870/                    # Core Python library (single source of truth, zero HA dependency)
│   ├── protocol/
│   │   ├── lan.py                  # Zero-dependency LAN UDP client, razer, ptReal, 250→243 mapper
│   │   └── ble.py                  # Encrypted BLE AES-ECB+RC4 controller & capture decryptor
│   ├── scenes/
│   │   ├── catalog.py              # 161-scene offline catalog + live type=5 palette/speed synthesis
│   │   └── scenes_h6870_raw.json   # Offline H6870 scene definitions
│   ├── effects/
│   │   ├── spatial.py              # 3D cone spiral, camera triangulation, xLights .xmodel, 3D/2D shaders
│   │   └── audio.py                # 5 audio-reactive 3D/2D visualizers
│   ├── bridges/
│   │   ├── ddp.py                  # Async DDP (4048) & Art-Net (6454) receiver
│   │   └── sendspin.py             # Music Assistant Sendspin visualizer@v1 + color@v1 + metadata@v1 client
│   └── engine/
│       ├── device_manager.py       # Multi-strand state machine, streaming loop, mode arbitration
│       ├── server.py               # aiohttp REST + WebSocket + HA Ingress server
│       └── static/index.html       # Web UI
│
├── addon_h6870_engine/             # Home Assistant Add-on (thin Docker wrapper)
│   ├── config.yaml / build.yaml / Dockerfile
├── custom_components/
│   └── govee_h6870/                # Home Assistant Custom Integration (HACS, local_push WS, zero MQTT)
├── cli/                            # Standalone Mac/Linux CLI tools importing `govee_h6870`
│   ├── scenes.py / animations.py / tree_3d.py / ddp_bridge.py / ddp_test_sender.py
│   ├── mapper_server.py / ble.py
│   └── probes/                     # Hardware & protocol diagnostic probes
├── scripts/
│   ├── deploy_ha.sh                # One-command SSH deploy & rebuild on Home Assistant OS
│   └── start_ledfx.sh              # One-command local DDP bridge + LedFx launcher
├── docs/
│   └── PROTOCOL.md                 # Complete H6870 LAN, ptReal, razer, and BLE protocol spec
├── exports/
│   └── Govee_H6870_Tree_3D.xmodel
└── tests/
    └── test_addon.py               # Automated unit + HTTP/WebSocket test suite
```

---

## Home Assistant Installation (Add-on + Custom Integration)

> **Before publishing your fork:** Replace `YOUR_USERNAME` in `repository.yaml`, `addon_h6870_engine/config.yaml`, and `custom_components/govee_h6870/manifest.json`.

### 1. Install the Engine App / Add-on
1. In Home Assistant: **Settings → Apps (Add-ons) → Store → ⋮ → Repositories** → add your GitHub repo URL.
2. Install **Govee H6870 Local Engine**, toggle **Start on boot** and **Show in sidebar** (HA Ingress UI), and click **Start**.
3. *(Optional / recommended if another Govee integration binds UDP 4002):* Under **Configuration**, add your tree's static IP:
   ```yaml
   devices:
     - ip: <DEVICE_IP>
       name: Christmas Tree
   ```

*(Using HA Container / plain Docker instead of HAOS? Run `docker build -f addon_h6870_engine/Dockerfile -t govee-h6870-engine . && docker run --network host -v h6870_data:/data govee-h6870-engine`. For local HAOS SSH deploys from this repo, run `./scripts/deploy_ha.sh`.)*

### 2. Install the Custom Integration
- **Via HACS:** HACS → Integrations → ⋮ → **Custom repositories** → add this repo URL (Category: *Integration*) → Download → Restart Home Assistant.
- **Or manually:** Copy `custom_components/govee_h6870` into `/config/custom_components/govee_h6870` and restart Home Assistant.

### 3. Add the Integration in HA
1. **Settings → Devices & Services → Add Integration → Govee H6870 Local**.
2. Keep the default URL `http://localhost:8099` (or your engine host IP) → Submit.
3. Each H6870 strand exposes:
   - `light.*` — On/Off, Hardware Brightness, RGB, Kelvin (`2000K–9000K`), and unified **Effect** dropdown (3D/2D streams + curated built-in scenes)
   - `select.*_palette`, `select.*_built_in_scene_all_161`, & `select.*_music_visualizer`
   - `number.*_effect_speed` (`0–100`), `number.*_stream_fps` (`10–50 FPS`), & `number.*_music_sync_latency` (`-500..2000 ms`)
   - `switch.*_ddp_art_net_bridge` & `switch.*_music_assistant_sync`
   - `sensor.*_active_mode`, `sensor.*_ddp_stream_fps`, & `sensor.*_music_assistant` (connection & Now Playing status)
   - Actions: `govee_h6870.play_scene`, `govee_h6870.play_custom_scene`, `govee_h6870.discover`

### 4. Music Assistant Audio Sync (Sendspin)
The add-on connects automatically to Music Assistant's built-in Sendspin server (`ws://localhost:8927/sendspin`) and registers itself as **`Christmas Tree Lights`** (configurable via `sendspin_name` in the App Configuration):

1. Open **Music Assistant** and open the player group / sync controls for your active speaker(s).
2. Group **`Christmas Tree Lights`** with the speaker(s) you're playing music on and press Play.
3. Your tree immediately switches into live 35 FPS audio-reactive mode (clock-synced to your speakers) and automatically restores its previous scene/color/off state when playback pauses or stops.
4. Pick from **5 built-in visualizers** (`Beat Scroll`, `3D Bass VU`, `3D Spectrum`, `3D Beat Fireworks`, `Album Pulse`), tune speaker sync offset (`-500..2000 ms`), or leave Palette on **Default** to automatically tint effects with the current track's **album art colors**.

---

## Standalone CLI Quick Start (No Home Assistant Needed)

```bash
# Optional: set GOVEE_H6870_IP=<DEVICE_IP> in your shell or a local .env file
# so CLI commands don't need --ip (otherwise they auto-discover on your LAN).

# Discover H6870 on your LAN
python3 cli/probes/probe_lan.py discover

# Built-in scenes (161 offline) & custom autonomous type=5 synthesis
python3 cli/scenes.py list --category Festival
python3 cli/scenes.py play "Classic Christmas"
python3 cli/scenes.py play "Christmas Stripe B" --colors 0080FF,FF00C0,FFFFFF --speed 50
python3 cli/scenes.py white 2700 --brightness 80

# Real-time 2D & 3D animations (243 px @ 30-50 FPS)
python3 cli/animations.py fire --ip <DEVICE_IP> --fps 30 --duration 15
python3 cli/tree_3d.py run barber --ip <DEVICE_IP> --fps 30 --duration 15
python3 cli/tree_3d.py run plane  --ip <DEVICE_IP> --fps 30 --duration 15
python3 cli/tree_3d.py export-xlights

# DDP (4048) & Art-Net (6454) bridge for LedFx / xLights / WLED Sync
python3 cli/ddp_bridge.py --ip <DEVICE_IP>
./scripts/start_ledfx.sh <DEVICE_IP>

# Encrypted direct BLE handshake / capture decryptor
.venv/bin/python cli/ble.py handshake <BLE_UUID>
```

---

## Development & Tests

```bash
# Install the core library editable (with server + Sendspin extras)
pip install -e ".[server,sendspin]"

# Run unit + HTTP/WebSocket tests
.venv-ledfx/bin/python -m unittest -v tests/test_addon.py

# Run the engine server locally on your Mac at http://localhost:8099
.venv-ledfx/bin/python -m govee_h6870.engine.server

# Deploy Add-on + Custom Integration directly to Home Assistant via SSH
./scripts/deploy_ha.sh
```
