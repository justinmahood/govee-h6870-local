# Architecture

`govee-h6870-local` is structured as a **layered Python package** where dependencies point strictly downward. The core hardware protocol, offline scene catalog, and 3D/audio rendering engines have **zero third-party dependencies** and **zero Home Assistant coupling** — higher layers (the HTTP/WebSocket daemon, protocol bridges, and Home Assistant integration) are completely optional.

## Layered Overview

```mermaid
flowchart TB
    subgraph L5["Layer 5 · Consumers & Deployment Wrappers (Optional)"]
        CLI["Python Scripts & CLI<br/>cli/"]
        WEB["Web UI & 3D Mapper<br/>engine/static/index.html"]
        HA["Home Assistant<br/>custom_components/ + addon_h6870_engine/"]
        MA["Music Assistant<br/>Sendspin / WLED AudioSync"]
        EXT["External Lighting Apps<br/>LedFx · xLights · WLED App"]
    end

    subgraph L4["Layer 4 · Input Bridges & APIs (govee_h6870.bridges + server.py)"]
        HTTP["HTTP & WebSocket API<br/>TCP :8099"]
        SP["Sendspin Bridge<br/>WS Client :8927"]
        WLED["Virtual WLED Shim<br/>HTTP :80 · mDNS · UDP 11988"]
        DDP["DDP & Art-Net Receiver<br/>UDP :4048 / :6454"]
    end

    subgraph L3["Layer 3 · Engine & Orchestration (govee_h6870.engine)"]
        CFG["EngineConfig & CLI<br/>config.py · Atomic I/O"]
        ARB["FrameArbiter<br/>arbiter.py · Priority + TTL Leases"]
        DM["DeviceManager & H6870Device<br/>device_manager.py · Pub/Sub"]
    end

    subgraph L2["Layer 2 · Core Library (govee_h6870 · Zero Dependencies · PEP 561)"]
        PROTO["Protocol Layer<br/>protocol/lan.py · ble.py"]
        SCENES["161 Offline Scenes<br/>scenes/catalog.py"]
        FX["3D Spatial & Audio Renderers<br/>effects/spatial.py · audio.py"]
    end

    subgraph L1["Layer 1 · Physical Hardware (Local LAN)"]
        HW["Govee H6870 Controller<br/>250 RGBWIC LEDs · UDP :4001 / :4003"]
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

---

## Design Principles

1. **Strict downward dependencies**
   The core library (`protocol/`, `scenes/`, `effects/`) uses only the Python standard library and never imports the server, input bridges, or Home Assistant. Any third-party Python project can depend on `govee-h6870` directly.
2. **Independent, decoupled bridges**
   Input bridges (`SendspinVisualizerBridge`, `WledBridge`, `DdpArtnetReceiver`) do not import or inspect one another. Each bridge pushes frames or audio states to `DeviceManager` and publishes status via the generic `manager.broadcast(event_type, payload)` event bus.
3. **Priority-based source arbitration (`FrameArbiter`)**
   Competing real-time inputs are mediated per strand by `FrameArbiter` using explicit priority tables and expiring TTL leases:
   - `sendspin` policy: `sendspin` (20) > `ddp` (12) > `wled_audiosync` (10)
   - `wled_ddp` policy: `ddp` (15) > `wled_audiosync` (10) (`sendspin` disabled)
   - `off` policy: blocks automatic live takeover (manual control and WLED HTTP `/json/state` remain available)
   - Custom bridges can supply an explicit priority without modifying existing bridges or core policies.
4. **Single hardware owner at runtime**
   When running as a daemon, `DeviceManager` owns the UDP `:4003` I/O lock, frame-rate throttling, state save/restore when live music ends, and atomic JSON persistence (`tmp` + `fsync` + `os.replace`) for `devices.json`, 3D camera maps (`map_<id>.json`), and pairing state. Home Assistant and the Web UI remain thin REST/WebSocket clients.

---

## Layer & Dependency Matrix

| Layer | Modules / Paths | Dependencies | Standalone? |
|---|---|---|---|
| **Core Library** | `govee_h6870/protocol/lan.py`, `scenes/`, `effects/`, `py.typed` | None (stdlib only) | Yes — `pip install .` |
| **Optional BLE** | `govee_h6870/protocol/ble.py` | `[ble]` (`bleak`, `cryptography`) | Yes — `pip install ".[ble]"` |
| **Orchestration** | `govee_h6870/engine/{config,arbiter,device_manager}.py` | None (stdlib only) | Yes — embeddable in any Python app |
| **Daemon & Bridges** | `govee_h6870/engine/server.py`, `bridges/{ddp,wled}.py` | `[server]` (`aiohttp`, `zeroconf`) | Yes — `govee-h6870-server` or Docker |
| **Sendspin Bridge** | `govee_h6870/bridges/sendspin.py` | `[sendspin]` (`aiosendspin`) | Optional — disable with `--no-sendspin` |
| **Home Assistant** | `addon_h6870_engine/`, `custom_components/govee_h6870/` | Home Assistant / HAOS | Optional packaging & thin HACS client |

---

## Choosing an Entry Point

### 1. Python Library Only (No Server, No Home Assistant)
```python
from govee_h6870 import GoveeLanClient, SceneCatalog, build_scene_frames, discover

devices = discover()
client = GoveeLanClient(devices[0].ip)
scene = SceneCatalog().find("Classic Christmas")
client.set_power(True)
client.send_pt_real(build_scene_frames(scene))
```

### 2. Standalone Server (macOS, Linux, Raspberry Pi, or Docker)
```bash
pip install ".[server]"
govee-h6870-server --port 8099 --data-dir ./state --no-sendspin
```
Configuration precedence is `defaults < JSON options file (--config / H6870_OPTIONS_FILE) < H6870_* environment variables < CLI flags`. Run `govee-h6870-server --help` to see all options.

### 3. Home Assistant Add-on + HACS Integration
`addon_h6870_engine/` is a 3-file Docker wrapper (`Dockerfile`, `config.yaml`, `build.yaml`) with zero duplicated Python code — it installs `govee-h6870` and runs `python3 -m govee_h6870.engine.server`. `custom_components/govee_h6870/` connects to `:8099` over REST + WebSocket push to expose native HA entities.

---

## Further Reading
- Wire-level LAN, `ptReal`, `razer`, and BLE protocol specification: [docs/PROTOCOL.md](PROTOCOL.md)
