# Architecture

`govee_h6870` is a Python package split into independent layers. The lower layers (LAN/BLE protocol, offline scene catalog, 3D mapping, and effect renderers) use only the Python standard library and can be imported on their own. The HTTP/WebSocket daemon, protocol bridges, and Home Assistant integration sit on top as optional layers.

```mermaid
flowchart TB
    subgraph L5["Consumers (optional)"]
        CLI["Python / CLI<br/>cli/"]
        WEB["Web UI & 3D Mapper<br/>engine/static/index.html"]
        HA["Home Assistant<br/>custom_components/ + addon_h6870_engine/"]
        MA["Music Assistant<br/>Sendspin / WLED AudioSync"]
        EXT["External Apps<br/>LedFx, xLights, WLED"]
    end

    subgraph L4["Bridges & API (govee_h6870.bridges + server.py)"]
        HTTP["HTTP / WebSocket API<br/>TCP :8099"]
        SP["Sendspin Client<br/>WS :8927"]
        WLED["Virtual WLED<br/>HTTP :80, mDNS, UDP 11988"]
        DDP["DDP & Art-Net<br/>UDP :4048 / :6454"]
    end

    subgraph L3["Engine (govee_h6870.engine)"]
        CFG["EngineConfig & CLI<br/>config.py"]
        ARB["FrameArbiter<br/>arbiter.py"]
        DM["DeviceManager & H6870Device<br/>device_manager.py"]
    end

    subgraph L2["Core Library (stdlib only)"]
        PROTO["Protocol<br/>protocol/lan.py, ble.py"]
        SCENES["161 Offline Scenes<br/>scenes/catalog.py"]
        FX["3D & Audio Effects<br/>effects/spatial.py, audio.py"]
    end

    subgraph L1["Hardware"]
        HW["Govee H6870<br/>250 RGBWIC LEDs, UDP :4001 / :4003"]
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

    DM --> FX
    DM --> SCENES
    DM --> PROTO
    CLI --> FX
    CLI --> SCENES
    CLI --> PROTO

    PROTO --> HW
```

## Boundaries

**Downward-only imports.** `protocol/`, `scenes/`, and `effects/` do not import the server, bridges, or `homeassistant`. They can be installed and used from any Python 3.11+ script.

**No cross-bridge coupling.** `sendspin.py`, `wled.py`, and `ddp.py` do not import or check each other's state. Each bridge submits frames to `DeviceManager` and publishes status updates through `manager.broadcast(event_type, payload)`.

**Source arbitration (`FrameArbiter`).** Each strand uses a `FrameArbiter` with priority policies and expiring TTL leases to decide which live source drives the hardware:

- `sendspin`: `sendspin` (20) > `ddp` (12) > `wled_audiosync` (10)
- `wled_ddp`: `ddp` (15) > `wled_audiosync` (10); `sendspin` blocked
- `off`: live takeover disabled (manual control and WLED HTTP `/json/state` still work)

Additional sources can pass an explicit priority without modifying existing bridges.

**Single hardware owner.** In server mode, `DeviceManager` owns the UDP `:4003` lock, frame pacing, prior-state restore after audio playback stops, and atomic file writes (`tmp` + `fsync` + `os.replace`) for `devices.json`, saved 3D maps (`map_<id>.json`), and Sendspin identity state. Home Assistant and the Web UI only talk to `:8099`.

## Package Matrix

| Component | Path | Extra / Dependencies | Notes |
|---|---|---|---|
| Core library | `govee_h6870/protocol/lan.py`, `scenes/`, `effects/` | stdlib only (`py.typed`) | `pip install .` |
| Direct BLE | `govee_h6870/protocol/ble.py` | `[ble]` (`bleak`, `cryptography`) | Optional |
| Engine | `govee_h6870/engine/{config,arbiter,device_manager}.py` | stdlib only | Embeddable |
| Server & WLED/DDP | `govee_h6870/engine/server.py`, `bridges/{ddp,wled}.py` | `[server]` (`aiohttp`, `zeroconf`) | `govee-h6870-server` |
| Sendspin bridge | `govee_h6870/bridges/sendspin.py` | `[sendspin]` (`aiosendspin`) | Disable via `--no-sendspin` |
| Home Assistant | `addon_h6870_engine/`, `custom_components/govee_h6870/` | Home Assistant | Docker wrapper + HACS client |

## Usage Modes

### Library only

```python
from govee_h6870 import GoveeLanClient, SceneCatalog, build_scene_frames, discover

devices = discover()
client = GoveeLanClient(devices[0].ip)
scene = SceneCatalog().find("Classic Christmas")
client.set_power(True)
client.send_pt_real(build_scene_frames(scene))
```

### Standalone server

```bash
pip install ".[server]"
govee-h6870-server --port 8099 --data-dir ./state --no-sendspin
```

Config precedence: defaults < JSON options file (`--config` or `H6870_OPTIONS_FILE`) < `H6870_*` env vars < CLI flags. See `govee-h6870-server --help` for all flags.

### Home Assistant

`addon_h6870_engine/` is a 3-file Docker wrapper (`Dockerfile`, `config.yaml`, `build.yaml`) that installs `govee-h6870` and runs `python3 -m govee_h6870.engine.server`. `custom_components/govee_h6870/` connects to `:8099` over REST and WebSocket to expose HA entities.

See [docs/PROTOCOL.md](PROTOCOL.md) for LAN, `ptReal`, `razer`, and BLE wire formats.
