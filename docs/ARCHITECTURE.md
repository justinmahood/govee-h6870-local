# Architecture

`govee_h6870` separates its standard-library core (LAN protocol, offline scene catalog, 3D mapping, audio/effect renderers, and declarative preset composer) from the optional aiohttp daemon, protocol bridges, and Home Assistant packaging.

```mermaid
flowchart TB
    subgraph L5["Consumers (optional)"]
        CLI["Python / CLI (cli/)"]
        WEB["Web UI & Designer (engine/static/)"]
        HA["Home Assistant (custom_components/ + addon_h6870_engine/)"]
        MA["Music Assistant (Sendspin / WLED AudioSync)"]
        EXT["External Apps (LedFx, xLights, Hyperion, WLED)"]
    end

    subgraph L4["Bridges & API (govee_h6870.bridges + engine/server.py)"]
        HTTP["HTTP / WebSocket API (TCP :8099)"]
        SP["Sendspin Client (WS :8927)"]
        WLED["Virtual WLED (HTTP :80, mDNS, UDP :11988)"]
        DDP["DDP & Art-Net Receiver (UDP :4048 / :6454)"]
    end

    subgraph L3["Engine (govee_h6870.engine)"]
        CFG["EngineConfig & CLI (config.py)"]
        ARB["FrameArbiter (arbiter.py)"]
        PS["PresetStore (presets.py)"]
        DM["DeviceManager & H6870Device (device_manager.py)"]
    end

    subgraph L2["Core Library (stdlib only)"]
        PROTO["Protocol (protocol/lan.py, ble.py)"]
        SCENES["161 Offline Scenes (scenes/catalog.py)"]
        FX["3D, Audio & Composer Effects (effects/spatial.py, audio.py, composer.py)"]
    end

    subgraph L1["Hardware"]
        HW["Govee H6870 (250 RGBWIC LEDs, LAN UDP :4001 / :4002 / :4003)"]
    end

    HA --> HTTP
    WEB --> HTTP
    MA --> SP
    MA --> WLED
    EXT --> WLED
    EXT --> DDP

    HTTP --> DM
    SP --> DM
    WLED --> DM
    DDP --> DM
    CFG --> DM
    ARB <--> DM
    PS <--> DM

    DM --> FX
    DM --> SCENES
    DM --> PROTO
    CLI --> FX
    CLI --> SCENES
    CLI --> PROTO

    PROTO --> HW
```

---

## Architectural Boundaries

### Downward-only imports
`protocol/`, `scenes/`, and `effects/` (including `effects/composer.py`) do not import the server, bridges, or `homeassistant`. The core engine modules (`engine/config.py`, `engine/arbiter.py`, `engine/presets.py`, `engine/device_manager.py`) also remain stdlib-only and have no `homeassistant` dependency.

### No cross-bridge coupling
`bridges/sendspin.py`, `bridges/wled.py`, and `bridges/ddp.py` do not import or inspect each other. Each bridge submits frames to `DeviceManager` / `H6870Device` and publishes status updates via `manager.broadcast(event_type, payload)`.

### Single hardware owner & atomic persistence
In server mode, `DeviceManager` and `H6870Device` own the per-strand UDP `:4003` I/O lock, `razer` arm/disarm lifecycle, frame rate pacing, prior-state restore after audio or Designer preview exits, and atomic file writes (`tmp` + `fsync` + `os.replace` via `atomic_write_json` / `atomic_write_text`) in `<data_dir>`:

| File | Purpose |
| --- | --- |
| `<data_dir>/devices.json` | Persisted strand inventory (ID, IP, name, SKU, geometry options) |
| `<data_dir>/map_<id>.json` | Saved phone-camera 3D triangulation map for a strand |
| `<data_dir>/custom_effects.json` | Saved Visualizer Designer JSON presets managed by `PresetStore` |
| `<data_dir>/sendspin_pairing.json` | Persistent Sendspin peer identity and pairing PSK |

Home Assistant and the Web UI never talk to the H6870 directly; both communicate exclusively with the engine's HTTP/WebSocket API on `:8099`.

---

## Source Arbitration (`FrameArbiter`)

Each `H6870Device` owns a `FrameArbiter` (`govee_h6870/engine/arbiter.py`) that resolves competing real-time frame sources using priority tables and expiring monotonic TTL leases.

### Policy Tables (`SYNC_POLICIES`)

| Sync Mode (`sync_source`) | Allowed Sources & Priorities | Blocked Sources |
| --- | --- | --- |
| `sendspin` *(default)* | `sendspin` (`20`) > `ddp` (`12`) > `wled_audiosync` (`10`) | None |
| `wled_ddp` | `ddp` (`15`) > `wled_audiosync` (`10`) | `sendspin` |
| `off` | None (automatic live takeover disabled) | `sendspin`, `ddp`, `wled_audiosync` |

### Lease TTLs & Interactive Designer Override

| Source ID | Priority | Lease TTL | Notes |
| --- | --- | --- | --- |
| `designer` | `30` (`custom_priority`, `allow_when_off=True`) | `2.0 s` | Acquired when **Send Live to Tree** is enabled over `/ws/designer`. Preempts all other live sources even when `sync_source` is `off`, and restores `_pre_designer_state` when disabled or disconnected. |
| `sendspin` | `20` (in `sendspin` policy) | `2.5 s` | Saves `_pre_music_state` on entry and restores prior power/scene/stream/color state on lease release. |
| `ddp` | `12` (`sendspin`) / `15` (`wled_ddp`) | `3.0 s` | Driven by DDP (`UDP 4048`) or Art-Net (`UDP 6454`). Idle timeout releases lease after 3s of no packets. |
| `wled_audiosync` | `10` | `2.5 s` | Driven by WLED AudioReactive V2 packets (`UDP 11988`), rendering through `MusicEffectEngine`. |

Additional custom sources can acquire leases by passing `custom_priority` without modifying existing bridges. Virtual WLED HTTP `/json/state` remains available in all sync modes.

---

## Package Matrix

| Component | Path | Extra / Dependencies | Notes |
| --- | --- | --- | --- |
| Core LAN, scenes & effects | `govee_h6870/protocol/lan.py`, `scenes/`, `effects/{spatial,audio,composer}.py` | stdlib only (`py.typed`) | Installed by `pip install .` |
| Direct BLE GATT | `govee_h6870/protocol/ble.py` | `[ble]` (`bleak`, `cryptography`) | Optional |
| Engine core | `govee_h6870/engine/{config,arbiter,presets,device_manager}.py` | stdlib only | Embeddable |
| Static Web UI | `govee_h6870/engine/static/{index.html,styles.css,app.js}` | Served by `server.py` | Vanilla HTML/CSS/JS, no build step |
| Server & WLED/DDP bridges | `govee_h6870/engine/server.py`, `bridges/{ddp,wled}.py` | `[server]` (`aiohttp`, `zeroconf`) | `govee-h6870-server` CLI entrypoint |
| Sendspin bridge | `govee_h6870/bridges/sendspin.py` | `[sendspin]` (`aiosendspin`) | Disable via `--no-sendspin` |
| Home Assistant Add-on | `addon_h6870_engine/{Dockerfile,config.yaml,build.yaml,DOCS.md}` | Home Assistant Supervisor | Thin Docker wrapper running `govee_h6870.engine.server` |
| Home Assistant Integration | `custom_components/govee_h6870/` | Home Assistant Core | Platforms: `light`, `select`, `number`, `sensor`, `button` |

---

## HTTP & WebSocket API (`govee_h6870/engine/server.py`)

### Engine & UI Endpoints (`:8099`)

| Method & Path | Purpose |
| --- | --- |
| `GET /` | Serves `engine/static/index.html` (Web UI & HA Ingress entrypoint) |
| `GET /static/{filename}` | Serves static assets (`styles.css`, `app.js`, `.svg`, `.html`) from `engine/static/` |
| `WS /ws` | Full state snapshot on connect + real-time pub/sub push (`device_update`, `presets_update`, `sendspin_status`, `wled_status`) and command dispatch |
| `WS /ws/designer` | Live 25 FPS `ComposedEffectRenderer` preview stream (750-byte RGB binary frames + meter telemetry JSON) and optional `send_to_tree` hardware takeover |
| `GET /api/info` | Engine metadata, version, ports, stream/visualizer lists, custom presets, palettes, favorite scenes, bridge statuses, and devices |
| `GET /api/scenes` | Summary list of all 161 offline onboard scenes |
| `GET /api/presets` | Saved custom presets, 6 built-in starter templates, and `GENERATOR_SCHEMA` metadata |
| `POST /api/presets` | Validates and atomically saves a custom `EffectPreset` (broadcasts `presets_update`) |
| `DELETE /api/presets/{id}` | Deletes a saved preset and resets any device referencing it |
| `GET /api/devices` | Lists all managed H6870 strands and current state |
| `POST /api/devices` | Manually registers an H6870 strand by LAN `ip` (plus optional `device_id`, `name`, `sku`) |
| `POST /api/discover` | Runs a LAN UDP discovery scan and returns updated device list |
| `GET / POST /api/sendspin` | Reads Sendspin status, updates `latency_ms`, or triggers `reconnect` |
| `POST /api/devices/{id}/command` | Applies a unified state/control command dict (`on`, `brightness`, `rgb`, `kelvin`, `effect`, `scene`, `stop_effect`, `speed`, `palette`, `custom_colors`, `stream_fps`, `sync_source`, `music_visualizer`, `music_sensitivity`, `music_smoothing`) |
| `GET /api/devices/{id}/map` | Returns active 3D coordinates (`cone` or `camera`), metadata, and pending captures |
| `GET /api/devices/{id}/xmodel` | Downloads an xLights 3D `.xmodel` XML file for the strand |
| `POST /api/devices/{id}/mapper/pattern` | Displays calibration patterns (`off`, `all`, `single` index `k`) during phone camera mapping |
| `POST /api/devices/{id}/mapper/capture` | Submits 2D bulb centroids for a capture `angle_deg` |
| `POST /api/devices/{id}/mapper/reset` | Clears pending captures (and optionally saved camera map if `clear_saved: true`) |
| `POST /api/devices/{id}/mapper/solve` | Triangulates captures into 250 3D LED coordinates and saves `map_<id>.json` |

### Virtual WLED Endpoints (`:80` and mounted on `:8099`)

When `wled_enabled` is true, `WledBridge` serves the WLED JSON API on `wled_port` (default `80`) and mounts the `/json*` routes on the main `:8099` app as well:
- `GET / POST /json`, `GET /json/info`, `GET / POST /json/state`, `GET /json/si`
- `GET /json/eff`, `GET /json/effects`, `GET /json/pal`, `GET /json/palettes`, `GET /json/fxdata`, `GET /json/cfg`, `GET /presets.json`

---

## Configuration Precedence & Usage Modes

### Standalone Server Configuration
`EngineConfig.from_sources()` loads settings with strict precedence:
1. Dataclass defaults (`EngineConfig`)
2. JSON options file (`--config <PATH>`, `H6870_OPTIONS_FILE`, or `/data/options.json`)
3. `H6870_*` environment variables (plus `H6870_IP` / `GOVEE_H6870_IP` convenience device seed)
4. CLI flags (`govee-h6870-server --help`)

### Library Only

```python
from govee_h6870 import GoveeLanClient, SceneCatalog, build_scene_frames, discover

devices = discover()
client = GoveeLanClient(devices[0].ip)
scene = SceneCatalog().find("Classic Christmas")
client.set_power(True)
client.send_pt_real(build_scene_frames(scene))
```

### Home Assistant Deployment
`addon_h6870_engine/` packages `govee-h6870` into an Alpine Python container that reads `/data/options.json` and runs `python3 -m govee_h6870.engine.server`. `custom_components/govee_h6870/` connects to `:8099` over REST and WebSocket (`local_push`) to expose all 5 HA entity platforms (`light`, `select`, `number`, `sensor`, `button`) and 4 services (`play_scene`, `play_custom_scene`, `stop_effect`, `discover`).

See [docs/PROTOCOL.md](PROTOCOL.md) for wire-level LAN, `razer`, `ptReal`, and BLE specifications, and [docs/PRESETS.md](PRESETS.md) for the Visualizer Designer schema.
