# Extend Wavefront

[Documentation](README.md) / Drivers and effects

A **driver** turns an ordered list of RGB colors into commands for one controller. An **effect** turns positions and time into that list of colors. Wavefront routes each color to the right device. You can add a controller without rewriting any effects, or write one effect for a room full of different controllers.

| What you want to do | Where to start |
| --- | --- |
| Connect new lights | [Register a driver](#add-a-driver) in a Python host and [describe the physical outputs](#give-the-lights-positions). |
| Create and share an effect without code | [Import a preset in Effect Designer](#build-an-effect-in-designer) and edit the layers. |
| Invent a new pattern | [Write a 2D or 3D renderer](#write-a-2d-or-3d-effect) and test it in memory. |
| Make that renderer selectable in Control | [Add it to the built-in effect catalog](#add-an-effect-to-the-picker) in a source checkout. |

## Choose an integration point

Decide who controls the display and who produces the pixels. The same effect can run under direct control or as a Music Assistant destination. The engine checks ownership for every device in the selected display or space.

| Goal | Implementation path | Regression to preserve |
|---|---|---|
| Add a passive audio feed | [Register the provider](PYTHON.md#register-an-audio-input) before starting the runtime. Open one producer with `audio_input(id)`. Bind a compatible effect with `inputs={"audio": id}`. | [Switch providers](../tests/test_input_providers.py) without replacing playback or letting old samples through. |
| Let a controller temporarily direct a display or space | For a targeted audio session, adapt explicit activity to [`target_audio_input`](PYTHON.md#coordinate-music-across-displays). Keep connection and group checks in the adapter. | [Reclaim](../tests/test_sendspin_targets.py) must survive queued frames, a failed leave and a changed group. |
| Accept finished RGB frames | Decode the protocol in the bridge. Use [`pixel_input()`](PYTHON.md#supply-rgb-frames) and pin each device registration. DDP and Art-Net share one receiver input. | [Pixel delivery](../tests/test_runtime_pixels.py) must respect device order, removal and replacement. |
| Extend native animation or timed composition | Bind an internal [program](../packages/engine/src/wavefront_engine/engine/programs.py) to existing geometry and sample it on the [shared timeline](../packages/engine/src/wavefront_engine/engine/delivery.py). The timed show is a test fixture. There is no public show file format or scheduler. | [Interrupt the show](../tests/test_program_playback.py) during a crossfade. Rejoin at the current tick or stay stopped after expiry. |
| Drive a new kind of hardware | [Register a driver](#add-a-driver). Keep device addressing, streaming and native restoration behind its interface. | [Run the reusable checks](../tests/driver_contract.py), [exercise registration](../tests/test_runtime_drivers.py) and repeat the mixed-device show with a slow output. |

For an API client, follow the [guarded control contract](API.md#guarding-edits-and-stop). Read the actions on the observed owner before offering Stop or Take control. A rendering label such as Bass Pulse cannot tell you which action is valid.

## Try the Python examples

From the root of a [checkout](STANDALONE.md#install-from-a-checkout) with a Python 3.11+ virtual environment active, install the application in editable mode. This lets the server pick up your source changes on restart.

```bash
python -m pip install -e ".[server]"
python examples/rgb_output.py
python examples/custom_effects.py
```

Both examples run without hardware or a running server. They also work with the [standalone engine and renderer](PYTHON.md#run-a-virtual-engine).

## Add a driver

Start with [`examples/rgb_output.py`](../examples/rgb_output.py). It registers a five-pixel strip, sets RGB to `(20, 40, 60)` at 50% brightness and checks the bytes written to an in-memory stream. [Run the example](#try-the-python-examples) and look for `desk displayed 5 pixels with RGB (10, 20, 30)`.

Use `DeviceDriver` when the engine should manage the lights. If your own program handles power, timing and connections and only needs to receive frames, the smaller [`FrameOutput` interface](../packages/rendering/README.md#connect-an-output) is enough.

### Adapt the output

1. **Open the connection in `create_strip(config)`.** Keep the `BytesIO` example as a test. In your application, open the controller's transport and return a fresh driver for each device. Release anything you opened if construction fails. After the factory returns, the engine calls `close()` on shutdown.
2. **Declare the logical pixel count** in `DeviceCapabilities`. One individually controlled lamp counts as one pixel. Advertise optional features such as white temperature, status or calibration only when you implement them.
3. **Implement the synchronous [`DeviceDriver` methods](../packages/engine/src/wavefront_engine/devices.py).** Handle power, brightness and solid RGB. A solid color must leave streaming mode and turn the lights on. Use `ensure_stream` to prepare the controller, `write_frame` to send colors and `stop_stream` to release the session.
4. **Adapt `_display` to your protocol.** Validate the frame length with `check_frame_size`, honor `reverse` once and translate logical colors into wire order. For example, a GRB controller needs the green byte first. Keep that conversion in the driver so previews and effects always use RGB.

### Register the factory

Inside `main()` in the example, replace the registry setup with the following to keep the installed built-in drivers and declare a **Pixels** field for the server. Import `DriverOption` alongside `DriverRegistry`.

```python
registry = DriverRegistry()
registry.register(
    "rgb_stream", create_strip, label="RGB strip", validate=validate_strip,
    options=[DriverOption("pixels", "Pixels", "integer", minimum=1, maximum=4096)],
)
```

Register the factory **before** creating the host. Its name selects the driver, while `device_id` identifies one physical device. Keep `validate_strip(config)` free of I/O. The engine validates saved options before opening connections and stores them in plain text, so keep credentials in the host.

- **Embedded engine.** Start `EngineRuntime(config, drivers=registry)`. The example calls `await engine.add_device({"driver": "rgb_stream", "device_id": "desk", "options": {"pixels": 5}})`.
- **Web UI.** Start the server with `create_app(config, drivers=registry)`. Follow the [runnable panel server example](../apps/server/README.md#register-a-custom-driver), check `GET /api/drivers` and open **Setup → Add lights**. Choose **Other devices** if the Hue picker opens.

Supply the same registry on every restart. A saved device selects a registered factory by name. Saving JSON or installing the Home Assistant integration cannot load Python driver code.

### Give the lights positions

For a 2×2 wall panel wired in a zigzag, the first row runs left to right and the second runs right to left. Inside a four-pixel driver's constructor, use `DeviceCapabilities` and `DisplayLayout` from `wavefront.engine`. List the points and permanent connector IDs in physical order before reversal.

```python
layout = DisplayLayout(
    "area",
    points=((-1, 0, 0), (1, 0, 0), (1, 0, 1), (-1, 0, 1)),
    output_ids=("port_a", "port_b", "port_c", "port_d"),
    labels=("Lower left", "Lower right", "Upper right", "Upper left"),
)
self.capabilities = DeviceCapabilities(pixel_count=4, display_layout=layout)
```

To test this layout in a copy of `rgb_output.py`, import `DisplayLayout` alongside `DeviceCapabilities`, replace the `self.capabilities` assignment with the block above and change both the requested pixel count and the byte assertion from 5 to 4.

Stable IDs let users [edit positions](MAPPING.md#place-individual-lights) and [combine individual outputs with other devices](PYTHON.md#bind-a-logical-display). Keep each ID tied to the same output when a label, position or channel order changes. Without IDs, the whole device can still join a space.

Check a solid color, an asymmetric frame, reversal, brightness changes and cleanup with a fake transport. [The RGB driver tests](../tests/test_external_driver.py) cover these cases. For more features, see [driver capabilities](ARCHITECTURE.md#managed-devices) and [device discovery](ARCHITECTURE.md#discover-devices).

## Build an effect in Designer

Select a device or whole-device assembly, then choose **Create → Open Effect Designer → Import**. Paste this preset to send two bands of color up a display.

```json
{
  "name": "Rising Tide",
  "category": "stream",
  "palette": "Aurora",
  "layers": [
    {
      "generator": "wave", "axis": "z", "opacity": 1,
      "params": {"frequency": 2, "speed": 0.4}
    }
  ]
}
```

Change **Axis** from `z` to `index`. The bands now follow the wiring order instead of the height of each light. Try `spiral` on a tree. Choose **Save Preset** to find it under **Control → Saved**, or **Export** to share the JSON. See [layers, blending and audio modulation](PRESETS.md#try-a-starter-template). To keep just the colors and speed of an existing effect, [save a look](USER_GUIDE.md#save-a-look).

## Write a 2D or 3D effect

[Run `examples/custom_effects.py`](#try-the-python-examples) to compare two effects. They use the same moving colors. Only the calculation of each light's offset changes. X goes left to right, Y goes back to front and Z goes up. X and Y range from −1 to 1 and Z from 0 to 1 in a [local layout](SPATIAL.md#start-with-a-single-display).

The [complete example](../examples/custom_effects.py) includes the imports. Each function takes the points in output order and two callbacks for the current speed and palette. It returns a function that draws one frame at a time.

### 2D diagonal sweep

Project the lights onto an upright wall by using X and Z. For a floor, use X and Y instead.

```python
def diagonal(points, get_speed, get_pal):
    offsets = [x + z - 0.5 for x, _y, z in points]
    return _moving_bands(offsets, get_speed, get_pal)
```

### 3D spherical ripple

Use distance from the center in all three dimensions. Lights the same distance away change together, even on different controllers.

```python
def ripple(points, get_speed, get_pal):
    offsets = [math.dist(point, (0, 0, 0.5)) for point in points]
    return _moving_bands(offsets, get_speed, get_pal)
```

The example places one light at the center and three more half a unit to the right, up and forward. At zero seconds, look at the last light.

| Effect | Center | Right | Up | Forward |
| --- | --- | --- | --- | --- |
| Diagonal sweep | Blue | Orange | Orange | Blue |
| Spherical ripple | Blue | Orange | Orange | Orange |

The forward light lines up with the center in the wall view. In 3D it sits on the same shell as the right and upper lights.

### Render each frame

Both functions build a renderer once per layout. This shared helper returns a function you call with elapsed seconds, such as `render(0.5)`. It advances the colors using the time since the previous frame, so changing the speed keeps the bands in place.

```python
def _moving_bands(offsets, get_speed, get_pal):
    phase = previous = 0.0

    def render(t):
        nonlocal phase, previous
        phase = (phase + (t - previous) * get_speed() / 100) % 1.0
        previous = t
        palette = get_pal()
        return [lerp_palette(palette, offset - phase) for offset in offsets]

    return render
```

- Read `get_speed()` (0–100) and `get_pal()` each frame so changes take effect during playback. `lerp_palette` blends the colors and supplies a rainbow for an empty palette.
- Return one `(red, green, blue)` tuple per point **in input order**, with integer channels from 0 to 255. Return `[]` for no points. Leave device routing, reversal and I/O to the engine and drivers.
- A new spatial effect gets [normalized coordinates](../packages/rendering/src/rendering/geometry.py) for the selected displays together. The special [Wave effect](SPATIAL.md#placement-in-a-space) uses meters. Avoid interpreting a normalized offset as a physical distance.

### Send your effect to the example driver

An application can feed its own frames to [`engine.pixel_input()`](PYTHON.md#supply-rgb-frames) without changing the catalog. Each target represents one device. In the original five-pixel [`rgb_output.py`](../examples/rgb_output.py), insert this block just after the `print` inside `main()`, at the same indentation. Run `python examples/rgb_output.py` again.

```python
from custom_effects import ripple

async with engine.pixel_input() as pixels:
    target, = pixels.targets()
    points = [(0, i / target.pixel_count, 0.5) for i in range(target.pixel_count)]
    render = ripple(points, lambda: 50, lambda: [])
    for tick in range(30):
        await pixels.push(target, render(tick / 30))
        await asyncio.sleep(1 / 30)
    print(list(output.getvalue()[-3 * target.pixel_count:]))
```

The last line shows 15 bytes, three per light. Change `ripple` to `diagonal` in the import and the builder call. The lights differ only in depth, so the ripple gives them different colors and the diagonal sweep gives all five the same color. For playback across a virtual display or space, add the effect to the picker so the engine handles the shared clock and routing.

## Add an effect to the picker

The built-in catalog is assembled when the engine imports the renderer. Adding Python code to **Control → Effects** requires a source change. For effects users can import into a running installation, [share a Designer preset](#build-an-effect-in-designer).

1. In [`packages/rendering/src/rendering/spatial.py`](../packages/rendering/src/rendering/spatial.py), copy `diagonal`, `ripple` and `_moving_bands` from the [example](../examples/custom_effects.py) above `STREAM_EFFECTS`. The module already has `math` and `lerp_palette`.
2. Add these two entries **inside** the existing `STREAM_EFFECTS` dictionary. Pass the functions themselves.

   ```python
   "3D: Diagonal Sweep": diagonal,
   "3D: Spherical Ripple": ripple,
   ```

   The picker groups both position-based effects under **Spatial**, including the flat projection. For a pattern that follows wiring order, calculate offsets by index with `[i / len(points) for i in range(len(points))]` and use a name like `Stream: Chase` to appear under **Along the strand**. The picker hides these prefixes. Use the full names in [API playback requests](API.md#play-one-display).

3. Run the [rendering tests](../tests/test_rendering.py) and start the server with the [virtual tree configuration](STANDALONE.md#try-a-virtual-tree) from the editable installation.

   ```bash
   python -m unittest discover -s tests -p 'test_rendering.py'
   wavefront-server --config examples/virtual-tree.json
   ```

4. In **Control → Effects → All effects**, try **Diagonal Sweep** and **Spherical Ripple** on **Living room tree**. Rotate the preview to compare the flat bands with the expanding shells. If a name is missing, check `preview_effects` in [the display catalog](API.md#logical-displays) and confirm the server restarted from the edited checkout.
