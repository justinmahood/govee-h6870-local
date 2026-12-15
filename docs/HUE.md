# Philips Hue Bridge

[Documentation](README.md) / Philips Hue

This experimental driver makes **one existing Entertainment area** a display in the Home Assistant app or standalone server. Use the color bulbs and compatible strips already in the area. Pairing and discovery leave the area definition and lights untouched. The first light command or live input changes the lights.

## How many pixels do I have?

Each Entertainment channel supplies one position and receives one RGB value. A bulb usually occupies one point. A strip can supply several if the bridge exposes separate segments. For instance, two single-channel bulbs and a three-channel strip form a five-pixel area. Use the reported count when sending external frames.

The [engine](ARCHITECTURE.md#managed-devices) uses those positions for effects and previews. You can group the whole area with a virtual display or an H6870 tree. The area remains a single device for power, brightness and static color. For a static command, each physical light gets one update, including a strip with multiple channels. A failure partway through the command can leave some lights updated.

## Pair once

1. Follow the [standalone installation](STANDALONE.md#install-from-a-checkout). With the virtual environment active, run `python -m pip install ".[server,hue]"` in the checkout.
2. Find your bridge's IPv4 address in the Hue app or your router. Use a trusted network and verify the address. Pairing trusts the first certificate it sees.
3. Press the bridge link button. Run these commands with your bridge IP in place of the example.

```sh
python -m govee_h6870.hue_control pair 192.0.2.10
python -m govee_h6870.hue_control list
```

The second command lists area UUIDs, names, channel counts and stream status. Keep your existing test area. If the list is empty, create an Entertainment area in the Hue app. Stop any Hue Sync session before testing.

The default pairing file is `~/.config/govee-h6870/hue-pairing.json`. It contains keys that can control the bridge. Keep it private and outside the repository. Use a dedicated key for each controller. To choose another location, put `--file PATH` before both subcommands. The client refuses to overwrite a pairing file or send saved credentials after a certificate change.

## Home Assistant app

Wavefront Engine 0.3.5 includes Hue streaming. If the app already has a pairing under `/data/hue`, upgrade normally. The app reuses that pairing and area. No button press or import is required.

For a new pairing, run [Pair once](#pair-once) on a trusted computer on the same LAN. Stop the Wavefront app before transferring the files. Leave the bridge and area out of the app options.

1. In the app's configuration share, find the folder ending in `_govee_h6870_engine` under `addon_configs`. The local install uses `local_govee_h6870_engine`. Create a private directory named `.hue-provision` inside it.
2. Copy the pairing file into that directory as `hue-pairing.json`. Create a plain text file named `area-id` beside it containing just the Entertainment area UUID printed by `list`.
3. Start Wavefront. It reads the two files from the read-only mount at `/config/.hue-provision` and saves a private copy under `/data/hue`. Look for the area in **Setup**. If automatic discovery is off, run discovery from **Setup → Devices & maps**.
4. Once the area appears, remove the transfer directory from the configuration share. Keep the original pairing and any backups private. Restarting the app now uses only the saved copy.

If either transfer file is missing or invalid, the log warns that setup was skipped. Correct both files and restart. A later transfer cannot overwrite a saved pairing. If the saved files are damaged, restore the app backup before starting again.

## Start a Hue-only test

Use a fresh data directory to keep the test separate from other installations. In a POSIX shell, clear existing device overrides and paste an actual area UUID from the list.

```sh
unset H6870_IP GOVEE_H6870_IP
export H6870_HUE_PAIRING_FILE="$HOME/.config/govee-h6870/hue-pairing.json"
export H6870_HUE_AREA_ID="replace-with-the-area-uuid"
govee-h6870-server --host 127.0.0.1 --config ./hue-test/options.json \
  --data-dir ./hue-test --builtin-drivers none --no-sendspin --no-wled \
  --ddp-port 0 --artnet-port 0
```

Open [the local UI](http://127.0.0.1:8099). The area should appear under its Hue name after startup discovery. If you disabled startup discovery, use **Discover devices** or send `POST /api/discover` with `{"driver":"hue_area"}`. The server reads the selected area from the paired bridge. HTTP clients cannot supply another address, key or area.

1. Check the point count and positions under **Setup → Devices & maps**. Several channels can share one position. A spatial effect can then give them the same color even though each channel is independently addressable. Use [Scan with phone](USER_GUIDE.md#scan-an-area-with-your-phone) for areas with eight or more directly visible channels, or [place individual lights](USER_GUIDE.md#place-individual-lights).
2. Set a low brightness and a solid color. Confirm that only the selected lights respond.
3. Start a slow animation, then stop it. Verify the solid color returns, power off, and check that `list` reports the area idle.

The first animation can take several seconds to start while the engine opens the Entertainment session. The driver reuses that connection for subsequent frames. Stopping an effect restores the engine's solid color. If you want to restore a particular Hue scene afterward, save it in the Hue app before testing.

To mix devices, omit `--builtin-drivers none` and use the same two environment variables. Enable external inputs only when you're ready to let them drive the lights. For embedding, pass an application `DriverRegistry`, a paired `HueBridge` and the area UUID to [`register_hue_area`](../govee_h6870/hue.py) before constructing the runtime.

## Behavior and limits

- With `hue-entertainment` 0.7.0 the driver handles both final handshake records arriving together. That avoids an extra three-second wait on bridges that combine them. Other versions use the SDK's normal sender. A fresh stream still checks the bridge and opens a new session.
- Static commands use local HTTPS. Animations and live input use [Hue Entertainment](https://developers.meethue.com/new-hue-api/) over DTLS. An active session reuses the sender for subsequent frames. The driver checks for a busy bridge before starting and checks the active application before sending a stop command.
- After saving **Light positions**, restart any manually started display or space session to use the new layout. Direct device streams pick up saved positions immediately. Restart the server to import changes made in the Hue app. The engine matches saved positions by service and segment, so a channel number or name change alone preserves them. Choose **Restore defaults** to use the imported positions again. If the Bridge supplies ambiguous or missing output identities, the map is read-only.
- Saved devices need their original driver configuration and a reachable bridge on startup. To switch areas, remove the old device before changing the environment variables or use a fresh data directory.
- A certificate mismatch requires verifying the device and pairing again to a new file. If the bridge IP changes, verify its new address and update only the `host` in your private file. Keep the pinned fingerprint.
- The UI reports the engine's requested state. The driver does not yet support aggregate bulb readback, white-temperature control, Hue scene selection or individual bulb registration.

[Standalone client library](../packages/hue-control/README.md) · [Engine API](API.md) · [Live inputs](USER_GUIDE.md#choose-a-live-input)
