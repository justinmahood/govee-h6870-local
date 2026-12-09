# Govee H6870 Local Engine Add-on

Local LAN engine for **Govee H6870** (*Christmas Sparkle String Lights*, 250 RGBWIC LEDs) with zero Govee cloud dependency.

This add-on runs the single-owner LAN controller, Web UI, Visualizer Designer, Phone Camera 3D Mapper, Music Assistant Sendspin client, Virtual WLED controller, and DDP / Art-Net receiver.

---

## Prerequisites

Enable **LAN Control** once for your H6870 in the Govee Home app (**Device Settings -> LAN Control**). Your H6870 controller must be on the same LAN subnet as Home Assistant.

---

## Opening the Web UI

1. Start the add-on and enable **Start on boot** and **Show in sidebar**.
2. Click **H6870 Tree** in the Home Assistant sidebar (or **Open Web UI** on the add-on page).
3. Use the Web UI for:
   - **Control:** solid RGB, Kelvin white (`2000K-9000K`), palettes, 3D/2D streams, and Music & External Sync
   - **Scenes (161):** all 161 offline hardware scenes plus custom colors on `type=5` scenes
   - **Designer:** layered JSON Visualizer Designer with live 3D preview and beat test bench
   - **3D Map & Setup:** phone camera 3D mapper (open HA Ingress over HTTPS from your phone), `.xmodel` export, diagnostics, and manual device registration

---

## Configuration Options

Configure under the add-on's **Configuration** tab:

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `api_port` | port | `8099` | HTTP/WebSocket API and Ingress Web UI port. |
| `ddp_port` | int (`0..65535`) | `4048` | DDP pixel receiver UDP port (`0` to disable). |
| `artnet_port` | int (`0..65535`) | `6454` | Art-Net DMX/pixel receiver UDP port (`0` to disable). |
| `default_fps` | int (`5..50`) | `30` | Default real-time streaming frame rate for new strands. |
| `max_fps` | int (`10..50`) | `50` | Maximum outgoing `razer` FPS cap sent to H6870 hardware. |
| `auto_discover` | bool | `true` | Run LAN UDP discovery (`4001/4002`) at startup. |
| `sendspin_enabled` | bool | `true` | Enable the Music Assistant Sendspin visualizer client. |
| `sendspin_url` | string | `ws://localhost:8927/sendspin` | Music Assistant Sendspin WebSocket URL. |
| `sendspin_name` | string | `Christmas Tree Lights` | Display name shown in Music Assistant when paired. |
| `sendspin_latency_ms` | int (`-500..2000`) | `0` | Initial clock offset in milliseconds to align light flashes with room speakers. |
| `wled_enabled` | bool | `true` | Enable Virtual WLED HTTP JSON API (`:80/json`) and AudioSync V2 receiver. |
| `wled_port` | int (`0..65535`) | `80` | Dedicated Virtual WLED HTTP port (`0` shares `api_port`). |
| `wled_mdns` | bool | `true` | Advertise `_wled._tcp.local.` over mDNS for auto-discovery by LedFx, xLights, WLED app, and Music Assistant. |
| `wled_audiosync_port` | int (`0..65535`) | `11988` | WLED AudioReactive V2 UDP port (`0` to disable). |
| `devices` | list | `[]` | Optional static device list (recommended if another Govee integration binds UDP `4002`). |

### Static `devices` Example

Each entry in `devices` supports `ip` (required), `name`, `reverse`, `turns`, and `top_down`:

```yaml
devices:
  - ip: 192.168.1.50
    name: Christmas Tree
    reverse: false
    turns: 11.0
    top_down: false
```

---

## Network Ports

This add-on runs with `host_network: true` so local discovery, mDNS, and Music Assistant loopback work out of the box:

| Port | Protocol | Purpose |
| --- | --- | --- |
| `8099` | TCP | Web UI (Ingress) and REST / WebSocket API for the HACS integration |
| `80` | TCP | Virtual WLED HTTP JSON API (configurable via `wled_port`) |
| `4001` / `4002` / `4003` | UDP | Govee LAN discovery and device control (`razer` / `ptReal`) |
| `4048` | UDP | DDP pixel streaming receiver |
| `6454` | UDP | Art-Net pixel streaming receiver |
| `11988` | UDP | WLED AudioSync V2 multicast/unicast receiver |
| `8927` | TCP (outbound WS) | Music Assistant Sendspin server connection |

If another service on your host already occupies TCP port `80`, set `wled_port: 0` (the WLED JSON routes remain available on port `8099`) or pick an alternate port.

---

## Pairing with Music Assistant

### Option A: Sendspin (Recommended)
1. In the Web UI (**Control** tab), verify **Live Sync Priority** is set to **Sendspin (Clock + Art)**.
2. Copy the `SP:...` pairing token shown in the Sendspin banner.
3. Paste the token into Music Assistant to pair `Christmas Tree Lights`, then click **Reconnect** if needed.
4. Group `Christmas Tree Lights` with your active speaker(s) in Music Assistant.

### Option B: WLED AudioSync / DDP
1. Switch **Live Sync Priority** to **WLED Sync / DDP** (this pauses Sendspin so external sync has exclusive control).
2. Point Music Assistant's WLED Audio Sync / DDP Light Sync provider (or LedFx / xLights / Hyperion) to this host's IP (discovered automatically via `_wled._tcp` mDNS when `wled_mdns: true`).

---

## Connecting the Home Assistant Integration

This add-on provides the engine and Web UI. To create native Home Assistant entities (`light`, `select`, `number`, `sensor`, `button`) and services:

1. Install **Govee H6870 Local** from HACS (`https://github.com/justinmahood/govee-h6870-local`) and restart Home Assistant Core.
2. Go to **Settings -> Devices & Services -> Add Integration -> Govee H6870 Local**.
3. Enter `http://localhost:8099` (the default when running on the same host) and submit.
