# Philips Hue Bridge

[Documentation](README.md) / Philips Hue

Pair the Bridge once. Then choose **Setup → Add lights** in Wavefront to select color bulbs and single-channel strips by name. You can start with one lamp and build up to a display or a space that also includes your tree. Pairing and listing lights leave light states unchanged.

## Choose individual lights

1. Open **Setup → Add lights**. A paired Bridge shows eligible Philips Hue lights. Search by name. Lights already added are marked **Added**.
2. Tap the lights you want. Leave them separate for individual point displays. To create one display, tap them in spatial order, check **Combine into one display** and enter a name. Wavefront starts with a simple row in the order you tapped.
3. Choose **Add lights** or **Create display**. Use **Setup → Your displays** to edit the layout. You can [combine lights later](USER_GUIDE.md#build-a-display) or use **New space** to coordinate several displays.
4. Test a solid color at low brightness, then try a slow animation. Only the participating lights should change. New Hue lights accept directed Sendspin playback for their displays and spaces. To change automatic input, open **Setup → Advanced controls**.

Each selected light is a point with one RGB value. The picker requires dimming, color and a verified single-channel streaming service. Lights with conflicting device references and multi-segment strips are excluded. The [standalone client](../packages/hue-control/README.md) can also list and control static lights.

## Upgrading from an area

The paired server reuses your key. The old `area-id` file and `H6870_HUE_AREA_ID` setting no longer select lights. On first import Wavefront leaves the original JSON files untouched and saves the upgraded inventory in `inventory.sqlite3`. It retires whole-area devices, removes their direct references from displays and spaces, and drops displays with no members and spaces with fewer than two displays.

Choose lights again in Setup. Wavefront leaves saved displays alone. A saved display that used old area outputs will show missing lights until you replace them. Recreate any affected Music Assistant destinations. Existing Hue app areas stay on the Bridge.

## Pair once

If the app already has a pairing in `/data/hue`, skip pairing and import. For a new installation, follow the [standalone installation](STANDALONE.md#install-from-a-checkout) on a trusted computer on the same network. With the virtual environment active, run `python -m pip install ".[server,hue]"` in the checkout.

Find the Bridge IPv4 address in the Hue app or router. Verify it before the first connection, which pins the Bridge certificate. Press the Bridge link button, then run this command with the actual address.

```sh
python -m govee_h6870.hue_control pair 192.0.2.10
```

The default pairing file is `~/.config/govee-h6870/hue-pairing.json`. Keep it and backups private and outside the repository. Use a dedicated key per controller. The client refuses to overwrite an existing file or send credentials after a certificate change. If the address changes, verify the Bridge and update only `host` in the private file.

## Home Assistant app

1. Stop Wavefront before transferring credentials. Under `addon_configs`, locate the folder ending in `_govee_h6870_engine`. For a local install this is `local_govee_h6870_engine`.
2. Create a private directory called `.hue-provision` inside it. Copy just `hue-pairing.json` there. Keep keys out of the app options.
3. Start Wavefront. The app imports the key once into `/data/hue`. Open **Setup → Add lights** to verify that you can see the lights. Remove the transfer directory from the configuration share.

A later transfer cannot replace a saved pairing. If the saved pairing is damaged, restore the app backup.

## Start a Hue-only test

Use a fresh data directory on a trusted network. The direct server accepts unauthenticated commands. This example disables automatic inputs and listens locally.

```sh
unset H6870_IP GOVEE_H6870_IP H6870_HUE_AREA_ID H6870_HUE_LIGHT_IDS
export H6870_HUE_PAIRING_FILE="$HOME/.config/govee-h6870/hue-pairing.json"
govee-h6870-server --host 127.0.0.1 --config ./hue-test/options.json \
  --data-dir ./hue-test --builtin-drivers none --no-sendspin --no-wled \
  --ddp-port 0 --artnet-port 0
```

Open [the local UI](http://127.0.0.1:8099) and [select lights](#choose-individual-lights). To mix devices, omit `--builtin-drivers none`. Enable external inputs when you're ready to let them drive the lights.

For unattended installations, `python -m govee_h6870.hue_control fixtures` lists light IDs and capabilities. An optional comma-separated `H6870_HUE_LIGHT_IDS` or one ID per line in a provisioned `light-ids` file limits the available lights and enables automatic registration during discovery. Remove saved devices before excluding them from that list. For Python embedding, use [`register_hue_fixtures`](../govee_h6870/hue.py).

## Behavior and limits

Power, brightness and solid color use local HTTPS. Starting an animation or live input can take a few seconds. Wavefront checks whether another controller is streaming, then borrows an idle Entertainment area only if the exact lights and channels match. Otherwise it creates a temporary area named `Wavefront …`. The Bridge decides which combinations it can stream. All participating Hue lights share one connection. Changes to the active set can briefly reconnect the other Hue lights. If the Bridge refuses to include a new display, Wavefront tries to reopen the previous set. If recovery also fails, check **Setup → Playback** before restarting the affected displays.

With the tested Hue streaming library (0.7.0), Wavefront ends playback by sending the saved colors to the departing lights for about a quarter second. This keeps a bulb from holding the last animation frame when the Bridge already shows the requested color in its cache. Wavefront then paces direct restoration commands separately from the animation stream. It retries a rate-limited light command up to twice, checking each time that the light is still available for direct control.

The driver removes its own temporary area on normal shutdown. It leaves externally edited areas alone. A crash or lost create response can leave an idle area. Inspect it in the Hue app before removing it.

Wavefront reads the Bridge when it starts and checks idle lights about every two seconds. Switch a light or change its brightness in the Hue app and Wavefront follows. Color swatches approximate the Bridge’s color in RGB. Reachability reflects the Bridge’s ability to report an idle light, so a physically disconnected bulb can still show its last state. If the Bridge is offline, other displays can start and Hue reads resume automatically when it returns.

Before playback, Wavefront takes a fresh snapshot of each participating light’s power, brightness and color or white temperature. For near-white colors, the Bridge can report both a color and a valid white temperature. Wavefront checks the Bridge’s color mode once for the joining lights to preserve that choice. If the optional mode lookup is unavailable, it uses the valid white temperature, which can shift the RGB swatch slightly. A missing or busy light blocks acquisition. While an animation runs, the app keeps its last static reading separate from the effect. Stopping restores each light individually, including lights that were off. Brightness changes made in Wavefront during playback carry through. A direct power-off or color command takes precedence over restoration.

Some bulbs can stay in color mode even when the Bridge initially reports that warm or cool white was restored. For lights that were on in white-temperature mode, Wavefront repeats just the temperature once during an idle check 7–15 seconds after release. You can start another effect immediately. A new Wavefront command, another stream, a missing reading or a different light setting cancels the follow-up. There is one exception. During this short window, choosing virtually the same white in XY mode in another app can look like the final animation frame and switch back to temperature mode.

Snapshots live in memory. A crash or a Bridge outage during release can prevent restoration. Wavefront restores static settings only. Hue scenes and dynamic effects do not resume. The Wavefront controls still offer RGB for these lights.

[Standalone client library](../packages/hue-control/README.md) · [Engine API](API.md) · [Live inputs](USER_GUIDE.md#choose-a-live-input)
