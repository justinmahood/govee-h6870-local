# REST and WebSocket API

[Documentation](README.md) / API

The HTTP server listens on TCP `8099` by default. Keep it reachable only from clients you trust. The direct listener accepts commands without authentication. Keep pairing tokens out of logs and screenshots.

[Quickstart](#try-the-api-without-hardware) · [Target IDs](#choose-a-target) · [Routes](#routes) · [Commands](#light-commands) · [Displays](#logical-displays) · [Spaces](#spaces) · [Playback](#coordinated-playback) · [Events](#websocket-events)

## Try the API without hardware

Start the [virtual tree](STANDALONE.md#try-a-virtual-tree) with `examples/virtual-tree.json`. Stop any animation in the Web UI. In a second terminal with the Python environment active, run these commands in a POSIX shell.

```bash
base=http://127.0.0.1:8099
curl -fsS "$base/api/devices"
curl -fsS "$base/api/devices/tree/command" -H 'Content-Type: application/json' \
  -d '{"on":true,"brightness":50,"rgb":[20,40,60]}'
curl -fsS "$base/api/devices/tree/frame" | python -c \
  'import json, sys; f = json.load(sys.stdin); print(f["id"], len(f["pixels"]), f["pixels"][0])'
```

Expect `tree 500 [10, 20, 30]`. The command sets the requested RGB value. The frame shows the virtual driver's output after 50% brightness.

### Play a wave and stop it

Save this as `wave.py` and run `python wave.py` with the same server running. It uses the Python standard library. Watch the output strip in [Advanced controls](http://127.0.0.1:8099/advanced#control).

```python
import json
import time
from urllib.parse import quote
from urllib.request import Request, urlopen


def request(path, data=None, method=None):
    body = json.dumps(data).encode() if data is not None else None
    req = Request("http://127.0.0.1:8099/api/" + path, data=body, method=method,
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=10) as response:
        return json.load(response)


catalog = request("displays")
tree = next(item for item in catalog["items"] if item["id"] == "device:tree")
path = "displays/" + quote(tree["id"], safe="")
selection = {"revision": catalog["revision"]}
layout = request(path + "/preview", selection)
print(len(layout["points"]), layout["outputs"])

session = request(path + "/playback", {**selection, "effect": catalog["wave_effect"]})
try:
    time.sleep(5)
    print(request("playback")["state"])
finally:
    request("playback", {"session_id": session["session_id"]}, method="DELETE")
```

The preview reports 500 points without changing the lights. Playback starts asynchronously. With only this session running, expect `playing` and then a return to the solid color. The stop request uses the ID from the start response, so it can only stop that session.

## Choose a target

The demo strand appears in several inventories. Pick the ID and revision that belong to the operation. Treat all IDs as opaque strings and URL-encode each ID when using it in a path.

| Task | Read first | Example request |
| --- | --- | --- |
| Command one device or inspect its frame | `GET /api/devices` → `devices[].id` | `POST /api/devices/tree/command` |
| Use direct controls on a device or complete display | `GET /api/info` → `live_displays[].id` | `POST /api/displays/device%3Atree/live/command` |
| Preview, play or control a display, including a fixed layout | `GET /api/displays` → `items[].id` and `revision` | `POST /api/displays/device%3Atree/playback` |
| Play a saved space or a temporary set of displays | `GET /api/spaces` → `spaces[].id` or `displays[].id`, plus `revision` | `POST /api/spaces/playback` with `space_id` or `display_ids` |
| Update or stop one manual session | Start response or `GET /api/playback` → `sessions[].session_id` | `PATCH /api/playback` or `DELETE /api/playback` |
| Stop observed direct runs | `GET /api/info` → `active_runs[]` with `stop` permission | [`POST /api/control/stop`](#guarding-edits-and-stop) |
| Reclaim an external controller | `GET /api/info` → `external_controls[]` with `take_control` permission | [`POST /api/control/take`](#reclaim-an-external-destination) |
| Configure a Music Assistant destination | `GET /api/sendspin/targets` → `targets[].id` and `revision` | `PUT /api/sendspin/targets` |

Direct controls support the full set of [light commands](#light-commands). A saved layout gets live controls when it covers every output on its devices. For a space, use [selection commands](#play-one-display) for power, brightness or RGB, and use playback for effects. Selection commands require complete output coverage. For an HTTP 409 on a layout edit, read the catalog again and check the selection before retrying.

## Routes

Send JSON bodies with `Content-Type: application/json`. Replace `{id}` with the identifier for that route. Lists in braces indicate alternative path segments.

### Inventory and device settings

| Method and path | Purpose |
| --- | --- |
| `GET /api/info`, `GET /api/scenes` | Engine snapshot, bridge status and scene catalog |
| `GET /api/drivers` | Registration fields, selection and discovery capabilities |
| `GET /api/drivers/{driver}/candidates` | List selectable lights without registering them. Send the chosen `device_id`, `name` and `driver` to `POST /api/devices`. |
| `POST /api/discover` | [Scan one or all providers](#device-registration-and-discovery) |
| `GET /api/devices`, `POST /api/devices` | List or register devices |
| `PATCH /api/devices/{id}`, `DELETE /api/devices/{id}` | Edit settings or remove a device |
| `POST /api/devices/reorder` | Set segment and external pixel order |
| `GET /api/devices/{id}/frame` | Read the latest virtual RGB output |
| `PUT /api/devices/{id}/layout`, `POST /api/devices/{id}/identify` | [Edit positions or briefly highlight one output](#display-geometry) |

### Displays, spaces and playback

| Method and path | Purpose |
| --- | --- |
| `GET /api/displays`, `POST /api/displays` | List displays or [create a fixed layout or assembly](#logical-displays) |
| `PUT /api/displays/{id}`, `DELETE /api/displays/{id}` | Edit or remove a configured display |
| `GET /api/displays/{id}/preview` | Render a local editor clip with `revision` and `effect` query parameters |
| `POST /api/displays/{id}/preview`, `POST /api/displays/{id}/playback` | [Inspect the layout, preview an effect or start playback](#play-one-display) |
| `GET /api/spaces`, `POST /api/spaces` | List or [create spaces](#spaces) |
| `PUT /api/spaces/{id}`, `DELETE /api/spaces/{id}` | Edit or remove a saved space |
| `GET /api/spaces/{id}/scan` | Download the last space scan |
| `POST /api/spaces/preview`, `POST /api/spaces/playback` | [Preview](#place-and-preview-displays) or [play](#coordinated-playback) a space or temporary selection |
| `POST /api/displays/{id}/command`, `POST /api/spaces/{id}/command` | Apply one power, brightness or RGB change using the catalog revision |
| `GET /api/playback`, `PATCH /api/playback`, `DELETE /api/playback` | Inspect manual sessions, change a running animation or release a session |
| `GET /api/spaces/playback`, `DELETE /api/spaces/playback` | Inspect or stop sessions in the same registry |

### Direct control and calibration

| Method and path | Purpose |
| --- | --- |
| `POST /api/control/stop` | [Stop a nonempty list of observed direct owners](#guarding-edits-and-stop) |
| `POST /api/control/take` | [Reclaim one observed external session](#reclaim-an-external-destination) |


Use `/api/devices/{id}` with a local device ID or `/api/displays/{id}/live` with the full, URL-encoded ID from `live_displays`. Partial layouts and layouts with missing outputs return HTTP 404 on live routes. Append one of the following suffixes.

| Method and suffix | Purpose |
| --- | --- |
| `POST /command` | Apply a [direct command](#light-commands). The response contains `device` or `display` according to the path. |
| `GET /map`, `GET /xmodel` | Read coordinates or export an xLights model |
| `GET /map/replay` | Download the last finished [live scan](#live-mapping) |
| `POST /mapper/{pattern,capture,reset,solve}` | [Calibrate from fixed camera angles](PYTHON.md#calibrate-from-fixed-camera-angles) |
| `POST /speech/arm` | Arm the speech visualizer or release it by token |

### Music, speech and presets

| Method and path | Purpose |
| --- | --- |
| `GET /api/sendspin`, `POST /api/sendspin` | Read the original client status, change latency or reconnect |
| `GET /api/sendspin/targets`, `PUT /api/sendspin/targets` | List or configure [display and space destinations](#music-assistant-displays) |
| `POST /api/sendspin/targets/pairing` | Request a private token for one destination |
| `GET /api/speech/options`, `POST /api/speech/say` | List available voices and speakers or [play an announcement](#speech-controls) |
| `GET /api/presets`, `POST /api/presets`, `DELETE /api/presets/{id}` | List, save or delete [Designer presets](PRESETS.md#designer-api) |

### Browser and WebSockets

| Method and path | Purpose |
| --- | --- |
| `GET /`, `GET /home`, `GET /advanced`, `GET /static/{filename}` | Main UI, advanced device controls and browser assets |
| `WS /ws` | [Snapshots, events and live display commands](#websocket-events) |
| `WS /ws/designer` | [Designer controls, RGB preview and meters](PRESETS.md#designer-api) |
| `WS /ws/mapper` | [Camera calibration](#live-mapping), preview and capture |

The optional [Virtual WLED interface](ARCHITECTURE.md#virtual-wled) also serves WLED JSON routes.

## Device registration and discovery

The `version` and `source_revision` fields in `GET /api/info` identify the running app and the source commit used for the Supervisor build. Local builds normally report a null source revision.

The `drivers` array in `GET /api/drivers`, `GET /api/info` and WebSocket snapshots
describes the registry captured by this runtime. An empty array means no drivers
are enabled. Each entry has a stable `name`, display `label`, a `discoverable` flag,
top-level registration `fields` and nested `options`. Use `name` as the submitted
`driver`. Fields include a name, label, kind, required flag and optional inclusive
integer bounds (`minimum` and `maximum`). A null `options` permits a JSON object
subject to the host's validator. An empty list means no driver options. Omit
`options` for built-ins. The catalog contains no device settings or credentials.
Device capabilities come from the registered output and can vary by device.

For a host running the [panel driver example](../apps/server/README.md#register-a-custom-driver), post
`{"driver":"panel","device_id":"wall","options":{"width":64}}` to `/api/devices`.
The engine validates and persists the entry just as it does at startup. Use a
stable ID for application drivers. For virtual devices the server generates an ID when omitted.
For an H6870, post `{"ip":"192.168.1.50"}` with the actual strand address.
A matching address reuses the existing device and a supplied ID is a suggestion. The response includes `device` and `devices`. Driver options stay out
of snapshots. Use public error messages in validators and keep secrets in the host.

For a discoverable driver, post its name (for example `{"driver":"h6870"}`) to `/api/discover` to scan just that provider, or send
an empty body or `{}` to scan all enabled providers. An unsupported provider
returns HTTP 400 without scanning. The response includes the complete inventory,
including previously registered devices.

## Inventory and displays

With the virtual demo running, send these requests once in order. Devices and displays persist in the [data directory](ARCHITECTURE.md#runtime-and-storage).

| Request | JSON body |
| --- | --- |
| `POST /api/devices` | `{"driver":"virtual","device_id":"strip","pixel_count":12}` |
| `PATCH /api/devices/strip` | `{"name":"Strip","reverse":true}` |
| `POST /api/devices/reorder` | `{"device_ids":["tree","strip"]}` |
| `GET /api/displays` | Read the current `revision` for the next request |
| `POST /api/displays` | `{"revision":"current-revision","name":"Combined tree","assembly":{"device_ids":["tree","strip"],"arrangement":"interleaved"}}` |

Substitute the returned `display_id` for `{id}` in `POST /api/displays/{id}/live/command`. Send `{"effect":"3D: Double Helix"}` to animate 512 pixels. Send `{"stop_effect":true}` to the same endpoint to stop.

Deleting an assembled display keeps the strands. Deleting a device removes it from assemblies and drops any that become empty. Devices listed in startup configuration return on the next launch. See [editable settings](PYTHON.md#devices-and-displays).

## Light commands

Send the same direct command body to a device or a complete display. Check the target's `capabilities` before exposing white temperature or onboard scenes.

| Field | Value |
| --- | --- |
| `on`, `stop_effect` | Boolean |
| `if_control` | Opaque guard from the current display’s `control` object |
| `brightness`, `speed` | Integer percentages, 1–100 and 0–100 respectively |
| `rgb`, `kelvin` | Three RGB channels or a supported white temperature in kelvin |
| `effect`, `scene` | Use the names from `/api/info` or the scene catalog |
| `palette`, `custom_colors` | Palette name or array of RGB triples or hex colors |
| `stream_fps`, `front_yaw_deg` | Integer frame rate subject to the configured cap, or rotation in degrees |
| `sync_source` | `sendspin`, `sendspin_targets`, `wled_ddp` or `off` for [live input priority](USER_GUIDE.md#choose-a-live-input) |
| `music_visualizer`, `music_sensitivity`, `music_smoothing` | Visualizer name, sensitivity (10–300) and smoothing (0–95) |

For compatibility, `ddp_enabled` and `music_sync_enabled` also accept booleans. A supplied `sync_source` takes precedence over both.

Live displays [validate a command](../packages/engine/src/wavefront_engine/engine/commands.py) before changing settings, stopping streams or writing to controllers. Send a JSON object with at most one of `effect`, `scene`, `rgb` and `kelvin`. The engine rejects unknown fields, unknown effects, conflicting actions and malformed colors with HTTP 400 or a WebSocket `error`. Brightness, speed and other slider values retain their range limits. RGB channels must be integers from 0 to 255. A custom palette accepts up to 15 RGB triples or six-digit hex strings. An explicit `scene` selects an onboard scene. Use `effect` for a stream, custom preset or onboard scene. Non-numeric yaw values are rejected, except that booleans and non-finite values retain the legacy reset to zero.

For a live display, `{"on":true,"brightness":70}` sets each member to 70% and turns on any lights that are off. Each light keeps its own color or white temperature. Send `{"brightness":70}` to adjust brightness alone. When the display is off or showing a solid color, `{"on":true}` by itself recalls the display’s saved solid setting.

Starting an animation without a brightness keeps each member's own level, even when the levels differ. A live solid command without a brightness uses a common member level when available and the display level otherwise.

Use `{"stop_effect":true}` to end an active direct effect. The aliases `{"effect":"Off"}` and `{"scene":null}` do the same. Stop on an idle display does nothing, even with `"on":true`. A separate brightness change still applies. When an animation stops, each acquired output returns to its own previous state, including off. Dimming during playback updates its return level. Power cycling a device does not relaunch a retired animation.

On an assembled display, an explicit whole-display RGB or Kelvin command saves a solid and its level. When `has_saved_solid` is true, send `{"recall_saved_solid":true}` to apply that color and level to all members. The only optional field is `if_control`. Recall takes manual control. An explicit RGB, Kelvin or power-off command also takes manual control.

If an assembled display reports a non-null `unsaved_preferences` token, the settings could not be saved. Send `{"retry_save":"<token>"}` alone to retry persistence without sending any light commands. A superseded token returns HTTP 409.

For a direct stream on a device or display, `speed`, `palette` and `custom_colors` supplied at start or during playback apply to that run. Edit those settings while idle to change the saved defaults. While the run is active, the target's `direct_delivery` object maps each device ID to `frames`, `first_frame_ms`, `max_gap_ms` and `delivery_errors`. It returns to `{}` after Stop.

For automatic Sendspin or WLED AudioSync, read `devices[].live_sync_delivery` from `GET /api/devices`. It holds the same four counters for that device and returns to `null` on release. A direct effect with a bound input reports its counters under `GET /api/playback`. These measure driver deliveries. Visual synchronization still needs a separate observation.

For a manual animation playing on this exact display, `effect`, `speed`, `palette` and `custom_colors` edit the running session. Omitted settings stay unchanged. Use the playback API for Wave's speed in meters per second. Brightness changes keep playback running. `stop_effect` releases the session and restores the previous output. Power off cancels the return to that run. With no external controller, RGB, white and onboard scenes can replace direct playback. During external control, reclaim the exact owner first or these replacements return 409. Edit a space, temporary selection or coordinated music stream at its own source.

### Guarding edits and Stop

While a device is busy, a snapshot can return its last published state with `state_pending: true`. The first read can wait if nothing has been published yet. Keep the last known values visible and wait for a fresh update before treating a pending write as complete. Use `reported_state` for hardware observations.

Read `control` from the live row, a WebSocket snapshot or the corresponding row of `GET /api/devices`. The separate `source` field describes frame delivery. A healthy strand can keep playing while another strand reports an error, so a mixed delivery state can still have a single owner.

- Use `control.owner_target_id` to find the controlling display. Only that target offers the actions in `control.actions`. An alias can show the owner without offering Stop.
- When `edit` or `stop` is available, capture `control.guard` with the user's action. Send it back unchanged, for example `{"if_control":"<guard>","speed":72}` or `{"if_control":"<guard>","stop_effect":true}`. A stale guard or a conflicting target returns HTTP 409. Refresh and let the user decide how to proceed. Retrying with the new guard can end a different animation.
- Immediate commands without a guard operate on the current state. The old `if_source` field is rejected. Use `control.health` and `control.failed_members` to show delivery problems. A native scene is stoppable only after a successful upload in this engine lifetime.

The `active_runs` list in `GET /api/info`, `GET /api/devices` and WebSocket snapshots includes each registered direct run once. For a display session whose layout has been deleted, use its `owner_target_id` and `guard` from this list. Space and temporary selections remain addressable through the playback API.

For a multi-display Stop, send a nonempty list to `POST /api/control/stop`. A malformed list returns HTTP 400 before any Stop is dispatched. The engine deduplicates exact target and guard pairs, reserves matching runs together and signals all of them before waiting for restoration.

```json
{"targets":[{"target_id":"display:tree","if_control":"<guard>"}]}
```

The response has one `results` entry per distinct pair in request order. Each entry echoes both fields and sets `status` to `stopped`, `stale` or `failed`. A missing or replaced run or a conflict produces `stale`. Check for failed restorations even on HTTP 200. Incomplete display writes include the member outcomes. Use the session-specific playback endpoint for a space or temporary selection.

### Reclaim an external destination

Read the active owner's `control` on a live display or find the matching entry in `GET /api/info` → `external_controls`. A named Music Assistant destination also exposes `playback.control` in `GET /api/sendspin/targets`. Offer **Take control** only when `actions` includes `take_control`. A member of a larger destination points to the owner. Show the entire scope before acting on a space.

Send `POST /api/control/take` with all three fields from that observation.

```json
{
  "target_id": "display:tree",
  "control_session_id": "<control_session_id>",
  "if_control": "<guard>"
}
```

The Python equivalent is `await engine.take_control(target_id, control_session_id=session, if_control=guard)`. A malformed body returns 400. A stale owner, alias, session or guard returns 409. Refresh the view and require a new user action before trying again.

The response includes `operation_id`, `target_id`, `control_session_id`, `local` and `departure`. Local reclaim drains the interrupted writers first. Check `local` for `reclaimed` or `degraded`. On a restoration failure, inspect `error` for a named destination or `failed_members` for a one-way input. Remote failure leaves local control intact.

| External controller | Scope and result |
|---|---|
| Named Sendspin destination | The whole selected display or space. After local release, allow up to two seconds for departure. The bridge reports `confirmed` when the same connection changes from the observed group to a different stopped group. A socket write, pause, timeout or disconnect alone leaves it `unconfirmed`. The bridge cannot count the remaining speakers. |
| Automatic WLED AudioSync or whole-engine Sendspin | `one_way: true`, `execution: "wavefront"`. Ignore that feed on the claimed display or device until the producer releases it or samples stop for 2.5 seconds. Other subscriptions and direct audio bindings continue. |
| DDP or Art-Net | `one_way: true`, `execution: "external_frames"`. Ignore valid traffic on the addressed device until the range has been quiet for three seconds. Other devices continue independently. |

For a named destination, device restoration can take longer than the 2.5-second Sendspin receive timeout. During a pending departure, incoming samples still count as traffic but cannot drive the lights. A real timeout, changed group or disconnected client prevents a delayed leave from targeting a different session. If departure is unconfirmed, check membership in Music Assistant before making another selection.

Both one-way cases return `departure: "not_applicable"`. Suppressed traffic extends the quiet period without renewing hardware control. The next eligible interval receives a fresh session and guard. A direct effect with an audio binding uses the normal playback controls.

Direct sessions keep their original playback IDs. Look for `suspended_device_ids` in playback status. A fully interrupted playing session reports `suspended`. A partial interruption leaves the other outputs playing. Direct Stop by playback ID cancels the return without stopping the external writer.

### Incomplete writes and delayed state

Manual member writes on assembled displays and revisioned display or space selections share one three-second budget per group. Direct display Stop also bounds its member restoration. On HTTP 502, inspect `members.succeeded`, `members.failed` and `members.skipped`. Skipped includes queued work cancelled before it started. A running call can still change a light after the response.

When `members.pending` is present, record the top-level `operation_id`. The engine rejects conflicting commands on pending outputs. The `command_completed` WebSocket event carries that ID and the final member lists. Do not resend the group. Refresh state if the connection drops. A snapshot marked `state_pending: true` contains the last published values while a write holds the state lock.

## Display geometry

A device snapshot's `display_type` is `strand`, `point`, `strip` or `area`. `GET /api/displays/{id}/live/map` reports each member’s type in `member_display_types`. Read `GET /api/devices/{id}/map` for coordinates in frame order. A [Hue light](HUE.md) is a single point. Streaming channel IDs are internal to the driver.

An editable map includes `placement` with `labels` in map order, an opaque `revision` and a `stale` flag. Send the current revision and a full list of coordinates to `PUT /api/devices/{id}/layout`. For example, a two-light display accepts the following body after you substitute its revision.

```json
{"revision":"revision-from-map","points":[[-0.7,0.3,0.8],[0.5,0.1,0.4]]}
```

X and Y range from −1 to 1 and Z from 0 to 1. Success returns the updated map with `source` set to `engine` and a fresh revision. Send `"points": null` with that revision to delete the override and restore `source` to `driver`. Both operations affect only the local engine. Invalid coordinates return 400. On 409, reload the map. If `stale` is true, the engine is using defaults because it could not apply the saved file. Restore the original device configuration or explicitly reset the override before saving new positions.

To identify a light on an idle device with editable positions, post `{"revision":"revision-from-map","index":0}` to `/api/devices/{id}/identify`. Use the zero-based index in the map. This sends a white highlight with all other channels on the same device dark for about 1.2 seconds. The engine then restores its last known state unless another command has taken control. Success returns `{"ok":true}`. A stale map or active stream returns 409. Invalid input returns 400 and device communication failures return 502. This operation does not edit positions.

### Live mapping

The [mapping guide](MAPPING.md) covers camera movement, the flashing patterns and the review process. The examples below use placeholder IDs for physical lights.

For an editable multi-output area, check `placement.fixture_scan` and `placement.stale` in the device map. Send `{"type":"start_fixtures","device_id":"…","revision":"…"}` to `/ws/mapper` only after the user starts a scan. This flashes the idle area for up to two minutes. The sequence uses logical channel order and the same codebook and keyframe messages as the tree. Send an increasing nonnegative `burst` with each frame. Finish releases the lights and returns `{"type":"draft","map":…}`. No positions are saved by finishing.

The draft includes the original `revision`, `captures_used` and `channels` in logical order. Each row has an index, accepted view count, ray angle in degrees, median reprojection error as a percentage of image height and either a local XYZ `point` or a null point with a reason. Keep previous positions for unresolved channels. After review use the [layout endpoint](#display-geometry) with the exact original revision. A new scan, cancel or disconnect releases the previous session. A manual command takes priority.

For a saved space send `{"type":"start_space_scan","space_id":"…","revision":"…","reference":"display:tree","height_m":2.1}`. Use the space catalog revision and one member display ID. Measure its vertical span from the lowest to the highest light. The scan requires idle, complete outputs with distinct local positions. All members flash together. Finish returns a draft with `placements`, `quality` per display, `space_id` and the original revision. Preview and save with the ordinary space endpoints. Only placements change. Download the last observation set with `GET /api/spaces/{id}/scan`. Its `space_scan_v1` models use anonymous indices in membership order.

The browser sends `{"type":"start","display_id":"display:tree"}` on `/ws/mapper`. Use the full display ID. The server replies with `started` and the codebook before forwarding timing and preview events. Send `keyframe` for each decoded view, `set_speed` to change the slot interval and `finish` to solve and save. A new `start` or `cancel` releases the previous scan before acknowledging the request. The [runtime session](../packages/engine/src/wavefront_engine/engine/live_calibration.py) owns the beacon timing, lease and map checks for both the WebSocket and embedded Python clients.

A `preview_status` with `reason: "camera_path"` warns about a sudden change in camera position. A later `preview_3d` clears the warning. A rejected final solve leaves the active map unchanged.

The area replay at `GET /api/devices/{id}/map/replay` uses `fixture_scan_v1` with a logical channel count, timestamp, outcome and indexed keyframes. Private output identities remain local. A failed finish with at least two accepted views retains observations for offline diagnosis. Run `python -m scripts.replay_mapper scan.json` to re-solve an exported scan.

For strands, `GET /api/displays/{id}/live/map/replay` returns a JSON attachment with `format: "live_video_sfm_v1"`, UTC `captured_at`, solver `outcome` (`solved` or `rejected`), ordered `calibration_layouts` and up to 36 decoded `keyframes`. Each keyframe contains `burst`, `aspect` and raw address observations (`index`, `u`, `v`, `conf`). The export omits device IDs and camera images. HTTP 404 means there is no target or saved scan. HTTP 409 means the file is unreadable or incompatible with the current strand order or wiring. See [offline replay](../CONTRIBUTING.md#replay-a-live-scan).

## Logical displays

`GET /api/displays` reads the engine's display catalog. Fetch it on demand. Geometry stays out of the regular device status feed.

Every configured display has a `display:<id>` key. Use the exact key returned by the catalog for playback, space membership, pulse origins and edits. Read `source` and `assembly` to determine how to edit a display. A whole device also has an automatic `device:<id>` layout. Renaming a display preserves its key. Deleting and recreating one generates a new key.

| Field | Meaning |
| --- | --- |
| `revision` | Opaque token for the current inventory, source geometry and saved displays. |
| `items` | All displays in a common format. This is the same list as `GET /api/spaces` → `displays`. |
| `devices` | Automatic layouts named `device:<id>`. The arrays `outputs`, `points` and `labels` follow device frame order. An empty `outputs` array means the driver lacks stable bindings. |
| `displays` | Whole-device assemblies and fixed layouts in render order. Assemblies carry `assembly` and any joint camera map. Fixed layouts carry zero-based `missing` indices for unresolved outputs. |
| `preview_effects`, `preview_fps` | Available preview names and the playback rate of a preview clip. |

Use `items` to build a picker. Each entry includes `id`, `name`, geometry `kind`, sample `count`, `source` (device, assembly or saved), `automatic`, ordered `device_ids`, a `missing` count and conflicting display IDs in `conflicts`. The `complete` flag means the display covers every output on the devices it uses. Automatic music requires complete coverage across its selection and permission from each device.

Show `primary` entries first. An assembled display takes precedence over an exact copy and its individual devices. A complete saved layout can also stand in for its devices. Keep the other entries available, especially when editing a space. Always resolve saved references by ID, even when the display is secondary. The two detailed arrays remain available for editing geometry.

Create with `POST /api/displays`. The request below uses placeholders for the catalog revision and one opaque output ID. Take both from the same catalog.

```json
{"revision":"catalog-revision","name":"Reading light","kind":"point","outputs":["output-id"],"points":[[0.6,-0.1,0.8]]}
```

Use `point` for one sample, `strip` for an ordered path and `cloud` for a collection of points. Supply one finite XYZ triple per output, in the same order. Preserve scan coordinates even if they extend past the usual unit bounds. Each logical output may belong to one saved display. Automatic layouts remain available.

Replace with `PUT /api/displays/{id}` using the same fields. Delete with `DELETE /api/displays/{id}` and a JSON body containing just `revision`. Success returns the refreshed catalog plus `display_id`. A `displays_update` WebSocket event carries the new revision. Refresh before retrying a stale edit (409). Invalid, overlapping or unresolved bindings return 400. Missing saved IDs return 404.

`GET /api/displays/{id}/preview?revision=…&effect=…` renders four seconds of the selected effect. URL-encode the name and use the current catalog revision. The response is packed RGB bytes in display order, three bytes per sample per frame. No output session opens. This original endpoint uses `preview_effects` and local editor coordinates.

### Build a display from whole devices

To keep a tree connected to its live strand layouts and joint camera map, send the following fields to `POST /api/displays`. Use the ordered local device IDs from the catalog. Replace `lower` and `upper` with your IDs. Drivers without stable output IDs can participate as whole devices. For these displays the catalog returns an empty `outputs` list. The assembly stores device IDs, arrangement and offsets. The engine resolves frame positions from the current layout at playback.

```json
{"revision":"catalog-revision","name":"Tree","assembly":{"device_ids":["lower","upper"],"arrangement":"stacked"}}
```

The response includes `display_id`. Look up that ID in `items` to read its `assembly` and `has_joint_camera_map`. Edit them in place with `PUT /api/displays/{id}`. Send the name, revision and assembly with the complete ordered membership. Omitted arrangement and offsets preserve existing choices on edit. For new displays the defaults are `stacked` and no explicit offsets. Each entry in `offsets` maps a selected device ID to three numbers from −20 to 20. Send an empty object to clear offsets.

Choose `stacked`, `interleaved`, or `side_by_side`. Use `joint_camera_map` only with the original ordered devices of a scanned display. Choose another arrangement before changing that order. Keep fixed point layouts separate from whole-device displays.

Treat display IDs as opaque. Deleting a display leaves physical devices and independently saved layouts in place. Spaces referencing a deleted ID require repair.

### Play one display

Choose an ID from `GET /api/displays` → `items`. Use the display catalog's `revision` for both preview and live requests. A display can play independently of any saved space.

- `POST /api/displays/{id}/preview` with only `revision` returns the layout and output coverage. Add an `effect` from `playback_effects` or `music_effects` for a four-second RGB clip using the same placement as live playback.
- `POST /api/displays/{id}/command` accepts the display `revision` plus one or more fields from `{"on":true,"brightness":70,"rgb":[255,120,30]}`. Brightness is an integer from 1 to 100 and RGB uses three integer channels from 0 to 255. Send `{"on":false}` separately. Use `POST /api/spaces/{id}/command` with the space revision for a saved space. Every selected controller must be fully covered across the selection. A stale revision returns 409 and partial coverage returns 400 before any writes. The response lists controller IDs in `members.succeeded`, `members.failed` and `members.skipped`. HTTP 502 means incomplete delivery. Check the [member lists and pending writes](#incomplete-writes-and-delayed-state) before retrying, since successful writes remain in effect.
- `POST /api/displays/{id}/playback` with `revision` and `effect` starts live playback (202). Bind audio with `"inputs":{"audio":"sendspin"}` using an ID from `input_providers`. The same speed, pulse origin and partial-output consent rules apply as in [coordinated playback](#coordinated-playback). The URL supplies the entire selection.
- `PATCH /api/playback` takes `session_id`, `effect`, optional `style` and optional Wave `speed_mps`. This replaces the manual animation settings on the original layout without reacquiring outputs. An expired session ID returns 409. To change the audio feed on a direct session, use a separate [input edit](#direct-audio-inputs). For destination settings, edit the Sendspin destination.
- `GET /api/playback` reports all [manual playback sessions](#coordinated-playback). `DELETE /api/playback` with only a `session_id` releases that session. Both paths share the same sessions with the space playback routes.

An unknown display returns 404. A stale display revision or competing playback returns 409. Space-only edits do not invalidate the display revision.

## Spaces

`GET /api/spaces` lists `spaces` and available `displays`, including automatic displays for whole devices. Each choice lists its sample `count`, number of `missing` outputs and IDs of `conflicts` that would select the same outputs. A saved space keeps its ordered `display_ids` even if a display disappears. An `issue` explains a broken selection. Choose replacements or delete the space.

Use `POST /api/spaces` with the current space revision. This example uses the `tree` and `strip` devices from [the inventory walkthrough](#inventory-and-displays).

```json
{"revision":"space-catalog-revision","name":"Front yard","display_ids":["device:tree","device:strip"]}
```

Use at least two distinct displays. Use IDs from the catalog, including the opaque ID of a named display if you have one. Automatic displays follow the entire device registration. Named displays follow the saved definition. A display can participate in several spaces. Within a single space, each output must appear only once.

Replace with `PUT /api/spaces/{id}` using the same fields. Delete with `DELETE /api/spaces/{id}` and just `revision` in the JSON body. Both leave displays, device configuration and playback unchanged. Successful edits return the catalog plus `space_id` and emit a `spaces_update` event with the new revision. A `displays_update` also invalidates a space catalog. Compare its revision to `display_revision`. On 409 reload the catalog before editing. Invalid selections return 400 and an unknown space returns 404.

### Place and preview displays

Add an optional `placements` object to a space. Keys are selected display IDs. Each entry requires `position` in meters. Optional `mirror_depth` reverses the local Y axis before rotation to reconcile opposite camera depth conventions. Preserve it when editing a scanned placement. Optional `rotation` defaults to zero degrees and `scale` to one meter per local unit on each axis. Each triple uses X, Y, Z order. A membership edit that omits `placements` keeps existing placements for retained displays. Supply `{}` to clear all placements or send the complete desired set of overrides.

`POST /api/spaces/preview` is read-only. Supply the current revision plus either `space_id` or an unsaved selection like this one.

```json
{
  "revision": "space-catalog-revision",
  "display_ids": ["device:tree", "device:strip"],
  "placements": {
    "device:tree": {"position":[-1,0,0], "scale":[0.7,0.7,2.1]},
    "device:strip": {"position":[1,0,1.2], "rotation":[0,0,90]}
  }
}
```

The JSON response contains `revision`, metric `points` and ordered `members` with the effective transform, sample `start` and `count` for each display. Add an `effect` from the catalog's `preview_effects` to the same request to receive four seconds of packed RGB instead. The clip uses the same order and `preview_fps`. An outdated revision returns 409. Neither request changes playback or saves the selection.

An unsaved selection can contain just one display. The JSON layout also lists `outputs` with the `device_id` and the `selected` and `total` slot counts for each affected device. For the effect identified by `wave_effect` you can set `speed_mps` to a positive number up to 100. It defaults to 1. Both preview and live playback use this speed.

For both display and space preview and playback, use the same `style` object. The engine supplies `palettes`, `fixed_color_effects` and `max_custom_colors` in both catalogs. `speed` is an integer from 0 to 100 with a default of 50. Wave and Bass Pulse use `speed_mps` instead. Choose a named palette or up to 15 ordered `custom_colors` as hex strings or RGB triples. Default keeps the renderer's own colors and follows album art for music where available. Some effects use fixed colors.

```json
{"revision":"display-catalog-revision","effect":"3D: Double Helix","style":{"speed":65,"palette":"Winter Ice"}}
```

`GET /api/spaces` also lists `stream_presets`. For saved Designer animations use the returned `id` as the effect. The ID changes when the definition changes. A running session keeps its original preset snapshots. Preset-defined colors take precedence over the fallback palette.

For a music preview choose a name from `music_effects`. The same preview endpoint renders four seconds of synthetic music at 120 BPM, even without a Sendspin connection. For `Bass Pulse`, `origin_id` selects a display's placement anchor and `speed_mps` sets the speed of a pulse through three-dimensional space. The defaults are the first display and 3 m/s. The catalog identifies this effect as `pulse_effect`.

```json
{"revision":"space-catalog-revision","display_ids":["device:tree","device:strip"],"effect":"Bass Pulse","origin_id":"device:tree","speed_mps":2}
```

`3D Spectrum` maps low to high frequencies along the widest axis of the entire selection. `Album Pulse` responds to track colors and loudness. Both use the engine palette when album colors are absent.

### Target tuning

Sensitivity is a percentage. At 100 the input levels pass through unchanged before smoothing. Lower settings attenuate linearly. Above 100, quiet sounds get the largest relative boost. Stronger signals approach full scale gradually, preserving differences between moderate and strong beats. Individual effects can still reach full brightness. Smoothing controls how quickly levels fall between beats.

When `GET /api/spaces` reports `playback_tuning: true`, Wavefront uses the target's facing angle, sensitivity and smoothing for direct rendering, coordinated playback, Music Assistant and private previews. Audio-reactive presets use the same gain and smoothing. The settings are independent of the selected effect, input and session.

- Read the three fields on a live display or on a saved Space in `light_targets.spaces`. Use the live display command for a device or display.
- For a saved Space, send `PATCH /api/spaces/{id}/tuning` with the current Space catalog `revision` and one or more integer fields. Use `front_yaw_deg` from −180 to 180, `music_sensitivity` from 10 to 300 and `music_smoothing` from 0 to 95. The response contains the three saved values. Invalid edits return 400 and stale revisions return 409.
- A Space update emits `space_tuning_update` with fresh light targets. It preserves geometry, revision, destination identity and playback. Tuning a Space leaves its members' own settings intact. A temporary selection containing one display uses that display's settings. An unsaved group uses defaults until saved and played as a Space.

Turning an effect changes the render coordinates only. Height-only patterns or effects based on pixel order can look identical at different angles. Device-native scenes, incoming DDP and Art-Net frames, and externally authored show frames retain their original pixels.

### Coordinated playback

`POST /api/spaces/playback` sends **live frames**. Use the same body as an effect preview, including an explicit `effect` and the current space catalog `revision`. Supply either a saved `space_id` or temporary `display_ids` with optional `placements`.

```json
{"revision":"space-catalog-revision","display_ids":["device:tree","device:strip"],"effect":"Wave · 1 m/s","speed_mps":2}
```

The wave name is the catalog identifier. The example overrides the default speed to 2 m/s. If any controller has unselected slots, playback requires `blackout_unselected: true`. Those slots receive black throughout playback. Check the preview counts and ask the operator first.

Start returns 202 with a `session_id`. Read `GET /api/spaces/playback` on reconnect and listen for `space_playback_update` WebSocket events on transitions. Status is `idle` before the first session. A session progresses from `starting` to `playing` once every driver has completed a frame write, then through `stopping` to `stopped` or `failed`. Check `error` for a failure and `frames` for delivery counts keyed by device. The session keeps its original placement until stopped, even if the space is edited or deleted.

Displays, temporary selections and saved spaces can run together on disjoint devices. Each session reserves its full set of physical writers through cleanup. Two names for the same strand conflict, as do two partial selections that each write black to other slots. Individual Hue lights can share a Bridge subject to its streaming limits.

After the first start, both GET routes include `sessions` in start order and `recent` with up to eight finished sessions, newest result first. Top-level session fields describe the newest active session or the last result if none remain. Each row and each transition event carries `session_id`, the pinned `device_ids` and `display_ids`, and a `target_id` equal to the display ID, `space:<id>` for a saved space or `null` for a temporary selection. Match controls by `session_id`. Writes and WebSocket events describe just the affected session. Published Music Assistant destinations still report separately through `GET /api/sendspin/targets`.

Coordinated playback status at `GET /api/playback` and `GET /api/spaces/playback` includes per-device maps for the same delivery metrics used by direct streams. `first_frame_ms` measures from the latest worker launch to the first completed driver write, or is `null` until then. It excludes time waiting for audio. `max_gap_ms` is the largest interval between consecutive completed writes in the session, initially `null`. Pauses between worker launches are excluded. A suspended writer can stay alive while another controller delivers frames. Its next successful write then includes the interruption in the gap. These timings cannot measure when a lamp visibly changes. `delivery_errors` counts I/O failures across the session, including recovered attempts. A failed attempt adds no frame.

Send `DELETE /api/spaces/playback` with `{"session_id":"space:…"}` to stop the session and wait for cleanup. A browser disconnect leaves playback running. Stop needs no catalog revision. An expired or incorrect session ID, overlapping start, stale catalog or busy device returns 409. Invalid input returns 400 and a missing saved space returns 404. Driver failures after acceptance appear in session status. See [playback behavior](SPATIAL.md#placement-in-a-space) for takeover and restoration behavior.

### Direct audio inputs

`GET /api/displays` and `GET /api/spaces` return `input_providers` entries with `id`, `label`, `signal` and `available`. Availability means that the producer channel is open. A registered feed can still be silent or disconnected. The input picker lists open channels. A direct request can bind a known feed before its producer opens. Automatic Live Sync can be off.

```json
{"revision":"space-catalog-revision","display_ids":["device:tree","device:strip"],"effect":"Bass Pulse","inputs":{"audio":"sendspin"},"origin_id":"device:tree","speed_mps":3}
```

A session reports `audio_requirement` as `none`, `optional` or `required`. Rings rejects an audio binding. A saved stream preset accepts one and continues without audio. Bass Pulse waits for a playing sample, including a quiet one. On release or a 2.5 s input timeout it restores its outputs and waits for fresh audio. Stop remains available. Previews use synthetic audio and never subscribe to a live feed.

Send `PATCH /api/playback` with the selected session's `session_id`, its current `input_guard` as `if_control`, and the full replacement `inputs`. For an optional input send `{}` to detach. The binding change preserves the session, timeline and other listeners. Old beat history is cleared. A stale guard returns 409. An incompatible or unknown binding returns 400.

```json
{"session_id":"space:…","if_control":"…","inputs":{"audio":"wled_audiosync"}}
```

### Sendspin playback

The older `audio_source` command explicitly arms Sendspin Live Sync and retains device opt-in checks. Use `inputs` for direct playback. When the application has Sendspin enabled and a server URL, `GET /api/spaces` includes `"sendspin"` in `audio_sources`. Use `POST /api/spaces/playback` with `audio_source` and an effect from `music_effects`. The same selection and partial-device consent rules apply. This example follows Sendspin across two displays.

```json
{"revision":"space-catalog-revision","display_ids":["device:tree","device:strip"],"effect":"Bass Pulse","audio_source":"sendspin","origin_id":"device:tree","speed_mps":3}
```

The response starts in `waiting`. This reserves the selection against other manual starts without opening device streams. Disjoint armed sessions receive the same input and render their own effects. The session progresses through `starting` to `playing` when the bridge delivers audio. Release or timeout moves through `pausing` back to `waiting` with the same session ID. Frame counts accumulate across songs. Stop with the usual session-specific DELETE, even while waiting. An unavailable source or disabled device policy returns 409. Invalid origins or incompatible effect options return 400. Omit `audio_source` when submitting a synthetic preview.

## Sendspin

### Music Assistant displays

`GET /api/sendspin/targets` returns `enabled`, `legacy_name`, `revision`, `music_effects`, `effects` and `targets`. Use `music_effects` for the audio-reactive picker. The broader `effects` list remains available for existing configurations and API clients. Each target has a stable ID, visibility, member device policies, layout issues, connection and playback status. Use the returned ID verbatim. Saved space IDs have a `space:` prefix here. The original whole-engine client and its explicitly armed playback session keep their existing endpoints.

Replace one destination's preferences with `PUT /api/sendspin/targets`. Use the latest revision and include the full preferences. Omitting a setting restores its default, except that `style` and `ignore_music` retain their current values when omitted. Pass `style: {}` to reset it. Use `speed_mps` and `origin_id` only with Bass Pulse.

```json
{"id":"display:tree","revision":"current-target-revision","enabled":true,"effect":"Bass Pulse","speed_mps":3}
```

Each destination defaults to `ignore_music: false`. Set `ignore_music: true` alongside the existing preferences to keep the destination connected without acquiring lights. An active destination releases its playback immediately. The speaker group and other destinations remain independent. The row can report `streaming: true` with idle playback while music is ignored. Set `ignore_music: false` with the selected effect to resume responding to incoming music, even mid-song. Use `enabled` separately to control visibility.

A stale revision or invalid setting returns 400. Reload before retrying. Unknown destinations return 404. Changing an effect, speed or pulse origin updates the active renderer in place. Renaming or hiding the destination changes the connection. Membership or geometry changes are reconciled within a few seconds. A separate `POST /api/sendspin/targets/pairing` with only `{"id":"display:tree"}` returns its private pairing token when available. The catalog and broadcast status never include pairing tokens.

Each targeted stream uses its own renderer. At a visualizer stream boundary, a playing destination keeps its writers open for up to 650 ms for the next track. An explicit group stop, pause or disconnect skips this delay. A shared space takes precedence over its member displays. An eligible named destination can interrupt direct playback. Check each output's `source`, the owner's `control` and the interrupted run's `suspended_device_ids` before offering actions. When the destination releases control, a surviving run can resume with its original playback ID. An invalid or incomplete layout cannot silently take over the rest of a device. `sync_source: "sendspin_targets"` admits only coordinated Sendspin, including explicitly armed selections. `off` blocks automatic sources.

`BridgeServices.status()` returns the current public `sendspin` and `wled` objects. The HTTP host uses these for `/api/info` and every WebSocket snapshot. Between snapshots the bridges publish `sendspin_status` and `wled_status` changes, including stream timeouts and changes to WLED listeners. For the original whole-engine client, only `GET /api/sendspin` includes its private pairing token. Use the destination-specific pairing route for displays and spaces.

`POST /api/sendspin` accepts a JSON object with optional integer `latency_ms` and boolean `reconnect` fields. The bridge clamps latency to −500 through 2000 ms. Invalid input returns HTTP 400 before applying either change. A stopped runtime returns HTTP 503.

## Speech controls

Post `{"mood": "santa", "ttl_s": 25}` to `POST /api/displays/{id}/live/speech/arm`. An empty body uses the defaults. The response contains `display`, the supported `moods` and the opaque `token` from the [runtime](PYTHON.md#arm-the-speech-visualizer). Send `{"disarm": true, "token": "..."}` to release just that announcement. Disarming returns a null token. The speech controls work without Home Assistant.

The HTTP host starts the [Home Assistant speech adapter](../wavefront/bridges/ha_speech.py) with one shared HTTP session. It reads Supervisor credentials and local preferences off the event loop. The headless engine has no dependency on the adapter. `GET /api/speech/options` returns `available`, `media_players`, `tts_entities`, `moods` and `prefs`. A failed entity lookup includes an `error` and reports `available: false`. A host without credentials returns empty choices and reports speech playback as unavailable.

`POST /api/speech/say` accepts a message of up to 800 characters. Supply `media_player_entity_id` and `tts_entity_id` on first use. The optional `announcement_volume` (0–100) applies only to a Music Assistant announcement. The adapter saves the speaker, voice, mood and `use_pre_announce` setting. Use a boolean for the chime setting. A missing or null value keeps the saved choice. Messages, volume and credentials stay out of the preferences file.

For `/api/speech/say`, pass the full live display ID as `target_id`. An unknown explicit target returns HTTP 404 before playback. An empty selection uses the first assembled display, then the first device, or plays audio alone if the inventory is empty. After Music Assistant finishes, the server allows 1.2 seconds of trailing audio before releasing the matching override. The `tts.speak` fallback leaves it active until expiry.

The speech adapter uses `tts.speak` when the TTS service supplies no audio URL or the URL or Music Assistant request returns HTTP 400 or 404. A timeout, lost connection, redirect, permission failure or server error returns HTTP 502 to the caller. Check whether the speaker already played the announcement before trying again.

## Command delivery

After validation, a controller write can still fail. A strand I/O failure or incomplete display command returns HTTP 502. A display error includes an `error` message and a `members` object. WebSocket clients receive the same member lists with `type` set to `error`, a `message` and `display_id` for `display_command`.

```json
{
  "error": "Failed on top. Skipped middle",
  "members": {"succeeded": ["bottom"], "failed": ["top"], "skipped": ["middle"]}
}
```

The lists follow display member order. A completed member command counts as `succeeded`, an exception or timeout as `failed`, and a missing or closed member as `skipped`. A timeout can leave a write in progress. UDP sends have no delivery acknowledgement. Consult `reported_state` for the latest readback.

Successful members keep their changes. After a partial strand write the engine publishes the completed changes and schedules a readback. The browser restores controls from the latest snapshot on rejection and keeps errors scoped to the selected target. If all members fail or are skipped, the engine does not start a replacement stream or adopt the requested lighting mode. Display preferences such as speed and palette can still change. Stream frame failures after startup use the [stream diagnostics](ARCHITECTURE.md#stream-failures).

A missing target returns HTTP 404. During shutdown the server can return HTTP 503 even if a write already completed. Refresh the inventory before retrying. For a physical strand, compare `last_seen` and `reported_state` with the requested settings. See [readback and recovery](ARCHITECTURE.md#state-updates).

## WebSocket events

Use `GET /api/info` and `WS /ws` for direct control. Both snapshots provide a single `live_displays` array. Each row carries the full `id` for commands, a `local_id` for its local registration, and a `kind` of `device` or `assembly`. The live command and speech endpoints return the same row shape under `display`. For configured displays, `assembly` identifies a shared control surface. The `geometry_source` field distinguishes `devices` from `outputs` when editing. Spaces use the playback API.

Configured displays include `light_state` with cached member power, average brightness, RGB or white temperature when shared, and `mixed_power`, `mixed_brightness` and `mixed_color` flags. Power is on if any member is on. Top-level brightness and color retain the display preferences. Member changes produce a live update on the maintenance cycle. For polling, `GET /api/devices` includes the same summaries under `display_states`, keyed by display ID.

Live rows and display summaries expose effective `mode`, `effect`, `speed`, `palette`, `custom_colors` and `source`. Read `source.kind` for the input (for example `direct`, `playback`, `sendspin`, `ddp` or `mixed`) and `source.target_id` for its target when known. Playback adds `session_id`. On the target and its device rows, `source.effect_id` is the catalog key and `source.speed_mps` gives the speed of metric effects. The top-level `effect` is a display label. Another layout using the same outputs can show `mode: shared`. When the member sources disagree the display shows `mode: mixed`. In either case the display has no single effect of its own.

Use `light_targets.primary` for the default controls. It lists complete display IDs and uncovered device IDs, with one default per identical set of outputs. `light_targets.spaces` lists optional groups with complete output coverage. Each has an `id` prefixed with `space:`, a name and local `member_ids`. Remove the prefix for `POST /api/spaces/{id}/command` and include `light_targets.revision` in the body. A stale revision returns 409.

Replace the full inventory on each snapshot. For a `live_display_update`, upsert the `display` by full ID. For a `live_displays_update`, replace just the rows of the specified `scope` (device or assembly) with `live_displays`, even when empty. A `displays_update` still indicates a layout revision change. Replace `light_targets` whenever it appears on an event, including `spaces_update`.

Connect to `ws://127.0.0.1:8099/ws` for the virtual demo. After the initial snapshot, send a JSON text message to change brightness.

```json
{"type":"display_command","display_id":"device:tree","data":{"brightness":47}}
```

Watch for state updates or an `error` message. There is no separate success acknowledgement. Send `{"type":"ping"}` for a `pong` reply.

`/ws` consumes the [same state subscription](PYTHON.md#subscribe-to-state-updates) as Python clients. The server sends a full `snapshot` on connect and again if the client falls behind. Each snapshot includes the current scene and preset lists and bridge status. Clients should replace their previous view when they receive a snapshot. The server serializes pushes and command replies on each connection. During shutdown it closes all three WebSocket endpoints before waiting for handlers to exit. Use `display_command` for all live displays. The `command` message with `device_id` addresses a single hardware device.

Standalone hosts can call `attach_websockets()` without installing the server middleware. All three routes return HTTP 503 with a JSON error if the engine has stopped or that host is shutting down. If shutdown overlaps the upgrade, the host closes the connection with code 1001 (Going Away). Each host closes only its own connections, so other hosts can continue using the shared engine.
