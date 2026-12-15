# Hue area control

A synchronous Python 3.11+ client for a Philips Hue Bridge. Pairing, fixture and area inventory, static commands and route selection use the standard library. The optional streaming extra uses [hue-entertainment](https://github.com/music-assistant/hue-entertainment) for DTLS and HueStream frames.

From the repository root, run `python -m pip install "./packages/hue-control[streaming]"`. Press the bridge link button on a trusted network, then run the following commands with the bridge's IPv4 address.

```sh
python -m hue_area_control pair 192.0.2.10
python -m hue_area_control fixtures
python -m hue_area_control list
```

The bundled module is `govee_h6870.hue_control`. Both accept `--file PATH` before the subcommand. The default is `~/.config/govee-h6870/hue-pairing.json`. Treat it as a password. Pairing trusts the initial certificate and pins it for subsequent HTTPS calls. Use a dedicated pairing per controller.

```python
from pathlib import Path
from hue_area_control import HueBridge, HueStream, Pairing

bridge = HueBridge(Pairing.load(Path.home() / ".config/govee-h6870/hue-pairing.json"))
area = bridge.area("YOUR-AREA-UUID")
bridge.set_lights(area, on=True, brightness=30)
stream = HueStream(bridge, area)
try:
    stream.open()
    stream.write([(255, 100, 0)] * len(area.channels), brightness=30)
    # Continue supplying frames in ascending channel ID order.
finally:
    stream.close()
```

Call from a worker thread and serialize access per bridge. Streams require an idle bridge. Release checks the active application ID. A static area update can partially succeed if a later light fails. Re-read the area after changing its layout.

## Individual lights

`bridge.fixtures()` returns all lights, including ones outside any area. `bridge.light_states()` reads idle color lights in one request keyed by light UUID. Each `LightState` includes power, fractional brightness, xy and the Bridge’s white temperature in mirek when valid. A valid temperature can also describe a near-white xy color. For a playback snapshot use `bridge.light_states(resolve_modes_for={fixture.id})`. One optional v1 request checks the color mode of ambiguous lights, leaving mirek unset for xy or hue/saturation. If mode lookup fails the v2 reading is retained. Streaming lights, duplicate IDs and incomplete states are omitted. Use `bridge.set_light(fixture, on=True)` for a static command. To restore a white setting on a supported light, pass `mirek=state.mirek` and omit `xy` when the snapshot has an active white temperature. For live playback choose specific fixtures marked `streamable`. Currently these must be dimmable color lights with one unambiguous single-segment renderer.

```python
from hue_area_control import FixtureRoute

lights = {light.id: light for light in bridge.fixtures()}
route = FixtureRoute(bridge)
colors = {"YOUR-LIGHT-UUID": (255, 100, 0)}
try:
    area, order = route.select([lights[key] for key in colors])
    stream = HueStream(bridge, area)
    try:
        stream.open()
        stream.write([colors[key] for key in order])
    finally:
        stream.close()
finally:
    route.close()
```

Before closing, `stream.finish(states)` can send a final native xy frame for the lights being released. Pass one `LightState` per channel in frame order or `None` for continuing channels. This best-effort step uses the version-specific encoder on hue-entertainment 0.7.0. Follow up with the direct setting after closing the stream on every SDK version.

For a delayed write, `bridge.set_light(fixture, mirek=state.mirek, expected=state)` checks the latest idle v2 reading against the supplied `LightState` before each attempt, including after rate limiting. A changed reading skips the write. Unavailable or streaming lights still raise `HueError`. The read and write are separate Bridge requests, so another controller can still intervene between them.

Selection can borrow an idle area with exactly those lights and channels. Otherwise it creates a temporary area with neutral positions. Stop the stream before selecting a different set. Only the originating route may resize or remove its own area. If the process crashes or a create response is lost, an idle temporary area may remain. Inspect it in the Hue app before removing it. Future sessions never assume ownership from the name.
