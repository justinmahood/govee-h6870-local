# Hue area control

A synchronous Python 3.11+ client for an existing Philips Hue Bridge Entertainment area. Pairing, area inventory and static light commands use the standard library. The optional streaming extra uses [hue-entertainment](https://github.com/music-assistant/hue-entertainment) for DTLS and HueStream frames.

From the repository root, run `python -m pip install "./packages/hue-control[streaming]"`. Press the bridge link button on a trusted network, then run the following commands with the bridge's IPv4 address.

```sh
python -m hue_area_control pair 192.0.2.10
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

Call from a worker thread and serialize access per area. Streams require an idle bridge. Release checks the active application ID. A static update can partially succeed if a later light fails. Re-read the area after changing its layout. This client never creates or deletes areas.
