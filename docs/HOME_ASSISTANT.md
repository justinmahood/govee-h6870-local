# Home Assistant setup and automations

[Documentation](README.md) / Home Assistant

The **Wavefront Engine app** runs the lights and serves the Web UI. The **Wavefront integration** connects Home Assistant Core to an engine over HTTP and WebSockets. You can use the Web UI on its own. If you already have an engine, [install the integration](#install-the-integration) and point it at that engine.

[Install](#install-the-engine) · [Engine URL](#choose-the-engine-url) · [Entities](#entities) · [Actions](#actions) · [Talking Tree](#talking-tree)

## Upgrading an existing installation

[Back up the engine app and its data](INVENTORY.md) before upgrading. Wavefront imports devices, displays and spaces into SQLite on first start. The original JSON files are retained for recovery.

For routine updates, open **Settings → Apps → Wavefront Engine → Update**. Home Assistant builds the new version on the host. The optional integration updates separately through HACS. Restart Home Assistant Core after updating the integration. Check which of these changes applies to your installation.

- **Repository rename.** Keep the installed app, HACS entry and integration, even if they still say Govee H6870 Local. The app slug and `govee_h6870` domain are unchanged. GitHub redirects the original repository URL. [Supervisor derives the repository ID from the URL](https://contributors.home-assistant.io/apps/guides/repository/#the-repository-id), including the branch. If your app uses the old default branch, follow [the transfer instructions](#beta-releases-and-changing-channels) before moving to a release channel.
- **Older group or assembly IDs.** Configured displays now use `display:<id>`. If you're migrating from older IDs, reselect displays in spaces, review Sendspin pairings and pulse origins, and update dashboards and automations that referred to the retired entities. Joint maps bound to an old ID require a new capture. Individual hardware identifiers stay the same. [Reclaim a suffixed entity ID](#reclaim-an-entity-id-after-replacing-a-display) only after identifying the retired display.
- **Hue areas.** The engine can reuse your Bridge pairing. [Choose individual lights again](HUE.md#upgrading-from-an-area) and repair affected layouts and music destinations.
- **Older Virtual WLED installations.** [Preserve the existing MAC](ARCHITECTURE.md#virtual-wled) before upgrading if you need to keep the WLED integration paired.

## Install the engine

### Home Assistant OS

The stable channel becomes available with the first stable [release](https://github.com/justinmahood/wavefront/releases). Until then, use the [beta channel](#beta-releases-and-changing-channels).

1. [Add the stable repository](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjustinmahood%2Fwavefront%23stable) to the app store. To add it manually, open **Settings → Apps**, open the app store and choose **⋮ → Repositories**. Older versions call [apps](https://www.home-assistant.io/docs/apps-and-integrations/) add-ons.
2. Paste `https://github.com/justinmahood/wavefront#stable` if adding manually. Install **Wavefront Engine** from **Wavefront (stable)**. Review the [app options and ports](../addon_h6870_engine/DOCS.md) and leave the API on 8099 for Ingress.
3. Select **Start**, then **Open Web UI**. The app opens on **Control**. Choose **Setup → Add lights** to [connect a strand](USER_GUIDE.md#connect-an-h6870), [choose paired Hue lights](HUE.md#home-assistant-app) or [create a virtual device](USER_GUIDE.md#add-a-virtual-tree). Turn it on and try **Control → Color → Set color** before proceeding.

### Beta releases and changing channels

For a new beta installation, use [the beta repository](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjustinmahood%2Fwavefront%23beta) or paste `https://github.com/justinmahood/wavefront#beta` instead in step 2. Choose **Wavefront (beta)** in the store. Beta subscribers also receive final releases unless already on a newer beta. Leave automatic updates off if you want to review changes first.

**Already installed?** If you use `#beta` or `#stable`, keep that URL for ordinary upgrades. The default source branch no longer receives app releases. Home Assistant treats local installations and each repository URL as separate apps with private storage. Never start two engines on the same host. A portable inventory export omits credentials and map files.

To move a current SQLite installation between these apps, an administrator can do a one-time offline transfer. Keep a full backup and keep the old app installed for rollback.

1. Install the new app but leave it stopped. Match its Configuration options to the old app. Turn off automatic startup and the watchdog on the old app, stop it, then take a fresh backup of that app.
2. On the host, extract only the old app backup’s **data directory contents** into the new app's private configuration folder under `.wavefront-import/`. It should contain `inventory.sqlite3` directly. Keep the directory private, including Hue keys, Sendspin identities and maps. The engine ignores the old Supervisor `options.json`. Never upload this folder to GitHub.
3. Start the new app. On a fresh installation it validates and copies the files once into private storage. Check displays, map coverage, pairings and music connections. Remove the temporary import directory, restart and verify again before enabling automatic startup.
4. If validation fails, stop the new app, disable its automatic startup and restart the untouched old app. An interrupted import requires a fresh destination. Changes made on the new app do not flow back to the old one.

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

The integration creates a light for each device and each complete display in the engine's [live inventory](API.md#websocket-events). A display is complete when it includes every output of each device it uses. A tree assembled from two strands gives you **three light entities**. You can control the whole tree or each strand separately. The same applies to a saved layout containing two Hue bulbs.

| Where to look | Available controls |
| --- | --- |
| Each device and complete display | A light with power, brightness, RGB and supported effects. Effect Speed (0–100), Palette, Music Visualizer, Live Sync Priority and Stop Effect. |
| Individual devices | Stream FPS (10–50, subject to the engine cap), Sensitivity (10–300%) and Smoothing (0–95%). Sensors for Active Mode, Live Sync Status, DDP Stream FPS and 3D Geometry Map. |
| H6870 | White temperature (2000–9000 K) and favorite scenes on the light. The strand also has **Built-in Scene (All 161)**. Assemblies expose white only when every member shares a supported range. |
| Engine hub | Discover Devices when a driver supports discovery, Reconnect Sendspin and Sendspin Sync Offset (−500 to 2000 ms) |
| Partial layouts, layouts with missing lights and spaces | These have no additional light entity. Use [Wavefront playback](USER_GUIDE.md#play-on-lights) for spaces and partial layouts. [Repair missing outputs](USER_GUIDE.md#choose-individual-pixels-or-make-a-fixed-copy) before playing a layout. |

**Stop Effect** returns a strand to its last solid RGB or white setting. Under **Live Sync Priority**, choose **Displays & spaces only** to let a device follow targeted music or **Off (Manual)** to block automatic inputs on the device. An assembly's setting only controls music for that assembly. Explicit speech and calibration still work.

### Check which state the light reports

A virtual light immediately reports the engine's requested power, brightness and RGB. For [Hue](HUE.md#behavior-and-limits), the Bridge supplies idle readings. For an H6870, compare the controller reply with the engine's requested state.

The H6870 light shows power, brightness, RGB, and white temperature from the strand's last LAN status reply. A change made in the Govee app appears after the next successful poll. After a light command, the engine requests a fresh reading. The light's `last_seen` attribute shows the latest reply timestamp delivered to Home Assistant. Idle polls refresh the timestamp in the engine's REST API without sending entity updates. Its `engine_mode`, `engine_power`, and `engine_brightness_pct` attributes show what the engine requested. The Active Mode sensor also reports the engine's mode.

An H6870 starts unavailable until it replies. After three consecutive missed polls its entities become unavailable, and the next reply brings them back. Live Sync Priority, the engine diagnostics sensors, discovery, and Sendspin bridge controls remain available while Home Assistant is connected to the engine and the strand is listed. Live Sync Priority survives engine restarts.

### Reclaim an entity ID after replacing a display

If Home Assistant adds a suffix such as `light.megatree_2`, open **Settings → Devices & services → Entities**. Confirm which controls belong to the replacement display before making changes. A light can also be unavailable while its hardware is offline.

1. Delete only the entities that belonged to the retired display. Include disabled entities when checking for remaining controls.
2. Edit the live entity ID, or select the replacement controls and choose **Recreate entity IDs of selected**. Review the proposed names and check any dashboards or automations that used the suffixed IDs. Live controls keep their Wavefront bindings.
3. To remove the empty device, open its device page and choose **Delete** from the menu. Wavefront checks the connected engine before allowing Home Assistant to remove the record. It protects the engine hub, current devices and displays, and records with dependent devices or entities. This action only changes Home Assistant.

## Actions

Use **Developer tools → Actions** to test a single action before adding it to an automation. Replace the sample entity IDs with your own. Start with an explicit target. Omitting it can affect all compatible lights.

| Action | Use |
| --- | --- |
| `govee_h6870.play_scene` | Run a scene by name or scene code. Accepts optional `brightness` (1–100). |
| `govee_h6870.play_custom_scene` | Play a customizable scene with optional `speed` (0–100), colors, and `brightness` (1–100). Supply `color_1` through `color_3` or a `colors` list of hex strings or RGB triplets. The list takes precedence. |
| `govee_h6870.stop_effect` | Return to the last solid RGB or white setting. |
| `govee_h6870.speak` | Play a TTS announcement on a speaker and arm the selected lights for Sendspin speech animation. |
| `govee_h6870.discover` | Start discovery on all configured engines. |

### Talking Tree

[Pair the original whole-engine client with Music Assistant](../addon_h6870_engine/DOCS.md#sendspin), then choose a speaker or Music Assistant sync group whose audio reaches the engine through Sendspin. The Home Assistant action can play speech even when the engine runs outside the app. The app’s **Setup → Advanced controls → Make the Tree Talk** controls use the [Supervisor adapter](API.md#speech-controls) to list speakers and voices. Refresh keeps valid speaker and voice selections and preserves unsaved mood and chime changes.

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

To end a scene or direct stream on that light, use the same target.

```yaml
action: govee_h6870.stop_effect
target:
  entity_id: light.christmas_tree
```

## Troubleshooting

If no integration appears after installing it through HACS, restart Home Assistant Core and reopen **Settings → Devices & services → Add integration**. For missing strands, connection problems or unexpected colors, see [Troubleshooting](TROUBLESHOOTING.md).
