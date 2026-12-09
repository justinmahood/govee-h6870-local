# govee-h6870-local

> Unofficial community project; not affiliated with or supported by Govee.

[![Add Add-on Repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjustinmahood%2Fgovee-h6870-local)
[![Open repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=justinmahood&repository=govee-h6870-local&category=integration)
[![Add Integration in Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=govee_h6870)

Local LAN and BLE control for the **Govee H6870** (*Christmas Sparkle String Lights*, 250 RGBWIC UNI-IC LEDs) using the stock controller, with no Govee cloud account or internet connection required.

Govee's stock H6870 LAN API only exposes basic power, solid color, and white temperature. This project runs a single-owner local engine that coordinates all real-time and onboard protocols over LAN UDP without conflicting sockets:

- **161 offline onboard scenes** via `ptReal`, including custom color and speed synthesis on `type=5` scenes running directly on the H6870 MCU
- **Up to 50 FPS 3D streaming** via the LAN `razer` protocol (250-to-243 physical LED mapping) with native hardware brightness scaling and `2000K-9000K` RGBWIC white control
- **Interactive Visualizer Designer** for building multi-layer JSON presets (10 generators, 5 blend modes, audio/LFO modulators) with live 3D preview and a synthetic beat test bench
- **Music Assistant & external sync** via native Sendspin (`visualizer@v1` + `color@v1`, 12 built-in 3D/2D visualizers, live album-art palettes), Virtual WLED (`:80/json` + mDNS + AudioSync V2 on `UDP 11988`), and DDP (`4048`) / Art-Net (`6454`) for LedFx, xLights, and Hyperion
- **Phone camera 3D calibration** for triangulating actual LED positions on your tree, plus `.xmodel` and `.json` export
- **Zero-dependency Python core library** (`govee_h6870`) usable directly from scripts or CLI without Home Assistant

---

## Quickstart

Before starting, enable **LAN Control** once for your H6870 in the Govee Home app (**Device Settings -> LAN Control**).

### Home Assistant (Recommended)

1. **Install and start the Engine Add-on**
   - Click **Add Add-on Repository to Home Assistant** above (or go to **Settings -> Apps / Add-ons -> Store -> Repositories** and add `https://github.com/justinmahood/govee-h6870-local`).
   - Install **Govee H6870 Local Engine**, enable **Start on boot** and **Show in sidebar**, then click **Start**.
   - If another Govee integration already binds UDP port `4002` on your host, set a static IP under the Add-on's **Configuration** tab:
     ```yaml
     devices:
       - ip: 192.168.1.50
         name: Christmas Tree
     ```
2. **Install the HACS Custom Integration**
   - Click **Open repository in HACS** above and download **Govee H6870 Local** (or copy `custom_components/govee_h6870` into `/config/custom_components/govee_h6870`).
   - **Restart Home Assistant Core** so the new integration is loaded.
3. **Connect the Integration**
   - Click **Add Integration in Home Assistant** above (or go to **Settings -> Devices & Services -> Add Integration -> Govee H6870 Local**).
   - Keep the default URL `http://localhost:8099` when running on the same HAOS host, or enter `http://<ENGINE_IP>:8099` for a remote engine.
   - To move the engine later without recreating entities or automations, open the integration menu and select **Reconfigure**.

### Standalone / Python Library (No Home Assistant)

#### Run the Standalone Server

```bash
pip install "govee-h6870[server] @ git+https://github.com/justinmahood/govee-h6870-local.git"
govee-h6870-server --port 8099 --data-dir ./state --no-sendspin
```

Or run in Docker with host networking:

```bash
docker build -f addon_h6870_engine/Dockerfile -t govee-h6870-engine .
docker run --network host -v h6870_data:/data govee-h6870-engine
```

Open `http://localhost:8099` for the Web UI, Visualizer Designer, 3D Camera Mapper, and Virtual WLED (`:80/json`) / DDP (`4048`) endpoints.

#### Use the Python Library Directly

The core library (`protocol/lan.py`, `scenes/`, `effects/`) uses only the Python standard library:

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

---

## Web UI & Mental Model

Open **H6870 Tree** from the Home Assistant sidebar (via Ingress) or `http://localhost:8099` when running standalone.

A persistent **Global Hardware Bar** stays pinned at the top across all tabs:
- **Device selector & Discover LAN** for switching between or scanning H6870 strands
- **Power toggle & Master Brightness slider** (scales hardware brightness even while streaming)
- **Active Owner indicator & Stop button** showing what currently owns the lights (`Solid Color`, `White`, `Onboard Scene`, `3D Stream`, `Music Visualizer`, `WLED / DDP Live`, or `Designer Preview`)
- **Health pills** for active 3D map (`Cone 3D` vs `Camera 3D`), Sendspin connection, and Virtual WLED / DDP status

The workspace is organized into four tabs:

| Tab | Purpose |
| --- | --- |
| **Control** | Solid RGB, native Kelvin white (`2000K-9000K`), color palettes, 11 built-in 3D/2D streams plus custom stream presets, Effect Speed & Stream FPS, Live Sync Priority (`Off`, `Sendspin`, `WLED Sync / DDP`), 12 built-in plus custom audio visualizers, Sensitivity / Smoothing / Sync Offset, and Sendspin pairing token. |
| **Scenes (161)** | Search and category filter for all 161 hardware-native firmware scenes (0% host CPU once triggered), plus the **Palette Override Studio** for live custom colors and speed on colorable `type=5` scenes. |
| **Designer** | Interactive **Visualizer Designer** for composing 1-6 layer JSON presets with 10 generators, 5 blend modes, and audio/LFO modulators. Includes a 25 FPS 3D preview canvas, synthetic audio test bench (beat loop, bass drop, treble sparkle, calm, manual sliders, or live audio), beat/downbeat tap buttons, JSON import/export, and a **Send Live to Tree** toggle. |
| **3D Map & Setup** | Interactive 3D LED viewer (strand order vs camera capture quality), multi-angle phone camera 3D mapper, `.xmodel` and `.json` map downloads, hardware/bridge diagnostics, and manual device registration by LAN IP. |

---

## Home Assistant Integration Reference

The integration connects to the engine over WebSocket (`local_push`) with automatic reconnection and exposes the following entities per H6870 strand.

### Controls

| Entity | Domain | Description |
| --- | --- | --- |
| Device Light | `light` | On/Off, hardware brightness (`1-100%`), RGB color, Kelvin white (`2000K-9000K`), and Effect picker (`off`, 11 built-in 3D/2D streams, saved custom stream presets, and 14 curated favorite onboard scenes). |
| Palette | `select` | Color palette for 3D streams and customizable `type=5` scenes (`Default`, `Christmas Classic`, `Candy Cane`, `Warm Starlight`, `Winter Ice`, `Aurora`, `Cyberpunk`, `Cozy Fireplace`). Exposes `custom_colors_active` and `custom_colors` attributes. |
| Built-in Scene (All 161) | `select` | Browse and trigger any of the 161 offline firmware scenes. Selecting `None` exits the scene and returns to solid color. |
| Music Visualizer | `select` | Selects the active audio visualizer (12 built-in visualizers plus saved custom `music` / `both` presets) used during Sendspin or WLED AudioSync playback. |
| Effect Speed | `number` | Animation speed (`0-100`) for 3D streams and customizable `type=5` onboard scenes. |
| Stop Effect | `button` | Exits any active onboard scene or 3D stream and returns the lights to solid color. |

### Configuration

| Entity | Domain | Description |
| --- | --- | --- |
| Live Sync Priority | `select` | Controls live source arbitration: `off` (`Off (Manual)`), `sendspin` (`Sendspin (Clock + Art)`), or `wled_ddp` (`WLED Sync / DDP`). |
| Stream FPS | `number` | Real-time streaming frame rate (`10-50 FPS`). |
| Sensitivity | `number` | Audio reactivity gain (`10-300%`, step `5`) for Sendspin and WLED AudioSync visualizers. |
| Smoothing | `number` | Temporal envelope smoothing (`0-95%`, step `5`) for audio visualizers. |
| Sendspin Sync Offset | `number` | Clock alignment offset (`-500` to `2000 ms`, step `25`) to align Sendspin visual flashes with room speakers. Unavailable when Sendspin is disabled. |
| Discover LAN Devices | `button` | Triggers a LAN UDP discovery scan on the engine to detect newly connected strands. |

### Sensors

| Entity | Domain | Description |
| --- | --- | --- |
| Active Mode | `sensor` | Enum state of the current hardware owner: `off`, `color`, `white`, `scene`, `stream`, `music`, `ddp`, or `designer`. Attributes: `effect`, `ip`. |
| Live Sync Status | `sensor` | Enum state of live bridges: `ddp_live`, `wled_audiosync`, `sendspin_streaming`, `sendspin_ready`, `sendspin_unpaired`, `wled_ready`, `disconnected`, or `disabled`. Attributes include `now_playing`, `artist`, `title`, `server_name`, `paired`, `client_name`, `wled_enabled`, `wled_http_port`, `audiosync_streaming`, `ddp_fps`, and `sync_source`. |

### Diagnostic

| Entity | Domain | Description |
| --- | --- | --- |
| DDP Stream FPS | `sensor` | Incoming frame rate (`FPS`) when driven externally over DDP or Art-Net. |
| 3D Geometry Map | `sensor` | Enum indicating active 3D coordinates: `cone` (`Cone Spiral`) or `camera` (`Camera 3D Map`). |
| Reconnect Sendspin | `button` | Forces a fresh Sendspin WebSocket handshake with Music Assistant (useful right after pasting a pairing token). |

### Services & Automation Examples

Services support standard Home Assistant `target:` selectors (`entity_id`, `device_id`, `area_id`, or `label_id`). Omitting `target:` applies the action to all configured H6870 strands.

#### Play any of the 161 onboard scenes (`govee_h6870.play_scene`)

```yaml
action: govee_h6870.play_scene
target:
  entity_id: light.christmas_tree
data:
  scene: "Classic Christmas"
  brightness: 80
```

#### Synthesize a custom-colored `type=5` onboard scene (`govee_h6870.play_custom_scene`)

Uses visual RGB pickers (`color_1`, `color_2`, `color_3`) or an advanced `colors` list of hex strings / RGB tuples (which overrides `color_1`-`color_3` if provided):

```yaml
action: govee_h6870.play_custom_scene
target:
  area_id: living_room
data:
  scene: "Christmas Stripe B"
  speed: 55
  color_1: [0, 128, 255]
  color_2: [255, 0, 192]
  color_3: [255, 255, 255]
  brightness: 85
```

#### Stop an active scene or 3D stream (`govee_h6870.stop_effect`)

```yaml
action: govee_h6870.stop_effect
target:
  device_id: your_device_id
```

#### Trigger LAN discovery (`govee_h6870.discover`)

```yaml
action: govee_h6870.discover
```

---

## Music Assistant & External Sync

Each strand uses a single-owner `FrameArbiter` configured via the **Live Sync Priority** selector:

| Mode | HA State | Behavior |
| --- | --- | --- |
| **Off (Manual)** | `off` | Disables automatic takeover by Sendspin, WLED AudioSync, and DDP/Art-Net. Manual controls, onboard scenes, 3D streams, and Virtual WLED HTTP `/json/state` continue to work. |
| **Sendspin (Clock + Art)** *(default)* | `sendspin` | Sendspin takes top priority during music playback (priority `20`), rendering at 40 FPS with beats/downbeats, 16-band log FFT with pink-noise EQ, and live album-art colors (when Palette is `Default`). Restores prior power/scene/color state when playback stops. DDP (`12`) and WLED AudioSync (`10`) still work when Sendspin is idle. |
| **WLED Sync / DDP** | `wled_ddp` | Pauses Sendspin so external DDP/Art-Net pixel senders (`15`) and WLED AudioSync V2 (`10`) have exclusive live control. Virtual WLED HTTP (`:80/json`) stays reachable in all modes. |

### Pairing with Music Assistant (Sendspin)

1. Confirm **Live Sync Priority** is set to **Sendspin (Clock + Art)**.
2. Open the Web UI (**H6870 Tree** in the HA sidebar) -> **Control** tab and copy the `SP:...` pairing token shown in the Sendspin banner.
3. Paste the token into Music Assistant to pair `Christmas Tree Lights` (or your configured `sendspin_name`).
4. Click **Reconnect** in the Web UI (or press `button.<device>_reconnect_sendspin` in HA) if it does not connect immediately.
5. Group `Christmas Tree Lights` with your active speaker(s) in Music Assistant. Use **Sendspin Sync Offset** (`-500` to `2000 ms`) if your speakers introduce playback latency.

### When to Choose Sendspin vs WLED Sync / DDP

- Use **Sendspin (Clock + Art)** when playing music through Music Assistant and you want clock-aligned beats/downbeats, automatic album-art color palettes, and automatic state restore after music stops.
- Use **WLED Sync / DDP** when driving the tree from **LedFx**, **xLights**, **Hyperion**, the **WLED** app, or Music Assistant's **WLED Audio Sync / DDP Light Sync** provider (`UDP 11988` / `UDP 4048` / `UDP 6454`).

---

## CLI Examples

Set `GOVEE_H6870_IP=192.168.1.50` in your shell or `.env` to omit `--ip`.

```bash
# Discover H6870 devices on your LAN
python3 cli/probes/probe_lan.py discover

# Offline built-in scenes (161) and type=5 palette/speed overrides
python3 cli/scenes.py list --category Festival
python3 cli/scenes.py --ip 192.168.1.50 play "Classic Christmas"
python3 cli/scenes.py --ip 192.168.1.50 play "Christmas Stripe B" --colors 0080FF,FF00C0,FFFFFF --speed 50
python3 cli/scenes.py --ip 192.168.1.50 white 2700 --brightness 80

# 2D & 3D animations (243 px @ 30-50 FPS)
python3 cli/animations.py fire --ip 192.168.1.50 --fps 30 --duration 15
python3 cli/tree_3d.py --ip 192.168.1.50 run barber --fps 30 --duration 15
python3 cli/tree_3d.py export-xlights

# DDP (UDP 4048) & Art-Net (UDP 6454) bridge
python3 cli/ddp_bridge.py --ip 192.168.1.50
./scripts/start_ledfx.sh 192.168.1.50

# Direct encrypted BLE (requires: pip install -e ".[ble]")
python3 cli/ble.py handshake <BLE_UUID>
```

---

## Troubleshooting & FAQ

**Device is not found during LAN discovery**
- Verify **LAN Control** is enabled in the Govee Home app (**Device Settings -> LAN Control**) and the light is on the same VLAN/subnet as the engine host.
- If another Govee integration (such as Govee2MQTT or Govee LAN) already holds UDP port `4002`, broadcast discovery replies may be intercepted. Add your device IP manually under the Add-on's `devices:` config or via **3D Map & Setup -> Add Device by LAN IP**.

**Ports and host networking**
- The Home Assistant Add-on uses `host_network: true` so it can receive LAN multicast/broadcast discovery (`UDP 4001/4002`), talk to H6870 controllers (`UDP 4003`), expose Virtual WLED (`TCP 80` + mDNS `_wled._tcp`), receive DDP (`UDP 4048`), Art-Net (`UDP 6454`), and WLED AudioSync (`UDP 11988`), and connect to Music Assistant Sendspin (`ws://localhost:8927/sendspin`).
- If port `80` is already in use on your host, set `wled_port: 0` (shares port `8099`) or choose another port in Add-on configuration.

**Sendspin stays on `Sendspin Unpaired` or `Disconnected`**
- Copy the `SP:...` pairing token from the Web UI's **Control** tab and paste it into Music Assistant, then click **Reconnect**.
- If Music Assistant runs on a different host than the engine, update `sendspin_url` in the Add-on configuration from `ws://localhost:8927/sendspin` to `ws://<MA_HOST>:8927/sendspin`.

**Phone camera will not start in the 3D Camera Mapper**
- Mobile browsers block `getUserMedia` camera access on plain `http://` pages (except `localhost`). Access the Web UI through **Home Assistant Ingress over HTTPS** (e.g., Nabu Casa or an HTTPS reverse proxy) when capturing 3D angles from your phone.

**Integration does not appear in Home Assistant after HACS install**
- Restart **Home Assistant Core** after downloading the repository in HACS, then hard-refresh your browser before opening **Settings -> Devices & Services -> Add Integration**.

---

## Documentation Map

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — Layer boundaries, `FrameArbiter` priorities, HTTP/WS route table, and package dependency matrix
- [docs/PRESETS.md](docs/PRESETS.md) — Visualizer Designer guide, preset JSON schema, all 10 generators, modulators, starter templates, and `/ws/designer` protocol
- [docs/PROTOCOL.md](docs/PROTOCOL.md) — Reverse-engineered Govee H6870 LAN UDP, `razer` 243-to-250 mapping, `ptReal`, `type=5` synthesis, and encrypted BLE GATT specification
- [addon_h6870_engine/DOCS.md](addon_h6870_engine/DOCS.md) — Home Assistant Add-on configuration reference (also displayed natively in HA Supervisor)
- [CONTRIBUTING.md](CONTRIBUTING.md) — Development setup, architectural rules, test commands, and PR checklist
