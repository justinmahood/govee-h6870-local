# Govee H6870 control

Control a strand directly over the local network with Python 3.11 or later. LAN discovery, commands, streaming packets and the 161 onboard scenes use only the standard library. Bluetooth is optional.

From this directory, install with `python -m pip install .` or `python -m pip install ".[ble]"` for the encrypted Bluetooth client in `govee_h6870_control.ble`.

## Play a scene

Enable LAN control on the strand and stop any other process streaming frames to it. Replace the example address with the controller's IP.

```python
from govee_h6870_control import GoveeLanClient, SceneCatalog, build_scene_frames

scene = SceneCatalog().find("Classic Christmas")
if scene is None:
    raise LookupError("Scene unavailable")
frames = build_scene_frames(scene)

with GoveeLanClient("192.168.1.50") as client:
    client.set_power(True)
    client.send_pt_real(frames)
```

Use `discover()` to list LAN devices. `resolve_device_ip()` accepts an explicit address, then checks `GOVEE_H6870_IP`, a local `.env`, and finally LAN discovery.

The built-in `PALETTES` mapping and its color tuples are read-only. To customize a scene, edit a copy such as `colors = list(PALETTES["Aurora"])` and pass it to `build_scene_frames(scene, colors=colors)`.

## Stream RGB frames

Each input frame has 250 RGB tuples in physical order. The H6870 accepts 243 Razer pixels, so the mapping averages the seven pairs that share a pixel. The caller controls timing and releases streaming mode when finished.

```python
from govee_h6870_control import GoveeLanClient, map_250_to_243

def stream(ip, timed_frames):
    with GoveeLanClient(ip) as client:
        client.razer_arm(True)
        try:
            for frame in timed_frames:
                client.razer_colors(map_250_to_243(frame))
        finally:
            client.razer_arm(False)
```

For offline use, `build_razer_frame(map_250_to_243(frame))` returns the encoded bytes. `razer_index_to_physical_250(index)` gives the physical LEDs associated with a Razer pixel.
