# Home Assistant setup and automations

[Documentation](README.md) / Home Assistant

The engine controls the lights and serves the Web UI. The integration adds entities and actions to Home Assistant. It uses HTTP for commands and WebSockets for updates. If the engine is already running, skip to [installing the integration](#install-the-integration).

## Upgrading an existing installation

[Back up the engine app and its data](INVENTORY.md) before upgrading. Wavefront imports devices, displays and spaces into SQLite on first start. The original JSON files are retained for recovery.

If you installed Govee H6870 Local or Wavefront before the repository moved, keep your installed app, HACS entry and integration. Wavefront retains the app slug, the `govee_h6870` integration domain and your entity identifiers. Existing entries may still show their previous names.

Keep the original repository URL in the Home Assistant app store. GitHub redirects it to Wavefront. [Supervisor derives the repository ID from that URL](https://github.com/home-assistant/supervisor/blob/main/supervisor/store/repository.py), so adding the new URL alongside the old one can show a second copy of the app. Use the links below for new installations.

## Install the engine

### Home Assistant OS

1. [Add the repository](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjustinmahood%2Fwavefront) to the app store. To add it manually, open **Settings → Apps**, open the app store and choose **⋮ → Repositories**. Older versions call [apps](https://www.home-assistant.io/docs/apps-and-integrations/) add-ons.
2. Paste `https://github.com/justinmahood/wavefront` if adding manually. Install **Wavefront Engine**. Review the [app options and ports](../addon_h6870_engine/DOCS.md) and leave the API on 8099 for Ingress.
3. Select **Start**, then **Open Web UI**. The app opens on **Control**. Choose **Setup → Add lights** to [connect a strand](USER_GUIDE.md#connect-an-h6870) or [create a virtual device](../addon_h6870_engine/DOCS.md#virtual-device). Confirm you can set a solid color in the Web UI before proceeding.

### Home Assistant Container or a separate host

Run the [standalone server](STANDALONE.md) on a host that can reach your lights. Allow Home Assistant to reach its [LAN address](STANDALONE.md#connect-from-another-host). You can skip the integration if the Web UI is all you need.

## Install the integration

1. With HACS installed, [open the repository in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=justinmahood&repository=wavefront&category=integration). Alternatively, open HACS, select **⋮ → Custom repositories**, paste `https://github.com/justinmahood/wavefront` and choose **Integration** as the [repository type](https://www.hacs.xyz/docs/faq/custom_repositories/).
2. [Download](https://www.hacs.xyz/docs/use/download/download/) **Wavefront** in HACS and restart Home Assistant Core.
3. [Add the integration](https://my.home-assistant.io/redirect/config_flow_start/?domain=govee_h6870) or open **Settings → Devices & services → Add integration** and search for **Wavefront**.

### Choose the engine URL

Enter the base URL that **Home Assistant Core** can reach. The strand IP, the Ingress page in your browser and paths like `/api` don't belong in this field.

| Where the engine runs | Example URL |
| --- | --- |
| Home Assistant OS app on the same host | `http://localhost:8099` |
| A different computer, or outside Core's container network | `http://192.168.1.20:8099` using the engine host's LAN address |

Inside an isolated container, `localhost` refers to that container. If the same engine moves, use **Reconfigure** on the integration entry. Test the new light entity by changing brightness and check that the Web UI updates.

## Entities

A live display can be a device, a tree built from several strands, or a saved layout covering all outputs of its devices. Each gets one light, speed, palette, music visualizer, live sync priority and stop controls. Individual devices keep their own tuning and diagnostic entities. Partial layouts, maps with missing lights and spaces have no direct light entity.

Upgrade the integration and engine together, then restart Home Assistant Core. Configured displays use `display:<id>` across Wavefront. Earlier destination IDs are not translated. Re-select displays in spaces, review Sendspin pairings and pulse origins, and update any automation or dashboard referencing a previous assembled light. Joint maps bound to an old ID need a new capture. Individual hardware identifiers stay the same.

| Domain | Entities and controls |
| --- | --- |
| `light` | Power, brightness, RGB, white temperature (2000–9000 K), and an effect picker with built-in streams, saved stream presets, and favorite scenes. |
| `select` | Palette, full onboard scene catalog, music visualizer, and live sync priority. |
| `number` | Effect Speed (0–100), Stream FPS (10–50 in Home Assistant), Sensitivity (10–300%), Smoothing (0–95%), and Sendspin Sync Offset (−500 to 2000 ms). The engine caps FPS at its configured maximum. |
| `button` | Stop Effect, Discover Devices (available when a driver supports discovery), and Reconnect Sendspin. |
| `sensor` | Active Mode, Live Sync Status, DDP Stream FPS, and 3D Geometry Map. |

Drivers without status readback report the engine’s requested state. A virtual light reports the engine's power, brightness and RGB values immediately. It has no white temperature or onboard scene selector. A display exposes white temperature only when every member supports a shared range. Streaming effects work on both virtual and physical lights.

On an H6870, the light's effect picker includes favorite onboard scenes. Use **Built-in Scene (All 161)** to browse the full catalog. **Stop Effect** returns the strand to its last solid RGB or white setting. Select **Off (Manual)** under **Live Sync Priority** on a strand to block automatic music, including music from an assembled display, and external pixel senders. The setting on an assembled display only controls music for that display. Explicit speech and calibration still work.

The H6870 light shows power, brightness, RGB, and white temperature from the strand's last LAN status reply. A change made in the Govee app appears after the next successful poll. After a light command, the engine requests a fresh reading. The light's `last_seen` attribute shows the latest reply timestamp delivered to Home Assistant. Idle polls refresh the timestamp in the engine's REST API without sending entity updates. Its `engine_mode`, `engine_power`, and `engine_brightness_pct` attributes show what the engine requested. The Active Mode sensor also reports the engine's mode.

An H6870 starts unavailable until it replies. After three consecutive missed polls its entities become unavailable, and the next reply brings them back. Live Sync Priority, the engine diagnostics sensors, discovery, and Sendspin bridge controls remain available while Home Assistant is connected to the engine and the strand is listed. Live Sync Priority survives engine restarts.

### Reclaim an entity ID after replacing a display

If Home Assistant adds a suffix such as `light.megatree_2`, open **Settings → Devices & services → Entities**. Confirm which controls belong to the replacement display before making changes. A light can also be unavailable while its hardware is offline.

1. Delete only the entities that belonged to the retired display. Include disabled entities when checking for remaining controls.
2. Edit the live entity ID, or select the replacement controls and choose **Recreate entity IDs of selected**. Review the proposed names and check any dashboards or automations that used the suffixed IDs. Live controls keep their Wavefront bindings.
3. To remove the empty device, open its device page and choose **Delete** from the menu. Wavefront checks the connected engine before allowing Home Assistant to remove the record. It protects the engine hub, current devices and displays, and records with dependent devices or entities. This action only changes Home Assistant.

## Actions

Use **Developer tools → Actions** to test a single action before adding it to an automation. Replace the sample entity IDs with your own.

| Action | Use |
| --- | --- |
| `govee_h6870.play_scene` | Run a scene by name or scene code. Accepts optional `brightness` (1–100). |
| `govee_h6870.play_custom_scene` | Play a customizable scene with optional `speed` (0–100), colors, and `brightness` (1–100). Supply `color_1` through `color_3` or a `colors` list of hex strings or RGB triplets. The list takes precedence. |
| `govee_h6870.stop_effect` | Return to the last solid RGB or white setting. |
| `govee_h6870.speak` | Play a TTS announcement on a speaker and arm the selected lights for Sendspin speech animation. |
| `govee_h6870.discover` | Start discovery on all configured engines. |

### Talking Tree

[Pair the engine with Music Assistant](../addon_h6870_engine/DOCS.md#sendspin), then choose a speaker or Music Assistant sync group whose audio reaches the engine through Sendspin. The Home Assistant action can play speech even when the engine runs outside the add-on. The add-on’s **Talk** controls use the [Supervisor adapter](API.md#speech-controls) to list speakers and voices. Refresh keeps valid speaker and voice selections and preserves unsaved mood and chime changes.

```yaml
action: govee_h6870.speak
target:
  entity_id: light.christmas_tree
data:
  message: "Welcome home!"
  media_player_entity_id: media_player.living_room
  tts_entity_id: tts.example
  mood: cheerful
```

### Scenes and targets

The scene and stop actions support `entity_id`, `device_id`, `area_id`, and `label_id` targets. Use a Home Assistant device or entity, or pass a full live display ID from [the engine inventory](API.md#websocket-events) as `device_id`. Use the full ID for an assembled display. A bare hardware ID only selects that device. When a display and its individual strands are selected together, the display receives one command.

Omit the target to stop effects everywhere or play a scene on every compatible strand. Area and label targets skip unsupported displays while retaining eligible members in the selected area or label. Explicitly targeting an RGB-only strand or mixed display for a scene returns an error before sending commands.

```yaml
action: govee_h6870.play_scene
target:
  entity_id: light.christmas_tree
data:
  scene: "Classic Christmas"
  brightness: 80
```

```yaml
action: govee_h6870.play_custom_scene
target:
  entity_id: light.christmas_tree
data:
  scene: "Christmas Stripe B"
  speed: 55
  colors: ["#0080FF", "#FF00C0", "#FFFFFF"]
```

## Troubleshooting

If no integration appears after installing it through HACS, restart Home Assistant Core and reopen **Settings → Devices & services → Add integration**. For missing strands, connection problems or unexpected colors, see [Troubleshooting](TROUBLESHOOTING.md).
