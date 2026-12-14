# Architecture

The engine runs independently of Home Assistant. The browser and Home Assistant integration send commands to the engine and subscribe to state updates. CLI scripts can also use the core library to control a strand directly.

```mermaid
flowchart LR
    UI["Web UI and Home Assistant"] --> API["Server · HTTP and WebSocket"]
    API --> Runtime["EngineRuntime"]
    API --> Speech["Optional Home Assistant speech adapter"]
    Speech --> HA["Supervisor API"]
    Runtime --> Engine["DeviceManager and ManagedDevice"]
    Music["Sendspin and WLED AudioSync"] -->|Audio inputs| Runtime
    Pixels["DDP and Art-Net"] -->|Pixel input| Runtime
    WLED["WLED controls"] -->|Snapshots and commands| Runtime
    Library["Other Python applications"] --> Runtime
    Library --> Effects
    Engine --> Effects
    subgraph Rendering["Rendering library"]
        Effects["Geometry, effects and presets"] --> Frames["Logical RGB frames"]
        Frames --> Virtual["VirtualOutput"]
    end
    Frames --> Custom["Custom FrameOutput"]
    Engine --> Registry["DriverRegistry"]
    Registry --> External["Application driver"]
    Registry --> Managed["VirtualDriver"]
    Registry --> Adapter["H6870Driver"]
    Frames --> Adapter
    Engine -->|Commands, status and calibration| Adapter
    Adapter --> Control["H6870 control library"]
    Engine -->|Discovery and scene catalog| Control
    CLI["Direct CLI and library callers"] --> Control
    Control --> Strand["H6870 controller"]
```

[Protocol notes](PROTOCOL.md) describe the wire format. [Designer and preset reference](PRESETS.md) covers the composer and preview WebSocket.

## Component boundaries

The [control library](../packages/govee-h6870-control/README.md) owns discovery, LAN and optional BLE commands, scene data and encoding, and the mapping between 250 physical LEDs and 243 Razer pixels. It has no imports from the engine, renderers, bridges or Home Assistant. A client that sends frames directly owns its timing and must coordinate access to the device.

| Build directory | Distribution | Python import | Contents |
| --- | --- | --- | --- |
| `packages/govee-h6870-control/` | `govee-h6870-control` | `govee_h6870_control` | Standalone device control |
| `packages/rendering/` | `govee-h6870-rendering` | `govee_h6870_rendering` | Logical frames, effects, music, presets and xLights export |
| `packages/engine/` | `govee-h6870-engine` | `govee_h6870_engine` | Headless runtime, device drivers, groups, presets, calibration and live inputs |
| `packages/bridges/` | `govee-h6870-bridges` | `govee_h6870_bridges` | DDP, Art-Net, WLED and Sendspin |
| Repository root | `govee-h6870` | `govee_h6870` | Control, rendering, engine, bridges and Web UI |

Each standalone library builds from its own directory and has an independent version. Control and rendering use only the standard library for their core features. The [standalone engine](../packages/engine/README.md) requires rendering. Install `govee-h6870-engine[h6870]` to include control. The standalone bridges depend on the engine and renderer. A host can run network inputs for virtual and custom devices with only those three packages.

The [application build](../setup.py) and an uninstalled checkout use the same [source map](../govee_h6870/_workspace.py). The application includes control and rendering as complete packages under `govee_h6870.protocol` and `govee_h6870.rendering`. It combines shared engine and bridge modules with local adapters for the bundled libraries, the legacy server launcher and Home Assistant speech. The resulting application wheel works without the standalone distributions or a checkout.

All five wheels can coexist. Pair `govee_h6870_bridges` with `govee_h6870_engine`, or use the bundled `govee_h6870.bridges` and `govee_h6870.engine` together. The [bridge package](../packages/bridges/README.md) imports the public engine and rendering APIs directly. Only the application includes the Home Assistant speech adapter. For each runtime, import `EngineRuntime`, `DeviceCapabilities`, `AudioState` and the driver contracts together from either `govee_h6870_engine` or `govee_h6870.engine`. Python loads separate classes for the two paths. For example, the standalone engine accepts `govee_h6870_rendering.audio_features.AudioState` and the bundled engine accepts `govee_h6870.rendering.audio_features.AudioState`. Exchange RGB tuples or preset JSON between installations. The former `govee_h6870.scenes.catalog` path re-exports the bundled catalog.

## Server application

The root distribution packages [apps/server/src/server](../apps/server/src/server/) as `govee_h6870.server`. It owns the REST API, WebSocket sessions, browser assets and application lifecycle. Install the `server` extra and run `govee-h6870-server` or `python -m govee_h6870.server`. The add-on uses the same module. Existing callers can continue to use `python -m govee_h6870.engine.server` and the original Python imports. Both paths share one application factory and the same aiohttp application keys.

To serve just the browser files, import `attach_ui` from `govee_h6870.server.ui` and call `attach_ui(app)` on an aiohttp application. This registers `/` and `/static/{filename}` without loading the engine or bridges. The host must supply the REST and WebSocket endpoints for interactive controls.

To run the server with a virtual strand on loopback, choose an empty data directory and pass an explicit configuration.

```python
from pathlib import Path

from aiohttp import web
from govee_h6870.engine import EngineConfig
from govee_h6870.server import create_app

config = EngineConfig(
    data_dir=Path("./demo-state"), auto_discover=False,
    devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 12}],
    ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
)
web.run_app(create_app(config), host="127.0.0.1", port=8099)
```

`create_app()` returns an aiohttp application. Startup initializes the engine and then opens the configured bridges. Shutdown closes browser connections and drains the bridges before closing the engine. The CLI sets up logging when launched. Python hosts retain their own logging configuration. For applications that only need the engine, [embed the runtime directly](../README.md#embed-the-engine-in-python).

## Rendering and outputs

The [rendering package](../packages/rendering/README.md) defines geometry, effects and frame interfaces for arbitrary point counts. An ordered list of `(x, y, z)` points defines the layout. Effects produce one `(r, g, b)` tuple per point in the same order, with integer channels from 0 to 255. A frame can be a list or another sequence. A renderer built with `STREAM_EFFECTS` keeps its points across frames. Rebuild it when the point count changes. Empty point lists produce empty frames. Cone layouts and outputs require a positive integer pixel count. Music and preset renderers resize their buffers as the supplied points change.

Use `govee_h6870.rendering.spatial` for spatial effects and xLights export. The older `govee_h6870.effects.spatial` module keeps its 250-point default, H6870 model name and camera calibration imports. The renderer and control library each carry a small copy of the built-in palettes so either can run alone. A parity test keeps the shipped names and RGB values in sync. The built-in `PALETTES` mappings and their tuples of colors are read-only. To customize a palette, copy it with `list(PALETTES["Aurora"])` and pass the edited colors through the palette callback or the scene encoder.

The `rendering.audio_features` module defines `AudioState` and its 16 spectrum bins. The preset composer consumes these values or generates synthetic inputs. The music renderer can run either a built-in visualizer or a user preset. Both return logical frames and leave audio capture, preset storage, timing and device selection to the caller. The engine provides those services for the Web UI and bridges.

An output implements `FrameOutput` by exposing `pixel_count` and a synchronous `write_frame(frame)` method. It checks the frame length, consumes the colors and copies any data it needs after returning. The caller owns pacing and any connection lifecycle. This example works offline from a checkout or a base installation of `govee-h6870`. With only the standalone renderer installed, replace `govee_h6870.rendering` with `govee_h6870_rendering` in both imports.

```python
from govee_h6870.rendering.spatial import STREAM_EFFECTS
from govee_h6870.rendering import FrameOutput, VirtualOutput, generate_cone_spiral

def render_sample(output: FrameOutput) -> None:
    points = generate_cone_spiral(output.pixel_count)
    render = STREAM_EFFECTS["3D: Double Helix"](points, lambda: 50, lambda: [])
    output.write_frame(render(0.5))

preview = VirtualOutput(37)
render_sample(preview)
assert preview.last_frame is not None
print(preview.last_frame[:3])
```

`VirtualOutput` retains only the latest frame in memory. [H6870Output](../packages/engine/src/govee_h6870_engine/_h6870_output.py) takes an already armed LAN client. It reverses the logical colors when configured, then uses the control library's mapping to pair the correct LEDs at each end. The managed driver reuses this mapping for logical frames. Camera calibration addresses the 243 controller pixels directly and bypasses both reversal and pairing.

## Managed devices

[DeviceCapabilities](../packages/engine/src/govee_h6870_engine/devices.py) describes the controls available to the engine. Strand and group snapshots include a `capabilities` object. The H6870 has 250 logical pixels (`pixel_count`), 243 raw calibration addresses (`calibration_pixel_count`), an inclusive `kelvin_range` of 2000–9000 K, `onboard_scenes` and `status_readback`. A zero calibration count or a null Kelvin range means that feature is unavailable. Power, brightness, RGB and logical frame writes are common to all strands.

Drivers can declare the raw scan order with `DeviceCapabilities(60, calibration_layout=CalibrationLayout.one_to_one(60))`. A driver that lights LEDs 0 and 1 together and LED 2 separately uses `CalibrationLayout(3, ((0, 1), (2,)))`. The groups must cover every logical LED exactly once, before any user reversal. Omit the calibration count to derive it from this immutable mapping. An explicit count must match. To disable calibration, set the count to zero and clear the layout. Snapshots omit the mapping. A single member retains its layout in `DeviceCapabilities.combined()`. For multiple members the aggregate omits the layout and the engine consults each member separately. Drivers with a nonzero count implement both `prepare_calibration` and `write_calibration`. Count-only drivers retain the [legacy 250/243 mapping](../packages/engine/src/govee_h6870_engine/_legacy_calibration.py) for that exact pair of counts. This frozen layout also identifies maps saved before explicit layouts. An address-by-address test checks it against the control library. Other count-only configurations cannot start a scan or display patterns.

Group snapshots sum pixel counts and report the shared temperature range and features of registered members. An empty group reports null capabilities. If there is no common white range, the group retains its saved Kelvin preference for future use. Invalid or nonpositive temperatures fall back to 2700 K before the group applies any shared limits. Single-device and group scans use the declared layouts. The members can have different logical lengths and raw address counts. A group reports zero calibration addresses if any configured member is missing or incompatible.

Explicit white and onboard scene requests fail before changing preferences, stopping streams or issuing writes when a target lacks the feature. When stopping an effect or powering back on, the engine clamps saved white settings to the current shared range. If there is no overlap it restores the saved RGB color. Speed and palette changes still update preferences when an onboard scene can no longer run. Streamed effects and presets remain available independently of onboard scenes.

[DeviceDriver](../packages/engine/src/govee_h6870_engine/devices.py) extends `FrameOutput` with synchronous control and lifecycle methods. The default [H6870Driver](../packages/engine/src/govee_h6870_engine/_h6870_output.py) owns its LAN client, translates status replies, sequences power and color changes, uploads scenes and tracks whether the controller is armed. It handles the hardware delays between packets. The engine decides when to render, which source can write and what to restore when it finishes.

An H6870 can accept power and brightness while ignoring a solid color sent too soon after power-on. RGB and white use the same `colorwc` packet. When the strand is off or its initial power state is unknown, the driver allows 450 ms from power-on before sending either color. A switch from another mode counts time already spent waking up. Once the strand is awake, both edits use the usual 30 ms spacing after the power packet. Each edit initially sends one color packet. See [state updates](#state-updates) for the limited recovery rule.

The driver tracks the last power command separately from subsequent status replies. During startup, an early off reply followed by an on reply preserves the original wake deadline. If the last reply still says off, the next solid color command allows a full 450 ms for startup. An explicit power-off clears the old deadline. The driver then waits for an off observation or a new power command before trusting an on reply for timing. Replies from polls that began before a newer power command or address change cannot update this timing state.

All drivers share the same `ManagedDevice` state machine. The public `H6870Device` name remains an alias of this class for existing constructors and type checks. The [LAN identity rules](../packages/engine/src/govee_h6870_engine/engine/h6870_identity.py) handle address validation, ID allocation and conflict detection before the manager commits inventory changes. A caller can pass a driver to `ManagedDevice(..., driver=driver)` without opening a LAN socket. Its frame size must match its capabilities. The strand sets the driver's reversal flag from its configuration, serializes writes, and closes the driver on shutdown. A status read can overlap writes or shutdown. The engine discards late replies and treats malformed observations as missed polls. Solid colors, white and onboard scenes must leave frame mode and turn power on. The [driver tests](../tests/test_drivers.py) exercise this path with a 37-pixel in-memory output.

[VirtualDriver](../packages/engine/src/govee_h6870_engine/outputs.py) is a managed RGB strand. It starts off, has no network address and retains only the latest logical frame. Its `last_frame` property shows the displayed colors after reversal and brightness scaling. Power-off displays black. Reading the frame does not open a socket or poll the device.

For a virtual device, supply a stable `device_id` (1–80 lowercase ASCII letters, digits or internal underscores, excluding the `group_` prefix) and 1–4096 pixels. The server limits each virtual strand to bound frame and renderer allocations. Legacy IP entries select the H6870 driver. Virtual strands are registered explicitly. Discovery can register LAN devices and devices from application providers. For example, this options file runs a virtual strand without LAN discovery.

~~~json
{"auto_discover": false, "devices": [
  {"driver": "virtual", "device_id": "demo", "pixel_count": 37, "name": "Desk"}
]}
~~~

Send the same device object to `POST /api/devices` for runtime registration. Only this endpoint generates a virtual ID when omitted. Device order, driver, size and geometry survive restart. Displayed frames and power state are transient. Driver and size are fixed when registering a strand.

The Web UI samples the selected virtual strand's displayed frame at most four times per second while **Control** is visible. Changing targets or leaving the tab cancels the request. Frames stay out of the normal WebSocket snapshots. The Web UI and Home Assistant use the target's capabilities for white and scene controls. Write-only lights report engine state in Home Assistant.

### Register an application driver

The public `govee_h6870.engine` API includes the driver contracts (`CalibrationLayout`, `DeviceCapabilities`, `DeviceDriver`), logical frame types (`Frame`, `FrameOutput`, `RGB`, `check_frame_size`) and live audio inputs (`AudioState`, `SPECTRUM_BINS`). These are the same objects exported by the bundled device and rendering modules. An application can implement a driver using only the engine API, as shown in the [RGB stream example](../examples/rgb_output.py).

An embedded application can supply a `DriverRegistry` to `EngineRuntime`. Import both from `govee_h6870.engine`. Call `registry.register("panel", create, validate=validate)` before constructing the runtime. Names start with a lowercase ASCII letter and contain up to 64 lowercase ASCII letters, digits or underscores. The registry reserves `h6870` and `virtual` for the built-in drivers. The default registry enables virtual outputs and enables `h6870` when the control library is installed. The application bundles both. The `in` membership test reports only enabled drivers. These drivers reject the custom `options` field. Duplicate registrations fail. Each runtime takes a copy of the registry. Configuration files select an existing factory by name and cannot import Python code.

Select the drivers the host supports when constructing its registry. Use `DriverRegistry(builtins=("virtual",))` for virtual and application drivers or `DriverRegistry(builtins=())` for application drivers alone. With `h6870` disabled, automatic and manual discovery still run registered providers but never scan for Govee devices. LAN registration is unavailable. Disabled names remain reserved. The engine rejects a disabled driver in the initial or saved inventory before opening any drivers. Supply the registry on every restart.

In the standalone engine, the [installation adapter](../packages/engine/src/govee_h6870_engine/_installation.py) checks for the control package when Python first imports the engine. A missing package or an empty namespace directory left after uninstall leaves the virtual driver available. An import error inside an installed package propagates. A saved or configured LAN entry without control fails preflight with an installation hint. The bundled application uses its own copy of control regardless of which standalone wheels are installed.

The engine binds built-in factories and the onboard scene catalog together in `engine/builtin_drivers.py`. H6870 currently supplies the only onboard catalog. Disabling it skips loading that catalog and returns empty scenes and favorites. This selection is independent of the current device inventory. Rendered effects, presets and palettes remain available.

For offline validation, pass the same registry to `validate_device_entry(row, drivers=registry)` to honor its built-in selection. Passing a plain collection of custom driver names includes all installed built-ins. Both built-in names remain reserved even in an installation without the control library.

Both callbacks are synchronous and receive separate copies of a resolved `DriverConfig`. Keep `validate(config)` free of I/O and raise `ValueError` for invalid options. Validation is optional. At startup the engine validates the entire inventory before opening any drivers. The factory `create(config)` returns a new [DeviceDriver](../packages/engine/src/govee_h6870_engine/devices.py) per strand. If creation fails, the factory must release any resources it opened. After a successful return the engine owns the output, including cleanup if registration fails. Use the device's capabilities to declare its size and optional features.

Custom entries use the same stable ID rules as virtual strands. Supply `driver` and `device_id`, plus optional `name`, `reverse`, `turns`, `top_down` and a JSON `options` object. Keep credentials in the application. Options are stored in plain text in `devices.json` and excluded from state snapshots. Supply the registry again when reopening that directory. An unknown driver stops startup without rewriting the saved inventory.

Use `RuntimeConfig.devices` for startup or `await engine.add_device(entry)` for a running engine. The latter persists the device and returns a `RuntimeTarget`. Like a command, a cancelled registration can still complete.

Python hosts can pass the same registry to `create_app(config, drivers=registry)` from
`govee_h6870.server`. Use the bundled `govee_h6870.engine.DriverRegistry`. The server
takes a snapshot when the app is created, starts the configured devices and discovery
providers with the runtime, and closes the devices on shutdown. Pass the registry
again on restart. Omitting it keeps the built-in defaults. Only register drivers
that are safe for clients of this server to operate.

The [RGB stream example](../examples/rgb_output.py) implements a write-only driver outside the engine package. Each frame contains one red, green and blue byte per pixel in display order, with no header. The driver validates each channel and keeps the unscaled pixels from the last successful write and flush. A partial write can leave the receiving controller between frames. A real transport needs a way to restore frame alignment before resuming. Its factory uses `BytesIO` for an offline demonstration. To use a controller, open a suitable transport in the factory and adapt the frame encoding to that controller. Package checks run the example with the standalone engine, with the base application wheel and with both installed. When both are present, the example selects the bundled engine.

For LAN devices, an explicit `device_id` in `engine.add_device()` requests a new registration. The ID, address and hardware identity must be available. Without an explicit ID the engine reuses a matching LAN registration and keeps its name and geometry. Discovery skips an address that conflicts with a known hardware identity. Startup rejects duplicate physical addresses or hardware IDs before opening any drivers.

### Opt into command recovery

By default, application drivers only receive readback probes after a command. To enable a corrective write, pass `recovery=policy` to `registry.register()` for a driver with status readback. The [recovery contracts](../packages/engine/src/govee_h6870_engine/engine/recovery.py) are exported from the engine API. The built-in [H6870 policy](../packages/engine/src/govee_h6870_engine/engine/h6870_recovery.py) applies only to that driver and model.

`policy(edit, previous)` receives an immutable `RecoveryEdit` and a copy of the last observation. Return `None` to skip recovery, or a fresh `RecoveryPlan` subclass instance for that edit with field `solid` or `brightness` and a finite monotonic deadline (`int` or `float`). Keep planning, `observe()` and optional `confirm_previous()` fast and free of I/O. Return false from `observe()` to disarm the plan. A late confirmation may refine the baseline for the next command. During live playback, both edits must belong to the same lease. A failed policy callback cancels recovery.

After a valid final mismatch, the engine checks the generation, target, device identity, live lease, deadline and runtime before calling `retry(driver)` once under the write lock. Return true after sending a correction to schedule read-only verification. The engine discards the plan even if the write fails. See [state updates](#state-updates) for the H6870 rules.

### Discover devices

An application can pass an optional synchronous discovery function to its driver registration. The engine supplies the driver name when registering a result.

```python
def scan_panels(timeout):
    for panel in controller.scan(timeout=timeout):
        yield {"device_id": panel.stable_id, "options": {"size": panel.size}}

registry.register("panel", create, validate=validate, discover=scan_panels)
```

Use `await engine.discover(driver="panel", timeout=2.5)` to run only that provider. Disable `auto_discover` to skip the startup scan. Automatic discovery, `await engine.discover()` and `POST /api/discover` run all available providers, beginning with LAN when H6870 is enabled. The virtual driver has no discovery service. Each scan returns the full device inventory. A repeated custom ID keeps the existing device and its saved settings.

Return an iterable of registration objects, even for a single result. The engine closes generator scans if registration fails. Providers run in worker threads and must enforce the requested timeout in seconds. Concurrent calls can overlap. The engine logs provider I/O failures and skips invalid replies. It persists valid registrations as they arrive. Cancelling a call or stopping the engine waits for accepted discovery work.

## Device state and frame sources

`DeviceManager` holds the strand registry and publishes updates to WebSocket subscribers. Each `ManagedDevice` holds the engine's view of the strand and shares one driver and I/O lock across local streams, live sources and manual commands. On registration it tries to read device status when supported. A strand without readback is available immediately. It starts in the off state until activated, tracks subsequent power changes locally and leaves `last_seen` unset and `reported_state` empty. Later state changes generally reflect what the engine has sent to the controller.

An onboard scene is uploaded and activated with `ptReal`. The controller then runs the effect. For streamed effects, the engine renders one RGB value per logical pixel. The H6870 driver maps its 250 colors to 243 addressable entries and sends `razer` frames. The default target is 30 FPS. The strand setting allows 5 FPS up to the configured maximum, which defaults to 50 FPS. Groups accept 10–50 FPS. Actual throughput depends on the host and workload.

Each local strand or group stream has its own [FramePacer](../packages/engine/src/govee_h6870_engine/engine/pacing.py). The first frame starts a monotonic animation clock. Changing FPS wakes the worker and schedules the next frame relative to the most recent frame start. Elapsed animation time continues across the change. Small wakeup delays preserve the scheduled cadence. If rendering or I/O runs past the next deadline, the worker starts the next frame as soon as the output permits and schedules a fresh interval from there. Stopping a stream interrupts its wait.

Group frames use contiguous ranges in member order. A 37-pixel virtual strand followed by an H6870 produces one 287-pixel canvas. The virtual strand gets pixels 0–36 and the H6870 gets 37–286. Skipped members keep their positions. Interleaved layouts take one pixel per strand per round until each strand runs out, then scatter the rendered colors back to their original ranges.

WLED segments and the DDP and Art-Net receivers use the same range calculation in registry order, independent of group membership. WLED advertises the total logical size and only the effects supported across the inventory. A segment can still accept white temperature if its strand supports it. The receivers keep partial RGB updates attached to the same device across reordering. Removing a device discards its pending data.

Before rendering again, a group waits until every member it currently drives can accept the next frame at its configured limit. This keeps the strands together when one member is slower. Rendering and dispatch time can therefore reduce throughput near the member limit. For example, a 50 FPS cap requires 20 ms between writes. With 8 ms of rendering after that wait, a group can deliver about 36 FPS. If a higher-priority source takes over all members, the group retries after 150 ms. Externally timed inputs such as DDP and Sendspin keep their own cadence and pass through the strand's rate and ownership checks.

The [stream runner](../packages/engine/src/govee_h6870_engine/engine/streaming.py) retries failed I/O after 50 and 100 ms. Three consecutive failures or a renderer error end the animation and trigger a best-effort return to manual settings. A group keeps animating healthy members and retries failed members after 150 ms. The retry interval starts when dispatch finishes. A failed write does not refresh the strand's lease. Invalid output ends the animation immediately. An intentional takeover by another source does not count as a delivery failure.

A group reports the last manual mode after terminal failure when that mode was on and members remain lit. Starting an animation can power on the members of a previously idle group. If they stay on after the failure, the group reports their solid fallback instead of its previous idle state. A later manual shutdown always takes precedence over historical errors.

Device and group snapshots report `stream_error_count` and `last_stream_error` for the latest local animation. Groups also report `failed_stream_members` and publish changes when members fail or recover. Starting a new animation resets its diagnostics. These describe software delivery attempts. Device status polling provides separate evidence of what reached a controller.

Each strand's [FrameArbiter](../packages/engine/src/govee_h6870_engine/engine/arbiter.py) gives live inputs priority and time-limited leases. A `FrameSource` describes the input kind, session ID, optional group and explicit override. The strand checks the input kind against its Live Sync policy and releases leases by session ID. Changing policy also revokes ineligible leases hidden behind a higher-priority session.

| Live Sync Priority | Eligible automatic sources, highest first |
| --- | --- |
| `sendspin` (default) | Sendspin (20), DDP/Art-Net (12), WLED AudioSync (10) |
| `wled_ddp` | DDP/Art-Net (15), WLED AudioSync (10) |
| `off` | None |

Sendspin and WLED AudioSync renew 2.5-second leases and DDP/Art-Net renews a 3-second lease. DDP/Art-Net always targets strands directly. A group can render music only where both the group and the strand allow that input. Group `off` disables unified music for that group alone. Strand `off` blocks all automatic inputs, including music from every group.

Each [audio input](#supply-live-audio) routes one sample at a time. Groups with speech go first, then other groups in registry order. Each group renders the full canvas so skipped members keep their positions. Only members that accept a slice are claimed. Remaining strands can render individually. A grouped input gets one extra priority point to take over from the same direct input. An existing equal-priority lease wins a tie.

Explicit commands can bypass Live Sync. A manual group effect runs at priority 5. Designer acquires a 2-second lease at priority 30 when **Send Live to Tree** is on. Group speech (31) takes precedence over Designer, and speech addressed to a specific strand (32) uses its own renderer even during group speech. Camera calibration (40) retains control through both.

The first live source saves the manual setting (power, RGB or white, scene, or stream). Higher-priority inputs can take over without replacing that saved setting. When the active input ends or expires, the next eligible lease holder can resume on its next frame. The engine restores the manual setting when the last live lease ends. Manual power-off suppresses automatic input and previews. Explicit speech and calibration can temporarily wake the strand.

Designer ownership belongs to the preview session on its selected strand. Camera calibration has priority 40 and holds a renewable five-second lease. The browser releases it when capture finishes. An engine timer checks for abandoned leases even when DDP is disabled.

### Camera calibration

A live scan on `/ws/mapper` binds beacon indices to the ordered strands present at Start. Finish cancels the preview, waits for pending controller writes, releases those original strands and runs the final solve. A cancelled preview can finish computing in a worker thread, but it can no longer publish a result. The engine checks membership and order again under the group lock before committing. If either changed during the scan, start a new scan.

The [camera map decoder](../packages/engine/src/govee_h6870_engine/engine/camera_map.py) checks LED counts, positions, finite coordinates and observation counts before activation or file replacement. New maps include `calibration_layouts` in scan order. Each entry records the logical length and the raw address groups. A joint map stores one variable-length block per member. Reordering the group moves each block and its observation counts together in memory, including after a restart. The file keeps the original order.

Changing membership clears pending fixed-angle captures. The decoder accepts older joint maps without layout data only for matching H6870 layouts. If a saved joint map has different wiring, different lengths or missing member IDs, the engine keeps the file and falls back to stacked geometry when joint mapping was selected. Restore the original strands and select **Joint Camera Map** to reuse their scan, or calibrate the new group.

Both solvers check for outliers against nearby LEDs on the same strand. On sparse curves the median window can span a full turn. For custom layouts, if the filter would replace half or more of a strand, the solver keeps that strand’s original points. H6870-only solves keep their previous filtering behavior.

A fixed-angle solve works from a snapshot of the captures. Replacing a capture, resetting the scan or changing the saved map during the solve invalidates its result. Start a new solve with the current captures.

## Headless Python API

The [offline example](../README.md#embed-the-engine-in-python) uses `RuntimeConfig` and `EngineRuntime` from `govee_h6870_engine`. The bundled application exports the same API from `govee_h6870.engine`. Use `async with EngineRuntime(config) as engine` or pair `await engine.start()` with `await engine.stop()` in a `finally` block. Use one event loop and a new runtime for each lifetime.

`engine.devices` and `engine.groups` return read-only snapshots keyed by ID. Each `RuntimeTarget` supports `await target.command({...})` with the [same command fields as HTTP](#api) and `await target.snapshot()` for cached state. Both return independent dictionaries. Use `await device.virtual_frame()` on an individual virtual device for a tuple of RGB pixels in display order.

Use `snap = await engine.snapshot()` to read both inventories as an `EngineSnapshot` dictionary. The lists at `snap["devices"]` and `snap["groups"]` contain independent state dictionaries in inventory order. Membership stays fixed while the engine copies each target in turn. Lights can continue changing during the read. The server uses this same snapshot for `/api/info` and `/ws` and adds its own bridge and application metadata.

For example, with two registered devices named `desk` and `shelf`, run this inside the context to animate them as a single canvas.

```python
room = await engine.create_group(
    name="Room", member_ids=["desk", "shelf"], arrangement="interleaved",
)
await room.command({"effect": "3D: Double Helix", "brightness": 75})
await asyncio.sleep(5)
await room.command({"on": False})
```

Save `room.id` and look it up in `engine.groups` on subsequent runs with the same data directory. Each call to `create_group` creates a new group. Unknown members raise `KeyError` on creation and `ValueError` when editing a group. An expired group handle raises `KeyError`. Invalid arrangements and malformed commands raise `ValueError`. A driver write can raise `OSError`. For incomplete manual group commands, catch `GroupCommandError` first and inspect its `members` dictionary for succeeded, failed and skipped IDs.

Use `await device.update_config({"name": "Shelf", "reverse": True})` to edit a strand. The other editable fields are `turns` (1–40) and `top_down`. Group handles accept `name`, `member_ids`, `arrangement` and `offsets` (three coordinates per ID, each from −20 to 20). Pass `group_id` at creation to suggest a stable ID. Use up to 80 printable ASCII characters with at least one letter or digit. The engine normalizes the ID and adds a suffix on collision with another group. Device and group IDs have separate namespaces. Use the returned handle's ID.

`await engine.reorder_devices(["shelf", "desk"])` moves those devices first, ignoring repeated and unknown IDs. `await target.remove()` deletes a device or group and returns the remaining entries of that kind. The engine writes configuration edits before applying them to live devices or groups. A failed file write raises `OSError`. Removing a device also removes it from groups and drops any groups left empty. Entries supplied in startup configuration are seeded again on restart.

Stopping rejects new calls and waits for accepted work. Cancelling a command waits for its worker to finish, so the command can still take effect. Removed targets raise `KeyError` even if a new device reuses the same ID. Using a target after shutdown raises `RuntimeError`. Calling the underlying `engine.manager` directly bypasses these lifetime checks.

### Build a control panel

`await engine.control_snapshot()` returns a `ControlSnapshot` with the ordered devices, stream effect names and favorite scene labels. Each `DeviceControl` captures the strand's current controls and capabilities. It also includes a `target` handle for that registration. Reordering preserves the handle. Removing the device invalidates it, even if a replacement takes the same ID.

```python
controls = await engine.control_snapshot()
for device in controls.devices:
    print(device.name, device.capabilities.pixel_count, device.brightness)
    if device.on and device.brightness > 50:
        await device.target.command({"brightness": 50})
```

The engine reads one strand at a time in a worker without polling hardware. Membership stays fixed during the read, but different strands can reflect different instants. Handles for the same registration compare equal across reads and reorders. Removing a device and adding another with the same ID produces a different handle.

Virtual WLED builds each dynamic JSON response from one snapshot so segment bounds, light capabilities and effect indices use the same order. Overlapping GET requests share a pending read. The next poll after completion starts a fresh one.

### Supply live audio

An embedded application can send normalized audio features directly to the engine. Choose the `"sendspin"` channel (default) for music and speech, or `"wled_audiosync"` for lower-priority music. Both follow the existing Live Sync policies. Each channel has one producer per runtime. Opening a second producer for that channel raises `RuntimeError`.

```python
from govee_h6870.engine import AudioState  # Standalone applications use govee_h6870_engine.

await engine.devices["desk"].command({"rgb": [20, 40, 60]})
async with engine.audio_input() as music:
    for level in (0.2, 0.6, 0.9, 0.4):
        await music.push(AudioState(playing=True, loudness=level, bass=level))
        await asyncio.sleep(0.05)
```

Supply levels in the range 0–1, 16 spectrum bins and optional RGB album colors. Each push copies mutable data and waits for routing on a worker thread. The producer supplies the cadence. The engine applies per-strand rate limits and arbitration, so completion does not guarantee a physical write. A driver I/O error on one output can skip that frame while other outputs continue.

Use `await music.release()` when playback ends. This releases the channel's device and group leases and clears Sendspin speech when that stream ends. You can push again within the same context. An idle release does nothing. Use all audio methods on the engine's event loop.

Once context exit or engine shutdown begins, queued calls are rejected. Cleanup waits for in-flight writes, including slow group members, before releasing active streams. A device or group restore failure can raise `OSError` from `release()`, context exit or `engine.stop()`. The engine still attempts the remaining restores. Drivers should bound their own I/O waits.

### Supply RGB frames

Use a pixel input to supply your own animation. It shares DDP and Art-Net's priority, manual power rules and three-second lease. The channel has one producer per runtime. Each target is one registered device, regardless of group membership.

```python
async with engine.pixel_input() as pixels:
    desk = next(t for t in pixels.targets() if t.id == "desk")
    for level in range(0, 150, 5):
        await pixels.push(desk, [(level, 20, 10)] * desk.pixel_count)
        await asyncio.sleep(0.05)
```

`pixels.targets()` returns a tuple of `PixelTarget` handles in current inventory order. A handle follows its registration across reordering. A removed device raises `KeyError` on the next push, even when a new device has the same ID. Read the targets again after an inventory change. Handles belong to the input that produced them.

Each frame has one RGB triple per logical pixel, with integer channels from 0 through 255. The input copies and validates the frame before delivery. The driver applies reversal and physical mapping. A push can be skipped by priority or rate limits. Driver I/O errors propagate to the caller. A synchronous receiver thread can call `pixels.push_from_thread(target, frame)` directly. Use `await pixels.push(target, frame)` on the engine loop.

Call `await pixels.release()` to restore the preceding state while keeping the channel reserved. Receiver threads can call `pixels.release_from_thread()` after their final frame. Context exit and engine shutdown immediately reject new and queued pushes, wait for in-flight writes, then release the channel. If a restore raises `OSError`, cleanup attempts the remaining devices before surfacing the error.

The DDP and Art-Net receiver shares one input and keeps packet assembly, universe handling and partial updates in the bridge. Set both receiver ports to zero to supply your own frames while hosting the other bridges. Standalone hosts should call `receiver.stop()` from a worker thread (or `await asyncio.to_thread(receiver.stop)` on the engine loop). It joins the receiver and releases its leases without waiting for expiry.

### Arm the speech visualizer

Both device and group handles can temporarily select the Singing Tree visualizer for incoming Sendspin audio. An application supplies its own speech playback. Arming alone sends no audio and needs no Home Assistant connection.

```python
announcement = await room.arm_speech("santa", ttl_s=25)
try:
    await play_announcement()
finally:
    await room.disarm_speech(token=announcement["token"])
```

A `SpeechActivation` pairs a detached `state` snapshot with an opaque `token`. Passing that token prevents late cleanup from ending a newer announcement. Omit it to clear the current override unconditionally. Disarming returns the resulting target snapshot. Tokens stay out of snapshots and events.

The lifetime defaults to 25 seconds and is clamped to 5–120 seconds. Unknown moods use `cheerful`. Maintenance publishes expiry even if no audio arrives. Incoming speech takes precedence over a custom music preset and still respects camera calibration ownership.

### Inspect a layout and export it to xLights

Both device and group handles expose the current geometry without starting a calibration session or sending commands. The map includes the geometry source, LED coordinates rounded to four decimal places, and available camera metadata. For groups, the LEDs appear in member order, with a zero-based `strand_index` on each LED even for interleaved layouts. Changes to the returned dictionary stay local to the caller.

```python
layout = await room.map_info()
print(layout["source"], layout["led_count"])
xml = await room.export_xmodel()
```

Save `xml` as a UTF-8 `.xmodel` file to import the layout into xLights. The exporter snapshots the original coordinates and name before building the XML, replacing characters that XML 1.0 disallows with the Unicode replacement character. Each call reads the target independently, so an edit between calls can change the exported layout.

### Calibrate from fixed camera angles

For each angle, use a unique session ID when addressing the raw controller pixels. Use the same ID through release. On groups the indices continue across strands in member order. Group snapshots and live scan descriptions expose the raw counts as `calibration_counts`. A 12-pixel one-to-one strip followed by an H6870 gives `[12, 243]`. The H6870 starts at raw address 12, which lights logical LEDs 12 and 13. The combined map has 262 LEDs and the legacy `razer_count` field reports 255 scan addresses. For groups with custom layouts, capture each strand to give the solver local points for interpolation. Live reconstruction needs multi-view points on each such strand. The camera application supplies normalized image coordinates for visible pixels.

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

### Calibrate from live video

Use `async with target.live_calibration()` for a strand or group. The engine drives the beacons. Live reconstruction requires at least six raw addresses and ten logical LEDs, with sufficient overlap across views. For strips with 10–19 logical LEDs, the solver accepts partially overlapping views with as few as six inliers, depending on length. Smaller devices can use fixed-angle captures. The camera application decodes the images using the sequence in `scan.info["codebook"]` and supplies keyframes. For example, a camera that synchronizes on the green pulse can run this loop.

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

Each detection has a raw `index`, normalized `u` and `v`, and optional confidence `conf`. The session ignores views with fewer than six distinct usable points. Coverage counts include all accepted views. The solver retains up to 36 views. Use `scan.set_speed(milliseconds)` to adjust timing.

One consumer can read `slot`, `preview_3d`, `preview_status` and `error` events. Only the latest pending slot and preview are kept. Leaving the context, calling `await scan.cancel()` or stopping the engine ends the scan and releases its strands. Only `await scan.finish()` saves a map. A reset, a new capture, a newer map or changed membership invalidates the scan. Cancelling before a save starts discards the result. Once the engine accepts a save, it waits for the write to complete.

If the camera adds views while a preview is computing, the next preview uses the newest available views. A clean engine shutdown ends iteration without an error event. If the controller is unreachable while restoring the previous lighting state, the engine logs a warning and still solves the captured views on Finish.

### List onboard scenes

Use `await engine.scene_catalog()` to get a `SceneCatalogSnapshot` containing `scenes` in catalog order and `favorite_scenes` as a list of labels. Each scene includes its display label, name, category, numeric code, type and whether it can be customized. The runtime returns independent copies and keeps the encoded controller payloads private.

The catalog describes the bundled H6870 scenes. Before offering a scene, check both `(await target.snapshot())["capabilities"]["onboard_scenes"]` and the available entries in `(await engine.scene_catalog())["scenes"]`. A custom driver can support scene playback even when the host has disabled the only catalog provider. In that case the catalog is empty and the engine rejects scene requests. A group needs support on every member, and an empty group has no capabilities. If a saved group scene is unavailable at restart, the group starts off without replaying the scene.

### Manage custom presets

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

### Preview a preset in Python

Use `engine.designer()` to try an unsaved preset. The session starts with a template, synthetic audio and live output disabled. This example uses the `desk` strand from the [offline example](../README.md#embed-the-engine-in-python).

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

Each session has its own renderer and audio controls. A reader pulls up to 25 frames per second. The engine renders on demand, so a slow reader never builds up a backlog. Each `DesignerFrame` contains RGB tuples in physical member order and a detached audio sample. A device or group handle supplies the layout and palette. With no target the preview uses a 250-point cone by default. Set `engine.designer(preview_pixels=60)` to choose a different positive point count for that session. Selecting a target always uses its own geometry.

The Python API allocates a point for each requested preview pixel when opening the session. Hosts that accept untrusted sizes should set an upper limit before calling `designer()`. The Designer WebSocket does not accept `preview_pixels`.

`configure()` accepts partial updates. Set `speed` from 0 to 100, `bpm` from 60 to 180, and manual levels from 0 to 1. Changing one manual level preserves the others. The [audio modes](PRESETS.md#designer-api) support synthetic beats, manual levels and live audio. Use `tap_beat()` or `tap_downbeat()` with synthetic audio. For live input pass `live_audio` to `engine.designer()` as a synchronous callback returning a `(source_name, AudioState)` tuple on the engine loop. Live mode defaults to idle audio.

To drive a powered strand or group, set `live_output` to `True` and keep reading frames. A device I/O error skips that write and the next frame can still reach the strand. If the target is off or unavailable, the session disables output and reports `"off"` or `"unavailable"` in `frame.output_disabled` once. Select a current handle and re-enable output to resume. Switching targets, disabling output, setting `paused` to `True`, leaving the context or stopping the engine releases the session's leases. Pausing suspends frame reads until resumed.

### Subscribe to state updates

Use one `async with engine.events()` block per consumer on the runtime's event loop. The engine queues changes during both initial and recovery snapshots. When several changes overlap a read, an older queued update can briefly replace a newer snapshot value until the remaining updates arrive. Each subscription yields its own copies of the data. Exiting the context or stopping the runtime wakes a waiting reader and ends iteration.

With the virtual `desk` strand from the [offline example](../README.md#embed-the-engine-in-python), run this inside the runtime context.

```python
async with engine.events() as events:
    initial = await anext(events)
    print(initial["devices"][0]["id"])  # desk
    await engine.devices["desk"].command({"brightness": 47})
    change = await anext(events)
    print(change["device"]["brightness"])  # 47
```

For a long-running consumer, use `async for event in events`. Replace both lists on every `snapshot`. Apply `device_update` and `group_update` by ID, and replace the corresponding list on `devices_update` or `groups_update`. Apply `presets_update` as a replacement catalog. On initial and recovery snapshots, consumers displaying presets should also read `await engine.preset_catalog()`. The HTTP host adds this information to WebSocket snapshots and publishes bridge events such as `sendspin_status`.

Each reader can have up to 64 queued changes. If a reader falls behind, the engine discards its backlog and supplies a fresh inventory snapshot on its next read. Other readers continue independently. Intermediate changes and host notifications can be lost. Use command results to verify delivery.

An embedded bridge can publish a public status change from an event callback or a worker thread. For example, `engine.publish_bridge_status("music", {"connected": True})` delivers `{"type": "music_status", "music": {"connected": True}}` to current subscribers. Use an ASCII identifier other than `type` and a plain dictionary with string keys and finite JSON values. The runtime copies up to 32 levels of containers, including the outer dictionary, and converts tuples such as RGB triples to lists. Invalid data raises `ValueError` even outside the running lifetime. Delivery begins after startup and ends when shutdown starts. Keep credentials and pairing tokens out of the payload.

The bridge owns the current status. Hosts that include it in a UI should read it directly when preparing initial and recovery snapshots. Publish on changes such as connecting or disconnecting. Audio samples and pixels use the dedicated input APIs.

`BridgeServices.status()` returns the current public `sendspin` and `wled` objects. The HTTP host uses these for `/api/info` and every WebSocket snapshot. Between snapshots the bridges publish `sendspin_status` and `wled_status` changes, including stream timeouts and changes to WLED listeners. Pairing tokens are available only through the dedicated `GET /api/sendspin` response.

`POST /api/sendspin` accepts a JSON object with optional integer `latency_ms` and boolean `reconnect` fields. The bridge clamps latency to −500 through 2000 ms. Invalid input returns HTTP 400 before applying either change. A stopped runtime returns HTTP 503.

## Runtime and storage

Use `RuntimeConfig` for embedding. It contains the data directory, device entries, optional built-in driver selection, discovery flag and default and maximum frame rates. The runtime snapshots nested driver settings when constructed. The server still reads the flat `EngineConfig` from the CLI, environment and add-on options. Existing calls to `EngineRuntime(config)` with that type select the same fields as `config.runtime_config()`. The full options snapshot is available at `app[KEY_OPTIONS]`. The manager receives only runtime settings.

[`EngineRuntime`](../packages/engine/src/govee_h6870_engine/engine/runtime.py) owns one device manager for a single async lifetime. Startup attaches the event loop, initializes devices and groups in a worker, then starts [maintenance](../packages/engine/src/govee_h6870_engine/engine/maintenance.py). Independent tasks check leases every 250 ms, poll status every 15 seconds and read back each strand 200 ms after its latest command. Shutdown drains pending I/O, closes groups before their devices and detaches the loop. A cancelled startup waits for the initialization worker and closes any partially registered inventory.

The HTTP server hosts the same runtime. It uses the runtime for preset changes and reads the scene and preset catalogs for each `/api/info` response and WebSocket snapshot, including recovery after a slow reader falls behind. The `/api/scenes` endpoint returns the runtime's scene summaries. The server supplies the Designer templates and schema. Each `/ws/designer` connection opens a [runtime preview session](#preview-a-preset-in-python), supplies the bridge audio callback and translates frames and meters into [WebSocket messages](PRESETS.md#designer-api).

REST inventory edits, light commands, virtual frame reads, map reads, fixed-angle calibration and xLights exports use runtime handles. WebSocket light commands use the same handles. HTTP registration of a LAN strand uses `engine.add_lan_address(ip, suggested_id=...)`. An existing address returns the same strand and an ID collision gets a unique suffix. Use `engine.add_device(entry)` when an explicit ID must be available. Group creation rejects unknown members and malformed settings with HTTP 400. A command that loses its target during a request returns HTTP 404 or a WebSocket error, even if another target has taken the ID. Once shutdown starts, new REST inventory requests, light commands, frame reads, map reads, fixed-angle calibration and xLights downloads receive a JSON HTTP 503 response. If a write succeeds but the target disappears or shutdown starts before the response inventory is read, the error explains that the write completed. Refresh the inventory before retrying. A WebSocket command that reaches a stopped runtime gets an error before the connection closes. An embedding application can supply a `RuntimeConfig` and enter the runtime directly without starting the server or any bridge. Discovery and configured LAN devices still use the network. For offline use, disable discovery and select a separate data directory with only virtual devices.

[`BridgeServices`](../packages/bridges/src/govee_h6870_bridges/services.py) creates the configured DDP/Art-Net receiver, Sendspin client and WLED bridge. The server starts them after the inventory is initialized. Each bridge registers cleanup before starting so partial startup and shutdown errors still unwind the other bridges in reverse order. Shutdown waits for in-flight rendering and the UDP receiver thread before closing devices, even when cancelled. Python hosts can use the DDP and Art-Net receiver without installing the HTTP dependencies. The Designer uses Sendspin when streaming, then WLED AudioSync, then idle audio.

To host the bridges yourself, import `BridgeConfig` and `BridgeServices` from `govee_h6870_bridges` or the matching bundled module. Pass `BridgeConfig(ddp_port=4048)` to enable only DDP. A bare `BridgeConfig()` starts no listeners. Sendspin stores its identity in the runtime directory unless you supply `sendspin_data_dir`. To add WLED routes to your own aiohttp host, enable `wled_enabled`, set `wled_fallback_port` to the host port and call `services.attach_routes(app)` before starting the host. The host retains its root route. A positive `wled_port` selects a dedicated HTTP listener unless it matches the fallback port. mDNS requires a bound listener or a positive fallback port.

The server uses `BridgeConfig.from_engine_config(cfg)` to preserve its existing defaults, including the API port for WLED fallback. `BridgeServices` also accepts the original flat `EngineConfig` directly. Use `async with BridgeServices(engine, config).running()` inside the runtime context. Construction leaves all inputs unallocated. The service checks `engine.require_running()` on the owning event loop before opening listeners. Calls before startup or after shutdown raise `EngineNotRunningError`. A different loop raises `RuntimeError`.

| Enabled listener | Reserved input |
|---|---|
| DDP or Art-Net with a positive port | One shared pixel input |
| Sendspin with a URL | Sendspin audio |
| WLED with a positive AudioSync port | WLED AudioSync |

The bridges keep their reservations between streams and release them after their workers stop. Disable an input to supply your own frames or samples on that channel. A directly started `WledBridge(engine)` also reserves AudioSync until `await bridge.stop()`. Calling `start()` twice raises `RuntimeError`. After `stop()` completes, you can start the bridge again on the running engine. Failed or cancelled startup closes any listeners it opened. WLED stores its identity under `engine.data_dir`.

The standalone `DeviceManager` constructors and synchronous WLED helpers remain available to hosts that manage their own producer lifetimes. The live runtime paths use the public engine interface for inputs, status events, control snapshots and commands.

If the host stops the runtime early, active audio loops exit on their next input operation. Leave the bridge context to close the listeners. During normal playback, a failed restore at stream end or idle timeout logs a warning and the bridge can receive the next stream. A restore error during explicit shutdown still propagates after cleanup.

The server uses aiohttp. Local animation loops and the DDP/Art-Net receiver run on worker threads. Sendspin and WLED AudioSync schedule audio snapshots on the event loop and hand rendering and delivery to the engine on worker threads. The Home Assistant add-on launches the server, and the HACS integration is a client of its REST and WebSocket APIs.

The package has no mandatory dependencies. Install `[server]` for HTTP, WebSocket, and Virtual WLED discovery, `[sendspin]` for Music Assistant's Sendspin protocol, or `[ble]` for direct Bluetooth control. The browser assets are served from `apps/server/src/server/static/`.

| File under the data directory | Contents |
| --- | --- |
| `devices.json` | Stable strand IDs, names and geometry, physical addresses, SKUs and discovered hardware IDs, virtual `driver` and `pixel_count`, custom `driver` and JSON `options` |
| `settings_<id>.json` | Strand's live sync priority |
| `map_<id>.json` | Saved camera reconstruction for a strand |
| `groups.json` | Group membership, arrangement, offsets and settings |
| `map_group_<id>.json` | Joint camera reconstruction with ordered strand IDs |
| `custom_effects.json` | User presets |
| `speech_prefs.json` | Last speaker, voice, mood and pre-announcement choice |
| `sendspin_pairing.json` | Pairing identity and credentials |
| `wled_identity.json` | Virtual WLED controller MAC shared by JSON and mDNS |

The write helpers flush a temporary file and replace the destination. Discovery associates a hardware ID with the existing strand at its current address. Once recorded, that ID lets the engine follow a DHCP address change while retaining the entity ID and camera map. Inventories from older releases that contain only addresses and names use the same address-derived IDs as before.

Groups save the last manual setting (off, color, white or onboard scene) and preferences such as speed and brightness. Local animations, speech, music and other live sessions only run in memory. Startup reads the saved settings without replaying commands. An explicit group power-on restores its saved solid color or white temperature across the members. Older files that recorded temporary activity start idle. A brightness change leaves a running animation's clock intact. Removing a strand rebuilds a running group for the remaining members and drops the group when its last member is removed.

Configuration is applied in order from built-in defaults to options file, environment variables, and command-line flags. Select the JSON options file with `--config` or `H6870_OPTIONS_FILE`. The default path is `/data/options.json`. Supply `--ip`, `H6870_IP`, or `GOVEE_H6870_IP` to seed device addresses.

### Select built-in drivers

By default the runtime enables all installed built-ins allowed by its host.
Select a subset with `builtin_drivers` in the JSON options, add-on settings,
`EngineConfig` or `RuntimeConfig`. The CLI and environment accept comma-separated
names or `none`. For example, these three settings are equivalent.

| Source | Virtual devices only |
| --- | --- |
| JSON | `{"builtin_drivers":["virtual"]}` |
| Environment | `H6870_BUILTIN_DRIVERS=virtual` |
| CLI | `--builtin-drivers virtual` |

An empty list disables all built-ins. A host can still register application
drivers. Configuration cannot load Python code or enable a driver excluded
by the host registry. Unknown or unavailable names fail validation. If configured
or saved devices require a disabled driver, startup stops before opening hardware
or changing the inventory. Re-enable the driver or use a separate data directory.

With only virtual devices enabled, the server skips Govee LAN discovery and
has no onboard scenes. Rendered effects and presets remain available.
`--no-discover` only skips automatic discovery. It leaves manual discovery
and driver availability unchanged. Network bridge settings are independent.

## API

The HTTP server listens on TCP `8099` by default. Keep it reachable only from clients you trust. The direct listener accepts commands without authentication.

| Method and path | Purpose |
| --- | --- |
| `GET /`, `GET /static/{filename}` | Web interface and assets |
| `GET /api/info`, `GET /api/scenes` | Engine metadata, bridge status, and scene catalog |
| `GET /api/drivers` | Describe enabled drivers, required registration fields and discovery support |
| `GET /api/devices`, `POST /api/devices` | List strands or register a device using an enabled driver |
| `GET /api/devices/{id}/frame` | Inspect the latest displayed RGB pixels of a virtual device |
| `POST /api/discover` | Run one or all discovery providers and return the full device inventory |
| `POST /api/devices/{id}/command` | Set power, brightness, RGB, white temperature, scene, effect, palette, speed, or sync settings |
| `POST /api/groups/{id}/command` | Apply the same command to a unified canvas |
| `GET /api/devices/{id}/map`, `GET /api/devices/{id}/xmodel` | Read the geometry or download an xLights model |
| `GET /api/groups/{id}/map`, `GET /api/groups/{id}/xmodel` | Read the [group layout](#inspect-a-layout-and-export-it-to-xlights) or download a unified xLights model |
| `POST /api/{devices,groups}/{id}/mapper/{pattern,capture,reset,solve}` | Run [fixed-angle calibration](#calibrate-from-fixed-camera-angles) on a strand or group |
| `POST /api/{devices,groups}/{id}/speech/arm` | Arm a speech visualizer or release it by token |
| `GET /api/speech/options`, `POST /api/speech/say` | Look up Home Assistant voices and speakers or play an announcement |
| `GET /api/sendspin`, `POST /api/sendspin` | Read bridge status, change latency, or reconnect |
| `GET /api/presets`, `POST /api/presets`, `DELETE /api/presets/{id}` | List, save, or delete user presets |
| `WS /ws` | Initial snapshot, update events, and device commands |
| `WS /ws/designer` | Designer controls, RGB preview, and meters |
| `WS /ws/mapper` | [Live camera calibration](#calibrate-from-live-video), preview, and map capture |

The browser sends `start` with a `device_id` or `group_id` on `/ws/mapper`. The server replies with `started` and the codebook before forwarding timing and preview events. Send `keyframe` for each decoded view, `set_speed` to change the slot interval and `finish` to solve and save. A new `start` or `cancel` releases the previous scan before acknowledging the request. The [runtime session](../packages/engine/src/govee_h6870_engine/engine/live_calibration.py) owns the beacon timing, lease and map checks for both the WebSocket and embedded Python clients.

Strands and groups [validate a command](../packages/engine/src/govee_h6870_engine/engine/commands.py) before changing settings, stopping streams or writing to controllers. Send a JSON object with at most one of `effect`, `scene`, `rgb` and `kelvin`. The engine rejects unknown fields, unknown effects, conflicting actions and malformed colors with HTTP 400 or a WebSocket `error`. Brightness, speed and other slider values retain their range limits. RGB channels must be integers from 0 to 255. A custom palette accepts up to 15 RGB triples or six-digit hex strings. An explicit `scene` selects an onboard scene. Use `effect` for a stream, custom preset or onboard scene. Non-numeric yaw values are rejected, except that booleans and non-finite values retain the legacy reset to zero.

Use `{"stop_effect": true}` to restore the last solid color or white temperature. The aliases `{"effect": "Off"}` and `{"scene": null}` do the same. A stop command can include a new RGB or Kelvin value to use instead. A group remembers its last solid mode across restarts.

### Device registration and discovery

The `drivers` array in `GET /api/drivers`, `GET /api/info` and WebSocket snapshots
describes the registry captured by this runtime. An empty array means no drivers
are enabled. Each entry has a stable `name`, display `label`, a `discoverable` flag,
top-level registration `fields` and nested `options`. Use `name` as the submitted
`driver`. Fields include a name, label, kind, required flag and optional inclusive
integer bounds (`minimum` and `maximum`). A null `options` permits a JSON object
subject to the host's validator. An empty list means no driver options. Omit
`options` for built-ins. The catalog contains no device settings or credentials.
Device capabilities come from the registered output and can vary by device.

For a host that registered a `panel` driver, post
`{"driver":"panel","device_id":"wall","options":{"pins":[4]}}` to `/api/devices`.
The engine validates and persists the entry just as it does at startup. Use a
stable ID for application drivers. Only virtual devices get an autogenerated
ID when omitted. An IP address with no driver retains the H6870 address-matching
behavior. The response includes `device` and `devices`. Driver options stay out
of snapshots. Use public error messages in validators and keep secrets in the host.

Post `{"driver":"panel"}` to `/api/discover` to scan just that provider, or send
an empty body or `{}` to scan all enabled providers. An unsupported provider
returns HTTP 400 without scanning. The response includes the complete inventory,
including previously registered devices.

### Speech controls

Post `{"mood": "santa", "ttl_s": 25}` to a device or group speech endpoint. An empty body uses the defaults. The response contains `device` or `group`, the supported `moods` and the opaque `token` from the [runtime](#arm-the-speech-visualizer). Send `{"disarm": true, "token": "..."}` to release just that announcement. Disarming returns a null token. The speech controls work without Home Assistant.

The HTTP host starts the [Home Assistant speech adapter](../govee_h6870/bridges/ha_speech.py) with one shared HTTP session. It reads Supervisor credentials and local preferences off the event loop. The headless engine has no dependency on the adapter. `GET /api/speech/options` returns `available`, `media_players`, `tts_entities`, `moods` and `prefs`. A failed entity lookup includes an `error` and reports `available: false`. A host without credentials returns empty choices and reports speech playback as unavailable.

`POST /api/speech/say` accepts a message of up to 800 characters. Supply `media_player_entity_id` and `tts_entity_id` on first use. The optional `announcement_volume` (0–100) applies only to a Music Assistant announcement. The adapter saves the speaker, voice, mood and `use_pre_announce` setting. Use a boolean for the chime setting. A missing or null value keeps the saved choice. Messages, volume and credentials stay out of the preferences file.

For `/api/speech/say`, use a device ID or `group:<id>` as `target_id`. A bare group ID takes precedence over a device ID for compatibility. An unknown explicit target returns HTTP 404 before playback. An empty selection uses the first group, then the first device, or plays audio alone if the inventory is empty. After Music Assistant finishes, the server allows 1.2 seconds of trailing audio before releasing the matching override. The `tts.speak` fallback leaves it active until expiry.

The speech adapter uses `tts.speak` when the TTS service supplies no audio URL or the URL or Music Assistant request returns HTTP 400 or 404. A timeout, lost connection, redirect, permission failure or server error returns HTTP 502 to the caller. Check whether the speaker already played the announcement before trying again.

### Command delivery

After validation, a controller write can still fail. A strand I/O failure or incomplete group command returns HTTP 502. A group error includes an `error` message and a `members` object. WebSocket clients receive the same member lists with `type` set to `error`, a `message` and the `group_id`.

```json
{
  "error": "Failed on top. Skipped middle",
  "members": {"succeeded": ["bottom"], "failed": ["top"], "skipped": ["middle"]}
}
```

The lists follow group order. A completed member command counts as `succeeded`, an exception or timeout as `failed`, and a missing or closed member as `skipped`. A timeout can leave a write in progress. UDP sends have no delivery acknowledgement. Consult `reported_state` for the latest readback.

Successful members keep their changes. After a partial strand write the engine publishes the completed changes and schedules a readback. The browser restores controls from the latest snapshot on rejection and keeps errors scoped to the selected target. If all members fail or are skipped, the engine does not start a replacement stream or adopt the requested lighting mode. Group preferences such as speed and palette can still change. Stream frame failures after startup use the separate stream diagnostics described above.

### State updates

[ReadbackState](../packages/engine/src/govee_h6870_engine/engine/readback.py) tracks each device’s observations, consecutive misses and outstanding command fields. The engine reads and validates a driver reply outside the device state and write locks, then checks the command generation under the state lock before committing it. Only the initial read seeds the requested lighting state.

Each device snapshot includes `reported_state` (last valid driver reply), `last_seen` (UTC timestamp), and `reachable`. The top-level power, color, and mode fields describe engine state. Background polling waits 15 seconds between passes. Idle polls refresh the timestamp in REST snapshots. WebSocket clients receive a health update when reachability or the reported state changes. Three consecutive scheduled misses mark a previously reachable strand offline. The engine retains its last reply and continues polling.

The [built-in adapter](../packages/engine/src/govee_h6870_engine/engine/builtin_drivers.py) serializes Govee discovery, address changes and status reads across engines sharing the fixed LAN reply port. It releases the port before registering discovered devices. Other drivers have a separate read lock per device. Each engine uses up to four dedicated workers for scheduled status and command probes, leaving the host’s default executor available for commands and lease expiry. Independent drivers can progress concurrently. On shared transports, periodic reads follow inventory order and command probes follow deadline order. Reads can overlap writes and shutdown. Drivers sharing a different transport must coordinate their own access to it.

The engine checks each strand about 200 ms after its latest command. A controller can report the new brightness while still reporting the previous power or color. If the reply is missing, malformed or disagrees with the expected state, the engine checks again after 350 ms and, if needed, once more after 750 ms. The engine compares the fields written in the current burst of commands, using only the fields the driver supports and reports. A brightness edit alone can therefore succeed even if another app changed the color.

The engine publishes valid observations throughout and leaves the offline counter unchanged on missed command checks. A newer command cancels earlier reads waiting for the read lock. Replies already in flight cannot update published state or count toward the new command’s checks. Each strand has its own retry budget, including when a group command updates multiple strands.

When an H6870 is already in solid RGB or white mode, a new solid color edit can trigger **one** extra `colorwc` packet. At least two fresh command checks, including the last, must still show the previous RGB and Kelvin combination, power on and the requested brightness. A timeout or malformed reply cannot supply evidence. A different color, power-off, newer edit, changed address or identity, live takeover, calibration, removal or shutdown cancels recovery. The check expires five seconds after dispatch so a delayed poll cannot apply an old color.

By default the engine compares those checks with the last reported color. If two solid edits overlap, a late reply to the immediately preceding edit can establish the previous color. It must confirm that edit’s exact power, brightness, RGB and Kelvin on the same strand within its five-second window. For example, when a white confirmation arrives just after a request to return to RGB, the engine can compare fresh replies with that confirmed white. The late reply alone can never trigger a write.

The engine tracks that confirmation separately from permission to retry. It can still confirm a color after a partial transition, a preference change that sent no packets, a scene or stream ending, or a successful retry awaiting verification. If the controller reports the earlier color with the newer command’s brightness, the reply is ambiguous and cannot establish the previous color. The engine keeps the last published observation as its comparison in that case.

Only the affected strand receives the extra packet. The engine never repeats the group command, power or brightness as part of color recovery. It checks the result with the same bounded read schedule and publishes what the controller actually reports, even if the second packet also fails. Idle polling and standalone driver reads never send corrections.

During direct DDP or Art-Net playback, a brightness-only edit has a separate, one-packet recovery rule. This includes a redundant `on: true` when power is already confirmed on and only brightness is sent. At least two command checks including the final one must show power on, the exact pre-edit brightness, and unchanged RGB and Kelvin. The same lease must remain active. Renewals keep its ID, but a stream restarting after expiry gets a new ID even before the next maintenance tick. A different level, a newer command, a released lease, a source change or shutdown cancels the correction. The five-second deadline and read-only verification after recovery also apply here. Recovery never rearms streaming or resends pixels. The engine waits for status on a maintenance worker without holding the strand's write lock.

`/ws` consumes the [same state subscription](#subscribe-to-state-updates) as Python clients. The server sends a full `snapshot` on connect and again if the client falls behind. Each snapshot includes the current scene and preset lists and bridge status. Clients should replace their previous view when they receive a snapshot. The server serializes pushes and command replies on each connection. During shutdown it closes all three WebSocket endpoints before waiting for handlers to exit. Incremental events include `device_update`, `presets_update`, `sendspin_status`, and `wled_status`. Clients can send a `command` message with `device_id` and `data`, or a `group_command` with `group_id` and `data`. See [websockets.py](../apps/server/src/server/websockets.py) for payloads.

Standalone hosts can call `attach_websockets()` without installing the server middleware. All three routes return HTTP 503 with a JSON error if the engine has stopped or that host is shutting down. If shutdown overlaps the upgrade, the host closes the connection with code 1001 (Going Away). Each host closes only its own connections, so other hosts can continue using the shared engine.

### Virtual WLED

Python hosts can pass a [BridgeIdentity](../packages/bridges/README.md#controller-identification) to `BridgeConfig` or directly to a bridge to set DDP and Sendspin product metadata, WLED name and product, and the mDNS hostname prefix. The default application keeps the existing identifiers. WLED chooses a local IPv4 address independently of the device drivers. DDP and WLED use the logical pixel counts of the registered devices and keep a 250-pixel placeholder when the inventory is empty.

With Virtual WLED enabled, its `/json` routes are available on the engine port and, when configured, a separate HTTP port. Use `GET /json/info` for device information and `GET /json/state` or `POST /json/state` to read or change state. See [wled.py](../packages/bridges/src/govee_h6870_bridges/wled.py) for the compatibility routes.

Virtual WLED assigns a locally administered unicast MAC on the first enabled startup. Keep `wled_identity.json` with the engine's data when moving installations. When cloning an engine, omit that file so the clone gets a distinct MAC. The controller keeps its address across restarts, reordering, and removal of all strands. Segment numbers still follow the current inventory order. Malformed identity files are replaced with a warning. If the file cannot be read or saved, the bridge logs a warning and keeps a temporary address for that session.

**Upgrading from a strand-derived MAC** — Existing clients may need to rediscover the controller once. To retain a pairing, copy the `mac` field from the old server's `GET /json/info` before upgrading. With the engine stopped, create `wled_identity.json` in the data directory with that value, for example `{"mac":"a80102030405"}`. The bridge accepts 12 hexadecimal digits or six pairs separated by colons or hyphens, in either case. It ignores surrounding whitespace and leaves valid files unchanged.

The bridge uses a hard link when creating the identity file. If two processes start at once, both use the first complete file published. If the filesystem lacks hard links, you can supply the identity file in advance.

Both `POST /json` and `POST /json/state` translate segment numbers and effects against one control snapshot before sending the first command. Each command uses the captured target. DDP and Art-Net frames continue directly through the pixel input.

An entry in the `seg` array defaults to its zero-based position when it omits `id`. Repeated IDs combine into one command per strand. Later settings override earlier ones, and segment settings override global fields. Global fields also apply to untouched strands. Out-of-range segments are ignored. Numeric fields reject booleans. A verbose request (`"v": true`) reads fresh state after dispatch, including the placeholder segment when the inventory is empty.

Invalid commands return HTTP 400. A removed target returns 404, a driver I/O failure returns 502 and an inactive runtime returns 503. Dispatch stops at the first failure. Earlier writes can have completed, so refresh state before retrying.
