# Wavefront Engine

This Home Assistant app (formerly an add-on) runs the engine and Web UI. Use one engine per strand. To use a Govee strand, enable **LAN Control** in Govee Home and make sure the engine can reach the strand over the LAN.

Start the add-on and select **Open Web UI**. Enable **Show in sidebar** to open it from **Wavefront**. For camera capture on a phone, use an HTTPS Home Assistant URL. In **Control → Music & External Sync**, switch each strand to **Off (Manual)** while capturing so automatic live inputs stay out of the way.

Install the [separate HACS integration](https://github.com/justinmahood/govee-h6870-local/blob/main/docs/HOME_ASSISTANT.md#install-the-integration) if you want Home Assistant entities and actions. Restart Home Assistant Core, add **Wavefront** under **Settings → Devices & services**, and enter `http://localhost:8099` for an engine on the same host. Use the engine's LAN address and port for a remote install.

## Philips Hue

The app includes experimental streaming for one existing Entertainment area. [Pair your Bridge and import the area](https://github.com/justinmahood/govee-h6870-local/blob/main/docs/HUE.md#home-assistant-app) using the app configuration share. Keep keys out of the options below. If your app already has a pairing in its private data, the upgrade reuses it automatically.

## Configuration Options

Set these options on the add-on's **Configuration** tab.

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `api_port` | port | `8099` | HTTP/WebSocket API. Keep 8099 for **Open Web UI** because Ingress uses a fixed port. |
| `ddp_port` | int (`0..65535`) | `4048` | DDP pixel receiver UDP port (`0` to disable). |
| `artnet_port` | int (`0..65535`) | `6454` | Art-Net DMX/pixel receiver UDP port (`0` to disable). |
| `default_fps` | int (`5..50`) | `30` | Default real-time streaming frame rate for new strands. |
| `max_fps` | int (`10..50`) | `50` | Cap on the frame rate sent to the strand. |
| `auto_discover` | bool | `true` | Run LAN UDP discovery (`4001/4002`) at startup. |
| `builtin_drivers` | list | `[h6870, virtual]` | Enable these device types for startup, registration and discovery. |
| `sendspin_enabled` | bool | `true` | Enable the Music Assistant Sendspin visualizer client. |
| `sendspin_url` | string | `ws://localhost:8927/sendspin` | Music Assistant Sendspin WebSocket URL. |
| `sendspin_name` | string | `Christmas Tree Lights` | Display name shown in Music Assistant when paired. |
| `sendspin_latency_ms` | int (`-500..2000`) | `0` | Initial clock offset in milliseconds to align light flashes with room speakers. |
| `wled_enabled` | bool | `true` | Enable Virtual WLED HTTP JSON API (`:80/json`) and AudioSync V2 receiver. |
| `wled_port` | int (`0..65535`) | `80` | Dedicated Virtual WLED HTTP port (`0` shares `api_port`). |
| `wled_mdns` | bool | `true` | Advertise the Virtual WLED service over mDNS for compatible clients. |
| `wled_audiosync_port` | int (`0..65535`) | `11988` | WLED AudioReactive V2 UDP port (`0` to disable). |
| `devices` | list | `[]` | Optional list of devices to load at startup. |

### Virtual device

To preview a strand without hardware, choose **Virtual RGB** under **Setup → Add lights**, then inspect the output under **Control**. To configure it here instead, supply a stable lowercase ID and 1–4096 pixels. Omit the IP address. Set `auto_discover: false` to skip startup discovery. Set `builtin_drivers: [virtual]` to disable the Govee driver entirely. If a saved or configured device needs a disabled driver, startup stops and preserves the inventory. Re-enable that driver to resume.

~~~yaml
devices:
  - driver: virtual
    device_id: demo
    pixel_count: 37
    name: Desk
~~~

### Static devices example

Use a static IP if discovery misses your strand. Set `auto_discover: false` to skip startup discovery. Status replies still use UDP `4002`. Check for other processes using that port if the strand stays unavailable.

```yaml
devices:
  - ip: 192.168.1.50
    name: Christmas Tree
    reverse: false
    turns: 11.0
    top_down: false
```

## Network Ports

The add-on uses host networking. Keep these ports on a trusted LAN. The engine's direct HTTP and WebSocket listeners have no built-in authentication.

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

## Music Assistant and external sync

Choose a mode under **Control → Music & External Sync** for each strand. Home Assistant calls this setting **Live Sync Priority**. Explicit commands through the API still work in every mode.

| Mode | Behavior |
| --- | --- |
| **Off (Manual)** | Blocks automatic takeover by Sendspin, DDP, Art-Net, and WLED AudioSync. |
| **Sendspin (Clock + Art)** | Gives Sendspin priority. DDP, Art-Net, and WLED AudioSync can drive the strand when higher-priority sources are idle. |
| **WLED Sync / DDP** | Blocks Sendspin from driving the strand. DDP and Art-Net take priority over WLED AudioSync. |

### Sendspin

**Playback → Music Assistant** lists individual display and space clients. Link the destination to a speaker in Music Assistant. Each has its own pairing token, identity and effect. Use **Displays & spaces only** on a device to allow targeted Sendspin without enabling whole-engine music or external pixel streams. The original client remains available with the configured `sendspin_name`. For that client, use these steps.

1. Select **Sendspin (Clock + Art)**.
2. Copy the `SP:...` token from **Control** and paste it into Music Assistant. Keep the token private.
3. If needed, click **Reconnect** and group **Christmas Tree Lights** with your speakers. Use **Sendspin Sync Offset** to adjust the timing.

If Music Assistant is on another host, set `sendspin_url` to `ws://<MA_HOST>:8927/sendspin`. The default URL uses the engine host's loopback address.

### WLED AudioSync, DDP, and Art-Net

If you already use the Home Assistant WLED integration, [save the existing MAC in `wled_identity.json` before upgrading](https://github.com/justinmahood/govee-h6870-local/blob/main/docs/ARCHITECTURE.md#virtual-wled) to keep your pairing.

Select **WLED Sync / DDP** and point your sender at the engine host and the appropriate port above. Compatible WLED clients can use mDNS discovery if `wled_mdns` is enabled. For DDP and Art-Net, use the RGB pixel ranges shown under **Registered Strands & Segment Order**. Each H6870 takes 250 pixels and the engine converts them to 243 controller addresses. Each virtual strand takes its configured pixel count. A 37-pixel virtual strand followed by an H6870 uses pixels 0–36 and 37–286 respectively.
