# Troubleshooting

[Documentation](README.md) / Troubleshooting

Start with one strand, one engine and a solid color. Use the Web UI before adding Home Assistant, music or another sender. A [virtual tree](STANDALONE.md#try-a-virtual-tree) lets you check the UI and rendering independently of the physical controller.

[Connection](#the-web-ui-or-integration-cannot-connect) · [Govee](#a-strand-is-missing-or-unavailable) · [Hue](#hue-lights-are-missing-or-busy) · [Playback](#the-preview-works-but-the-lights-do-not-change) · [Music](#music-or-speech-is-silent) · [Camera](#camera-access-or-mapping-fails) · [Startup](#startup-fails-after-a-configuration-change)

## The Web UI or integration cannot connect

- On the engine host, open [the engine information page](http://127.0.0.1:8099/api/info). Expect JSON. If it fails, inspect the startup log, bind address and API port. The Home Assistant app's Ingress panel expects port 8099.
- If the host can reach the API, try the engine's LAN address from the client. A host bound to `127.0.0.1` only accepts local connections. For Home Assistant, check the [engine URL](HOME_ASSISTANT.md#choose-the-engine-url) from the perspective of Core.
- If the UI opens but live updates fail, check that a reverse proxy forwards WebSocket upgrades for `/ws`, `/ws/designer` and `/ws/mapper`. Keep direct access on a trusted network.
- If TCP 80 is already in use, share the API port with `wled_port: 0` or `--wled-port 0`. To disable Virtual WLED entirely, use `wled_enabled: false` or `--no-wled`.

## A strand is missing or unavailable

1. Check power and **LAN Control** in Govee Home. Verify the current IP in your router. The engine needs a route to the strand, even if your phone can already control it.
2. Check that **H6870 LAN** appears under **Add a device**. If it doesn't, check [enabled drivers](ARCHITECTURE.md#select-built-in-drivers). If discovery misses the strand, [register its IP](USER_GUIDE.md#connect-an-h6870). A DHCP reservation helps keep that address stable.
3. Check UDP 4001 for discovery, 4002 for replies on the engine host and 4003 for commands to the strand. Discovery can fail across subnets. A static IP skips the need for discovery but status still needs the reply port. Stop any second engine or competing Govee LAN client on that host and retry.
4. Inspect `GET /api/devices` on the engine. For an H6870, `last_seen` records the latest valid reply and `reachable` tracks availability. Three missed scheduled polls mark it offline. A good reply restores availability. Idle polls run about every 15 seconds.

## Hue lights are missing or busy

- **No Hue picker.** Check that the [app imported the pairing](HUE.md#home-assistant-app) or that the [standalone process](HUE.md#start-a-hue-only-test) has the Hue extra and `WAVEFRONT_HUE_PAIRING_FILE`. A virtual demo has no Hue pairing.
- **A light is absent.** Only dimmable color lights with a verified single-channel streaming service appear. Check any configured light ID filter. If you previously controlled a whole area, [select lights again](HUE.md#upgrading-from-an-area).
- **A solid color works but streaming fails.** Stop other Entertainment sessions and try one light first. The Bridge may reject a particular combination. Check **Setup → Playback** and the [streaming limits](HUE.md#behavior-and-limits) before restarting other displays.

## The preview works but the lights do not change

The 3D view simulates your selection. To confirm output on the virtual tree, open **Setup → Advanced controls** and check the strip, or [read the current frame](API.md#try-the-api-without-hardware).

| What you see | What to do |
| --- | --- |
| **Play on lights** | Check the selected name, turn the lights on, set brightness and press the button. Use **Apply** for changes to a running animation. |
| **Preview only** | Select a display covering every output on its devices. If you intend to darken the other pixels on a strand, review the warning in [Playback](USER_GUIDE.md#play-on-lights). |
| **Manage playback** or no **Stop** button | Open **Setup → Playback** and check which session uses the lights. A closed browser tab can leave a session running. Stop only the session you mean to release. |
| Music is using these lights | Choose **Take control** on the display or space named in Control. This requests removal of that destination while the rest of the group keeps playing. To keep the destination grouped, pause music instead. |
| Wavefront cannot confirm departure | Check group membership in Music Assistant. Control has returned locally. A group change, connection loss or timeout can prevent confirmation. |
| A sender keeps transmitting after Take control | Wavefront ignores that [one-way input](USER_GUIDE.md#take-control-from-a-one-way-sender) locally. Stop sending to the affected outputs for three seconds for DDP or Art-Net, or 2.5 seconds for automatic audio, before restarting the sender. |
| The owner changed or an action returned 409 | Refresh and check the destination and its available actions before sending a new command. Do not reuse a guard from the old session. |
| A saved layout changed but the animation didn't | Stop and restart the session. A running session keeps the positions it started with. |
| **Effect unavailable** in Saved | The original preset may have changed or been removed. Select the current effect and [save a new look](USER_GUIDE.md#save-a-look). Browser looks stay in the browser that created them. |

If a fixed layout or space works in Wavefront but has no Home Assistant entity, check [which targets create entities](HOME_ASSISTANT.md#entities).

## A command succeeded but the lights look wrong

Stop any other controller, including direct CLI scripts. Choose **Off (Manual)** on the strand under **Setup → Advanced controls → Music & External Sync**, turn it on and send one solid color. Wait for readback before changing another setting.

Compare the requested fields in [the device inventory](http://127.0.0.1:8099/api/devices) with `reported_state` and its timestamp. A successful UDP send only confirms that the host sent a packet. A stale reply can show the previous color even when brightness has already changed. A display can also have [partial success](API.md#command-delivery).

The first check runs roughly 200 ms after a command, with up to two follow-ups after 350 and 750 ms. The engine can send a single correction in [specific cases](ARCHITECTURE.md#state-updates) when fresh replies confirm the old value. Missing replies alone don't trigger it. If the mismatch persists, check connectivity and try once with just that strand selected.

## A stream stutters, takes over or lights the wrong pixels

- Lower **Stream FPS** and try one strand with **3D: Double Helix**. Check the host load and Wi-Fi quality. Compare it with an onboard scene, which plays on the controller.
- Check the active source and [input priority](USER_GUIDE.md#choose-a-live-input) on each member. Stop competing senders. A display preference alone won't block direct pixels.
- For DDP and Art-Net, check the destination is the engine host, the UDP listener is enabled and the sender matches [segment order](USER_GUIDE.md#connect-an-external-sender). Use 250 logical pixels per H6870.
- If a WLED client lost its pairing after an upgrade, check [Virtual WLED identity](ARCHITECTURE.md#virtual-wled) and the engine's data directory.

## Music or speech is silent

If only the tree reacts after a restart, open **Setup → Music Assistant**. If your space is connected but idle, check which display the speaker is using in Music Assistant. Select the space again if the speaker reverted to the original whole-engine display. A saved pairing and a speaker assignment are separate settings.

In Music Assistant 2.11.0rc6, [Sendspin visualizers are session-only](https://github.com/music-assistant/server/blob/2.11.0rc6/music_assistant/providers/sendspin/player.py#L3792-L3799). Music Assistant [unregisters the player when it disconnects](https://github.com/music-assistant/server/blob/2.11.0rc6/music_assistant/providers/sendspin/provider.py#L2485-L2499). After an engine restart, wait for the destination to reconnect, then check its speaker assignment during playback before changing pairing or recreating a space.

Check the [Sendspin destination and input permissions](USER_GUIDE.md#sync-a-display-or-space-to-music), the address of the Music Assistant host and the speaker group. Play music through that group and check that the engine receives audio. If speech plays without animation, check that the selected speaker sends audio to the [original whole-engine client](USER_GUIDE.md#use-the-original-whole-engine-connection). If the Web UI has no speaker or voice choices outside the Home Assistant app, use the [integration action](HOME_ASSISTANT.md#talking-tree).

## Camera access or mapping fails

Use HTTPS on a phone and grant camera permission. Choose a physical target. Avoid reflections, frame the whole tree and move slowly enough to overlap views. For a difficult layout try [fixed camera angles](MAPPING.md#capture-from-fixed-angles). Check the [scan indicators](MAPPING.md#read-the-scan-results) and [export the current map](MAPPING.md#export-or-reset-a-map) before clearing it.

If **Scan with phone** is missing on a bulb, use [manual placement](MAPPING.md#place-individual-lights). For **Scan space**, include a reference display with measurable height and check the [channel and visibility requirements](MAPPING.md#scan-displays-together).

## Startup fails after a configuration change

Check the logged data directory and the [configuration precedence](STANDALONE.md#configuration-and-upgrades). If the virtual example tries to load an H6870 or Hue driver, check for leftover `WAVEFRONT_*`, `H6870_*` or `GOVEE_H6870_IP` variables.

Restore any driver required by saved or configured devices. The engine checks the whole inventory before opening outputs. `--no-discover` skips startup discovery and still loads saved devices. Use an empty data directory for isolated tests. Back up the [original directory](ARCHITECTURE.md#runtime-and-storage) before editing or moving anything.

## Report a problem

[Search existing issues](https://github.com/justinmahood/wavefront/issues) first. Include the app version or commit, installation method, driver, number of strands, active source, steps to reproduce, observed behavior and relevant log lines with timestamps. Remove tokens, private addresses, hardware IDs and personal messages. Don't upload the data directory or pairing files.
