# Headless Python API

[Documentation](README.md) / Python

Use the runtime when your program needs to own the lights, displays and timing. To control an engine that's already running, use its [HTTP API](API.md). For a single frame without a runtime, see the [rendering example](ARCHITECTURE.md#rendering-and-outputs).

To extend the engine, [register your own driver](EXTENDING.md#add-a-driver) or [write a renderer](EXTENDING.md#write-a-2d-or-3d-effect) and [supply its frames](#supply-rgb-frames).

[Virtual engine](#run-a-virtual-engine) · [Devices](#devices-and-displays) · [Displays](#play-one-display) · [Spaces](#save-a-space) · [Playback](#play-a-display-or-space) · [Audio](#supply-live-audio) · [Pixels](#supply-rgb-frames) · [Speech](#arm-the-speech-visualizer) · [Layouts](#inspect-a-layout-and-export-it-to-xlights) · [Presets](#manage-custom-presets) · [Events](#subscribe-to-state-updates)

## Run a virtual engine

From the repository root, install the two local packages into a Python 3.11+ environment. The [engine installation guide](../packages/engine/README.md#installation) covers physical H6870 devices.

```bash
python -m pip install ./packages/rendering ./packages/engine
```

Save this as `demo.py` and run `python demo.py`. The first RGB pixel should be `(10, 20, 30)` because the virtual driver scales the requested color to 50% brightness.

```python
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from wavefront_engine import EngineRuntime, RuntimeConfig


async def main():
    with TemporaryDirectory() as directory:
        config = RuntimeConfig(
            data_dir=Path(directory),
            auto_discover=False,
            builtin_drivers=["virtual"],
            devices=[
                {"driver": "virtual", "device_id": "desk", "pixel_count": 37},
                {"driver": "virtual", "device_id": "shelf", "pixel_count": 12},
            ],
        )
        async with EngineRuntime(config) as engine:
            desk = engine.devices["desk"]
            await desk.command({"on": True, "rgb": [20, 40, 60], "brightness": 50})
            print((await desk.virtual_frame())[0])
            # Insert the examples below here, inside the runtime context.


asyncio.run(main())
```

The example creates two virtual devices, `desk` and `shelf`. To try a snippet, paste it in place of the comment with the same indentation and run the script again. Start each example with a fresh run unless it refers to a previous snippet. The camera and speech examples also need the inputs described in those sections.

| To work with | Use |
| --- | --- |
| One device by local ID | `engine.devices["desk"]` |
| A device or complete display by full ID | `engine.display_target("device:desk")` or the returned `display_id` |
| Any display, including a fixed layout | `engine.display_catalog()`, `compile_display()` and `start_display()` |
| A space or temporary selection | `engine.space_catalog()`, `compile_space()` and `start_space()` |

The temporary directory is removed on exit. Use a stable [data directory](ARCHITECTURE.md#runtime-and-storage) for settings that should survive a restart.

## Devices and displays

The bundled application exports the same API from `wavefront.engine`. Use `async with EngineRuntime(config) as engine` or pair `await engine.start()` with `await engine.stop()` in a `finally` block. Use one event loop and a new runtime for each lifetime.

`engine.devices` lists hardware by local ID. `engine.live_displays` lists all directly controllable displays by full ID. Both mappings are read-only snapshots. Each `RuntimeTarget` supports `await target.command({...})` with the [same command fields as HTTP](API.md#light-commands) and `await target.snapshot()` for cached state. Both return independent dictionaries. Use `await device.virtual_frame()` on an individual virtual device for a tuple of RGB pixels in display order.

Use `snap = await engine.snapshot()` to read the ordered `snap["live_displays"]` list and `snap["active_runs"]` for the direct run inventory. Each row includes the full `id`, a `local_id` and its `kind`. Membership stays fixed while the engine copies each target in turn. Lights can continue changing during the read. The server uses this same snapshot for `/api/info` and `/ws` and adds its own bridge and application metadata.

Use the display ID from the catalog to control or calibrate an existing device or assembly. This example creates a display once from the two registered devices `desk` and `shelf`.

```python
catalog = await engine.display_catalog()
created = await engine.save_display({
    "name": "Tree",
    "assembly": {"device_ids": ["desk", "shelf"], "arrangement": "interleaved"},
}, revision=catalog["revision"])
tree = engine.display_target(created["display_id"])
await tree.command({"effect": "3D: Double Helix", "brightness": 75})
await asyncio.sleep(5)
await tree.command({"on": False})
```

Save `tree.display_id` to look it up with `engine.display_target` after restart. Its local `id` can match a hardware ID. A stale handle raises `KeyError` even if the ID is reused. A saved output map also gets a live handle when it covers every output on its devices. Update its geometry with `save_display`. Partial maps and spaces use revisioned playback. For partial command failures, catch `DisplayCommandError` and inspect its `members` dictionary for succeeded, failed, skipped and pending IDs. When `operation_id` is present, match the [completion event](API.md#incomplete-writes-and-delayed-state) instead of replaying successful writes.

### Stop only the animation you saw

Capture `control.guard` from the snapshot that populated the UI. The display ID survives a replacement run. The guard expires when the run ends. A delayed request raises `LayoutConflictError` if the user has changed playback.

```python
control = (await tree.snapshot())["control"]
if "stop" in control["actions"]:
    await tree.command({"stop_effect": True, "if_control": control["guard"]})
```

For several targets, build a list of `{"target_id": tree.display_id, "if_control": control["guard"]}` entries before the first write. Pass the nonempty list to `await engine.stop_effects(targets)` and inspect [each result](API.md#guarding-edits-and-stop). Idle Stop leaves power, color and brightness unchanged. Active Stop restores each member separately. Use `await tree.command({"recall_saved_solid": True})` to recall the assembled display’s saved solid and brightness on every member.

### Edit devices and displays

Use `await device.update_config({"name": "Shelf", "reverse": True})` to edit a strand. The other editable fields are `turns` (1–40) and `top_down`. Assembled display handles accept `name`, `member_ids`, `arrangement` and `offsets` (three coordinates per ID, each from −20 to 20). In a standalone runtime, `await engine.assemble_display(name="Tree", member_ids=["desk", "shelf"], local_id="pine")` lets you suggest a stable ID. Use up to 80 printable ASCII characters with at least one letter or digit. The engine normalizes the ID and adds a suffix on collision with another display. The engine generates a random ID if you omit `local_id`. Use the returned handle's `display_id` for catalog references. For example, a registered `device:pine` and a configured `display:pine` can coexist.

`await engine.reorder_devices(["shelf", "desk"])` moves those devices first, ignoring repeated and unknown IDs. `await target.remove()` deletes a device or display and returns the remaining entries of that kind. The engine writes configuration edits before applying them to live devices or displays. A failed file write raises `OSError`. Removing a device also removes it from whole-device arrangements and drops empty arrangements. Saved output maps keep their missing bindings for repair. Entries supplied in startup configuration are seeded again on restart.

Stopping rejects new calls and waits for accepted work. Cancelling a command waits for its worker to finish, so the command can still take effect. Removed targets raise `KeyError` even if a new device reuses the same ID. Using a target after shutdown raises `RuntimeError`. Calling the underlying `engine.manager` directly bypasses these lifetime checks.

## Build a control panel

`await engine.control_snapshot()` returns a `ControlSnapshot` with the ordered devices, stream effect names and favorite scene labels. Each `DeviceControl` captures the strand's effective controls and capabilities, including `control_mode` and `control_guard`. It also includes a `target` handle for that registration. Reordering preserves the handle. Removing the device invalidates it, even if a replacement takes the same ID.

```python
controls = await engine.control_snapshot()
for device in controls.devices:
    print(device.name, device.capabilities.pixel_count, device.brightness)
    if device.on and device.brightness > 50:
        await device.target.command({"brightness": 50})
```

The engine reads one strand at a time in a worker without polling hardware. Membership stays fixed during the read, but different strands can reflect different instants. Handles for the same registration compare equal across reads and reorders. Removing a device and adding another with the same ID produces a different handle.

Virtual WLED builds each dynamic JSON response from one snapshot so segment bounds, light capabilities and effect indices use the same order. Overlapping GET requests share a pending read. The next poll after completion starts a fresh one.

## Supply live audio

An embedded application can send normalized audio features directly to the engine. Choose the `"sendspin"` channel (default) for music and speech, or `"wled_audiosync"` for lower-priority music. Both follow the existing Live Sync policies. Each channel has one producer per runtime. Opening a second producer for that channel raises `RuntimeError`.

```python
from wavefront_engine import AudioState

await engine.devices["desk"].command({"rgb": [20, 40, 60]})
async with engine.audio_input() as music:
    for level in (0.2, 0.6, 0.9, 0.4):
        await music.push(AudioState(playing=True, loudness=level, bass=level))
        await asyncio.sleep(0.05)
```

Supply levels in the range 0–1, 16 spectrum bins and optional RGB album colors. Each push copies mutable data and waits for routing on a worker thread. The first automatic sample waits for the initial delivery decision on each participating light. Subsequent samples update the program on the engine clock. A slow writer can skip ticks while its peers continue. Use the device's `live_sync_delivery` counters to see automatic frame progress. A successful push alone does not confirm a physical write.

Use `await music.release()` when playback ends. This releases the channel's device and display leases and clears Sendspin speech when that stream ends. You can push again within the same context. An idle release does nothing. Use all audio methods on the engine's event loop.

Once context exit or engine shutdown begins, queued calls are rejected. Cleanup waits for in-flight writes, including slow display members, before releasing active streams. A device or display restore failure can raise `OSError` from `release()`, context exit or `engine.stop()`. The engine still attempts the remaining restores. Drivers should bound their own I/O waits.

## Supply RGB frames

Use a pixel input to supply your own animation. It shares DDP and Art-Net's priority, manual power rules and three-second lease. The channel has one producer per runtime. Each target is one registered device, regardless of display membership.

```python
async with engine.pixel_input() as pixels:
    output = next(t for t in pixels.targets() if t.id == "desk")
    for level in range(0, 150, 5):
        await pixels.push(output, [(level, 20, 10)] * output.pixel_count)
        await asyncio.sleep(0.05)
```

`pixels.targets()` returns a tuple of `PixelTarget` handles in current inventory order. A handle follows its registration across reordering. A removed device raises `KeyError` on the next push, even when a new device has the same ID. Read the targets again after an inventory change. Handles belong to the input that produced them.

Each frame has one RGB triple per logical pixel, with integer channels from 0 through 255. The input copies and validates the frame before delivery. The driver applies reversal and physical mapping. A push can be skipped by priority or rate limits. Driver I/O errors propagate to the caller. A synchronous receiver thread can call `pixels.push_from_thread(target, frame)` directly. Use `await pixels.push(target, frame)` on the engine loop.

Call `await pixels.release()` to restore the preceding state while keeping the channel reserved. Receiver threads can call `pixels.release_from_thread()` after their final frame. Context exit and engine shutdown immediately reject new and queued pushes, wait for in-flight writes, then release the channel. If a restore raises `OSError`, cleanup attempts the remaining devices before surfacing the error.

The DDP and Art-Net receiver shares one input and keeps packet assembly, universe handling and partial updates in the bridge. Set both receiver ports to zero to supply your own frames while hosting the other bridges. Standalone hosts should call `receiver.stop()` from a worker thread (or `await asyncio.to_thread(receiver.stop)` on the engine loop). It joins the receiver and releases its leases without waiting for expiry.

## Arm the speech visualizer

Both device and display handles can temporarily select the Singing Tree visualizer for incoming Sendspin audio. Here, `tree` is the display [created above](#devices-and-displays) and your application supplies `play_announcement()`. Arming alone sends no audio and needs no Home Assistant connection.

```python
announcement = await tree.arm_speech("santa", ttl_s=25)
try:
    await play_announcement()
finally:
    await tree.disarm_speech(token=announcement["token"])
```

A `SpeechActivation` pairs a detached `state` snapshot with an opaque `token`. Passing that token prevents late cleanup from ending a newer announcement. Omit it to clear the current override unconditionally. Disarming returns the resulting target snapshot. Tokens stay out of snapshots and events.

The lifetime defaults to 25 seconds and is clamped to 5–120 seconds. Unknown moods use `cheerful`. Maintenance publishes expiry even if no audio arrives. Incoming speech takes precedence over a custom music preset and still respects camera calibration ownership.

## Inspect a layout and export it to xLights

Use the `tree` handle from [Devices and displays](#devices-and-displays), or set `tree = engine.devices["desk"]` for a single strand. Both device and display handles expose the current geometry without starting a calibration session or sending commands. The map includes the geometry source, LED coordinates rounded to four decimal places, and available camera metadata. For displays, the LEDs appear in member order, with a zero-based `strand_index` on each LED even for interleaved layouts. Changes to the returned dictionary stay local to the caller.

```python
layout = await tree.map_info()
print(layout["source"], layout["led_count"])
xml = await tree.export_xmodel()
```

Save `xml` as a UTF-8 `.xmodel` file to import the layout into xLights. The exporter snapshots the original coordinates and name before building the XML, replacing characters that XML 1.0 disallows with the Unicode replacement character. Each call reads the target independently, so an edit between calls can change the exported layout.

For an editable device, set `target` to its device handle and use its current revision and the full point list in map order. The following example moves the first output on a compatible device.

```python
layout = await target.map_info()
edit = layout.get("placement")
if edit and not edit["stale"]:
    points = [[led[k] for k in "xyz"] for led in layout["leds"]]
    points[0] = [-0.5, 0.25, 0.75]
    saved = await target.set_layout(points, revision=edit["revision"])
```

For a physical identification check on an idle device, call `await target.identify_output(0, revision=saved["placement"]["revision"])`. This briefly lights the first channel and darkens the others. The engine releases that channel highlight even if the caller cancels.

Use `await target.set_layout(None, revision=saved["placement"]["revision"])` to restore defaults. On `LayoutConflictError`, inspect the latest map before retrying. See [display geometry](API.md#display-geometry).

## Bind a logical display

In a running engine with a fresh virtual device, create a strip using the first two outputs. These positions belong to the strip independently of the device's original geometry.

```python
catalog = await engine.display_catalog()
device = catalog["devices"][0]
saved = await engine.save_display({
    "name": "Shelf",
    "kind": "strip",
    "points": [[-1, 0, 0.5], [1, 0, 0.5]],
    "outputs": device["outputs"][:2],
}, revision=catalog["revision"])
plan = await engine.compile_displays([saved["display_id"]])
frames = {device["device_id"]: [(0, 0, 0)] * len(device["points"])}
plan.scatter([(255, 0, 0), (0, 0, 255)], frames)
```

`DisplayPlan.points` follows the requested display order. `spans` associates each display ID with its slice. Compile once per selection and rebuild after the inventory or layout changes. Missing outputs and overlapping selections fail at compile time. `scatter` writes only assigned slots into caller-owned logical frame buffers. It performs no driver I/O or identity lookups. The device driver still applies reversal and any controller-specific averaging.

Use `save_display(values, revision=..., display_id=...)` to replace a saved definition or `delete_display(display_id, revision=...)` to remove it. Read the [display catalog](API.md#logical-displays) again after a conflict. A plan is an immutable snapshot and keeps no device handles.

For a live multi-strand display, start a fresh run and pass whole devices in physical order. Existing trees already appear in `catalog["items"]` with an `assembly` field. Reuse their IDs to preserve references and calibration.

```python
catalog = await engine.display_catalog()
assembly = await engine.save_display({
    "name": "Tree",
    "assembly": {"device_ids": ["desk", "shelf"], "arrangement": "stacked"},
}, revision=catalog["revision"])
plan = await engine.compile_display(assembly["display_id"], revision=assembly["revision"])
```

## Play one display

Pick a primary display with complete output coverage. A live assembly and a saved layout work the same way as a single controller. The display revision covers its layout independently of saved spaces.

```python
import asyncio

catalog = await engine.display_catalog()
display = next(d for d in catalog["items"] if d["primary"] and d["complete"])
key = display["id"]
plan = await engine.compile_display(key, revision=catalog["revision"])
clip = plan.preview("3D: Rings")
session = await engine.start_display(key, revision=plan.revision, effect="3D: Rings")
try:
    await asyncio.sleep(10)
    print(await engine.playback_status())
finally:
    await engine.stop_playback(session["session_id"])
```

For a manual change use `await engine.command_display(key, {"brightness": 65}, revision=plan.revision)` or `await engine.command_space(space_id, {"on": False}, revision=space_revision)`. Power, brightness and RGB affect entire controllers. The engine checks combined coverage first and sends each controller one command. Brightness changes persist across playback. Color and power off take manual control of the affected lights. On partial delivery, inspect `DisplayCommandError.members` for succeeded, failed and skipped IDs.

Pass `style={"speed": 70, "palette": "Aurora"}` to `plan.preview`, `start_display` or `start_space`. Use `await engine.update_animation(session["session_id"], effect="3D: Gyroid", style={"custom_colors": ["#28d1ff", "#de42fb"]})` during manual playback to change the animation without releasing its writers. To change only speed or palette, supply the current effect and the complete new style.

Use `effect="Bass Pulse", inputs={"audio": "sendspin"}` for a visualizer with a required audio input. A `PlaybackPlan` uses the same transforms, effect, preview and routing code for a display or a space. The name `SpacePlan` remains available. Keep using `compile_displays` to access raw local coordinates for editing.

## Save a space

Use the two automatic displays from the [virtual engine](#run-a-virtual-engine). Keep this block in place for the playback and music examples below.

```python
catalog = await engine.space_catalog()
saved = await engine.save_space({
    "name": "Office",
    "display_ids": ["device:desk", "device:shelf"],
}, revision=catalog["revision"])
space_id = saved["space_id"]
```

Pass `space_id=space_id` to `save_space` to replace the selection or use `await engine.delete_space(space_id, revision=saved["revision"])` to remove it. Read the [space catalog](API.md#spaces) again after a conflict. For a temporary placement in meters, pass a selection to `compile_space`. Use `compile_displays` for the original local coordinates.

Compile a saved space by ID or try an unsaved selection with optional placement. Both produce an immutable `SpacePlan` with the same routing interface as `DisplayPlan`.

```python
plan = await engine.compile_space(space_id)
draft = await engine.compile_space({
    "display_ids": ["device:desk", "device:shelf"],
    "placements": {"device:desk": {"position": [-1, 0, 0], "scale": [0.7, 0.7, 2.1]}},
}, revision=plan.revision)
geometry = draft.layout()
clip = draft.preview("Wave · 1 m/s")
```

`points` are now in meters and `transforms` follow `spans`. The synchronous clip renderer produces RGB bytes in memory. Use `asyncio.to_thread` for large previews on an event loop. See [placement and preview](API.md#place-and-preview-displays) for the wire format.

## Play a display or space

Insert this after [saving the space](#save-a-space) to send live frames to `desk` and `shelf` for ten seconds. You can also pass a temporary selection such as `{"display_ids": ["device:desk"]}`. A single display needs no saved space. Use the same `effect` and `speed_mps` with `plan.preview` to test it in memory first.

```python
import asyncio

catalog = await engine.space_catalog()
session = await engine.start_space(
    space_id, revision=catalog["revision"], effect=catalog["wave_effect"], speed_mps=2,
)
try:
    await asyncio.sleep(10)
    print(await engine.playback_status())
finally:
    await engine.stop_playback(session["session_id"])
```

`start_space` returns while outputs connect. The older `space_playback` and `stop_space` names are aliases for `playback_status` and `stop_playback`. Check `state` for `playing`, `waiting`, `suspended` or `failed` and `frames` for per-device delivery counts. During a partial takeover, check `suspended_device_ids`. The original session can still advance on other outputs. Start additional displays or spaces independently when they use different devices. The engine raises `LayoutConflictError` for an overlapping selection. Read `(await engine.playback_status()).get("sessions", [])` and match each `session_id`. The top-level fields show the most recently started active session or the last result when all have finished. The `recent` list holds up to eight terminal results. Stop waits for each worker to release its lease. A stale session ID cannot stop a newer run. Runtime shutdown stops playback too.

Inspect `plan.layout()["outputs"]` before starting a subset. If `selected` is less than `total` for any device, the engine rejects playback unless you explicitly pass `blackout_unselected=True`. That sends black to all unselected slots on the affected controllers. An unrelated controller receives no commands.

## Register an audio input

Declare a normalized audio provider on the runtime before startup. A provider supplies data to interested programs. The direct playback request chooses the display. Multiple playbacks can consume one feed independently.

```python
from wavefront_engine import AudioState, EngineRuntime

engine = EngineRuntime(config)
engine.register_audio_provider("line_in", "Line in")
async with engine:
    catalog = await engine.display_catalog()
    run = await engine.start_display(
        "device:desk", revision=catalog["revision"], effect="Bass Pulse",
        inputs={"audio": "line_in"},
    )
    async with engine.audio_input("line_in") as producer:
        await producer.push(AudioState(playing=True, bass=0.9))
        # A host would keep submitting normalized samples here.
        await engine.update_inputs(
            run["session_id"], if_control=run["input_guard"], inputs={"audio": "sendspin"},
        )
    await engine.stop_playback(run["session_id"])
```

Call `engine.audio_providers()` for registered feeds and producer availability. Each ID allows one open producer. Leaving the context drains pending work and releases only that producer's subscriptions to live samples. The listening programs keep their bindings. A required effect waits after a gap. Saved stream presets allow `inputs={}` to continue without modulation. An invalid binding or stale guard leaves playback unchanged.

## Coordinate music across displays

For independent producers, get target IDs from `await engine.music_catalog()`. Use `async with engine.target_audio_input(target_id, effect="Bass Pulse") as channel` and `await channel.push(audio)` for each live sample. Call `await channel.release()` when playback stops. The application server reserves inputs for published Music Assistant displays. Avoid opening a second producer on the same target.

For a producer with explicit activity boundaries, use `session = await channel.begin(leave=leave)` on a genuine start. If admitted, call `channel.feed(session, audio)` with each live sample and `await channel.release(session)` at the end. Audio levels may be zero. The optional async `leave` callback belongs to this interval and should verify that the observed connection and group still match before sending anything. Return true only when departure is confirmed. The callback runs on the producer loop after local delivery drains.

To reclaim an exact destination, capture an entry from `(await engine.snapshot())["external_controls"]` when the user chooses it. Keep that observed entry until the action completes.

```python
result = await engine.take_control(
    owner["owner_target_id"],
    control_session_id=owner["control_session_id"],
    if_control=owner["guard"],
)
```

Check [local and remote results](API.md#reclaim-an-external-destination) separately. A stale action raises `LayoutConflictError`. For a one-way pixel input the action affects a single physical registration. Incoming frames on that registration stay suppressed until the sender is idle for three seconds. For automatic audio, the block follows the feed and affected outputs. Call `await feed.release()` at the end of an interval or allow a 2.5-second gap. A direct effect bound to that feed can still consume samples.

For the older whole-engine Live Sync mode, arm one display or a saved space with `audio_source="sendspin"`. A single producer supplies this shared input. If a Sendspin bridge is already running, use its channel and omit the `audio_input` block below. Insert this after [saving the space](#save-a-space) to supply a test beat through the same public interface.

```python
from wavefront_engine import AudioState

catalog = await engine.space_catalog()
music = await engine.start_space(
    space_id, revision=catalog["revision"], audio_source="sendspin",
    effect="Bass Pulse", origin_id="device:desk", speed_mps=2,
)
try:
    async with engine.audio_input("sendspin") as channel:
        await channel.push(AudioState(playing=True, bass=1, album_colors=[(255, 110, 20)]))
        await asyncio.sleep(2)
        await channel.release()
    print(await engine.playback_status())  # waiting for the next stream
finally:
    await engine.stop_playback(music["session_id"])
```

Use the selected display ID for `origin_id`, or omit it for the first display. Each device must allow Sendspin in Live Sync. The session waits without opening streams until audio arrives. Release restores the prior engine settings and clears beats in flight. Stop disarms the selection. Ordinary music routing continues for other devices throughout.

## Calibrate from fixed camera angles

Use a device or display that supports calibration and provide a `detect()` callback for the camera. Virtual devices cannot display calibration patterns. For each angle, use a unique session ID when addressing the raw controller pixels. Use the same ID through release. On assemblies the indices continue across strands in member order. Assembly snapshots and live scan descriptions expose the raw counts as `calibration_counts`. A 12-pixel one-to-one strip followed by an H6870 gives `[12, 243]`. The H6870 starts at raw address 12, which lights logical LEDs 12 and 13. The combined map has 262 LEDs and the legacy `razer_count` field reports 255 scan addresses. For displays with custom layouts, capture each strand to give the solver local points for interpolation. Live reconstruction needs multi-view points on each such strand. The camera application supplies normalized image coordinates for visible pixels.

```python
from uuid import uuid4

async def capture(target, angle, detect):
    session = uuid4().hex
    count = (await target.snapshot())["capabilities"]["calibration_pixel_count"]
    points = []
    try:
        await target.show_calibration_pattern("off", arm=True, session=session)
        for k in range(count):
            await target.show_calibration_pattern("single", k=k, session=session)
            position = await detect()  # Wait for the image to settle and locate the lit pixel.
            if position is not None:
                u, v = position
                points.append({"index": k, "u": u, "v": v})
    finally:
        await target.show_calibration_pattern("release", session=session)
    return await target.add_calibration_capture(angle, points)
```

Pass the angle in degrees, `u` from −1 at the left to 1 at the right and `v` from 0 at the bottom to 1 at the top. A repeat angle replaces the previous view. Inspect `(await target.map_info())["pending_captures"]` and use `await target.solve_calibration()` to save and activate the map. Use `await target.reset_calibration()` to clear pending views. Add `clear_saved=True` to also delete the saved map.

## Calibrate from live video

Use `async with target.live_calibration()` for a strand or display. The engine drives the beacons. Live reconstruction requires at least six raw addresses and ten logical LEDs, with sufficient overlap across views. For strips with 10–19 logical LEDs, the solver accepts partially overlapping views with as few as six inliers, depending on length. Smaller devices can use fixed-angle captures. The camera application decodes the images using the sequence in `scan.info["codebook"]` and supplies keyframes. For example, a camera that synchronizes on the green pulse can run this loop.

```python
async with target.live_calibration(slot_ms=185) as scan:
    async for event in scan.events():
        if event["type"] == "error":
            raise RuntimeError(event["message"])
        if event["type"] == "slot" and event["slot"] == 0:
            view = await camera.read_burst(scan.info["codebook"])
            progress = scan.submit_keyframe(view.points, aspect=view.aspect, burst=event["burst"])
            if progress and camera.done:
                saved = await scan.finish()
                break
```

Each detection has a raw `index`, normalized `u` and `v`, and optional confidence `conf`. Use the decoder's confidence values. An exact match uses 1.0 (the default), one missing color uses 0.9, a one-bit correction uses 0.8 and two or three missing colors use 0.7 or 0.55. The solver reserves 0.8 for corrections requiring a nearby match in an adjacent burst. Pass the actual burst number so skipped bursts break adjacency. Omitted numbers default to the order of accepted submissions.

The session ignores views with fewer than six distinct usable points. Coverage counts include all accepted views before filtering. The solver retains up to 36 views and needs at least two views with six raw addresses and eight logical LEDs each after filtering. Use `scan.set_speed(milliseconds)` to adjust timing.

One consumer can read `slot`, `preview_3d`, `preview_status` and `error` events. Only the latest pending slot and preview are kept. Leaving the context, calling `await scan.cancel()` or stopping the engine ends the scan and releases its strands. Only `await scan.finish()` saves a map. A reset, a new capture, a newer map or changed membership invalidates the scan. Cancelling before a save starts discards the result. Once the engine accepts a save, it waits for the write to complete.

Use `async with engine.space_scan(space_id, revision=revision, reference=display_id, height_m=height) as scan` for upright displays with known local geometry. Measure the vertical span of the reference display in meters. Each optical code identifies one independent address across all selected drivers. Review the proposed `placements` from `await scan.finish()` before passing them to `save_space`. Use `await engine.space_scan_replay(space_id)` to export the last captured observations and anonymous local models.

For editable area channels, use `async with target.fixture_scan(revision=revision) as scan`. This flashes the selected area. Supply decoded keyframes with increasing burst numbers. The result of `await scan.finish()` is a proposed layout. Keep missing points at their old positions, review the result, then call `target.set_layout` with the original revision. The [area scan protocol](API.md#live-mapping) describes support and quality diagnostics.

Use `await target.calibration_replay()` to read the last finished live scan with at least two accepted keyframes. The returned [scan dictionary](API.md#live-mapping) includes the solver outcome. A rejected solve can therefore be replayed while the previous map remains active. A missing scan raises `KeyError`, and incompatible strand order or wiring raises `ValueError`. Calling `await target.reset_calibration(clear_saved=True)` clears both the saved map and replay.

If the camera adds views while a preview is computing, the next preview uses the newest available views. A clean engine shutdown ends iteration without an error event. If the controller is unreachable while restoring the previous lighting state, the engine logs a warning and still solves the captured views on Finish.

## List onboard scenes

Use `await engine.scene_catalog()` to get a `SceneCatalogSnapshot` containing `scenes` in catalog order and `favorite_scenes` as a list of labels. Each scene includes its display label, name, category, numeric code, type and whether it can be customized. The runtime returns independent copies and keeps the encoded controller payloads private.

The catalog describes the bundled H6870 scenes. Before offering a scene, check both `(await target.snapshot())["capabilities"]["onboard_scenes"]` and the available entries in `(await engine.scene_catalog())["scenes"]`. A custom driver can support scene playback even when the host has disabled the only catalog provider. In that case the catalog is empty and the engine rejects scene requests. An assembly needs support on every member, and an empty assembly has no capabilities. If a saved assembly scene is unavailable at restart, the display starts off without replaying the scene.

## Manage custom presets

Use `await engine.list_presets()` for custom definitions or `await engine.preset_catalog()` to read `presets`, `stream_effects` and `music_visualizers` together. Both reads return detached data. A save or delete returns the affected `preset` and the resulting list of `presets`.

```python
change = await engine.save_preset({
    "name": "Evening Wave", "category": "both", "layers": [{"generator": "wave"}],
})
preset = change["preset"]
await engine.devices["desk"].command({"effect": preset["name"]})
await engine.delete_preset(preset["id"])
```

Use the saved ID to edit a preset. An omitted or empty string ID creates a new preset. The engine rejects duplicate display names and appends a numeric suffix if the derived ID is already in use. Explicit IDs must be strings containing an ASCII letter or digit. A null ID is invalid. Deleting a missing ID raises `KeyError`. Deleting, renaming or changing the category clears any selections that are no longer available, including suspended streams and saved power-on effects. Edits that keep the same display name and stream category update running renderers. Failed file writes leave the previous definitions in place.

## Preview a preset in Python

Use `engine.designer()` to try an unsaved preset. The session starts with a template, synthetic audio and live output disabled. This example uses the `desk` strand from the [offline example](#run-a-virtual-engine).

```python
async with engine.designer() as preview:
    await preview.configure({
        "target": engine.devices["desk"],
        "preset": {"name": "Evening Wave", "layers": [{"generator": "wave"}]},
        "audio_mode": "manual", "manual": {"bass": 0.8},
    })
    preview.tap_downbeat()
    async for frame in preview.frames():
        print(len(frame.pixels), frame.audio.bass, frame.audio_source)
        break
```

Each session has its own renderer and audio controls. A reader pulls up to 25 frames per second. The engine renders on demand, so a slow reader never builds up a backlog. Each `DesignerFrame` contains RGB tuples in physical member order and a detached audio sample. A device or display handle supplies the layout and palette. With no target the preview uses a 250-point cone by default. Set `engine.designer(preview_pixels=60)` to choose a different positive point count for that session. Selecting a target always uses its own geometry.

The Python API allocates a point for each requested preview pixel when opening the session. Hosts that accept untrusted sizes should set an upper limit before calling `designer()`. The Designer WebSocket does not accept `preview_pixels`.

`configure()` accepts partial updates. Set `speed` from 0 to 100, `bpm` from 60 to 180, and manual levels from 0 to 1. Changing one manual level preserves the others. The [audio modes](PRESETS.md#designer-api) support synthetic beats, manual levels and live audio. Use `tap_beat()` or `tap_downbeat()` with synthetic audio. For live input pass `live_audio` to `engine.designer()` as a synchronous callback returning a `(source_name, AudioState)` tuple on the engine loop. Live mode defaults to idle audio.

To drive a powered strand or display, set `live_output` to `True` and keep reading frames. A device I/O error skips that write and the next frame can still reach the strand. If the target is off or unavailable, the session disables output and reports `"off"` or `"unavailable"` in `frame.output_disabled` once. Select a current handle and re-enable output to resume. Switching targets, disabling output, setting `paused` to `True`, leaving the context or stopping the engine releases the session's leases. Pausing suspends frame reads until resumed.

## Subscribe to state updates

Use one `async with engine.events()` block per consumer on the runtime's event loop. The engine queues changes during both initial and recovery snapshots. When several changes overlap a read, an older queued update can briefly replace a newer snapshot value until the remaining updates arrive. Each subscription yields its own copies of the data. Exiting the context or stopping the runtime wakes a waiting reader and ends iteration.

With the virtual `desk` strand from the [offline example](#run-a-virtual-engine), run this inside the runtime context.

```python
async with engine.events() as events:
    initial = await anext(events)
    print(initial["live_displays"][0]["id"])  # device:desk
    await engine.devices["desk"].command({"brightness": 47})
    change = await anext(events)
    print(change["display"]["brightness"])  # 47
```

For a long-running consumer, use `async for event in events`. Replace the inventory on each `snapshot`. Upsert `live_display_update` by full ID. On `live_displays_update` replace only rows of the given `scope`, even for an empty list. Apply `presets_update` as a replacement catalog. On initial and recovery snapshots, consumers displaying presets should also read `await engine.preset_catalog()`. The HTTP host adds this information to WebSocket snapshots and publishes bridge events such as `sendspin_status`.

Each reader can have up to 64 queued changes. If a reader falls behind, the engine discards its backlog and supplies a fresh inventory snapshot on its next read. Other readers continue independently. Intermediate changes and host notifications can be lost. Use command results to check dispatch and [readback](ARCHITECTURE.md#state-updates) for the latest controller observation.

An embedded bridge can publish a public status change from an event callback or a worker thread. For example, `engine.publish_bridge_status("music", {"connected": True})` delivers `{"type": "music_status", "music": {"connected": True}}` to current subscribers. Use an ASCII identifier other than `type` and a plain dictionary with string keys and finite JSON values. The runtime copies up to 32 levels of containers, including the outer dictionary, and converts tuples such as RGB triples to lists. Invalid data raises `ValueError` even outside the running lifetime. Delivery begins after startup and ends when shutdown starts. Keep credentials and pairing tokens out of the payload.

The bridge owns the current status. Hosts that include it in a UI should read it directly when preparing initial and recovery snapshots. Publish on changes such as connecting or disconnecting. Audio samples and pixels use the dedicated input APIs.
