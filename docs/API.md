# REST and WebSocket API

[Documentation](README.md) / API

The HTTP server listens on TCP `8099` by default. Keep it reachable only from clients you trust. The direct listener accepts commands without authentication.

## Try the API without hardware

Start the [virtual Desk server](STANDALONE.md#try-a-virtual-tree) with `demo.json`. In another terminal, run the following in a POSIX shell. Inspect the available drivers, set a solid color and read the displayed pixels.

```bash
base=http://127.0.0.1:8099
curl -fsS "$base/api/drivers"
curl -fsS "$base/api/devices"
curl -fsS "$base/api/devices/desk/command" -H 'Content-Type: application/json' \
  -d '{"on":true,"brightness":50,"rgb":[20,40,60]}'
curl -fsS "$base/api/devices/desk/frame"
```

The last response has `id` set to `desk` and 37 entries in `pixels`. Each is `[10,20,30]` at 50% brightness. Start a stream, watch it in the UI, then stop it to restore the solid color.

```bash
curl -fsS "$base/api/devices/desk/command" -H 'Content-Type: application/json' \
  -d '{"effect":"3D: Double Helix"}'
sleep 5
curl -fsS "$base/api/devices/desk/command" -H 'Content-Type: application/json' \
  -d '{"stop_effect":true}'
```

## Routes

Use `Content-Type: application/json` for JSON bodies. Replace `{id}` with the identifier returned by the engine. Where several alternatives appear in braces, choose one path segment.

| Method and path | Purpose |
| --- | --- |
| `GET /`, `GET /static/{filename}` | Web interface and assets |
| `GET /api/info`, `GET /api/scenes` | Engine metadata, bridge status, and scene catalog |
| `GET /api/drivers` | Describe enabled drivers, registration fields, selection and discovery support |
| `GET /api/drivers/{driver}/candidates` | For a selectable driver, list candidate `device_id` and `name` pairs without registration. Send a chosen pair with `driver` to `POST /api/devices`. |
| `GET /api/devices`, `POST /api/devices` | List strands or register a device using an enabled driver |
| `PATCH /api/devices/{id}`, `DELETE /api/devices/{id}` | Edit settings or remove a device |
| `POST /api/devices/reorder` | Set the leading device order for segments and pixel inputs |
| `GET /api/displays`, `POST /api/displays` | List displays or [build one from whole devices](#build-a-display-from-whole-devices) or fixed points |
| `PUT /api/displays/{id}`, `DELETE /api/displays/{id}` | Edit or remove a display while keeping its devices |
| `POST /api/displays/{id}/command` | Apply a revision-checked power, brightness or color change to a complete selection |
| `GET /api/devices/{id}/frame` | Inspect the latest displayed RGB pixels of a virtual device |
| `POST /api/discover` | Run one or all discovery providers and return the full device inventory |
| `POST /api/devices/{id}/command` | Set power, brightness, RGB, white temperature, scene, effect, palette, speed, or sync settings |
| `POST /api/displays/{id}/live/command` | Apply a direct command to one live display |
| `GET /api/devices/{id}/map`, `GET /api/devices/{id}/xmodel` | Read the geometry or download an xLights model |
| `PUT /api/devices/{id}/layout` | [Save or restore editable output positions](#display-geometry) |
| `POST /api/devices/{id}/identify` | [Briefly light one editable output](#display-geometry) |
| `GET /api/displays/{id}/live/map`, `GET /api/displays/{id}/live/xmodel` | Read the [display layout](PYTHON.md#inspect-a-layout-and-export-it-to-xlights) or download an xLights model |
| `GET /api/displays/{id}/live/map/replay` | Download the [last finished live scan](#live-mapping) for offline reconstruction |
| `POST /api/displays/{id}/live/mapper/{pattern,capture,reset,solve}` | Run [fixed-angle calibration](PYTHON.md#calibrate-from-fixed-camera-angles) on a live display |
| `POST /api/displays/{id}/live/speech/arm` | Arm a speech visualizer or release it by token |
| `GET /api/speech/options`, `POST /api/speech/say` | Look up Home Assistant voices and speakers or play an announcement |
| `GET /api/sendspin`, `POST /api/sendspin` | Read bridge status, change latency, or reconnect |
| `GET /api/presets`, `POST /api/presets`, `DELETE /api/presets/{id}` | List, save, or delete user presets |
| `WS /ws` | Initial snapshot, update events, and live display commands |
| `WS /ws/designer` | Designer controls, RGB preview, and meters |
| `WS /ws/mapper` | [Live camera calibration](PYTHON.md#calibrate-from-live-video), preview, and map capture |

For live controls, use the full, URL-encoded display ID from `items`. Live controls are available for devices and configured displays covering every output of their member devices. A direct command returns the target state under `display`. Partial layouts and unresolved bindings return HTTP 404 on live routes. Use revisioned selection commands and playback for spaces.

Use the display endpoints for all whole-device assemblies. To control hardware directly, the same live operation suffixes are available under `/api/devices/{local_id}`.

For WLED compatibility routes see [Virtual WLED](ARCHITECTURE.md#virtual-wled). For preview messages and preset fields see the [Designer API](PRESETS.md#designer-api).

### Live mapping

For an editable multi-output area, check `placement.fixture_scan` and `placement.stale` in the device map. Send `{"type":"start_fixtures","device_id":"…","revision":"…"}` to `/ws/mapper` only after the user starts a scan. This flashes the idle area for up to two minutes. The sequence uses logical channel order and the same codebook and keyframe messages as the tree. Send an increasing nonnegative `burst` with each frame. Finish releases the lights and returns `{"type":"draft","map":…}`. No positions are saved by finishing.

The draft includes the original `revision`, `captures_used` and `channels` in logical order. Each row has an index, accepted view count, ray angle in degrees, median reprojection error as a percentage of image height and either a local XYZ `point` or a null point with a reason. Keep previous positions for unresolved channels. After review use the [layout endpoint](#display-geometry) with the exact original revision. A new scan, cancel or disconnect releases the previous session. A manual command takes priority.

For a saved space send `{"type":"start_space_scan","space_id":"…","revision":"…","reference":"display:tree","height_m":2.1}`. Use the space catalog revision and one member display ID. Measure its vertical span from the lowest to the highest light. The scan requires idle, complete outputs with distinct local positions. All members flash together. Finish returns a draft with `placements`, `quality` per display, `space_id` and the original revision. Preview and save with the ordinary space endpoints. Only placements change. Download the last observation set with `GET /api/spaces/{id}/scan`. Its `space_scan_v1` models use anonymous indices in membership order.

The browser sends `{"type":"start","display_id":"display:tree"}` on `/ws/mapper`. Use the full display ID. The server replies with `started` and the codebook before forwarding timing and preview events. Send `keyframe` for each decoded view, `set_speed` to change the slot interval and `finish` to solve and save. A new `start` or `cancel` releases the previous scan before acknowledging the request. The [runtime session](../packages/engine/src/govee_h6870_engine/engine/live_calibration.py) owns the beacon timing, lease and map checks for both the WebSocket and embedded Python clients.

A `preview_status` with `reason: "camera_path"` warns about a sudden change in camera position. A later `preview_3d` clears the warning. A rejected final solve leaves the active map unchanged.

The area replay at `GET /api/devices/{id}/map/replay` uses `fixture_scan_v1` with a logical channel count, timestamp, outcome and indexed keyframes. Private output identities remain local. A failed finish with at least two accepted views retains observations for offline diagnosis. Run `python -m scripts.replay_mapper scan.json` to re-solve an exported scan.

For strands, `GET /api/displays/{id}/live/map/replay` returns a JSON attachment with `format: "live_video_sfm_v1"`, UTC `captured_at`, solver `outcome` (`solved` or `rejected`), ordered `calibration_layouts` and up to 36 decoded `keyframes`. Each keyframe contains `burst`, `aspect` and raw address observations (`index`, `u`, `v`, `conf`). The export omits device IDs and camera images. HTTP 404 means there is no target or saved scan. HTTP 409 means the file is unreadable or incompatible with the current strand order or wiring. See [offline replay](../CONTRIBUTING.md#replay-a-live-scan).

## Light commands

Send the same direct command body to a device or an assembled display. Check the target's `capabilities` before exposing white temperature or onboard scenes.

| Field | Value |
| --- | --- |
| `on`, `stop_effect` | Boolean |
| `brightness`, `speed` | Integer percentages, 1–100 and 0–100 respectively |
| `rgb`, `kelvin` | Three RGB channels or a supported white temperature in kelvin |
| `effect`, `scene` | Use the names from `/api/info` or the scene catalog |
| `palette`, `custom_colors` | Palette name or array of RGB triples or hex colors |
| `stream_fps`, `front_yaw_deg` | Integer frame rate subject to the configured cap, or rotation in degrees |
| `sync_source` | `sendspin`, `sendspin_targets`, `wled_ddp` or `off` for [live input priority](USER_GUIDE.md#choose-a-live-input) |
| `music_visualizer`, `music_sensitivity`, `music_smoothing` | Visualizer name, sensitivity (10–300) and smoothing (0–95) |

For compatibility, `ddp_enabled` and `music_sync_enabled` also accept booleans. A supplied `sync_source` takes precedence over both.

Live displays [validate a command](../packages/engine/src/govee_h6870_engine/engine/commands.py) before changing settings, stopping streams or writing to controllers. Send a JSON object with at most one of `effect`, `scene`, `rgb` and `kelvin`. The engine rejects unknown fields, unknown effects, conflicting actions and malformed colors with HTTP 400 or a WebSocket `error`. Brightness, speed and other slider values retain their range limits. RGB channels must be integers from 0 to 255. A custom palette accepts up to 15 RGB triples or six-digit hex strings. An explicit `scene` selects an onboard scene. Use `effect` for a stream, custom preset or onboard scene. Non-numeric yaw values are rejected, except that booleans and non-finite values retain the legacy reset to zero.

For a live display, `{"on":true,"brightness":70}` sets each member to 70% and turns on any lights that are off. Each light keeps its own color or white temperature. Send `{"brightness":70}` to adjust brightness alone. When the display is off or showing a solid color, `{"on":true}` by itself recalls the display’s saved solid setting.

Use `{"stop_effect": true}` to restore the last solid color or white temperature. The aliases `{"effect": "Off"}` and `{"scene": null}` do the same. A stop command can include a new RGB or Kelvin value to use instead. A display remembers its last solid mode across restarts.

## Display geometry

A device snapshot's `display_type` is `strand`, `point`, `strip` or `area`. `GET /api/displays/{id}/live/map` reports each member’s type in `member_display_types`. Read `GET /api/devices/{id}/map` for coordinates in frame order. A [Hue light](HUE.md) is a single point. Streaming channel IDs are internal to the driver.

An editable map includes `placement` with `labels` in map order, an opaque `revision` and a `stale` flag. Send the current revision and a full list of coordinates to `PUT /api/devices/{id}/layout`. For example, a two-light display accepts the following body after you substitute its revision.

```json
{"revision":"revision-from-map","points":[[-0.7,0.3,0.8],[0.5,0.1,0.4]]}
```

X and Y range from −1 to 1 and Z from 0 to 1. Success returns the updated map with `source` set to `engine` and a fresh revision. Send `"points": null` with that revision to delete the override and restore `source` to `driver`. Both operations affect only the local engine. Invalid coordinates return 400. On 409, reload the map. If `stale` is true, the engine is using defaults because it could not apply the saved file. Restore the original device configuration or explicitly reset the override before saving new positions.

To identify a light on an idle device with editable positions, post `{"revision":"revision-from-map","index":0}` to `/api/devices/{id}/identify`. Use the zero-based index in the map. This sends a white highlight with all other channels on the same device dark for about 1.2 seconds. The engine then restores its last known state unless another command has taken control. Success returns `{"ok":true}`. A stale map or active stream returns 409. Invalid input returns 400 and device communication failures return 502. This operation does not edit positions.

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

To keep a tree connected to its live strand layouts and joint camera map, send the following fields to `POST /api/displays`. Use the ordered device IDs from the catalog. Drivers without stable output IDs can participate as whole devices. For these displays the catalog returns an empty `outputs` list. Only the ordered devices are saved, and frame positions resolve from the current layout at playback.

```json
{"revision":"catalog-revision","name":"Tree","assembly":{"device_ids":["lower","upper"],"arrangement":"stacked"}}
```

The response includes `display_id`. Look up that ID in `items` to read its `assembly` and `has_joint_camera_map`. Edit them in place with `PUT /api/displays/{id}`. Send the name, revision and assembly with the complete ordered membership. Omitted arrangement and offsets preserve existing choices on edit. For new displays the defaults are `stacked` and no explicit offsets. Each entry in `offsets` maps a selected device ID to three numbers from −20 to 20. Send an empty object to clear offsets.

Choose `stacked`, `interleaved`, or `side_by_side`. Use `joint_camera_map` only with the original ordered devices of a scanned display. Choose another arrangement before changing that order. Keep fixed point layouts separate from whole-device displays.

Treat display IDs as opaque. Deleting a display leaves physical devices and independently saved layouts in place. Spaces referencing a deleted ID require repair.

### Play one display

Choose an ID from `GET /api/displays` → `items`. Use the display catalog's `revision` for both preview and live requests. A display can play independently of any saved space.

- `POST /api/displays/{id}/preview` with only `revision` returns the layout and output coverage. Add an `effect` from `playback_effects` or `music_effects` for a four-second RGB clip using the same placement as live playback.
- `POST /api/displays/{id}/command` accepts the display `revision` plus one or more fields from `{"on":true,"brightness":70,"rgb":[255,120,30]}`. Brightness is an integer from 1 to 100 and RGB uses three integer channels from 0 to 255. Send `{"on":false}` separately. Use `POST /api/spaces/{id}/command` with the space revision for a saved space. Every selected controller must be fully covered across the selection. A stale revision returns 409 and partial coverage returns 400 before any writes. The response lists controller IDs in `members.succeeded`, `members.failed` and `members.skipped`. HTTP 502 means incomplete delivery. Check the lists before retrying, since successful writes remain in effect.
- `POST /api/displays/{id}/playback` with `revision` and `effect` starts live playback (202). For music include `"audio_source":"sendspin"` when listed in `audio_sources`. The same speed, pulse origin and partial-output consent rules apply as in [coordinated playback](#coordinated-playback). The URL supplies the entire selection.
- `PATCH /api/playback` takes `session_id`, `effect`, optional `style` and optional Wave `speed_mps`. This replaces the manual animation settings on the original layout without reacquiring outputs. An expired session ID returns 409. For music, edit the Sendspin destination.
- `GET /api/playback` reports all [manual playback sessions](#coordinated-playback). `DELETE /api/playback` with only a `session_id` releases that session. Both paths share the same sessions with the space playback routes.

An unknown display returns 404. A stale display revision or competing playback returns 409. Space-only edits do not invalidate the display revision.

## Spaces

`GET /api/spaces` lists `spaces` and available `displays`, including automatic displays for whole devices. Each choice lists its sample `count`, number of `missing` outputs and IDs of `conflicts` that would select the same outputs. A saved space keeps its ordered `display_ids` even if a display disappears. An `issue` explains a broken selection. Choose replacements or delete the space.

Create with `POST /api/spaces` using the revision from this endpoint. For example, with virtual devices registered as `tree` and `strip`, send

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

### Coordinated playback

`POST /api/spaces/playback` sends **live frames**. Use the same body as an effect preview, including an explicit `effect` and the current space catalog `revision`. Supply either a saved `space_id` or temporary `display_ids` with optional `placements`.

```json
{"revision":"space-catalog-revision","display_ids":["device:tree","device:strip"],"effect":"Wave · 1 m/s","speed_mps":2}
```

The wave name is the catalog identifier. The example overrides the default speed to 2 m/s. If any controller has unselected slots, playback requires `blackout_unselected: true`. Those slots receive black throughout playback. Check the preview counts and ask the operator first.

Start returns 202 with a `session_id`. Read `GET /api/spaces/playback` on reconnect and listen for `space_playback_update` WebSocket events on transitions. Status is `idle` before the first session. A session progresses from `starting` to `playing` once every device has received a frame, then through `stopping` to `stopped` or `failed`. Check `error` for a failure and `frames` for delivery counts keyed by device. The session keeps its original placement until stopped, even if the space is edited or deleted.

Displays, temporary selections and saved spaces can run together on disjoint devices. Each session reserves its full set of physical writers through cleanup. Two names for the same strand conflict, as do two partial selections that each write black to other slots. Individual Hue lights can share a Bridge subject to its streaming limits.

After the first start, both GET routes include `sessions` in start order and `recent` with up to eight finished sessions, newest result first. Top-level session fields describe the newest active session or the last result if none remain. Each row and each transition event carries `session_id`, the pinned `device_ids` and `display_ids`, and a `target_id` equal to the display ID, `space:<id>` for a saved space or `null` for a temporary selection. Match controls by `session_id`. Writes and WebSocket events describe just the affected session. Published Music Assistant destinations still report separately through `GET /api/sendspin/targets`.

Space playback and each active Music Assistant destination report two more maps keyed by device ID. `first_frame_ms` measures from the latest worker launch to the first frame accepted by the driver, or is `null` until then. It excludes time waiting for audio and cannot measure when a lamp visibly changes. `delivery_errors` counts I/O failures across the session, including recovered attempts. A failed attempt adds no frame.

Send `DELETE /api/spaces/playback` with `{"session_id":"space:…"}` to stop the session and wait for cleanup. A browser disconnect leaves playback running. Stop needs no catalog revision. An expired or incorrect session ID, overlapping start, stale catalog or busy device returns 409. Invalid input returns 400 and a missing saved space returns 404. Driver failures after acceptance appear in session status. See [playback behavior](SPATIAL.md#placement-in-a-space) for takeover and restoration behavior.

### Sendspin playback

When the application has Sendspin enabled and a server URL, `GET /api/spaces` includes `"sendspin"` in `audio_sources`. Use `POST /api/spaces/playback` with `audio_source` and an effect from `music_effects`. The same selection and partial-device consent rules apply. For example, to follow Sendspin across two displays, send

```json
{"revision":"space-catalog-revision","display_ids":["device:tree","device:strip"],"effect":"Bass Pulse","audio_source":"sendspin","origin_id":"device:tree","speed_mps":3}
```

The response starts in `waiting`. This reserves the selection against other manual starts without opening device streams. Disjoint armed sessions receive the same input and render their own effects. The session progresses through `starting` to `playing` when the bridge delivers audio. Release or timeout moves through `pausing` back to `waiting` with the same session ID. Frame counts accumulate across songs. Stop with the usual session-specific DELETE, even while waiting. An unavailable source or disabled device policy returns 409. Invalid origins or incompatible effect options return 400. Omit `audio_source` when submitting a synthetic preview.

## Device registration and discovery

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
| `POST /api/devices` | `{"driver":"virtual","device_id":"shelf","pixel_count":12}` |
| `PATCH /api/devices/shelf` | `{"name":"Shelf","reverse":true}` |
| `POST /api/devices/reorder` | `{"device_ids":["desk","shelf"]}` |
| `GET /api/displays` | Read the current `revision` for the next request |
| `POST /api/displays` | `{"revision":"current-revision","name":"Tree","assembly":{"device_ids":["desk","shelf"],"arrangement":"interleaved"}}` |

Substitute the returned `display_id` for `{id}` in `POST /api/displays/{id}/live/command`. Send `{"effect":"3D: Double Helix"}` to animate 49 pixels. Send `{"stop_effect":true}` to the same endpoint to stop.

Deleting an assembled display keeps the strands. Deleting a device removes it from assemblies and drops any that become empty. Devices listed in startup configuration return on the next launch. See [editable settings](PYTHON.md#devices-and-displays).

## Sendspin

### Music Assistant displays

`GET /api/sendspin/targets` returns `enabled`, `legacy_name`, `revision`, `effects` and `targets`. Each target has a stable ID, visibility, member device policies, layout issues, connection and playback status. Use the returned ID verbatim. Saved space IDs have a `space:` prefix here. The original whole-engine client and its explicitly armed playback session keep their existing endpoints.

Replace one destination's preferences with `PUT /api/sendspin/targets`. Use the latest revision and include the full preferences. Omitting a setting restores its default, except that clients omitting `style` retain the current style. Pass `style: {}` to reset it. Use `speed_mps` and `origin_id` only with Bass Pulse.

```json
{"id":"display:tree","revision":"current-target-revision","enabled":true,"effect":"Bass Pulse","speed_mps":3}
```

A stale revision or invalid setting returns 400. Reload before retrying. Unknown destinations return 404. Changing an effect, speed or pulse origin updates the active renderer in place. Renaming or hiding the destination changes the connection. Membership or geometry changes are reconciled within a few seconds. A separate `POST /api/sendspin/targets/pairing` with only `{"id":"display:tree"}` returns its private pairing token when available. The catalog and broadcast status never include pairing tokens.

Each targeted stream uses its own renderer. At a visualizer stream boundary, a playing destination keeps its writers open for up to 650 ms for the next track. An explicit group stop, pause or disconnect skips this delay. A shared space takes precedence over its member displays, and an explicit playback request takes precedence over automatic music. An invalid or incomplete layout cannot silently take over the rest of a device. `sync_source: "sendspin_targets"` admits only coordinated Sendspin, including explicitly armed selections. `off` blocks automatic sources.

`BridgeServices.status()` returns the current public `sendspin` and `wled` objects. The HTTP host uses these for `/api/info` and every WebSocket snapshot. Between snapshots the bridges publish `sendspin_status` and `wled_status` changes, including stream timeouts and changes to WLED listeners. Pairing tokens are available only through the dedicated `GET /api/sendspin` response.

`POST /api/sendspin` accepts a JSON object with optional integer `latency_ms` and boolean `reconnect` fields. The bridge clamps latency to −500 through 2000 ms. Invalid input returns HTTP 400 before applying either change. A stopped runtime returns HTTP 503.

## Speech controls

Post `{"mood": "santa", "ttl_s": 25}` to `POST /api/displays/{id}/live/speech/arm`. An empty body uses the defaults. The response contains `display`, the supported `moods` and the opaque `token` from the [runtime](PYTHON.md#arm-the-speech-visualizer). Send `{"disarm": true, "token": "..."}` to release just that announcement. Disarming returns a null token. The speech controls work without Home Assistant.

The HTTP host starts the [Home Assistant speech adapter](../govee_h6870/bridges/ha_speech.py) with one shared HTTP session. It reads Supervisor credentials and local preferences off the event loop. The headless engine has no dependency on the adapter. `GET /api/speech/options` returns `available`, `media_players`, `tts_entities`, `moods` and `prefs`. A failed entity lookup includes an `error` and reports `available: false`. A host without credentials returns empty choices and reports speech playback as unavailable.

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

Replace the full inventory on each snapshot. For a `live_display_update`, upsert the `display` by full ID. For a `live_displays_update`, replace just the rows of the specified `scope` (device or assembly) with `live_displays`, even when empty. A `displays_update` still indicates a layout revision change.

Connect to `ws://127.0.0.1:8099/ws` for the virtual demo. After the initial snapshot, send a JSON text message to change brightness.

```json
{"type":"display_command","display_id":"device:desk","data":{"brightness":47}}
```

Watch for state updates or an `error` message. There is no separate success acknowledgement. Send `{"type":"ping"}` for a `pong` reply.

`/ws` consumes the [same state subscription](PYTHON.md#subscribe-to-state-updates) as Python clients. The server sends a full `snapshot` on connect and again if the client falls behind. Each snapshot includes the current scene and preset lists and bridge status. Clients should replace their previous view when they receive a snapshot. The server serializes pushes and command replies on each connection. During shutdown it closes all three WebSocket endpoints before waiting for handlers to exit. Use `display_command` for all live displays. The `command` message with `device_id` addresses a single hardware device.

Standalone hosts can call `attach_websockets()` without installing the server middleware. All three routes return HTTP 503 with a JSON error if the engine has stopped or that host is shutting down. If shutdown overlaps the upgrade, the host closes the connection with code 1001 (Going Away). Each host closes only its own connections, so other hosts can continue using the shared engine.
