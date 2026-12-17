# Use the lights

[Documentation](README.md) / Web UI

Open Wavefront through [Home Assistant](HOME_ASSISTANT.md) or the [standalone server](STANDALONE.md). If you're running the virtual demo, go straight to [your first effect](#control-a-display).

[Connect lights](#connect-an-h6870) · [Play effects](#control-a-display) · [Save a look](#save-a-look) · [Build a display](#build-a-display) · [Mapping](MAPPING.md) · [Arrange a space](#arrange-a-space) · [Music](#sync-a-display-or-space-to-music) · [External senders](#connect-an-external-sender)

## Find your way around

Tap the name at the top of **Control** to choose a display or saved space. **Music** and **Create** follow your choice. This browser remembers it. **Setup** lets you edit layouts without changing the playback selection.

| You have | Wavefront calls it | Example |
| --- | --- | --- |
| One connection to a light or controller | A **device** | A single Hue bulb, virtual strand or H6870 |
| Lights you want to treat as one object | A **display** | A Govee strand and two Hue lamps mapped together as **Bookcase** |
| Displays you want to coordinate | A **space** | **Living room**, with the bookcase and other displays placed in meters |

Each device gets a display automatically. A **virtual display** is a layout you define in software. It can control real lights from several manufacturers. A **Virtual RGB device** simulates lights for testing.

**Setup → Advanced controls** opens a second set of tabs for device settings, onboard scenes, speech and sync. Its **Control** tab acts directly on the device or display named in the top bar. Check that name before sending commands, especially if you came from a space or partial layout. Use **← Wavefront** to return.

## Connect your lights

If you have a Hue Bridge, [pair it and select lamps](HUE.md). For a strand or virtual tree, use the device form below.

### Connect an H6870

1. Enable **LAN Control** for the strand in Govee Home. Stop other controllers sending it commands. If the strand already appears in Wavefront, skip to step 3.
2. Open **Setup → Add lights**. If you see the Hue picker, select **Other devices**. Use **Discover LAN** in the top bar. To add by IP, choose **H6870 LAN** under **Add a device**, enter the strand's IPv4 address and select **Add Device**.
3. Return to **Wavefront → Control**. Select the strand by name, turn it on and lower the brightness. Choose **Color**, pick a swatch and tap **Set color**. The whole strand should match.
4. For white light, open **Setup → Advanced controls**, set **White Temperature** between 2000 and 9000 K and choose **Apply White**. If another source takes over, [switch the strand to manual](#choose-a-live-input) while testing.

[Strand missing or unavailable?](TROUBLESHOOTING.md#a-strand-is-missing-or-unavailable)

### Add a virtual tree

Choose **Setup → Add lights → Virtual RGB**. If the Hue picker opens, choose **Other devices** first. Set **Pixels** to **500**, enter a name and select **Add Device**. Return to **Wavefront** and choose the new display. A virtual device supports 1–4096 RGB pixels, animations, Designer and spaces. It has no camera calibration, white temperature or onboard scenes.

### Other drivers

**Add a device** lists the drivers enabled by the host. For an [application driver](../apps/server/README.md#register-a-custom-driver), supply the stable device ID and options it requests. Options are stored in plain text. Keep credentials out of the form. With multiple discovery providers, **Scan selected driver** scans one and **Discover devices** scans all.

## Control a display

1. Select a display in **Control**. Choose **Effects → Wave** or search **All effects**. Drag the preview to rotate it. The pause icon freezes only the preview.
2. Turn the lights on and choose **Play on lights**. While the effect runs, preview a different effect or change its settings. Tap **Apply** to update the running session.
3. Choose **Stop** to end that session. Closing the page leaves playback running. Open the same display again to adjust or stop it, even from a different browser. For temporary selections use **Setup → Playback → Stop live**.

**Control** also follows effects started from Home Assistant. The status by the display name shows what is running while you preview another effect. Other clients can change the running effect without discarding your unapplied preview. To switch from a direct effect to Wave, stop the direct effect first.

Power and brightness act immediately. When only some lights are on, tapping power turns them all on. **Avg. brightness** shows the mean across devices. Release the slider to set a common level. If an external controller owns the lights, use **Take control** before setting a color or starting another effect.

### Save a look

Open **Create**, choose an effect and adjust the palette and speed. In **Control** and **Music**, the sliders button beside the play or save button opens the same settings.

To make a palette, tap the color strip, choose **Copy selected**, then edit swatches and reorder them with the arrows. Use up to 15 colors. Choose **Preview custom palette** before applying. **Default** follows the effect's colors. **Album art** follows the track when available. Some effects and presets supply fixed colors.

| To keep | Choose | Where to find it |
| --- | --- | --- |
| An effect with your colors and speed | Name it and tap **Save look** | **Control → Saved**, labeled **On this browser**. Choose it for any display or space, then play or apply it. |
| A layered effect you can share | **Create → Open Effect Designer** and [save a preset](PRESETS.md#try-a-starter-template) | The engine stores the preset. Stream presets also appear in **Control → Saved**. |
| A visualizer for a speaker | **Music → Save visualizer** | The enabled [Music Assistant destination](#sync-a-display-or-space-to-music) for the selected display or space |

### Try a scene and a stream

On an H6870, open **Control → Color → Device scenes** and choose **Classic Christmas**. The animation runs on the controller. Try **Christmas Stripe B** to change the colors and speed of a customizable scene.

In the advanced **Control** tab, choose **3D & 2D Live Streams → 3D: Double Helix**. The engine now sends continuous RGB frames. **Effect Speed** changes the motion. **Stream FPS** changes frame delivery. Start at 30 FPS and lower it if playback stutters. **Stop** returns each light to its own previous setting. A light that began off goes back off. If you dim during playback, the new level stays with the light. Speed and palette changes apply to the current animation. To change the defaults, adjust them while the display is idle.

To give the whole display one color, use **Recall solid** in Advanced. This action becomes available after you set a solid color or white temperature for the whole display. It recalls the brightness saved with that color. If you see **Applied, could not save**, choose **Retry** to save the settings without sending the light command again.

### Try the tree effects

Choose a [virtual tree](#add-a-virtual-tree) or [mapped tree](MAPPING.md#map-a-tree), then open **Control → Effects → All effects → Spatial**. Start with the **Default** palette and **50%** speed to see a full cycle in the four-second preview.

| Effect | What to watch for |
| --- | --- |
| **Collider** | Blue and orange waves twist in from the ends. At impact, sparks shoot past the waves as they trade places. |
| **Starfall** | Gold spirals race to the tip. Stars spill down the branches, bounce at the base and leave colored lights glowing until the next launch. |
| **Kaleidoscope** | Pink and turquoise diamonds fold around the tree. White highlights dart along their edges. |

The preview runs at 15 FPS. For smoother motion on the lights, try **Stream FPS** at 40 or 50 in **Advanced controls → Control** if your controller and network can keep up. Leave **Effect Speed** unchanged to compare the same motion at different frame rates.

## Build a display

To mix a strand and individual bulbs, follow [Combine Govee and Hue](#combine-govee-and-hue). For a group of strands or a row of bulbs, use the shortcuts below.

Choose **Setup → Combine lights into one display**. Name it, tap at least two devices in order and select **Save display**. Tap a device again to remove it before saving. Open the picker in **Control** to select the result. Its individual devices remain available under **More displays**.

- **Strands** form an assembly. The tree follows the current strand layouts or a joint camera scan. Use **Setup → Edit** to rename it while keeping the scan, music pairing and space memberships.
- **Single bulbs** form a fixed layout. They start in a row from left to right in tap order. Use **Setup → Edit** to change their points. A fixed layout keeps its own positions even when the original maps change.

Home Assistant enables a light, speed and palette for each primary display and standalone device. You can [enable individual members, alternate layouts and saved space lights](HOME_ASSISTANT.md#enable-optional-controls). Use Wavefront for partial layouts and space playback.

### Combine Govee and Hue

[Connect an H6870](#connect-an-h6870) and [add two Hue color lamps](HUE.md#choose-individual-lights) to the same engine. Leave **Combine into one display** unchecked in the Hue picker. Turn on the lights and test a solid color on each. The two arrangements below can coexist.

**Make one virtual display called Bookcase**

1. Open **Setup → Combine lights into one display → Choose individual pixels**. Select **New display**, name it **Bookcase** and choose **Point cloud**.
2. Under **Source device or display**, select the Govee strand and tap **Add available**. Repeat for each Hue lamp. With all three sources available you should see **252 selected**. If an output is greyed out, it already belongs to another [fixed layout](#choose-individual-pixels-or-make-a-fixed-copy).
3. Check the strand’s shape in the preview. The editor copies its current map, which defaults to a cone. Under **Display order**, edit the points to match the shelves. For a strand spanning X = −1 to 1, set **Left / right · X** to −1.2 for the left lamp and 1.2 for the right. Adjust **Height · Z** as needed. These coordinates are relative to the display.
4. Choose **Save display**. Return to **Control**, select **Bookcase** and try **Wave**. Check the direction in the preview, then choose **Play on lights**. Stop the effect before trying the next arrangement.

**Keep three displays in a space called Living room**

1. Choose **Setup → New space**. Select the strand and the two lamps individually, expanding **More displays** if needed. Leave **Bookcase** out of this selection because it uses the same lights.
2. Under **Move**, put the strand at the center and set **Right** to −1.5 m and 1.5 m for the two lamps. Set **Front** and **Height** to match the room. [Adjust the strand’s size](#arrange-a-space) if needed.
3. Choose **Wave** at 1 m/s and **Play preview**. The color at the left lamp reaches the right lamp three seconds later. Name the space **Living room** and tap **Save space**.

Choose either arrangement by name in **Control**. The fixed **Bookcase** layout keeps a copy of the strand’s positions. The separate strand in **Living room** follows changes to its original map. To coordinate **Bookcase** with other lights, include it once in a new space alongside displays that use different outputs.

### Combine strands

Open **Setup → Devices & maps → Registered Strands & Segment Order**. Check each strand's direction and set **Turns** to the number of wraps on the tree. Use **Top-Down** for a strand wound from the top, or **Reverse** to flip the pixel order. Save the changes and test a moving effect. Use **Facing Angle** under **Setup → Advanced controls** to rotate the rendered view.

In **Setup → Combine lights into one display**, name the tree and tap each strand in order. Choose a layout and tap **Save display**. For side-by-side strands, **Adjust positions** lets you override their automatic spacing. To clear those adjustments, tap **Restore automatic positions** and save.

| Arrangement | Use it for |
| --- | --- |
| Wrapped around one tree | Multiple strands covering the same tree |
| Stacked bottom to top | Strands covering successive sections from bottom to top |
| Side by side | Adjacent trees that should share one animation |
| Camera scan | Strands you have scanned together from the same viewpoints |

Changing the layout leaves the [external pixel order](#connect-an-external-sender) unchanged. A joint scan depends on the exact strand order. Before reordering a scanned tree, choose another layout. Save the new order and scan again.

### Choose individual pixels or make a fixed copy

Tap **Edit** beside a saved bulb display to open its points in the advanced editor. To start a new layout, tap **Setup → Combine lights into one display → Choose individual pixels**. You can also open `/advanced#displays` directly. Previewing a display leaves the physical lights alone. The power, brightness and stop controls in the top bar still act on the selected device or display.

1. Choose **New display** and name it. Pick **Single light** for a bulb, **Ordered strip** for a path or **Point cloud** for a tree or cluster of lights.
2. Select a **Source device or display**. Check the lights you want or choose **Add available**. Switch sources to add lights from another device. A greyed-out light belongs to the display named beside it.
3. Choose a sample under **Display order**. Change its local coordinates or move it earlier or later in the path. Drag the preview to rotate. A multiplier beside a dot means several lights share its position.
4. Choose **Save display**, select an effect and press **Play preview**. The engine renders a four-second clip. **Spin** follows the angle around the center, **Rings** uses height and **Rainbow** follows output order.

To make an independent copy of a calibrated two-strand tree, choose the **tree display** as the source and select **Add available**. This copies the joint scan. Adding the strands separately uses their individual maps instead.

Fixed copies retain their positions when you change the original display. If a light disappears, use **Display order** to remove the missing output and add a replacement. Deleting a fixed copy leaves the original display and calibration intact. To play a saved display on its own, select it in **Playback**.

## Arrange a space

Use a space when displays belong together for some effects and play independently the rest of the time. Open **Setup → Playback**. Choosing a display or saved space here only changes the preview.

1. Select your tree, expand **Add displays** and select a porch lamp. Or choose **New space** to start with an empty selection. Look under **More displays** for individual strands and alternative layouts. Choices that share lights with a selected display are disabled.
2. Choose **Wave** and tap **Play preview**. A four-second wave travels left to right. It starts at 1 m/s. Try 2 m/s to see it cross the same distance in half the time. Displays start in a row. Automatic positions can shift when you change the selection.
3. To arrange the scene, tap **Top view** and drag a numbered marker. For overlapping markers choose a display under **Move**. Positive X moves right, positive Y moves toward the front, and Z sets the height of the display’s base in meters. Switch to **3D** and drag to rotate the view.
4. For a strip or tree, expand **Orientation and size**. Set the meters per local unit along each axis. A tree whose scan runs from 0 to 1 in Z needs scale Z of 2.1 for a height of 2.1 meters. **Reset position** restores automatic placement, orientation and size for that display.
5. To keep an arrangement of two or more displays, enter a name and tap **Save space**. Select it again by name to reopen it. **Edit space** opens its membership and name controls. **Discard edits** restores the saved arrangement. Deleting a space leaves all its displays available.

Each space stores its own placements. A display can belong to several spaces. If a display goes missing, remove it from the selection or repair it in **Displays**. If another browser has edited the shared catalog, reload before saving again. Return to **Control** and choose the saved space by name to play across it.

### Try it on the virtual tree

With the [virtual demo](STANDALONE.md#try-a-virtual-tree) running, [add a second virtual device](#add-a-virtual-tree) named **Porch lamp** with **1** pixel. Choose **Setup → New space** and include **Living room tree** and **Porch lamp**. Under **Move**, select each display and enter its position in meters.

| Display | Right | Front | Height |
| --- | ---: | ---: | ---: |
| Living room tree | 0 | 0 | 0 |
| Porch lamp | 2 | 0 | 1 |

Save the space as **Porch**. Select **Wave** at 1 m/s and press **Play preview**. A wave that crosses the center of the tree reaches the lamp two seconds later. Double the speed and replay to see the delay shrink to one second.

## Play on lights

For independent animations, play an effect on the tree in **Control**, switch to a different display and start another effect. Switch back to adjust or stop the tree alone. If you select a space that includes the tree, **Manage playback** shows which sessions already use those lights. If music is using the lights, [take control](#choose-lights-from-music-assistant) to leave the speaker playing.

For a temporary selection, choose **Setup → Playback**, select displays and try **Play preview**. **Play on lights** starts the effect. **Stop live** releases that session. Editing a layout leaves existing sessions on their starting layout. Stop and restart to use new positions.

**Partial selections** are preview-only in **Control**. In **Setup → Playback**, you can explicitly allow the remaining pixels on a strand to go dark. This reserves the entire strand for that session. Individually registered Hue lights count as separate devices.

Closing the browser leaves the effect running. A temporary takeover can suspend delivery on some or all devices. A still-active effect resumes at its current time when the other controller releases the lights. A new solid color or power-off can end direct playback. Wavefront tries to restore previous settings on the devices it still controls. See [Hue restoration limits](HUE.md#behavior-and-limits).

### Check whether displays are in sync

In Wavefront Next, select a saved Space in **Control** and choose **All effects → Timing test → Sync Beat**. For a one-time check, open **Playback & inputs**, choose the displays together under **Choose displays**, select **Effects → Sync Beat** and press **Play on lights**. You can preview the beat first without saving a Space.

Watch the leading edge of each pulse. All selected lights should come on together for a quarter second, once a second. Each group of four starts with cyan followed by three white beats. The pattern uses fixed timing and colors, independent of the previous effect, map and audio. Use one playback session for all the lights. Starting each display separately gives each its own clock.

The test shows timing differences at the hardware. It does not measure latency or correct it. Stop the session when finished.

## Map your lights

### Map a tree

Use **Setup → Map** for one strand or **Edit → Map with camera** for a combined tree. The [tree walkthrough](MAPPING.md#map-a-tree) covers the flashing patterns, scan results, fixed camera angles and xLights export.

### Place individual lights

Choose **Map lights** for [editable positions](MAPPING.md#place-individual-lights). Choose **Edit** for the points in a [fixed display](#choose-individual-pixels-or-make-a-fixed-copy).

### Scan an area with your phone

If an editable device offers **Scan with phone**, [scan its channels](MAPPING.md#scan-an-area-with-your-phone) and review the draft before saving.

### Scan displays together

Use **Setup → Scan space** to [measure distances between displays](MAPPING.md#scan-displays-together). Have the height of a reference display ready, measured from its lowest light to its highest.

## Sync a display or space to music

Choose **Music** to try a visualizer with a sample beat. Music Assistant uses Sendspin. Check the [Home Assistant app settings](../addon_wavefront/DOCS.md#sendspin) or [enable Sendspin on the standalone server](STANDALONE.md#enable-only-the-inputs-you-use).

### Choose lights from Music Assistant

1. Open **Music → Manage** or **Setup → Music Assistant**. Expand the display or saved space you want to follow a speaker. For a two-strand tree, choose the combined tree. If needed, expand **Hidden displays and devices** and check **Show in Music Assistant**.
2. Choose **Bass Pulse**, **3D Spectrum** or **Album Pulse** and tap **Save**. For Bass Pulse, set the speed and, in a space, **Pulse from**. At 3 m/s, a lamp three meters from the tree's base lights up one second after the beat.
3. If a device blocks input, select **Allow displays & spaces** for that device. This changes its [live input setting](#choose-a-live-input) for all selections. Turn the lights on.
4. In Music Assistant, link the destination to a speaker or playback group. If pairing is required, use **Show pairing token** on that destination. Keep tokens private.
5. Start music on that speaker. Check for **Playing** under **Setup → Music Assistant**. You can close the browser or change the effect while music plays. Pausing or stopping the group releases the lights.

A space takes priority over its member displays. Unrelated displays can play independently. Automatic music needs every output on each participating device. An exact copy of a tree keeps its original positions. Choose the original to follow future scans. Renaming a destination keeps its pairing. Hiding it disconnects the client and keeps its settings and identity.

A linked speaker can also run an effect like **Rings** that needs no audio. Choosing the destination gives Music Assistant control. Dimming or changing its effect keeps it connected. When music ends, an interrupted animation resumes at its current time if it is still running.

To switch back yourself, open the destination in Control and choose **Take control**. If a space owns the lights, open that space first. Wavefront releases the lights locally and asks Music Assistant to remove just that destination. If the app cannot confirm departure, check the group in Music Assistant. You can still control the lights locally. Adding the destination back to a playing group starts a new session.

### Take control from a one-way sender

For automatic WLED AudioSync or the whole-engine Sendspin connection, choose **Take control** on the display or device that is following the feed. Wavefront ignores the feed there until it ends or sends no updates for 2.5 seconds. A quiet passage still counts as playback if updates keep arriving. A visualizer you start yourself can still use that audio.

For DDP or Art-Net, choose the individual device receiving pixels. The sender must stop sending to that device for three seconds before it can take over again. Other strands can keep playing. Neither action changes your saved Live Sync settings.

### Use the original whole-engine connection

The original **Christmas Tree Lights** client remains available for existing links, visualizers and speech. [Pair that client](../addon_wavefront/DOCS.md#sendspin) and choose **Sendspin (Clock + Art)** on each participating device.

### Choose an audio input for direct playback

Open **Setup → Playback**, choose displays or a space and tap **Music**. Under **Audio input**, pick an available feed such as Sendspin or WLED AudioSync. **Play preview** uses a synthetic 120 BPM beat. **Sync lights** starts listening. If the status says **Waiting for Sendspin**, play music through the linked speaker.

You can change the input while the visualizer is playing. Other displays keep their own input. For a saved Designer preset under **Effects**, choose a feed to drive its audio controls, or **No audio** to run it on its own. These direct choices work with automatic Live Sync switched off.

For visualizers that require audio, pausing releases the lights but leaves the selection ready for the next track. **Stop sync** ends the shared effect, even while paused. Devices with automatic sync enabled can still react independently.

## Choose a live input

Open **Setup → Advanced controls → Music & External Sync** and check the device in the top bar. Home Assistant calls this **Live Sync Priority**.

| Mode | What can take over automatically |
| --- | --- |
| **Off (Manual)** | No automatic inputs. Explicit commands, including Virtual WLED JSON writes, still work. |
| **Displays & spaces only** | Targeted Sendspin and manually armed Sendspin selections |
| **Sendspin (Clock + Art)** | Sendspin first, then DDP or Art-Net, then WLED AudioSync |
| **WLED Sync / DDP** | DDP or Art-Net first, then WLED AudioSync |

An assembly's setting applies to its own music. To block automatic inputs on a strand, set the strand itself to manual. Stop competing senders and allow a few seconds for release. See [how the engine selects a source](ARCHITECTURE.md#live-input-priority).

## Connect an external sender

Enable the [standalone inputs](STANDALONE.md#enable-only-the-inputs-you-use) or check the [app ports](../addon_wavefront/DOCS.md#network-ports). On each participating device, choose **WLED Sync / DDP** for automatic inputs. Point the sender at the **engine host** on your trusted LAN.

| Sender | Default destination | Format |
| --- | --- | --- |
| DDP, including xLights | UDP 4048 | RGB, 3 bytes per logical pixel. One H6870 uses 750 bytes. |
| Art-Net | UDP 6454 | ArtDMX starting at universe 0, 510 channels per universe. One H6870 uses 510 channels in universe 0 and 240 in universe 1. |
| WLED AudioSync | UDP 11988 | AudioReactive V2 data for the engine's music visualizer |
| Virtual WLED client | HTTP port 80 or the engine port | Read `/json/info` or send commands to `/json/state`. The engine emulates a WLED controller. |

For DDP and Art-Net, follow **Setup → Devices & maps → Registered Strands & Segment Order**. A 37-pixel virtual strand followed by one H6870 uses zero-based pixels 0–36 and 37–286. The engine handles the H6870's [shared addresses](PROTOCOL.md#datagram-size-and-pixel-mapping). Recheck the sender's ranges after reordering devices.

[Back to documentation](README.md) · [Troubleshooting](TROUBLESHOOTING.md)
