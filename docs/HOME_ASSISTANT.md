# Home Assistant integration

The integration connects to the engine over HTTP and receives state updates over WebSocket. See the [README](../README.md#run-with-home-assistant) for installation. If you move the same engine to a new address, use **Reconfigure** on the integration entry to update its URL.

## Entities

| Domain | Entities and controls |
| --- | --- |
| `light` | Power, brightness, RGB, white temperature (2000–9000 K), and an effect picker with built-in streams, saved stream presets, and favorite scenes. |
| `select` | Palette, full onboard scene catalog, music visualizer, and live sync priority. |
| `number` | Effect Speed (0–100), Stream FPS (10–50 in Home Assistant), Sensitivity (10–300%), Smoothing (0–95%), and Sendspin Sync Offset (−500 to 2000 ms). The engine caps FPS at its configured maximum. |
| `button` | Stop Effect, Discover Devices (available when a driver supports discovery), and Reconnect Sendspin. |
| `sensor` | Active Mode, Live Sync Status, DDP Stream FPS, and 3D Geometry Map. |

A virtual light reports the engine's power, brightness and RGB values immediately. It has no white temperature or onboard scene selector. Group lights expose white temperature only when every strand supports a shared range. Streaming effects work on both virtual and physical lights.

On an H6870, the light's effect picker includes favorite onboard scenes. Use **Built-in Scene (All 161)** to browse the full catalog. **Stop Effect** returns the strand to its last solid RGB or white setting. Select **Off (Manual)** under **Live Sync Priority** on a strand to block automatic music, including group music, and external pixel senders. The group setting only controls unified music for that group. Explicit speech and calibration still work.

The H6870 light shows power, brightness, RGB, and white temperature from the strand's last LAN status reply. A change made in the Govee app appears after the next successful poll. After a light command, the engine requests a fresh reading. The light's `last_seen` attribute shows the latest reply timestamp delivered to Home Assistant. Idle polls refresh the timestamp in the engine's REST API without sending entity updates. Its `engine_mode`, `engine_power`, and `engine_brightness_pct` attributes show what the engine requested. The Active Mode sensor also reports the engine's mode.

A physical strand starts unavailable until it replies. After three consecutive missed polls its entities become unavailable, and the next reply brings them back. Live Sync Priority, the engine diagnostics sensors, discovery, and Sendspin bridge controls remain available while Home Assistant is connected to the engine and the strand is listed. Live Sync Priority survives engine restarts.

## Actions

| Action | Use |
| --- | --- |
| `govee_h6870.play_scene` | Run a scene by name or scene code. Accepts optional `brightness` (1–100). |
| `govee_h6870.play_custom_scene` | Play a customizable scene with optional `speed` (0–100), colors, and `brightness` (1–100). Supply `color_1` through `color_3` or a `colors` list of hex strings or RGB triplets. The list takes precedence. |
| `govee_h6870.stop_effect` | Return to the last solid RGB or white setting. |
| `govee_h6870.speak` | Play a TTS announcement on a speaker and arm the selected lights for Sendspin speech animation. |
| `govee_h6870.discover` | Start discovery on all configured engines. |

For Talking Tree, choose a speaker or Music Assistant sync group whose audio reaches the engine through Sendspin. The Home Assistant action can play speech even when the engine runs outside the add-on. The add-on’s **Talk** controls use the [Supervisor adapter](ARCHITECTURE.md#speech-controls) to list speakers and voices. Refresh keeps valid speaker and voice selections and preserves unsaved mood and chime changes.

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

The scene and stop actions support `entity_id`, `device_id`, `area_id`, and `label_id` targets. Omit the target to stop effects everywhere or play a scene on every compatible strand, including H6870 members of mixed groups. Area and label targets skip unsupported devices and groups while retaining compatible members in the selected area or label. Explicitly targeting an RGB-only strand or mixed group for a scene returns an error before sending commands.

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

If no integration appears after installing it through HACS, restart Home Assistant Core and reopen **Settings → Devices & services → Add integration**. For missing strands, see [Add-on configuration](../addon_h6870_engine/DOCS.md#static-devices-example).
