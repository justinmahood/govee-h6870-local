# Home Assistant setup and automations

[Documentation](README.md) / Home Assistant

The **Wavefront app** runs the lights and serves the Web UI. The **Wavefront integration** connects Home Assistant Core to an engine over HTTP and WebSockets. You can use the Web UI on its own. If you already have an engine, [install the integration](#install-the-integration) and point it at that engine.

[Install](#install-the-engine) · [Engine URL](#choose-the-engine-url) · [Entities](#entities) · [Actions](#actions) · [Talking Tree](#talking-tree)

## Upgrading an existing installation

Use the same release for the app and the HACS integration. [Back up the installation](INVENTORY.md#before-and-after-an-upgrade), update both components, restart Core after updating HACS and reload open browser tabs. The playback actions depend on the current engine's control fields. A local development app is a separate installation from the [beta channel](#beta-releases-and-changing-channels).

**Check the IDs even if the old installation already says Wavefront.** Home Assistant tracks the [app by repository and slug](https://contributors.home-assistant.io/apps/how-apps-work/) and the [integration by domain](https://contributors.home-assistant.io/core/integrations/manifest/#domain). Each change below needs a one-time migration. If both IDs already use `wavefront`, use **Settings → Apps → Wavefront → Update** and update the integration through HACS and restart Core after the HACS update.

| Component | Previous ID | Current ID |
| --- | --- | --- |
| App slug | `govee_h6870_engine` | `wavefront` |
| Integration domain | `govee_h6870` | `wavefront` |
| Actions | `govee_h6870.*` | [`wavefront.*`](#actions) |

### Move the app data

For a standalone server, follow the [standalone upgrade instructions](STANDALONE.md#upgrading-to-the-wavefront-names) instead. On Home Assistant OS, the new app starts with separate [private storage](https://contributors.home-assistant.io/apps/reference/configuration/#folders). Keep the original app installed for rollback. Never run both engines at once.

1. Save the old app's Configuration options. Disable **Start on boot** and **Watchdog**, stop the old app and [back up Home Assistant](https://www.home-assistant.io/common-tasks/general/backups/) including Core, the app and its data. Keep the backup private.
2. [Install Wavefront](#home-assistant-os) and **leave it stopped**. Reuse your existing repository URL if it already offers the new app. Match the old options, including drivers, ports and device order. The app page URL shows the full ID, such as `local_wavefront` or `<repository_id>_wavefront`.
3. Download the backup through Home Assistant. Open the archive for the old app ending in `_govee_h6870_engine.tar` or `.tar.gz`. Copy the **contents** of its [`data/` directory](https://github.com/home-assistant/supervisor/blob/main/supervisor/apps/app.py) into `.wavefront-import/` in the **new** app's configuration folder. For example, use `app_configs/local_wavefront/.wavefront-import/` for a local install. Some file shares call the parent folder `addon_configs`.
4. Check that `inventory.sqlite3` or the older `devices.json` is directly inside `.wavefront-import/`. Include [maps, settings, Hue keys and music pairings](ARCHITECTURE.md#saved-files). Keep this folder private. The app ignores the old Supervisor `options.json`.
5. Start Wavefront. The app checks the inventory and any Hue pairing before copying the files into its fresh `/data`. Check displays, maps, lights and music destinations. Remove the temporary transfer folder, restart and verify again before enabling automatic startup.

The importer leaves existing databases alone. If you already started the new app, preserve any new work before retrying with a fresh destination. If migration fails, stop the new app and disable automatic startup before restarting the original. Changes made in the new app stay there.

### Reconnect the integration

1. Back up Core. Record the engine URL, entity IDs, custom names, areas and labels. Pause affected automations. Remove the old integration entry in **Settings → Devices & services** while its code is installed. This releases the old entity IDs and leaves the engine inventory intact.
2. Remove the old integration download in HACS, then [install and add Wavefront](#install-the-integration) with the same engine URL. For a manual install, replace `custom_components/govee_h6870/` with `custom_components/wavefront/` and restart Core before adding it. Keep only one copy.
3. Change the action prefix in scripts, automations and dashboards. For example, `govee_h6870.stop_effect` becomes `wavefront.stop_effect`. Check entity IDs, restore customizations and reselect Home Assistant device targets. The new integration creates new registry entries. Test an action on one light before resuming automations.

### Other upgrade considerations

- **Virtual WLED.** Update clients that saved a hostname to `wavefront-<suffix>.local` or rediscover the controller. Transferring `wled_identity.json` keeps the same MAC and suffix.

- **Older group or assembly IDs.** Configured displays now use `display:<id>`. If you're migrating from older IDs, reselect displays in spaces, review Sendspin pairings and pulse origins, and update dashboards and automations that referred to the retired entities. Joint maps bound to an old ID require a new capture. Individual hardware identifiers stay the same. [Reclaim a suffixed entity ID](#reclaim-an-entity-id-after-replacing-a-display) only after identifying the retired display.
- **Hue areas.** The engine can reuse your Bridge pairing. [Choose individual lights again](HUE.md#upgrading-from-an-area) and repair affected layouts and music destinations.
- **Older Virtual WLED installations.** [Preserve the existing MAC](ARCHITECTURE.md#virtual-wled) before upgrading if you need to keep the WLED integration paired.

## Install the engine

### Home Assistant OS

The stable channel becomes available with the first stable [release](https://github.com/justinmahood/wavefront/releases). Until then, use the [beta channel](#beta-releases-and-changing-channels).

1. [Add the stable repository](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjustinmahood%2Fwavefront%23stable) to the app store. To add it manually, open **Settings → Apps**, open the app store and choose **⋮ → Repositories**. Older versions call [apps](https://www.home-assistant.io/docs/apps-and-integrations/) add-ons.
2. Paste `https://github.com/justinmahood/wavefront#stable` if adding manually. Install **Wavefront** from **Wavefront (stable)**. Review the [app options and ports](../addon_wavefront/DOCS.md) and leave the API on 8099 for Ingress. If migrating, [transfer your data before the first start](#move-the-app-data).
3. Select **Start**, then **Open Web UI**. The app opens on **Control**. Choose **Setup → Add lights** to [connect a strand](USER_GUIDE.md#connect-an-h6870), [choose paired Hue lights](HUE.md#home-assistant-app) or [create a virtual device](USER_GUIDE.md#add-a-virtual-tree). Turn it on and try **Control → Color → Set color** before proceeding.

### Beta releases and changing channels

For a new beta installation, use [the beta repository](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjustinmahood%2Fwavefront%23beta) or paste `https://github.com/justinmahood/wavefront#beta` instead in step 2. Choose **Wavefront (beta)** in the store. Beta subscribers also receive final releases unless already on a newer beta. Leave automatic updates off if you want to review changes first.

**Already installed?** If you use `#beta` or `#stable`, keep that URL for ordinary upgrades. The default source branch no longer receives app releases. Home Assistant treats local installations and each repository URL as separate apps with private storage. Never start two engines on the same host. A portable inventory export omits credentials and map files.

To change channels or move from the old app, [transfer your data before starting the new app](#move-the-app-data). For a channel change, use the backup archive for your current app ID.

### Home Assistant Container or a separate host

Run the [standalone server](STANDALONE.md) on a host that can reach your lights. Allow Home Assistant to reach its [LAN address](STANDALONE.md#connect-from-another-host). You can skip the integration if the Web UI is all you need.

## Install the integration

1. With HACS installed, [open the repository in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=justinmahood&repository=wavefront&category=integration). Alternatively, open HACS, select **⋮ → Custom repositories**, paste `https://github.com/justinmahood/wavefront` and choose **Integration** as the [repository type](https://www.hacs.xyz/docs/faq/custom_repositories/).
2. [Download](https://www.hacs.xyz/docs/use/download/download/) **Wavefront** in HACS and restart Home Assistant Core.
3. [Add the integration](https://my.home-assistant.io/redirect/config_flow_start/?domain=wavefront) or open **Settings → Devices & services → Add integration** and search for **Wavefront**.

### Choose the engine URL

Enter the base URL that **Home Assistant Core** can reach. The strand IP, the Ingress page in your browser and paths like `/api` don't belong in this field.

| Where the engine runs | Example URL |
| --- | --- |
| Home Assistant OS app on the same host | `http://localhost:8099` |
| A different computer, or outside Core's container network | `http://192.168.1.20:8099` using the engine host's LAN address |

Inside an isolated container, `localhost` refers to that container. If the same engine moves, use **Reconfigure** on the integration entry. Test the new light entity by changing brightness and check that the Web UI updates.

## Entities

Each primary display starts with **Light**, **Effect Speed** and **Palette**. The light handles power, brightness, RGB, supported white temperatures and effects. Choose **Off** in the effect picker to stop an animation.

An independent bulb or strip is its own primary display. A complete layout includes every output of each device it uses. Group two bulbs into a complete display and you get one light for the pair. The same rule applies to panels, strands, fixed layouts and mixed device types. A partial layout leaves the individual lights available.

When two layouts cover exactly the same devices, a whole-device assembly takes precedence over a fixed copy. For equivalent assemblies the first in inventory order is primary. Different sets of devices can each have a primary display.

### Enable optional controls

Open **Settings → Devices & services → Entities**, filter by **Wavefront** and include disabled entities. Open the entity you want, select its settings and enable it. You can enable controls individually. Existing registry choices survive a normal reconnect.

| Where to look | Disabled by default |
| --- | --- |
| Member devices and alternate layouts | Independent light, speed and palette |
| All devices and complete displays | Stop Effect button, Music Visualizer and Live Sync Priority |
| Individual devices | Stream FPS, Sensitivity, Smoothing, Active Mode, Live Sync Status, DDP Stream FPS, 3D Geometry Map and the full scene picker on compatible hardware |
| Wavefront Engine | One group light per complete saved space for power, average brightness and RGB. Choose animations and music for the space in Wavefront. |

The engine hub keeps Discover Devices, Reconnect Sendspin and Sendspin Sync Offset under configuration and diagnostics. Partial layouts, incomplete spaces and temporary selections stay in [Wavefront playback](USER_GUIDE.md#play-on-lights).

### Control a running animation

If you start an animation in Wavefront, open the **same display** in Home Assistant. The light shows the running effect. Change **Effect Speed**, **Palette** or the effect itself to edit that session. **Stop Effect** releases it and restores the previous output. For an effect started directly on a light, **Stop Effect** returns to the last solid RGB or white setting. Use Wavefront for Wave's speed in meters per second and for coordinated music settings.

Use the **Take control** action (`wavefront.take_control`) with a single Wavefront light or device. For a music group, select its exact display or enabled space light. The action rejects a member of a larger destination, area and label filters, and an empty selection. The integration logs a warning if Wavefront reclaimed the lights but could not confirm departure. With automatic AudioSync or whole-engine Sendspin, select the owning display or device. With DDP or Art-Net, select the affected device. These [one-way inputs](API.md#reclaim-an-external-destination) can only be ignored locally. **Stop Effect** never requests group departure.

The light’s `engine_source` and `engine_target_id` describe the last delivered frames. Check `engine_owner` and `engine_actions` for control rights. When one strand fails, `engine_health` and `engine_failed_members` identify the problem and the owning display can still offer Stop. If two displays use the same strands, only the selected display controls the session. A second display can report `engine_mode: shared`. For a space or temporary selection, use **Setup → Playback** in Wavefront.

Under **Live Sync Priority**, choose **Displays & spaces only** to let a device follow targeted music or **Off (Manual)** to block automatic inputs on the device. An assembly's setting only controls music for that assembly. Explicit speech and calibration still work.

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
| `wavefront.play_scene` | Run a scene by name or scene code. Accepts optional `brightness` (1–100). |
| `wavefront.play_custom_scene` | Play a customizable scene with optional `speed` (0–100), colors, and `brightness` (1–100). Supply `color_1` through `color_3` or a `colors` list of hex strings or RGB triplets. The list takes precedence. |
| `wavefront.stop_effect` | End eligible direct effects on the selected displays. With no target, stop all eligible owners once, including nonprimary displays. Idle lights stay unchanged. A replacement animation keeps playing if the request arrives late. |
| `wavefront.take_control` | [Reclaim one external destination](#take-control-of-one-destination). Select one exact light or device. Broadcast and area targets are rejected. |
| `wavefront.speak` | Play a TTS announcement on a speaker and arm the selected lights for Sendspin speech animation. |
| `wavefront.discover` | Start discovery on all configured engines. |

### Talking Tree

[Pair the original whole-engine client with Music Assistant](../addon_wavefront/DOCS.md#sendspin), then choose a speaker or Music Assistant sync group whose audio reaches the engine through Sendspin. The Home Assistant action can play speech even when the engine runs outside the app. The app’s **Setup → Advanced controls → Make the Tree Talk** controls use the [Supervisor adapter](API.md#speech-controls) to list speakers and voices. Refresh keeps valid speaker and voice selections and preserves unsaved mood and chime changes.

```yaml
action: wavefront.speak
target:
  entity_id: light.christmas_tree
data:
  message: "Welcome home!"
  media_player_entity_id: media_player.living_room
  tts_entity_id: tts.example
  mood: cheerful
```

### Take control of one destination

Use the exact destination currently following a group. For a space, enable its light entity and target that entity. A member cannot reclaim the whole space. The action requires one explicit entity or device and rejects areas, labels and empty targets.

```yaml
action: wavefront.take_control
target:
  entity_id: light.christmas_tree
```

### Scenes and targets

The scene and stop actions support `entity_id`, `device_id`, `area_id`, and `label_id` targets. Use a Home Assistant device or entity, or pass a full live display ID from [the engine inventory](API.md#websocket-events) as `device_id`. Use the full ID for an assembled display. A bare hardware ID only selects that device. When a display and its individual strands are selected together, the display receives one command.

Omit the target to stop effects on their owning lights or play a scene on every compatible strand. A stop broadcast skips other names for the same active display. End space playback and coordinated music at their original source. Area and label targets skip unsupported displays while retaining eligible members in the selected area or label. Explicitly targeting an RGB-only strand or mixed display for a scene returns an error before sending commands.

```yaml
action: wavefront.play_scene
target:
  entity_id: light.christmas_tree
data:
  scene: "Classic Christmas"
  brightness: 80
```

```yaml
action: wavefront.play_custom_scene
target:
  entity_id: light.christmas_tree
data:
  scene: "Christmas Stripe B"
  speed: 55
  colors: ["#0080FF", "#FF00C0", "#FFFFFF"]
```

To end a scene or animation on that light, use the same target.

```yaml
action: wavefront.stop_effect
target:
  entity_id: light.christmas_tree
```

## Troubleshooting

If no integration appears after installing it through HACS, restart Home Assistant Core and reopen **Settings → Devices & services → Add integration**. For missing strands, connection problems or unexpected colors, see [Troubleshooting](TROUBLESHOOTING.md).
