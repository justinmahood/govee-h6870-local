# Architecture

[Documentation](README.md) / Architecture

The headless engine owns the devices, geometry and playback clock. The bundled server connects the browser, Home Assistant and network inputs to that runtime. An embedded Python program can host the runtime itself.

[The stack](#the-wavefront-stack) · [Packages](#component-boundaries) · [Server](#server-application) · [Rendering](#rendering-and-outputs) · [Drivers](#managed-devices) · [Live inputs](#device-state-and-frame-sources) · [Storage](#runtime-and-storage) · [Readback](#state-updates)

## The Wavefront stack

![The UI, Home Assistant and WLED JSON clients send device commands or select effects. AudioSync and Sendspin feed visualizers. Wavefront routes rendered pixels by display map and DDP or Art-Net pixels by device order. Both frame paths share per-device priority and frame rate checks.](images/wavefront-stack.svg)

[Full-size diagram](images/wavefront-stack.svg) · [Supported lights](../README.md#supported-lights) · [Add a driver](EXTENDING.md#add-a-driver)

| System | How it connects |
| --- | --- |
| Wavefront UI | The UI uses the same [REST and WebSocket API](API.md) available to custom clients. REST requests [control devices](API.md#light-commands), edit layouts and start playback. [WebSocket events](API.md#websocket-events) report changes. A [spatial effect](SPATIAL.md#placement-in-a-space) runs on one clock across the selected outputs, with each controller receiving frames at its own pace. |
| [Home Assistant](HOME_ASSISTANT.md#entities) | Primary displays have a light, speed and palette. Member controls, alternate layouts and saved space lights are opt-in. The integration sends commands over HTTP and receives state over WebSockets. The optional Home Assistant app hosts the engine itself. |
| [Music Assistant](USER_GUIDE.md#choose-lights-from-music-assistant) | Wavefront publishes displays and spaces as Sendspin destinations. Link one to a speaker or group to drive a visualizer with the music, timing and album colors. |
| [WLED clients](#virtual-wled) | Wavefront emulates a WLED controller. Clients use the JSON API to read state, control lights and select effects. AudioSync sends audio data to the engine’s music visualizer. |
| [xLights, LedFx and other pixel senders](USER_GUIDE.md#connect-an-external-sender) | The DDP and Art-Net receiver splits incoming RGB data into consecutive ranges using registered device order and each device’s pixel count. Changing a display layout leaves those ranges unchanged. You can also [export a layout](MAPPING.md#export-or-reset-a-map) as an `.xmodel` file for xLights. |
| [Python applications](PYTHON.md) | An application can host the engine directly, [supply audio](PYTHON.md#supply-live-audio) or [push RGB frames](PYTHON.md#supply-rgb-frames) to a device. |

The [display catalog](API.md#logical-displays) contains automatic device layouts, whole-device assemblies and fixed layouts. The [live inventory](API.md#websocket-events) includes devices and displays that cover every output of their member devices. For a [selection command](API.md#play-one-display), the engine checks the catalog revision and complete device coverage. [Input priority](#live-input-priority) determines which live source can use each device.

## Component boundaries

<details>
<summary>Trace the server, runtime and drivers in the source code</summary>

```mermaid
flowchart TD
    UI["Web UI and Home Assistant integration"] --> Server["HTTP and WebSocket server"]
    Server --> Speech["Optional Supervisor speech adapter"]
    Server --> Runtime
    Bridges["DDP, Art-Net, Sendspin and WLED"] --> Runtime
    Host["Embedded Python application"] --> Runtime
    subgraph Engine["Headless engine"]
        Runtime["EngineRuntime"] --> Manager["DeviceManager"]
        Registry["DriverRegistry"] -->|Creates drivers| Manager
        Manager --> Coordinator["ControlCoordinator · direct runs and external sessions"]
        Coordinator -->|Permitted outputs| Device["Managed devices and displays"]
        Runtime -->|Display or space| Plan["Compiled geometry and routes"]
        Plan --> Playback["Wavefront program and frame timeline"]
        Playback -->|Paced output writers| Device
        Runtime -->|Finished RGB by registration| Device
    end
    Rendering["Rendering library"] -->|Logical RGB frames| Playback
    Device --> Virtual["Virtual driver"]
    Device --> Custom["Application driver"]
    Device --> Hue["Hue light driver"]
    Hue --> Session["Shared Hue streaming session"]
    Session --> Bridge["Hue Bridge"]
    Hue -->|Static controls| Bridge
    Device --> H6870["H6870 driver"]
    H6870 --> Control["Control library"]
    CLI["Direct CLI scripts"] --> Control
    Control --> Strand["H6870 controller"]
```

</details>

[Protocol notes](PROTOCOL.md) describe the wire format. [Designer and preset reference](PRESETS.md) covers the composer and preview WebSocket.

The [control library](../packages/govee-h6870-control/README.md) owns discovery, LAN and optional BLE commands, scene data and encoding, and the mapping between 250 physical LEDs and 243 Razer pixels. It has no imports from the engine, renderers, bridges or Home Assistant. A client that sends frames directly owns its timing and must coordinate access to the device.

| Build directory | Distribution | Python import | Contents |
| --- | --- | --- | --- |
| [`packages/govee-h6870-control/`](../packages/govee-h6870-control/README.md) | `govee-h6870-control` | `govee_h6870_control` | Standalone H6870 device control |
| [`packages/hue-control/`](../packages/hue-control/README.md) | `hue-area-control` | `hue_area_control` | Hue pairing, static light control and optional Entertainment streaming |
| [`packages/rendering/`](../packages/rendering/README.md) | `wavefront-rendering` | `wavefront_rendering` | Logical frames, effects, music, presets and xLights export |
| [`packages/engine/`](../packages/engine/README.md) | `wavefront-engine` | `wavefront_engine` | Headless runtime, device drivers, displays, presets, calibration and live inputs |
| [`packages/bridges/`](../packages/bridges/README.md) | `wavefront-bridges` | `wavefront_bridges` | DDP, Art-Net, WLED and Sendspin |
| Repository root | `wavefront` | `wavefront` | Both control libraries, rendering, engine, bridges and [Web UI](../apps/server/README.md) |

The browser and the [Home Assistant integration](../custom_components/wavefront/) are clients of the server. The [checkout tools](../apps/cli/README.md) can instead call the control library directly. The server ships with the root application. It is also the process launched by the Home Assistant app.

Each standalone library builds from its own directory and has an independent version. Control and rendering use only the standard library for their core features. The [standalone engine](../packages/engine/README.md) requires rendering. Install `wavefront-engine[h6870]` to include control. The standalone bridges depend on the engine and renderer. A host can run network inputs for virtual and custom devices with only those three packages.

The [application build](../setup.py) and an uninstalled checkout use the same [source map](../wavefront/_workspace.py). The application includes both control libraries and rendering as complete packages under `wavefront.protocol`, `wavefront.hue_control` and `wavefront.rendering`. It combines shared engine and bridge modules with local adapters for the bundled libraries, the legacy server launcher and Home Assistant speech. The resulting application wheel works without the standalone distributions or a checkout.

All six wheels can coexist. Pair `wavefront_bridges` with `wavefront_engine`, or use the bundled `wavefront.bridges` and `wavefront.engine` together. The [bridge package](../packages/bridges/README.md) imports the public engine and rendering APIs directly. Only the application includes the Home Assistant speech adapter. For each runtime, import `EngineRuntime`, `DeviceCapabilities`, `AudioState` and the driver contracts together from either `wavefront_engine` or `wavefront.engine`. Python loads separate classes for the two paths. For example, the standalone engine accepts `wavefront_rendering.audio_features.AudioState` and the bundled engine accepts `wavefront.rendering.audio_features.AudioState`. Exchange RGB tuples or preset JSON between installations. The module `wavefront.scenes.catalog` re-exports the bundled catalog.

## Server application

The root distribution packages [apps/server/src/server](../apps/server/src/server/) as `wavefront.server`. It owns the REST API, WebSocket sessions, browser assets and application lifecycle. Install the `server` extra and run `wavefront-server` or `python -m wavefront.server`. The add-on uses the same module. The bundled engine also accepts `python -m wavefront.engine.server`. Both paths share one application factory and the same aiohttp application keys.

To serve just the browser files, import `attach_ui` from `wavefront.server.ui` and call `attach_ui(app)` on an aiohttp application. This registers `/`, `/home`, `/advanced` and `/static/{filename}` without loading the engine or bridges. The root opens the main UI. Existing links with a `target` query parameter open the advanced console. The host must supply the REST and WebSocket endpoints for interactive controls.

To run the server with a virtual strand on loopback, choose an empty data directory and pass an explicit configuration.

```python
from pathlib import Path

from aiohttp import web
from wavefront.engine import EngineConfig
from wavefront.server import create_app

config = EngineConfig(
    data_dir=Path("./demo-state/embedded"), auto_discover=False, builtin_drivers=["virtual"],
    devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 12}],
    ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
)
web.run_app(create_app(config), host="127.0.0.1", port=8099)
```

`create_app()` returns an aiohttp application. Startup initializes the engine and then opens the configured bridges. Shutdown closes browser connections and drains the bridges before closing the engine. The CLI sets up logging when launched. Python hosts retain their own logging configuration. For applications that only need the engine, [embed the runtime directly](../README.md#embed-the-engine-in-python).

## Rendering and outputs

Spatial playback uses the [display map](SPATIAL.md#boundaries) to look up each device’s pixels in the rendered frame. The [DDP and Art-Net receiver](../packages/bridges/src/wavefront_bridges/ddp.py) builds each device’s frame from its assigned range of incoming pixels. In both cases, the [managed device](../packages/engine/src/wavefront_engine/engine/device_manager.py) checks [source priority](#live-input-priority) and the device’s frame rate limit before writing to the driver. Power, brightness and solid color use separate driver methods.

The [rendering package](../packages/rendering/README.md) defines geometry, effects and frame interfaces for arbitrary point counts. An ordered list of `(x, y, z)` points defines the layout. Effects produce one `(r, g, b)` tuple per point in the same order, with integer channels from 0 to 255. A frame can be a list or another sequence. A renderer built with `STREAM_EFFECTS` keeps its points across frames. Rebuild it when the point count changes. Empty point lists produce empty frames. Cone layouts and outputs require a positive integer pixel count. Music and preset renderers resize their buffers as the supplied points change.

Use `wavefront.rendering.spatial` for spatial effects and xLights export. The older `wavefront.effects.spatial` module keeps its 250-point default, H6870 model name and camera calibration imports. The renderer and control library each carry a small copy of the built-in palettes so either can run alone. A parity test keeps the shipped names and RGB values in sync. The built-in `PALETTES` mappings and their tuples of colors are read-only. To customize a palette, copy it with `list(PALETTES["Aurora"])` and pass the edited colors through the palette callback or the scene encoder.

The `rendering.audio_features` module defines `AudioState` and its 16 spectrum bins. The preset composer consumes these values or generates synthetic inputs. The music renderer can run either a built-in visualizer or a user preset. Both return logical frames and leave audio capture, preset storage, timing and device selection to the caller. The engine provides those services for the Web UI and bridges.

An output implements `FrameOutput` by exposing `pixel_count` and a synchronous `write_frame(frame)` method. It checks the frame length, consumes the colors and copies any data it needs after returning. The caller owns pacing and any connection lifecycle. This example works offline from a checkout or a base installation of `wavefront`. With only the standalone renderer installed, replace `wavefront.rendering` with `wavefront_rendering` in both imports.

```python
from wavefront.rendering.spatial import STREAM_EFFECTS
from wavefront.rendering import FrameOutput, VirtualOutput, generate_cone_spiral

def render_sample(output: FrameOutput) -> None:
    points = generate_cone_spiral(output.pixel_count)
    render = STREAM_EFFECTS["3D: Double Helix"](points, lambda: 50, lambda: [])
    output.write_frame(render(0.5))

preview = VirtualOutput(37)
render_sample(preview)
assert preview.last_frame is not None
print(preview.last_frame[:3])
```

`VirtualOutput` retains only the latest frame in memory. [H6870Output](../packages/engine/src/wavefront_engine/_h6870_output.py) takes an already armed LAN client. It reverses the logical colors when configured, then uses the control library's mapping to pair the correct LEDs at each end. The managed driver reuses this mapping for logical frames. Camera calibration addresses the 243 controller pixels directly and bypasses both reversal and pairing.

## Display definitions and live controls

Each configured display has one immutable [DisplayDefinition](../packages/engine/src/wavefront_engine/engine/display_definition.py) and one [ManagedDisplay](../packages/engine/src/wavefront_engine/engine/display_runtime.py) registration. The geometry can follow whole devices and their joint scan, or bind saved positions to stable output IDs. A layout snapshot keeps sample order separate from device write order. Designer, music, streaming and the catalog use the same geometry.

A complete display can accept whole-device commands. A partial or unresolved output map stays in the catalog for preview and repair. Removing a bound device retires live handles, releases leases and retains the original map. If the same outputs return, fetch a fresh handle. A map with explicit coordinates uses the layout editor for changes. Joint calibration remains available on supported whole-device arrangements.

### Display storage

Each public display ID combines `display:` with a stable local key. [DisplayRecords](../packages/engine/src/wavefront_engine/engine/display_storage.py) translates the version 2 arrays in `displays.json` into a single inventory. It keeps optional preferences for output maps under `settings` by local ID. Device slots are resolved at registration and never persisted. Existing maps default to automatic input off so upgrading cannot start a second music stream. Directed playback remains available.

The engine publishes inventory edits after the database commits. An absent JSON catalog starts empty on first import. A damaged or unsupported catalog stops the import before any driver opens. Repair the indicated source and restart. Once the database exists, changes to the old files have no effect.

Joint camera maps and scan replays live in `display_maps/`. Spaces and Sendspin settings retain the display IDs that were saved with them. The engine never searches older inventories or reassigns references by name.

## Managed devices

[DeviceCapabilities](../packages/engine/src/wavefront_engine/devices.py) describes the controls available to the engine. Strand and display snapshots include a `capabilities` object. The H6870 has 250 logical pixels (`pixel_count`), 243 raw calibration addresses (`calibration_pixel_count`), an inclusive `kelvin_range` of 2000–9000 K, `onboard_scenes` and `status_readback`. A zero calibration count or a null Kelvin range means that feature is unavailable. Power, brightness, RGB and logical frame writes are common to all strands.

A driver can describe the display independently of calibration with `DeviceCapabilities(1, display_layout=DisplayLayout("point", ((0, 0, 0.5),)))`. A `point` has one position, a `strip` follows a path and an `area` places channels throughout a volume. Supply a position per logical pixel in frame order. X and Y range from −1 to 1, and height Z ranges from 0 to 1. Without an explicit layout the engine retains its strand and camera behavior.

For editable positions, pass unique, stable `output_ids` to `DisplayLayout` in physical output order before reversal. Optional `labels` identify the lights in the editor. Keep IDs independent of display names, coordinates and reorderable frame indices. Hue uses an identity derived from each light service UUID. Missing or ambiguous bindings disable editing. Devices with camera calibration continue to use their own map workflow.

The engine saves an entire placement by output ID in `layout_<device_id>.json` under the data directory. At registration it checks the driver, display kind and exact set of outputs, then resolves positions in frame order. A mismatched file remains available for recovery. A new revision invalidates previous edits after a save, reset, reversal or restart. See [how layouts survive changes](SPATIAL.md#how-layouts-survive-changes).

The [Hue adapter](../wavefront/hue.py) can register selected `hue_light` point devices. Stable device and output IDs derive from the light UUID. Static commands go directly to the light. One [session](../wavefront/_hue_session.py) combines concurrent output workers on the same Bridge. The [client](../packages/hue-control/src/hue_control/routing.py) resolves the exact set of participating renderers to channels at acquisition time. Changes to the temporary area or its channel order leave display geometry and identity intact.

The [server](HUE.md) reads the pairing file outside the engine configuration. Only the application and Hue client deal with pairing and Entertainment areas. A driver's candidate list supports explicit enrollment independently of startup discovery.

Drivers can declare the raw scan order with `DeviceCapabilities(60, calibration_layout=CalibrationLayout.one_to_one(60))`. A driver that lights LEDs 0 and 1 together and LED 2 separately uses `CalibrationLayout(3, ((0, 1), (2,)))`. The groups must cover every logical LED exactly once, before any user reversal. Omit the calibration count to derive it from this immutable mapping. An explicit count must match. To disable calibration, set the count to zero and clear the layout. Snapshots omit the mapping. A single member retains its layout in `DeviceCapabilities.combined()`. For multiple members the aggregate omits the layout and the engine consults each member separately. Drivers with a nonzero count implement both `prepare_calibration` and `write_calibration`. Count-only drivers retain the [legacy 250/243 mapping](../packages/engine/src/wavefront_engine/_legacy_calibration.py) for that exact pair of counts. This frozen layout also identifies maps saved before explicit layouts. An address-by-address test checks it against the control library. Other count-only configurations cannot start a scan or display patterns.

Display snapshots sum pixel counts and report the shared temperature range and features of registered members. An empty display reports null capabilities. If there is no common white range, the display retains its saved Kelvin preference for future use. Invalid or nonpositive temperatures fall back to 2700 K before the display applies any shared limits. Single-device and display scans use the declared layouts. The members can have different logical lengths and raw address counts. A display reports zero calibration addresses if any configured member is missing or incompatible.

Explicit white and onboard scene requests fail before changing preferences, stopping streams or issuing writes when a target lacks the feature. When stopping an effect or powering back on, the engine clamps saved white settings to the current shared range. If there is no overlap it restores the saved RGB color. Speed and palette changes still update preferences when an onboard scene can no longer run. Streamed effects and presets remain available independently of onboard scenes.

[DeviceDriver](../packages/engine/src/wavefront_engine/devices.py) extends `FrameOutput` with synchronous control and lifecycle methods. The default [H6870Driver](../packages/engine/src/wavefront_engine/_h6870_output.py) owns its LAN client, translates status replies, sequences power and color changes, uploads scenes and tracks whether the controller is armed. It handles the hardware delays between packets. The engine decides when to render, which source can write and what to restore when it finishes.

An H6870 can accept power and brightness while ignoring a solid color sent too soon after power-on. RGB and white use the same `colorwc` packet. When the strand is off or its initial power state is unknown, the driver allows 450 ms from power-on before sending either color. A switch from another mode counts time already spent waking up. Once the strand is awake, both edits use the usual 30 ms spacing after the power packet. Each edit initially sends one color packet. See [state updates](#state-updates) for the limited recovery rule.

The driver tracks the last power command separately from subsequent status replies. During startup, an early off reply followed by an on reply preserves the original wake deadline. If the last reply still says off, the next solid color command allows a full 450 ms for startup. An explicit power-off clears the old deadline. The driver then waits for an off observation or a new power command before trusting an on reply for timing. Replies from polls that began before a newer power command or address change cannot update this timing state.

All drivers share the same `ManagedDevice` state machine. The [LAN identity rules](../packages/engine/src/wavefront_engine/engine/h6870_identity.py) handle address validation, ID allocation and conflict detection before the manager commits inventory changes. A caller can pass a driver to `ManagedDevice(..., driver=driver)` without opening a LAN socket. Its frame size must match its capabilities. The strand sets the driver's reversal flag from its configuration, serializes writes, and closes the driver on shutdown. A status read can overlap writes or shutdown. The engine discards late replies and treats malformed observations as missed polls. Solid colors, white and onboard scenes must leave frame mode and turn power on. The [driver tests](../tests/test_drivers.py) exercise this path with a 37-pixel in-memory output.

[VirtualDriver](../packages/engine/src/wavefront_engine/outputs.py) is a managed RGB strand. It starts off, has no network address and retains only the latest logical frame. Its `last_frame` property shows the displayed colors after reversal and brightness scaling. Power-off displays black. Reading the frame does not open a socket or poll the device.

For a virtual device, supply a stable `device_id` (1–80 lowercase ASCII letters, digits or internal underscores) and 1–4096 pixels. The server limits each virtual strand to bound frame and renderer allocations. Legacy IP entries select the H6870 driver. Virtual strands are registered explicitly. Discovery can register LAN devices and devices from application providers. For example, this options file runs a virtual strand without LAN discovery.

~~~json
{"auto_discover": false, "devices": [
  {"driver": "virtual", "device_id": "demo", "pixel_count": 37, "name": "Desk"}
]}
~~~

Send the same device object to `POST /api/devices` for runtime registration. Only this endpoint generates a virtual ID when omitted. Device order, driver, size and geometry survive restart. Displayed frames and power state are transient. Driver and size are fixed when registering a strand.

The Web UI samples the selected virtual strand's displayed frame at most four times per second while **Control** is visible. Changing targets or leaving the tab cancels the request. Frames stay out of the normal WebSocket snapshots. The Web UI and Home Assistant use the target's capabilities for white and scene controls. Write-only lights report engine state in Home Assistant.

### Register an application driver

The public `wavefront.engine` API includes the driver contracts (`CalibrationLayout`, `DeviceCapabilities`, `DeviceDriver`), logical frame types (`Frame`, `FrameOutput`, `RGB`, `check_frame_size`) and live audio inputs (`AudioState`, `SPECTRUM_BINS`). These are the same objects exported by the bundled device and rendering modules. An application can implement a driver using only the engine API, as shown in the [RGB stream example](../examples/rgb_output.py).

An embedded application can supply a `DriverRegistry` to `EngineRuntime`. Import both from `wavefront.engine`. Call `registry.register("panel", create, validate=validate)` before constructing the runtime. Names start with a lowercase ASCII letter and contain up to 64 lowercase ASCII letters, digits or underscores. The registry reserves `h6870` and `virtual` for the built-in drivers. The default registry enables virtual outputs and enables `h6870` when the control library is installed. The application bundles both. The `in` membership test reports only enabled drivers. These drivers reject the custom `options` field. Duplicate registrations fail. Each runtime takes a copy of the registry. Configuration files select an existing factory by name and cannot import Python code.

Select the drivers the host supports when constructing its registry. Use `DriverRegistry(builtins=("virtual",))` for virtual and application drivers or `DriverRegistry(builtins=())` for application drivers alone. With `h6870` disabled, automatic and manual discovery still run registered providers but never scan for Govee devices. LAN registration is unavailable. Disabled names remain reserved. The engine rejects a disabled driver in the initial or saved inventory before opening any drivers. Supply the registry on every restart.

In the standalone engine, the [installation adapter](../packages/engine/src/wavefront_engine/_installation.py) checks for the control package when Python first imports the engine. A missing package or an empty namespace directory left after uninstall leaves the virtual driver available. An import error inside an installed package propagates. A saved or configured LAN entry without control fails preflight with an installation hint. The bundled application uses its own copy of control regardless of which standalone wheels are installed.

The engine binds built-in factories and the onboard scene catalog together in `engine/builtin_drivers.py`. H6870 currently supplies the only onboard catalog. Disabling it skips loading that catalog and returns empty scenes and favorites. This selection is independent of the current device inventory. Rendered effects, presets and palettes remain available.

For offline validation, pass the same registry to `validate_device_entry(row, drivers=registry)` to honor its built-in selection. Passing a plain collection of custom driver names includes all installed built-ins. Both built-in names remain reserved even in an installation without the control library.

Both callbacks are synchronous and receive separate copies of a resolved `DriverConfig`. Keep `validate(config)` free of I/O and raise `ValueError` for invalid options. Validation is optional. At startup the engine validates the entire inventory before opening any drivers. The factory `create(config)` returns a new [DeviceDriver](../packages/engine/src/wavefront_engine/devices.py) per strand. If creation fails, the factory must release any resources it opened. After a successful return the engine owns the output, including cleanup if registration fails. Use the device's capabilities to declare its size and optional features.

Custom entries use the same stable ID rules as virtual strands. Supply `driver` and `device_id`, plus optional `name`, `reverse`, `turns`, `top_down` and a JSON `options` object. Keep credentials in the application. Options are stored in plain text in `inventory.sqlite3` and excluded from state snapshots. Supply the registry again when reopening that directory. An unknown driver stops startup without rewriting the saved inventory.

Use `RuntimeConfig.devices` for startup or `await engine.add_device(entry)` for a running engine. The latter persists the device and returns a `RuntimeTarget`. Like a command, a cancelled registration can still complete.

The [server example](../apps/server/README.md#register-a-custom-driver) declares registration fields and serves a custom panel. Python hosts can pass the same registry to `create_app(config, drivers=registry)` from
`wavefront.server`. Use the bundled `wavefront.engine.DriverRegistry`. The server
takes a snapshot when the app is created, starts the configured devices and discovery
providers with the runtime, and closes the devices on shutdown. Pass the registry
again on restart. Omitting it keeps the built-in defaults. Only register drivers
that are safe for clients of this server to operate.

The [RGB stream example](../examples/rgb_output.py) implements a write-only driver outside the engine package. Each frame contains one red, green and blue byte per pixel in display order, with no header. The driver validates each channel and keeps the unscaled pixels from the last successful write and flush. A partial write can leave the receiving controller between frames. A real transport needs a way to restore frame alignment before resuming. Its factory uses `BytesIO` for an offline demonstration. To use a controller, open a suitable transport in the factory and adapt the frame encoding to that controller. Package checks run the example with the standalone engine, with the base application wheel and with both installed. When both are present, the example selects the bundled engine.

For LAN devices, an explicit `device_id` in `engine.add_device()` requests a new registration. The ID, address and hardware identity must be available. Without an explicit ID the engine reuses a matching LAN registration and keeps its name and geometry. Discovery skips an address that conflicts with a known hardware identity. Startup rejects duplicate physical addresses or hardware IDs before opening any drivers.

### Opt into command recovery

By default, application drivers only receive readback probes after a command. To enable a corrective write, pass `recovery=policy` to `registry.register()` for a driver with status readback. The [recovery contracts](../packages/engine/src/wavefront_engine/engine/recovery.py) are exported from the engine API. The built-in [H6870 policy](../packages/engine/src/wavefront_engine/engine/h6870_recovery.py) applies only to that driver and model.

`policy(edit, previous)` receives an immutable `RecoveryEdit` and a copy of the last observation. Return `None` to skip recovery, or a fresh `RecoveryPlan` subclass instance for that edit with field `solid` or `brightness` and a finite monotonic deadline (`int` or `float`). Keep planning, `observe()` and optional `confirm_previous()` fast and free of I/O. Return false from `observe()` to disarm the plan. A late confirmation may refine the baseline for the next command. During live playback, both edits must belong to the same lease. A failed policy callback cancels recovery.

After a valid final mismatch, the engine checks the generation, target, device identity, live lease, deadline and runtime before calling `retry(driver)` once under the write lock. Return true after sending a correction to schedule read-only verification. The engine discards the plan even if the write fails. See [state updates](#state-updates) for the H6870 rules.

### Discover devices

An application can pass a synchronous discovery function to its driver registration. For the [example panel](../apps/server/README.md#register-a-custom-driver), supply a controller that scans for panels and replace the original registration with the one below. The engine supplies the driver name when registering a result.

```python
def scan_panels(timeout):
    for panel in controller.scan(timeout=timeout):
        yield {"device_id": panel.stable_id, "options": {"width": panel.width}}


drivers.register(
    "panel", open_panel, label="RGB panel", discover=scan_panels,
    options=[DriverOption("width", "Panel width", "integer", minimum=1, maximum=256)],
)
```

Use `await engine.discover(driver="panel", timeout=2.5)` to run only that provider. Disable `auto_discover` to skip the startup scan. Automatic discovery, `await engine.discover()` and `POST /api/discover` run all available providers, beginning with LAN when H6870 is enabled. The virtual driver has no discovery service. Each scan returns the full device inventory. A repeated custom ID keeps the existing device and its saved settings.

Return an iterable of registration objects, even for a single result. The engine closes generator scans if registration fails. Providers run in worker threads and must enforce the requested timeout in seconds. Concurrent calls can overlap. The engine logs provider I/O failures and skips invalid replies. It persists valid registrations as they arrive. Cancelling a call or stopping the engine waits for accepted discovery work.

## Device state and frame sources

`DeviceManager` holds the strand registry and publishes updates to WebSocket subscribers. Each `ManagedDevice` holds the engine's view of the strand and shares one driver and I/O lock across local streams, live sources and manual commands. On registration it tries to read device status when supported. A strand without readback is available immediately. It starts in the off state until activated, tracks subsequent power changes locally and leaves `last_seen` unset and `reported_state` empty. Later state changes generally reflect what the engine has sent to the controller.

An onboard scene is uploaded and activated with `ptReal`. The controller then runs the effect. For streamed effects, the engine renders one RGB value per logical pixel. The H6870 driver maps its 250 colors to 243 addressable entries and sends `razer` frames. The default target is 30 FPS. The strand setting allows 5 FPS up to the configured maximum, which defaults to 50 FPS. Displays accept 10–50 FPS. Actual throughput depends on the host and workload.

### Frame timing and display playback

Direct animations, coordinated playback and automatic Live Sync use [FrameSession](../packages/engine/src/wavefront_engine/engine/delivery.py). A monotonic timeline renders one logical frame on demand per sampled tick. Each writer gathers its own precomputed slots and uses a separate [FramePacer](../packages/engine/src/wavefront_engine/engine/pacing.py) deadline. Direct display writers share the display rate and cancellation signal. A slow handshake skips missed ticks and samples the current frame before writing. Changing FPS preserves elapsed time.

[DirectSession](../packages/engine/src/wavefront_engine/engine/delivery.py) registers the full device or display binding before starting writers, joins them on exit and publishes local stream health. The coordinated adapter retains playback IDs, suspension, audio expiry and space bindings. Direct starts use the local layout snapshot. Coordinated starts use the space compiler. Both use [Animation](../packages/engine/src/wavefront_engine/engine/animations.py) with pinned preset contents. Local speed, palette and yaw changes reach the next sampled tick. Direct, coordinated and incoming pixel frames share the device's final stream write path.

A [program](../packages/engine/src/wavefront_engine/engine/programs.py) samples the logical frame from time and the current input snapshot. Its audio requirement is independent of the controller. A [direct input change](API.md#direct-audio-inputs) replaces one subscription and clears its old audio history while preserving playback identity and elapsed time. Finite programs can bind multiple effects to display spans on the same timeline. The [show fixture](../tests/test_program_playback.py) exercises completion, crossfade and delayed output. Only trusted code can bind a finite program.

[Designer](../packages/engine/src/wavefront_engine/engine/designer.py) and saved presets share the same layer sampler and coordinate normalization. The editor pulls frames on demand, supplies its current draft and target geometry, and rechecks the target before sending any live output. Compatible layer edits keep their phase. The editor keeps its own preview lease.

[DisplayStore](../packages/engine/src/wavefront_engine/engine/displays.py) checks registration and layout metadata under the manager lock. A change rebuilds the catalog on its next use and invalidates the cached routes. Public callers receive detached catalog data. Up to 128 ordered selections can reuse their immutable slot assignments within a revision. The engine still checks live registrations before dispatch.

Display frames use contiguous ranges in member order. A 37-pixel virtual strand followed by an H6870 produces one 287-pixel canvas. The virtual strand gets pixels 0–36 and the H6870 gets 37–286. Skipped members keep their positions. Interleaved layouts take one pixel per strand per round until each strand runs out, then scatter the rendered colors back to their original ranges.

WLED segments and the DDP and Art-Net receivers use the same range calculation in registry order, independent of display membership. WLED advertises the total logical size and only the effects supported across the inventory. A segment can still accept white temperature if its strand supports it. The receivers keep partial RGB updates attached to the same device across reordering. Removing a device discards its pending data.

A higher-priority source can preempt a direct display writer. That writer backs off independently while the other lights keep animating. DDP and Art-Net deliver finished frames at the sender’s cadence. Sendspin and WLED AudioSync supply features to a Wavefront program. The engine schedules its output frames.

### Stream failures

A first-frame failure ends the run and releases acquired peers. During direct and manual coordinated playback, a writer retries transient I/O errors after 50 ms and then 100 ms, measured from the end of each failed call. Healthy writers keep advancing during retries. Exhaustion ends the run. Coordinated music has a longer retry schedule. A preempted direct display writer checks again after 150 ms. Invalid output ends the animation. A failed write does not refresh the lease. An explicit transport refusal before acquisition leaves that output alone.

[Manual member commands](../packages/engine/src/wavefront_engine/engine/member_commands.py) share one operation deadline and retain a control reservation for each unsettled output. The engine publishes a final member result when the last write settles. State readers can return a detached last-known row marked `state_pending` while a driver holds its lock.

A display reports the last manual mode after terminal failure when that mode was on and members remain lit. Starting an animation can power on the members of a previously idle display. If they stay on after the failure, the display reports their solid fallback instead of its previous idle state. A later manual shutdown always takes precedence over historical errors.

Device and display snapshots report `stream_error_count` and `last_stream_error` for the latest local animation. Displays also report `failed_stream_members` and publish changes when members fail or recover. Starting a new animation resets its diagnostics. These describe software delivery attempts. Device status polling provides separate evidence of what reached a controller.

### Effective light state

[Effective light state](../packages/engine/src/wavefront_engine/engine/sources.py) comes from the sources driving the member devices. A playback session shares one set of settings across its leases. Replacing those settings changes the effect shown in inventory snapshots and triggers a live update on frame delivery, even when only the speed changed. A session waiting for audio owns no frames. The display's stored settings stay separate so release can restore them.

An assembled light reports the session's effect only when its ID and complete output coverage match. A second layout using the same strands reports shared control. Members with different owners report mixed control. A live command can edit or stop the matching manual session through the [runtime](../packages/engine/src/wavefront_engine/engine/runtime.py). The engine releases the target lock before waiting for a stop, since the workers need device locks to restore the lights.

### Control during playback

Start with the [product model](ARCHITECTURE_RECOMMENDATION.md#the-product-model) for terminology and the [extension guide](EXTENDING.md#choose-an-integration-point) for code and tests. The [migration record](CONTROL_OWNERSHIP_PLAN.md#m4-implementation-checkpoint) documents the old paths and live trials.

The [control coordinator](../packages/engine/src/wavefront_engine/engine/control.py) tracks a direct run and the current external controller for each device registration. The [playback clock](../packages/engine/src/wavefront_engine/engine/playback.py) keeps advancing while an output is suspended. An eligible writer rejoins at the current tick. Ending the program or switching off a device can remove its right to resume. Disjoint displays remain independent.

| How playback started | What runs | How control returns |
|---|---|---|
| The user starts a Wavefront effect with optional or required audio | A direct program samples the chosen input. | The input can become idle or change without taking ownership. Use the direct controls to edit or stop the program. |
| A named Music Assistant destination starts receiving visualizer frames | A [destination session](../packages/engine/src/wavefront_engine/engine/target_audio.py) controls the display or space. Wavefront renders its effect, including effects that use no audio. | Pause or stop releases the lights. Explicit reclaim also asks [Sendspin](../packages/bridges/src/wavefront_bridges/sendspin.py) to leave the observed group. |
| Automatic AudioSync or whole-engine Sendspin starts on eligible lights | Wavefront renders the automatic effect for a display or device. | Reclaim blocks that feed locally on the affected registrations until release or a 2.5-second input gap. A display cannot reacquire those registrations through individual fallback. |
| A DDP or Art-Net sender supplies finished pixels | The receiver writes the addressed device range directly. | Reclaim ignores that range until three seconds without valid traffic. |

Clients use the [observed controller, guard and exact scope](API.md#reclaim-an-external-destination) for Take control. The engine revokes local permission before any remote request. The bridge confirms exit from the previous group only upon observing a different stopped group on the same connection. A group change before dispatch cancels the send. The bridge never sends a group Stop or retries against another group.

#### Following a command through the code

1. [EngineRuntime](../packages/engine/src/wavefront_engine/engine/runtime.py) exposes device and display commands, selection playback, input channels and guarded operations. [SpaceStore](../packages/engine/src/wavefront_engine/engine/spaces.py) compiles a playback selection into positions and output routes.
2. [ControlCoordinator](../packages/engine/src/wavefront_engine/engine/control.py) records registered runs and interruptions. Its view determines which actions a client can offer. [FrameArbiter](../packages/engine/src/wavefront_engine/engine/arbiter.py) checks per-device priority and lease expiry.
3. [DirectSession and LiveSession](../packages/engine/src/wavefront_engine/engine/delivery.py) handle local streams and automatic audio. [SpacePlayback](../packages/engine/src/wavefront_engine/engine/playback.py) handles coordinated playback, including a single display started through the playback API. These paths share frame sampling and pacing. A [program](../packages/engine/src/wavefront_engine/engine/programs.py) declares its audio requirement independently of who started it.
4. The [managed device](../packages/engine/src/wavefront_engine/engine/device_manager.py) serializes delivery, releases the exact source and restores eligible state through its driver. Native scenes execute on firmware. External RGB bypasses Wavefront rendering.

Keep these identifiers separate when writing clients.

| Observed value | Use |
|---|---|
| Catalog `revision` | Validate the layout used for a selection or edit. |
| `control.owner_target_id` and `control.guard` | [Edit or stop](API.md#guarding-edits-and-stop) the exact direct owner when the action is offered. |
| Playback `session_id` and `input_guard` | Address one coordinated session. [Rebind audio](API.md#direct-audio-inputs) with that session's current input guard. |
| External `control_session_id`, target and guard | [Reclaim](API.md#reclaim-an-external-destination) only the observed external session. |

A stale operation needs a fresh snapshot and new intent. A rejected command must never be replayed automatically against a replacement.

### Live input priority

Each strand's [FrameArbiter](../packages/engine/src/wavefront_engine/engine/arbiter.py) gives live inputs priority and time-limited leases. A `FrameSource` describes the input kind, session ID, optional display and explicit override. The strand checks the input kind against its Live Sync policy and releases leases by session ID. Changing policy also revokes ineligible leases hidden behind a higher-priority session.

| Live Sync Priority | Eligible automatic sources, highest first |
| --- | --- |
| `sendspin` (H6870 and virtual default) | Published destination (23), armed selection (22), whole-engine Sendspin (20), DDP/Art-Net (12), WLED AudioSync (10) |
| `sendspin_targets` (Hue default) | Published displays and spaces (23), manually armed Sendspin selections (22) |
| `wled_ddp` | DDP/Art-Net (15), WLED AudioSync (10) |
| `off` | None |

Sendspin and WLED AudioSync renew 2.5-second leases and DDP/Art-Net renews a 3-second lease. DDP/Art-Net always targets strands directly. A display can render music only where both the display and the strand allow that input. Display `off` disables unified music for that display alone. Strand `off` blocks all automatic inputs, including music from every display.

Each [audio input](PYTHON.md#supply-live-audio) routes one sample at a time. [Spatial music](PYTHON.md#coordinate-music-across-displays) uses priority 23 for published music destinations and 22 for a manually armed Sendspin selection. A display or space receives a separate Sendspin connection and renderer. The engine lets a space suspend its member displays, which resume on their next live sample after release. Equal-priority destinations sharing a device wait for their turn. Device policy still applies. Music on an assembled display adds one point (21). Speech retains priority over both. Ordinary displays process remaining outputs in registry order, keeping the original sample positions of skipped members. Unclaimed devices can render individually. An existing equal-priority lease wins a tie.

For automatic music, [LiveSession](../packages/engine/src/wavefront_engine/engine/delivery.py) waits for the first delivery decision on each member so an eligible individual light can take a declined slice. A slow first connection can delay that routing call. Once admitted, writers pull the current frame independently. Each tick consumes pending peak and downbeat values once. Release, expiry, manual control and speech transitions invalidate the affected writer. A late cleanup checks the exact output instance so it cannot release a replacement with the same input name. Failed writes retry after 50 and 100 ms. An exhausted writer releases its output and can try a fresh admission on a later input.

The spatial renderer records beat edges when the bridge delivers a clock-aligned sample. The latest sample feeds a shared timeline. Each controller independently requests the current tick, so one slow stream cannot queue old frames for another. Arming creates no workers until music arrives. Release or 2.5 seconds without audio stops the workers, restores owned outputs and returns to waiting. The next track starts with fresh envelopes. A manual takeover or explicit Stop ends the coordinated session. Other Sendspin listeners retain their own Live Sync settings.

For established coordinated music outputs, a transient I/O error delays only the affected writer. Retries use the latest sample after waits of 50, 100, 200, 400 and 600 ms. A successful write resets the retry count. Each retry still requires fresh audio, the original control revision and a valid output lease. Failed writes never extend the lease. A first-write failure, a refused connection or an exhausted retry budget ends the coordinated session and releases the remaining outputs.

Explicit commands can bypass Live Sync. A manual display effect runs at priority 5. Designer acquires a 2-second lease at priority 30 when **Send Live to Tree** is on. Display speech (31) takes precedence over Designer, and speech addressed to a specific strand (32) uses its own renderer even during display speech. Camera calibration (40) retains control through both.

The first live source saves the manual setting (power, RGB or white, scene, or stream). Higher-priority inputs can take over without replacing that saved setting. When the active input ends or expires, the next eligible lease holder can resume on its next frame. The engine restores the manual setting when the last live lease ends. Manual power-off suppresses automatic input and previews. Explicit speech and calibration can temporarily wake the strand.

Designer ownership belongs to the preview session on its selected strand. Camera calibration has priority 40 and holds a renewable five-second lease. The browser releases it when capture finishes. An engine timer checks for abandoned leases even when DDP is disabled.

### Camera calibration

The engine separates camera geometry from display assumptions. `effects/beacons.py` generates and decodes the identification patterns. `effects/reconstruction.py` takes indexed image observations and estimates camera poses, focal length, depth and support in a common frame with arbitrary scale. It only reports observed points. `effects/mapper_sfm.py` handles strand wiring, the tree axis, interpolation along the wire and normalization of the tree model. The original mapper imports remain available for existing callers.

The [live mapper](../apps/server/src/server/static/mapper_live.js) requests a 1080p camera feed. It finds peaks before scaling to the 640-pixel tracking coordinates. Close peaks must have a dip in brightness between them. The browser reads at most one image per sample, up to 1920 pixels on the long edge and about two megapixels. Three consecutive samples over 25 ms reduce the processing limit to 1280 and then 640 pixels. The overlay and the coordinates sent to the engine stay in the same frame of reference. Camera images stay in the browser.

The red/blue code has a minimum distance of four. With no missing slots the decoder can correct one flipped bit. With gaps it accepts only a unique exact completion. With two or three gaps the browser requires clear separation between colors and rejects a result that conflicts with the track's ID. With three gaps the track must already have an ID. The engine gives those recoveries lower weight. Where the solver has enough anchors to filter depth outliers, a two-view point relying on a low-confidence recovery needs a third inlier before it can guide strand interpolation.

A live scan on `/ws/mapper` binds beacon indices to the ordered strands present at Start. Finish cancels the preview, waits for pending controller writes, releases those original strands and runs the final solve. A cancelled preview can finish computing in a worker thread, but it can no longer publish a result. The engine checks membership and order again under the display lock before committing. If either changed during the scan, start a new scan.

The [camera map decoder](../packages/engine/src/wavefront_engine/engine/camera_map.py) checks LED counts, positions, finite coordinates and observation counts before activation or file replacement. New maps include `calibration_layouts` in scan order. Each entry records the logical length and the raw address groups. A joint map stores one variable-length block per member. Reordering the display moves each block and its observation counts together in memory, including after a restart. The file keeps the original order.

Changing membership clears pending fixed-angle captures. The decoder accepts older joint maps without layout data only for matching H6870 layouts. If a saved joint map has different wiring, different lengths or missing member IDs, the engine keeps the file and falls back to stacked geometry when joint mapping was selected. Restore the original strands and select **Joint Camera Map** to reuse their scan, or calibrate the new display.

Each target retains one live scan separately from its map in `scan_<map filename>`. Finish writes the ordered layouts and the exact bounded set of decoded keyframes supplied to the solver, including rejected solves with at least two keyframes. The engine checks the calibration revision and registration before writing. Export checks the original strand order and wiring, then omits the internal member IDs. Cancelling and previewing leave the file alone. Reverting removes it.

Before triangulation, both preview and final solves check one-bit corrections in the original raw address order. Each needs an exact or single-erasure decode of the same address in the previous or next beacon burst, less than 5% of the frame height away in aspect-corrected image coordinates. Corrections cannot confirm one another. `stats.unconfirmed_corrections` counts discarded readings before expansion to physical LEDs. The solver keeps the original view indices and burst numbers. Filtering leaves the replay unchanged.

The live solver compares camera azimuths across consecutive beacon bursts. With at least four consecutive-burst pairs, a step must exceed both 100° and five times the median step to count as a jump. A jump immediately followed by a return within 45° of the previous view triggers one refit without the suspect view. An unresolved jump rejects the solve. Missing bursts break adjacency. `stats.pose_rejected_views` lists removed zero-based input view indices. `stats.max_camera_step_deg` includes gaps in the final camera trail.

When few LEDs are visible on both sides of a gap, factorization can place the two parts of a walk too far apart. After the camera checks pass, a final solve with at least five accepted views, a step over 60° and a final p95 error over 2% of frame height tries a second initialization. Previews skip this retry. The second pass starts with upright cameras spaced by burst number along a 120° arc. It alternates between triangulating lights and estimating image centers, then runs the same unconstrained perspective refinement and camera checks as the first pass.

The second fit must reduce the largest step and lower p95 error by at least 20%. It must preserve or increase the counts of accepted views, triangulated LEDs and finite multi-view projections without increasing median error or projections behind the camera. The solver keeps one entire reconstruction. When a retry runs, `stats.arc_retry` records `selected`, `rejected` or `failed`. A failed retry leaves the first fit intact.

Both solvers check for outliers against nearby LEDs on the same strand. On sparse curves the median window can span a full turn. For custom layouts, if the filter would replace half or more of a strand, the solver keeps that strand’s original points. The live solver checks each proposed replacement at saved precision. It blocks moves behind a supporting camera and collisions with another observed position. Interpolated positions have no camera constraint.

For observed LEDs each supporting projection must stay at least as accurate, with one exception. When every pair of accepted rays for a triangulated LED is less than 10° apart, depth is poorly constrained. The solver can accept a strand median if its error stays within 10% of frame height in every supporting view. `narrow_baseline_repairs` counts these adjustments within `outliers_repaired`. `outlier_repairs_blocked` counts rejected moves. A repaired LED retains its observation count.

Live maps retain the solver median in `stats.reproj_err_pct`. After clipping, strand repairs and rounding, the solver reverses the map normalization and projects the exported coordinates into the accepted cameras. `final_reproj_median_pct` and `final_reproj_p95_pct` summarize deviations in percent of frame height over `final_reproj_samples` multi-view inlier observations in logical LED order. Projections behind a camera count separately in `final_reproj_behind_camera`. These diagnostics measure consistency with the scan. The [offline benchmark](../scripts/benchmark_mapper.py) measures 3D placement against known coordinates, including estimated points.

A fixed-angle solve works from a snapshot of the captures. Replacing a capture, resetting the scan or changing the saved map during the solve invalidates its result. Start a new solve with the current captures.

## Headless Python API

The [Python guide](PYTHON.md) starts with two virtual devices and covers [display controls](PYTHON.md#devices-and-displays), [live audio](PYTHON.md#supply-live-audio), [RGB frames](PYTHON.md#supply-rgb-frames), [camera calibration](PYTHON.md#calibrate-from-fixed-camera-angles), [presets](PYTHON.md#manage-custom-presets) and [event subscriptions](PYTHON.md#subscribe-to-state-updates). The runtime owns the devices. Its host owns the event loop and listeners.

## Runtime and storage

Use `RuntimeConfig` for embedding. It contains the data directory, device entries, optional built-in driver selection, discovery flag and default and maximum frame rates. The runtime snapshots nested driver settings when constructed. The server still reads the flat `EngineConfig` from the CLI, environment and add-on options. Existing calls to `EngineRuntime(config)` with that type select the same fields as `config.runtime_config()`. The full options snapshot is available at `app[KEY_OPTIONS]`. The manager receives only runtime settings.

[`EngineRuntime`](../packages/engine/src/wavefront_engine/engine/runtime.py) owns one device manager for a single async lifetime. Startup attaches the event loop, initializes devices and displays in a worker, then starts [maintenance](../packages/engine/src/wavefront_engine/engine/maintenance.py). Independent tasks check leases every 250 ms, poll status every 15 seconds and read back each strand 200 ms after its latest command. Shutdown drains pending I/O, closes displays before their devices and detaches the loop. A cancelled startup waits for the initialization worker and closes any partially registered inventory.

The HTTP server hosts the same runtime. It uses the runtime for preset changes and reads the scene and preset catalogs for each `/api/info` response and WebSocket snapshot, including recovery after a slow reader falls behind. The `/api/scenes` endpoint returns the runtime's scene summaries. The server supplies the Designer templates and schema. Each `/ws/designer` connection opens a [runtime preview session](PYTHON.md#preview-a-preset-in-python), supplies the bridge audio callback and translates frames and meters into [WebSocket messages](PRESETS.md#designer-api).

REST inventory edits, light commands, virtual frame reads, map reads, fixed-angle calibration and xLights exports use runtime handles. WebSocket light commands use the same handles. HTTP registration of a LAN strand uses `engine.add_lan_address(ip, suggested_id=...)`. An existing address returns the same strand and an ID collision gets a unique suffix. Use `engine.add_device(entry)` when an explicit ID must be available. Display creation rejects unknown members and malformed settings with HTTP 400. A command that loses its target during a request returns HTTP 404 or a WebSocket error, even if another target has taken the ID. Once shutdown starts, new REST inventory requests, light commands, frame reads, map reads, fixed-angle calibration and xLights downloads receive a JSON HTTP 503 response. If a write succeeds but the target disappears or shutdown starts before the response inventory is read, the error explains that the write completed. Refresh the inventory before retrying. A WebSocket command that reaches a stopped runtime gets an error before the connection closes. An embedding application can supply a `RuntimeConfig` and enter the runtime directly without starting the server or any bridge. Discovery and configured LAN devices still use the network. For offline use, disable discovery and select a separate data directory with only virtual devices.

[`BridgeServices`](../packages/bridges/src/wavefront_bridges/services.py) creates the configured DDP/Art-Net receiver, Sendspin client and WLED bridge. The server starts them after the inventory is initialized. Each bridge registers cleanup before starting so partial startup and shutdown errors still unwind the other bridges in reverse order. Shutdown waits for in-flight rendering and the UDP receiver thread before closing devices, even when cancelled. Python hosts can use the DDP and Art-Net receiver without installing the HTTP dependencies. The Designer uses Sendspin when streaming, then WLED AudioSync, then idle audio.

To host the bridges yourself, import `BridgeConfig` and `BridgeServices` from `wavefront_bridges` or the matching bundled module. Pass `BridgeConfig(ddp_port=4048)` to enable only DDP. A bare `BridgeConfig()` starts no listeners. Sendspin stores its identity in the runtime directory unless you supply `sendspin_data_dir`. To add WLED routes to your own aiohttp host, enable `wled_enabled`, set `wled_fallback_port` to the host port and call `services.attach_routes(app)` before starting the host. The host retains its root route. A positive `wled_port` selects a dedicated HTTP listener unless it matches the fallback port. mDNS requires a bound listener or a positive fallback port.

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

The root distribution has no mandatory dependencies. Its extras include `[server]` for HTTP, WebSockets and Virtual WLED discovery, `[hue]` for Hue streaming, `[sendspin]` for Music Assistant and `[ble]` for direct Bluetooth control. The browser assets are served from `apps/server/src/server/static/`.

### Names and compatibility

The app slug, integration domain and action prefix are all `wavefront`. [Existing installations need a one-time transfer](HOME_ASSISTANT.md#upgrading-an-existing-installation). The engine hub and its API identify the server as **Wavefront Engine**.

The [package table](#component-boundaries) lists each distribution and its import path. See the [standalone migration guide](STANDALONE.md#upgrading-to-the-wavefront-names) for changes to launch scripts, imports, storage and WLED clients.

The `govee-h6870-control` library, `h6870` driver, model labels and scene catalog identify physical controllers. Device IDs and their references in saved layouts stay unchanged.

### Saved files

Back up the entire directory while the engine is stopped. It contains private pairing data. Browser-saved looks live in local storage and require the same browser and site. Standalone Hue pairing files live at the separately configured path.

| File under the data directory | Contents |
| --- | --- |
| `inventory.sqlite3` | Ordered device registrations and driver options, display definitions and settings, ordered bindings or member IDs and offsets, space membership and placements |
| `layout_<id>.json` | Local device position overrides keyed by output identity |
| `settings_<id>.json` | Strand's live sync priority and facing angle (`front_yaw_deg`) |
| `map_<id>.json` | Saved camera reconstruction for a strand |
| `display_maps/map_<id>.json` | Joint camera reconstruction with ordered device IDs |
| `scan_map_<id>.json`, `display_maps/scan_map_<id>.json` | Last retained device or assembly scan for [offline replay](../CONTRIBUTING.md#replay-a-live-scan) |
| `scan_space_<id>.json` | Space survey observations and local models |
| `custom_effects.json` | User presets |
| `speech_prefs.json` | Last speaker, voice, mood and pre-announcement choice |
| `sendspin_identity`, `sendspin_pairing.json` | Original whole-engine pairing identity and credentials |
| `sendspin_targets/` | Preferences in `settings.json` and separate pairing data for Music Assistant destinations |
| `hue/` | [Home Assistant app](HUE.md#home-assistant-app) pairing and optional light filter |
| `wled_identity.json` | Virtual WLED controller MAC shared by JSON and mDNS |

The [inventory store](../packages/engine/src/wavefront_engine/engine/inventory.py) uses Python's built-in SQLite support. On first startup the engine imports `devices.json`, version 2 `displays.json` and version 1 `spaces.json` into a private staging file. Only the complete, committed database is published. The source files stay in place for recovery. There is no second writer to keep them up to date.

Inventory operations run on workers. A single writer serializes transactions and checks a revision token to reject a second engine's stale edits. Run one engine per data directory. The manager holds the relevant registration locks through commit and publication. Display preferences share a lock with display edits. Removing a device and editing or retiring its displays uses one transaction. Spaces retain missing references for repair. Rendering and frame delivery use the in-memory registrations. Shutdown waits for pending work and each transaction closes its own connection.

Separate JSON write helpers flush a temporary file and replace the destination. Discovery associates a hardware ID with the existing strand at its current address. Once recorded, that ID lets the engine follow a DHCP address change while retaining the entity ID and camera map. Inventories from older releases that contain only addresses and names use the same address-derived IDs as before.

Displays save the last manual setting (off, color, white or onboard scene) and preferences such as speed and brightness. Local animations, speech, music and other live sessions only run in memory. Startup reads the saved settings without replaying commands. An explicit display power-on restores its saved solid color or white temperature across the members. Older files that recorded temporary activity start idle. A brightness change leaves a running animation's clock intact. A change to member bindings stops a direct animation and requires a fresh start. Removing the last strand drops the display. Geometry-only edits take effect at the next start.

Configuration is applied in order from built-in defaults to options file, environment variables, and command-line flags. Select the JSON options file with `--config` or `WAVEFRONT_OPTIONS_FILE`. The default path is `/data/options.json`. Supply `--ip` or `WAVEFRONT_IP` to seed device addresses. See [legacy environment variables](STANDALONE.md#configuration-and-upgrades).

### Select built-in drivers

By default the runtime enables all installed built-ins allowed by its host.
Select a subset with `builtin_drivers` in the JSON options, add-on settings,
`EngineConfig` or `RuntimeConfig`. The CLI and environment accept comma-separated
names or `none`. For example, these three settings are equivalent.

| Source | Virtual devices only |
| --- | --- |
| JSON | `{"builtin_drivers":["virtual"]}` |
| Environment | `WAVEFRONT_BUILTIN_DRIVERS=virtual` |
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

The [REST and WebSocket reference](API.md) covers [routes](API.md#routes), [driver registration](API.md#device-registration-and-discovery), [speech](API.md#speech-controls), [command delivery](API.md#command-delivery) and [WebSocket events](API.md#websocket-events). The same runtime serves the browser, Home Assistant and direct API clients.

### State updates

[ReadbackState](../packages/engine/src/wavefront_engine/engine/readback.py) tracks each device’s observations, consecutive misses and outstanding command fields. The engine reads and validates a driver reply outside the device state and write locks, then checks the command generation under the state lock before committing it. By default, only the initial read seeds the requested lighting state.

Drivers with `status_readback=True` can opt into `follow_external_state=True` when another controller can change a light. The first read runs in background maintenance, then idle lights refresh every two seconds. Valid observations update power, brightness and color without writing back. A change of owner or a newer command invalidates an in-flight observation. The engine suspends adoption while streaming and keeps the last valid static `reported_state` separate from the current effect.

Each device snapshot includes `reported_state` (last valid driver reply), `last_seen` (UTC timestamp), and `reachable`. The top-level power, color, and mode fields describe engine state. Standard polling waits 15 seconds between passes. Idle polls refresh the timestamp in REST snapshots. WebSocket clients receive a health update when reachability or the reported state changes. Three consecutive scheduled misses mark a previously reachable strand offline. The engine retains its last reply and continues polling.

The [built-in adapter](../packages/engine/src/wavefront_engine/engine/builtin_drivers.py) serializes Govee discovery, address changes and status reads across engines sharing the fixed LAN reply port. It releases the port before registering discovered devices. Other drivers default to a separate read lock per device. Hue fixtures share a `threading.Lock` through the driver's `readback_lock`, so one Bridge request can serve a whole polling pass. Each engine uses up to four dedicated workers for scheduled status and command probes, leaving the host’s default executor available for commands and lease expiry. Independent drivers can progress concurrently. On shared transports, periodic reads follow inventory order and command probes follow deadline order. Reads can overlap writes and shutdown. Drivers sharing a different transport must coordinate their own access to it.

A driver that follows external state may supply `restore_stream_state()`. The driver captures its native settings on acquisition and returns the restored target in `read_status()` format on release. A refused acquisition has no target and must issue no fallback writes. The engine queues a separate confirmation read. Hue takes one fresh snapshot for each batch of joining lights, preserving each original xy or mirek setting through changes in membership. When near-white colors have valid temperature values, one optional pinned v1 lookup disambiguates the active mode for the batch. V2 supplies all numerical settings and write targets. Ordinary frames use only the streaming transport.

The optional `settle_stream_restore(reported)` hook runs under the device write lock after an idle observation passes the generation and ownership checks. A missed read passes `None`. Hue uses this hook to reassert white temperature once after the lamp has had time to leave Entertainment. The Bridge can report the saved white immediately and only reveal the final xy frame a minute later. The driver cancels on a new command, a new stream, a missed or changed reading, or expiry. It accepts one switch to the final xy white within 0.003 in CIE u′v′ at unchanged power and brightness. Subsequent xy changes cancel the write. The existing idle poll schedules this work without a separate timer or a delay in Stop.

#### Command readback

The engine checks each strand about 200 ms after its latest command. A controller can report the new brightness while still reporting the previous power or color. If the reply is missing, malformed or disagrees with the expected state, the engine checks again after 350 ms and, if needed, once more after 750 ms. The engine compares the fields written in the current burst of commands, using only the fields the driver supports and reports. A brightness edit alone can therefore succeed even if another app changed the color.

The engine publishes valid observations throughout and leaves the offline counter unchanged on missed command checks. A newer command cancels earlier reads waiting for the read lock. Replies already in flight cannot update published state or count toward the new command’s checks. Each strand has its own retry budget, including when a display command updates multiple strands.

#### Solid color recovery

When an H6870 is already in solid RGB or white mode, a new solid color edit can trigger **one** extra `colorwc` packet. At least two fresh command checks, including the last, must still show the previous RGB and Kelvin combination, power on and the requested brightness. A timeout or malformed reply cannot supply evidence. A different color, power-off, newer edit, changed address or identity, live takeover, calibration, removal or shutdown cancels recovery. The check expires five seconds after dispatch so a delayed poll cannot apply an old color.

By default the engine compares those checks with the last reported color. If two solid edits overlap, a late reply to the immediately preceding edit can establish the previous color. It must confirm that edit’s exact power, brightness, RGB and Kelvin on the same strand within its five-second window. For example, when a white confirmation arrives just after a request to return to RGB, the engine can compare fresh replies with that confirmed white. The late reply alone can never trigger a write.

The engine tracks that confirmation separately from permission to retry. It can still confirm a color after a partial transition, a preference change that sent no packets, a scene or stream ending, or a successful retry awaiting verification. If the controller reports the earlier color with the newer command’s brightness, the reply is ambiguous and cannot establish the previous color. The engine keeps the last published observation as its comparison in that case.

Only the affected strand receives the extra packet. The engine never repeats the display command, power or brightness as part of color recovery. It checks the result with the same bounded read schedule and publishes what the controller actually reports, even if the second packet also fails. Idle polling and standalone driver reads never send corrections.

#### Brightness recovery during pixel streaming

During direct DDP or Art-Net playback, a brightness-only edit has a separate, one-packet recovery rule. This includes a redundant `on: true` when power is already confirmed on and only brightness is sent. At least two command checks including the final one must show power on, the exact pre-edit brightness, and unchanged RGB and Kelvin. The same lease must remain active. Renewals keep its ID, but a stream restarting after expiry gets a new ID even before the next maintenance tick. A different level, a newer command, a released lease, a source change or shutdown cancels the correction. The five-second deadline and read-only verification after recovery also apply here. Recovery never rearms streaming or resends pixels. The engine waits for status on a maintenance worker without holding the strand's write lock.

### Virtual WLED

Python hosts can pass a [BridgeIdentity](../packages/bridges/README.md#controller-identification) to `BridgeConfig` or directly to a bridge to set DDP and Sendspin product metadata, WLED name and product, and the mDNS hostname prefix. The default product label is Wavefront Engine. The default hostname is `wavefront-<suffix>.local`, where the suffix is the last six hexadecimal digits of the saved MAC. The MAC and Sendspin identities stay the same when you keep the data directory. WLED chooses a local IPv4 address independently of the device drivers. DDP and WLED use the logical pixel counts of the registered devices and keep a 250-pixel placeholder when the inventory is empty.

With Virtual WLED enabled, its `/json` routes are available on the engine port and, when configured, a separate HTTP port. Use `GET /json/info` for device information and `GET /json/state` or `POST /json/state` to read or change state. See [wled.py](../packages/bridges/src/wavefront_bridges/wled.py) for the compatibility routes.

Virtual WLED assigns a locally administered unicast MAC on the first enabled startup. Keep `wled_identity.json` with the engine's data when moving installations. When cloning an engine, omit that file so the clone gets a distinct MAC. The controller keeps its address across restarts, reordering, and removal of all strands. Segment numbers still follow the current inventory order. Malformed identity files are replaced with a warning. If the file cannot be read or saved, the bridge logs a warning and keeps a temporary address for that session.

**Upgrading from a strand-derived MAC** — Existing clients may need to rediscover the controller once. To retain a pairing, copy the `mac` field from the old server's `GET /json/info` before upgrading. With the engine stopped, create `wled_identity.json` in the data directory with that value, for example `{"mac":"a80102030405"}`. The bridge accepts 12 hexadecimal digits or six pairs separated by colons or hyphens, in either case. It ignores surrounding whitespace and leaves valid files unchanged.

The bridge uses a hard link when creating the identity file. If two processes start at once, both use the first complete file published. If the filesystem lacks hard links, you can supply the identity file in advance.

Both `POST /json` and `POST /json/state` translate segment numbers and effects against one control snapshot before sending the first command. Each command uses the captured target. DDP and Art-Net frames continue directly through the pixel input.

An entry in the `seg` array defaults to its zero-based position when it omits `id`. Repeated IDs combine into one command per strand. Later settings override earlier ones, and segment settings override global fields. Global fields also apply to untouched strands. Out-of-range segments are ignored. Numeric fields reject booleans. A verbose request (`"v": true`) reads fresh state after dispatch, including the placeholder segment when the inventory is empty.

Invalid commands return HTTP 400. A removed target returns 404, a driver I/O failure returns 502 and an inactive runtime returns 503. Dispatch stops at the first failure. Earlier writes can have completed, so refresh state before retrying.
