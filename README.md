# Govee H6870 Local Control Library & Home Assistant Suite

> *Unofficial community project — not affiliated with, endorsed by, or supported by Govee.*

100% local programmatic control for the **Govee H6870** (*Christmas Sparkle String Lights* — 250 RGBWIC UNI-IC LEDs) using the **stock controller** with zero cloud or app dependency:

- **243-pixel @ 50 FPS real-time streaming** over local LAN UDP (`razer` protocol + exact 250→243 physical LED mapper)
- **All 161 built-in H6870 scenes offline** (`ptReal` over LAN UDP — 0% host CPU once triggered) + **live custom palette & speed synthesis** on `type=5` scenes
- **Native RGBWIC Kelvin white** (`2000K–9000K`) + **hardware brightness scaling** even during live streaming
- **Built-in Music Assistant Audio Sync**: native **Sendspin** (`visualizer@v1` + `color@v1`, clock-synced 16-band log spectrum with dB-linear decoding, pink-noise EQ, beats/downbeats, and live album-art palettes) plus **WLED AudioSync V2** (`UDP 11988`), driving **12 real-time 3D/2D visualizers** with tunable Sensitivity, Smoothing, and Sync Offset
- **Virtual WLED Controller (`:80/json` + mDNS) & DDP (`4048`) / Art-Net (`6454`) bridge** so **LedFx**, **xLights**, **Hyperion**, and WLED apps can discover and drive the stock H6870 directly
- **3D Tree Volumetric Engine, Phone Camera Mapper & Interactive 3D Preview** + **xLights `.xmodel` / `.json` export**
- **Standalone Python Library & CLI Server** (`pip install .`, zero required deps for core) plus optional **Home Assistant Add-on + thin HACS Integration** — zero MQTT required
- **Encrypted Direct BLE** (`e7 01`/`e7 02` AES-ECB+RC4 handshake, 250/250-LED `a4` DIY uploads, capture decryptor)

> Architecture & layering overview: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · Wire-level protocol spec: [docs/PROTOCOL.md](docs/PROTOCOL.md)

---

## Architecture at a Glance

The core library (`govee_h6870`) has **zero Home Assistant coupling** and **zero required dependencies**. Each higher layer is optional:

```mermaid
flowchart TB
    C["Consumers · Python/CLI · Web UI · Home Assistant · Music Assistant · LedFx / xLights"]
    B["Input Bridges · HTTP/WS (:8099) · Sendspin (:8927) · Virtual WLED (:80 / 11988) · DDP/Art-Net (4048 / 6454)"]
    E["Engine · EngineConfig/CLI · FrameArbiter (priority leases) · DeviceManager (pub/sub + atomic /data)"]
    L["Core Library (0 deps) · protocol/ (LAN + BLE) · scenes/ (161 offline) · effects/ (3D + 12 audio visualizers)"]
    H["Hardware · Govee H6870 (250 RGBWIC LEDs · LAN UDP :4001 / :4003)"]
    C --> B --> E --> L --> H
    C -. "direct Python import (no server)" .-> L
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full component diagram, dependency matrix, and source arbitration rules.

---

## Repository Structure

```text
govee-h6870-local/
├── pyproject.toml                  # Installable Python package `govee-h6870` (extras: server, sendspin, ble)
├── repository.yaml                 # Home Assistant Add-on / App Store repository manifest
├── hacs.json                       # HACS Custom Integration manifest
│
├── govee_h6870/                    # Standalone Python library (zero HA dependency, PEP 561 typed)
│   ├── py.typed                    # PEP 561 typing marker
│   ├── protocol/
│   │   ├── lan.py                  # Zero-dependency LAN UDP client, razer, ptReal, 250→243 mapper
│   │   └── ble.py                  # Encrypted BLE AES-ECB+RC4 controller & capture decryptor
│   ├── scenes/
│   │   ├── catalog.py              # 161-scene offline catalog + live type=5 palette/speed synthesis
│   │   └── scenes_h6870_raw.json   # Offline H6870 scene definitions
│   ├── effects/
│   │   ├── spatial.py              # 3D cone spiral, camera triangulation, xLights .xmodel, 11 streams
│   │   └── audio.py                # 12 generic audio-reactive 3D/2D visualizers
│   ├── bridges/
│   │   ├── ddp.py                  # DDP (4048) & Art-Net (6454) pixel receiver
│   │   ├── wled.py                 # Virtual WLED HTTP (:80/json), mDNS, and AudioSync V2 (11988)
│   │   └── sendspin.py             # Sendspin visualizer@v1 + color@v1 client (dB + pink-noise EQ)
│   └── engine/
│       ├── config.py               # Typed EngineConfig, CLI argument parser, atomic JSON/text writes
│       ├── arbiter.py              # Priority + TTL lease FrameArbiter decoupling input bridges
│       ├── device_manager.py       # Multi-strand state machine, streaming loop, generic pub/sub
│       ├── server.py               # aiohttp REST + WebSocket + Web UI server
│       └── static/index.html       # Web UI + interactive 3D map preview
│
├── addon_h6870_engine/             # Home Assistant Add-on (thin 3-file Docker wrapper)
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
│   ├── ARCHITECTURE.md             # Layered architecture, dependency matrix, and design principles
│   └── PROTOCOL.md                 # Complete H6870 LAN, ptReal, razer, and BLE protocol spec
├── exports/
│   └── Govee_H6870_Tree_3D.xmodel
└── tests/
    ├── test_addon.py               # Static, scene, stream, visualizer, HTTP/WS & WLED API tests
    └── test_architecture.py        # EngineConfig/CLI, atomic persistence, FrameArbiter & pub/sub tests
```

---

## Home Assistant Installation (Add-on + Custom Integration)

### 1. Install the Engine App / Add-on
1. In Home Assistant: **Settings → Apps (Add-ons) → Store → ⋮ → Repositories** → add `https://github.com/justinmahood/govee-h6870-local`.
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
   - `light.*` — On/Off, Hardware Brightness, RGB, Kelvin (`2000K–9000K`), and unified **Effect** dropdown (`Off`, 3D/2D streams, and curated built-in scenes)
   - `select.*_palette`, `select.*_built_in_scene_all_161`, `select.*_live_sync_priority`, & `select.*_music_visualizer`
   - `number.*_effect_speed` (`0–100`), `number.*_stream_fps` (`10–50 FPS`), `number.*_music_sensitivity` (`10–300%`), `number.*_music_smoothing` (`0–95%`), & `number.*_music_sync_latency` (`-500..2000 ms`)
   - `sensor.*_active_mode`, `sensor.*_ddp_stream_fps`, & `sensor.*_music_assistant_sync` (live Sendspin / WLED AudioSync / DDP status)
   - Actions: `govee_h6870.play_scene`, `govee_h6870.play_custom_scene`, `govee_h6870.discover`

### 4. Music Assistant Audio Sync (Sendspin or WLED AudioSync)
The engine connects automatically to Music Assistant's built-in Sendspin server (`ws://localhost:8927/sendspin`) as **`Christmas Tree Lights`** (configurable via `sendspin_name`):

1. Copy the one-time **`SP:0...` Pairing Token** from the add-on UI into Music Assistant to pair **`Christmas Tree Lights`**.
2. Group **`Christmas Tree Lights`** with your active speaker(s) and press Play.
3. Your tree switches into live 40 FPS clock-synced audio-reactive mode and automatically restores its previous scene/color/off state when playback pauses or stops.
4. Pick from **12 built-in 3D/2D visualizers**, tune **Sensitivity**, **Smoothing**, and **Sync Offset**, or leave Palette on **Default** to tint visuals with live **album art colors**. *(Alternatively, switch **Live Sync Priority** to **WLED Sync / DDP** to follow Music Assistant's WLED Audio Sync zone on UDP `11988` or external LedFx/xLights DDP streams on UDP `4048`.)*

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

# Run the full test suite (16 tests)
python3 -m unittest discover -s tests -v

# Run the engine server locally (no Home Assistant required)
govee-h6870-server --port 8099 --data-dir ./state --no-sendspin

# Deploy Add-on + Custom Integration directly to Home Assistant via SSH
./scripts/deploy_ha.sh
```
