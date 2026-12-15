# Use the lights

[Documentation](README.md) / Web UI

Open the Web UI through [Home Assistant](HOME_ASSISTANT.md) or the [standalone server](STANDALONE.md). **Control** opens first. Tap the name at the top to switch displays or choose a saved space. A tree made of several strands appears as one display. Its individual strands and alternative layouts are under **More displays**.

## Find your way around

- **Control** lets you change brightness, play an effect, set a color or recall a saved look.
- **Music** previews visualizers for the selected lights. Choose **Manage** for Music Assistant destinations and pairing.
- **Create** lets you choose an effect, adjust its palette and speed where supported, and name the result. **Save look** adds it to **Control → Saved** in this browser. Open **Effect Designer** for layered presets.
- **Setup** lists displays and spaces. Tap one to edit or map it without changing which lights you control. Use **Add lights** to connect hardware or **New space** to coordinate displays.

Control, Music and Create share your selection. This browser remembers it when you return. If you need white temperature, speech, stream rate or advanced sync settings, open **Setup → Advanced controls**. Check the device or display in the top bar before sending commands. Use **← Wavefront** to return. Existing `/home` bookmarks still work, and `/advanced` opens the device console.

## Control a display

- Power and brightness control the selected lights directly. For mixed power states, tap power to turn everything on. The brightness slider shows the average and sets a common level when released.
- **Effects** shows a 3D view of the mapped lights. Drag to turn the view. Open **All effects** to search spatial animations, strand effects and saved Designer streams. Tap **Play on lights** to start. While playing, preview changes and tap **Apply** to update the same session. The pause icon pauses the preview. **Stop** ends the session you started here. Use **Setup → Playback** to manage sessions started elsewhere.
- **Color** previews a swatch or a custom color. **Set color** takes manual control of the selected lights. Choose **Device scenes** for supported onboard scenes.
- **Music** previews a sample beat. **Save visualizer** updates the enabled Music Assistant destination. Choose that destination on your speaker in Music Assistant. Use **Setup → Playback** for input settings, pulse origins and whole-engine sync.

Tap the sliders beside the play or save button, then tap the color strip to choose a palette. **Copy selected** starts a custom palette from the selected colors. Tap a swatch to edit it, reorder with the arrows, and add up to 15 colors. Choose **Preview custom palette** before applying it. **Default** follows each effect’s original colors. **Album art** follows the track when available. Some animations and Designer presets provide their own fixed colors.

The preview is a simulation. A selection that covers only part of a controller stays in preview mode. To control it, select a display or space covering all its outputs.

## Connect an H6870

1. Enable **LAN Control** for the strand in Govee Home. Stop other controllers that are sending it commands.
2. Open **Setup → Add lights** and select **Discover LAN**. If the strand doesn't appear, open **3D Map & Setup → Add a device**, choose **H6870 LAN**, enter the strand's IP address and select **Add Device**.
3. Select the strand and turn it on in the top bar. Under **Control → Music & External Sync**, choose **Off (Manual)** while testing.
4. Pick a color, select **Apply RGB** and adjust brightness. For white light, set a temperature between 2000 and 9000 K and select **Apply White**. Both controls apply to the entire strand.

If you have a [virtual tree](STANDALONE.md#try-a-virtual-tree), start at step 3 and use RGB. The virtual driver supports 1–4096 pixels, streams, multi-device displays and Designer previews. It has no onboard scenes, white temperature control or lights for the camera to track.

### Other drivers

**Add a device** lists the drivers enabled by the host. If the host provides an [application driver](../apps/server/README.md#register-a-custom-driver), enter a stable device ID and the settings it requests. Some drivers accept a JSON object. The engine stores options in plain text, so keep credentials out of the form. If several drivers support discovery, use **Scan selected driver** for one or **Discover devices** for all.

## Scan an area with your phone

Open **Setup** over HTTPS. Under **Your displays**, tap **Map lights** beside the area you want to scan. Choose **Scan with phone** and allow the camera. Opening the camera leaves the lights alone. Finish or discard pending manual edits first.

1. Pause playback. Frame at least eight individually visible lights at a range of heights and depths. One channel is one point, even when it lights a whole strip. Diffuse wall reflections, flat rows and hidden bulbs can be hard to locate. Manual placement remains available.
2. **Start light scan** cycles the area through flashing red, green and blue patterns for up to two minutes. Keep the phone level, hold still for the first pattern and walk slowly sideways. Keep most of the lights in frame from several angles. Turning in place gives little depth information.
3. Choose **Review positions** when the camera has at least four usable views and enough depth. This stops the patterns. Check the result in 3D. Unresolved channels retain their previous positions and are listed for review. Use **Next** to check each one.
4. **Save positions** applies the draft. **Discard edits** restores the previous layout. **Download scan** exports decoded observations for [offline replay](../CONTRIBUTING.md#replay-a-live-scan). Camera images stay in the browser.

The engine restores its last known light state, which may differ from settings made in the Hue app. Leaving the page stops an active scan. This scan measures relative positions within an area. It does not establish the distance to another display.

## Scan displays together

Use a space scan to measure the relative placement of upright displays. Map the tree and area individually first. If you saved a copy of a tree, check that it has the map you want. It keeps its own geometry when the original is rescanned.

1. Open **Setup** over HTTPS. Use **New space** if needed and include every light on each device. Pause effects and music. Tap **Scan space** beside the space. If a display needs a map first, follow the shortcut to map it. Saving the positions returns you to the space scan.
2. Pick a tall reference display. Enter the vertical distance in meters from its lowest light to its highest. The bottom center becomes the origin. A wrong measurement changes all distances and the speed of meter-based effects.
3. Tap **Open camera**. Frame the displays together, then tap **Start light scan**. Every member flashes red, green and blue for up to two minutes. Keep the phone level and walk slowly sideways. Show the top and bottom of the reference. Keep at least four lights on each multi-light display visible in overlapping views.
4. Tap **Review placements**. Rotate the preview and check the spacing. The median fit error measures how closely the existing display shape matches the observed lights. A low error alone cannot verify the height you entered. Use **Download scan** for offline replay.
5. **Save placements** updates this space only. Each display keeps its own map and channel order. **Discard** leaves the saved placements alone. For manual adjustments, open **Playback**.

A scan supports 8–900 independently controlled channels across all displays, with at least eight well-observed lights at different heights and depths. A single light can be placed as a point. A larger display needs at least four distinct positions. If a strip appears as one glow, or the camera cannot see enough lights together, use the manual space controls.

## Place individual lights

Open **Setup** and tap **Map lights** beside a display with identifiable outputs, such as a [Hue light](HUE.md). If offered a phone scan, choose **Adjust by hand**. The same positions are available under **3D Map & Setup → Light positions** at `/#mapper`. Camera-calibrated devices keep their existing scan controls.

1. Choose the light by name. If several share one spot, use **Next** to step through them. The number inside the dot matches the menu. A badge such as ×3 counts the lights at that spot.
2. Tap the grid to place the selected light, or drag an existing dot. The top is the back of the display. Move the height slider from floor to ceiling. For exact placement use X and Y from −1 to 1 and Z from 0 to 1.
3. Switch to **3D preview** and drag to rotate. A gold ring marks the selected light in the preview. The original map uses a white ring. Edits stay in this browser until you choose **Save positions**. **Discard edits** returns to the last saved layout.
4. Save to update the layout. Effects started from the original device controls pick up edits immediately. A manual display or space session keeps its starting layout, so stop and restart it to use the new positions. **Restore defaults** removes the local override after confirmation. Neither operation changes the vendor's configuration or the order of external RGB frames.

**Identify** is optional. Pause playback first. This button turns the selected channel white and the other channels on that device black for about 1.2 seconds. The engine restores its previous state unless another command takes over. The engine cannot reconstruct individual colors set separately in the Hue app. Opening the editor and moving lights only change the preview.

If another editor saved first, discard your draft to reload its layout. If the set of physical outputs changed, the engine uses the driver defaults and retains the incompatible file until you explicitly reset it.

## Build a display

One device is already a display. When several devices form one object, open **Setup → Combine lights into one display**. Name it and tap the lights in order. Tap a light again to remove it. Bulbs start in a row from left to right. For [multiple strands](#combine-strands), choose how they fit together. Tap **Save display**.

If your tree already appears as **MEGATREE**, tap **Edit** beside it in **Setup**. You can rename it without losing the scan, changing its music pairing or updating its spaces. A scan depends on the exact strand order. To change that order, choose another layout, save, then scan again.

### Choose individual pixels or make a fixed copy

Tap **Edit** beside a saved bulb display to open its points in the advanced editor. To start a new layout, tap **Combine lights into one display → Choose individual pixels**. You can also open `/advanced#displays` directly. Previewing a display leaves the physical lights alone. The power, brightness and stop controls in the top bar still act on the selected device or display.

1. Choose **New display** and name it. Pick **Single light** for a bulb, **Ordered strip** for a path or **Point cloud** for a tree or cluster of lights.
2. Select a **Source device or display**. Check the lights you want or choose **Add available**. Switch sources to add lights from another device. A greyed-out light belongs to the display named beside it.
3. Choose a sample under **Display order**. Change its local coordinates or move it earlier or later in the path. Drag the preview to rotate. A multiplier beside a dot means several lights share its position.
4. Choose **Save display**, select an effect and press **Play preview**. The engine renders a four-second clip. **Spin** follows the angle around the center, **Rings** uses height and **Rainbow** follows output order.

To make an independent copy of a calibrated two-strand tree, choose the **tree display** as the source and select **Add available**. This copies the joint scan. Adding the strands separately uses their individual maps instead. For Hue, select individual lights to build a display.

Fixed copies retain their positions when you change the original display. If a light disappears, use **Display order** to remove the missing output and add a replacement. Deleting a fixed copy leaves the original display and calibration intact. To play a saved display on its own, select it in **Playback**.

## Arrange a space

Open **Setup → Playback** or go to `/#playback`. Existing `/#spaces` links still work. The picker lists displays first, followed by saved spaces and **More displays**. The first complete display in alphabetical order is selected initially. Choosing one opens a preview without changing the lights.

1. Select your tree, expand **Add displays** and select a porch lamp. Or choose **New space** to start with an empty selection. Look under **More displays** for individual strands and alternative layouts. Choices that share lights with a selected display are disabled.
2. Choose **Wave** and tap **Play preview**. A four-second wave travels left to right. It starts at 1 m/s. Try 2 m/s to see it cross the same distance in half the time. Displays start in a row. Automatic positions can shift when you change the selection.
3. To arrange the scene, tap **Top view** and drag a numbered marker. For overlapping markers choose a display under **Move**. Positive X moves right, positive Y moves toward the front, and Z sets the height of the display’s base in meters. Switch to **3D** and drag to rotate the view.
4. For a strip or tree, expand **Orientation and size**. Set the meters per local unit along each axis. A tree whose scan runs from 0 to 1 in Z needs scale Z of 2.1 for a height of 2.1 meters. **Reset position** restores automatic placement, orientation and size for that display.
5. To keep an arrangement of two or more displays, enter a name and tap **Save space**. Select it again by name to reopen it. **Edit space** opens its membership and name controls. **Discard edits** restores the saved arrangement. Deleting a space leaves all its displays available.

Each space stores its own placements. A display can belong to several spaces. If a display goes missing, remove it from the selection or repair it in **Displays**. If another browser has edited the shared catalog, reload before saving again. Use **Control** for live playback on displays and spaces.

## Play on lights

Open **Setup → Playback**, choose a display and select an effect. Tap **Play preview** for a simulation or **Play on lights** for live output. You can also choose **Open playback controls** in **Displays** to carry your display and effect over without starting anything. If a device was manually switched off, turn it on in **Control** first.

To run **independent animations**, start an effect on the tree, switch to a display such as Family Room and start a different effect there. Switch back to the tree to apply changes or stop just that animation. Spaces work the same way. If a space includes lights already in use, **Manage playback** shows which sessions to stop first. You can still preview the space.

**Check partial selections.** In [individual Hue light mode](HUE.md#choose-individual-lights), only the selected lights participate in playback. A strand receives a complete frame. If you select part of a strand, the app asks before sending black to the other pixels. That reserves the whole strand for this session.

The live status names the displays that are actually playing. Editing the layout or playing a preview leaves that session alone. Use **Stop live** and start again to apply changes. You can close the browser and return to **Playback** to stop playback later.

If a device disconnects, a manual color change takes over or another input wins control, the coordinated effect ends. The engine tries to restore its previous settings on the other devices. This can include turning off a whole area. If another app set individual Hue colors, be prepared to recall that scene in Hue.

## Sync a display or space to music

### Choose lights from Music Assistant

Open **Setup → Music Assistant**. With Sendspin enabled, the server can publish each complete display and saved space as a separate Music Assistant display. For a two-strand tree, select the tree itself. Both strands follow one coordinated animation using its current map.

1. Expand a destination. Choose **Bass Pulse**, **3D Spectrum** or **Album Pulse** and save. For Bass Pulse you can also set the starting display and travel speed.
2. If a device blocks music, select **Allow displays & spaces** for that device. This permits targeted sync while keeping automatic whole-engine music, WLED and DDP off. Manual off still takes priority.
3. In Music Assistant, link that display to the speaker or playback group you want it to follow. If pairing is required, use **Show pairing token** on that destination. Keep tokens private.
4. Start music. The panel reports which destination is playing. You can close the browser or change the effect, speed or pulse origin while the music plays. The display stays connected. Short gaps between songs keep the lights in sync. Pausing or stopping the group releases the lights.

A space takes priority over its member displays. Other displays can keep playing independently. Two selections at the same priority that share hardware take turns. A display using part of a device can still be previewed or played manually. For automatic music, include the entire device in a single selection.

**Hidden displays and devices** contains the individual strands and any saved copy using exactly the same lights as a multi-strand display. You can expose these separately. A saved copy keeps its original positions. Select the original display to follow future scans. Renaming a destination keeps its pairing. Hiding it disconnects its client and preserves its settings and identity on disk.

### Use the original whole-engine connection

The original **Christmas Tree Lights** client remains available for existing links, multi-strand visualizers and speech. To direct that input to a temporary selection, use the controls below.

1. In **Playback**, choose a display, several displays or a saved space. Tap **Music · Sendspin**.
2. Choose **Bass Pulse** and tap **Play preview**. A synthetic 120 BPM beat plays on the canvas for four seconds. No music server or device connection is needed.
3. With several displays selected, choose **Pulse from** to set the starting point. For example, set the origin to your tree and the speed to 3 m/s. A light three meters from the tree's base receives the pulse one second later. Check the positions and sizes in meters before judging the timing.
4. [Configure Sendspin](../addon_h6870_engine/DOCS.md#sendspin) and choose **Sendspin (Clock + Art)** under **Control → Music & External Sync** for each participating device. Return to **Playback** and tap **Sync lights**. If the status says **Waiting for Sendspin**, start music in Music Assistant. You can also start sync while a track is playing.
5. Pause the music to release the lights. The session stays ready for the next song. **Stop sync** ends the shared effect, including while paused. Other device and display music settings still apply, so lights with automatic sync enabled may continue reacting independently.

Try **3D Spectrum** for a low-to-high frequency sweep across the widest dimension of the layout, or **Album Pulse** for a glow based on loudness and album colors. The canvas preview always uses the test beat. The live status shows which displays are following Sendspin.

## Try a scene and a stream

| Try this | What to expect |
| --- | --- |
| Open **Scenes** and choose **Classic Christmas**. | The H6870 runs the animation itself. Try **Christmas Stripe B** to change the colors and speed of a customizable scene. |
| Under **Control → 3D & 2D Live Streams**, choose **3D: Double Helix**. | The engine continuously sends RGB frames. The default cone layout works without a camera scan. |
| Adjust **Effect Speed**, then **Stream FPS**. | Speed changes the motion. FPS changes the rate of frame delivery. Start at 30 FPS and lower it if playback stutters. The configured cap, host and LAN all affect the actual rate. |
| Select **Stop** in the top bar. | The strand returns to its last solid RGB or white setting. |

For an animation of your own, [start with a Designer template](PRESETS.md#try-a-starter-template).

## Combine strands

Open **Setup → Devices & maps → Registered Strands & Segment Order**. Check each strand's direction and set **Turns** to the number of wraps on the tree. Use **Top-Down** for a strand wound from the top, or **Reverse** to flip the pixel order. Save the changes and test a moving effect. Use **Facing Angle** under **Control** to rotate the rendered view.

In **Setup → Combine lights into one display**, name the tree and tap each strand in order. Choose a layout and tap **Save display**. For side-by-side strands, **Adjust positions** lets you override their automatic spacing. To clear those adjustments, tap **Restore automatic positions** and save.

| Arrangement | Use it for |
| --- | --- |
| Wrapped around one tree | Multiple strands covering the same tree |
| Stacked bottom to top | Strands covering successive sections from bottom to top |
| Side by side | Adjacent trees that should share one animation |
| Camera scan | Strands you have scanned together from the same viewpoints |

Select the display and start a stream. The engine renders one effect across the layout. After you [scan the tree](#map-a-tree), you can use **Camera scan**. White temperature is available only when the members share a supported range. Changing the layout leaves the [external pixel order](#connect-an-external-sender) unchanged.

## Map a tree

A camera map helps when the lights are unevenly spaced or the display isn't cone-shaped. The scan flashes the LEDs in patterns. Choose a time when those flashes won't disturb anyone. For a phone, open the UI over HTTPS and allow camera access.

1. Choose the physical strand or tree display. First set each member to **Off (Manual)** under **Music & External Sync**. Leave power on and make sure the intended target is still selected.
2. Open **Setup**. For a multi-strand tree, tap **Edit → Map with camera**. For a single strand, tap **Map**. Choose **Scan Tree in 3D**. Keep the tree in view and move slowly around it, overlapping consecutive views. Watch the tracking indicators and pause to let the camera pick up more lights.
3. When **Done** becomes available and you have covered the tree, select it to solve and save the map.
4. Inspect **Current 3D LED Map** from the front, side and top. Run a stream to check the result. Use **Download .xmodel** for xLights or **Download .json** for the coordinates.

The live counter shows how many independently controlled lights the camera has decoded in at least two views, before filtering. Two bulbs that always light together count once. **Done** means the engine has enough observations to try a solve. Keep scanning from different angles if important areas are still missing.

On the saved map, **2+ views** counts LEDs triangulated from multiple views, including those adjusted during depth repair. **1 view** means the engine estimated depth from nearby lights. **Interpolated** means the engine filled in a position along the strand. A high interpolated count is a reason to try another angle, even when the error is small.

**Unconfirmed readings skipped** counts individual corrected light IDs the engine could not verify in a neighboring burst. A light can have multiple skipped readings. **Depth repairs** counts LEDs adjusted using nearby lights on the same strand because the camera saw them from nearly the same angle. Pause briefly at each viewpoint, then move slowly to a different angle.

**Final error** measures how closely the saved positions line up with the accepted multi-view observations, as a percentage of camera frame height. The median describes the middle observation. The **p95** value means 95% of these observations have that much error or less. Older scans show the solver median from before the final position adjustments.

After you select **Done**, the engine may take extra time to reconstruct a scan with a large gap between camera positions and a high final error. **Camera fit improved on second pass** means it found a smoother path with lower error while keeping at least as many camera views and triangulated LEDs. Both passes use the light positions from the same scan.

If you see **Camera jump**, move more slowly and keep the same lights visible across consecutive views. The engine can skip an isolated bad view and try again. If the final camera path is still inconsistent, the previous map stays active. **Skipped views** counts the views removed for a camera jump. **Positions protected** counts proposed adjustments the engine skipped to preserve observed positions.

Use **Download last scan** to [replay a capture offline](../CONTRIBUTING.md#replay-a-live-scan). Each strand or tree display keeps one finished live scan with at least two usable views, even if the solver rejected it. Download it before finishing another scan. The file contains decoded light positions and wiring, without photos or video. Cancelling leaves the previous scan intact. Older maps have coordinates only.

For fixed views, open **Advanced Settings & Classic Tripod Mode → Start Tripod Camera**. Start at 0°, hold the camera still through **Capture Angle**, then move to the next indicated angle. Repeat from several sides and select **Solve & Save 3D Map**.

**Clear Captures** clears the tripod observations. **Revert to Cone Spiral** removes the saved map and last live scan. Download both before reverting if you want to keep them.

## Choose a live input

In **Control → Music & External Sync**, select the priority for each strand. Home Assistant calls this **Live Sync Priority**.

- **Displays & spaces only** accepts scoped Sendspin playback on the device.
- **Sendspin (Clock + Art)** gives [Music Assistant](../addon_h6870_engine/DOCS.md#sendspin) first priority, followed by DDP or Art-Net, then WLED AudioSync.
- **WLED Sync / DDP** lets external pixels take priority over AudioSync and excludes Sendspin.
- **Off (Manual)** blocks automatic takeover. Explicit commands, including Virtual WLED JSON writes, still work. A display’s setting applies only to music sent to that display. Set individual members to manual to block automatic inputs on those strands.

Turn the lights on before starting playback. If another source takes over, stop that sender and allow a few seconds for the engine to release it. See [how the engine selects a source](ARCHITECTURE.md#live-input-priority).

## Connect an external sender

Enable the [standalone inputs](STANDALONE.md#enable-only-the-inputs-you-use) or check the [app ports](../addon_h6870_engine/DOCS.md#network-ports). Choose **WLED Sync / DDP**. Point the sender at the **engine host** on your trusted LAN.

| Sender | Default destination | Format |
| --- | --- | --- |
| DDP, including xLights | UDP 4048 | RGB, 3 bytes per logical pixel. One H6870 uses 750 bytes. |
| Art-Net | UDP 6454 | ArtDMX starting at universe 0, 510 channels per universe. One H6870 uses 510 channels in universe 0 and 240 in universe 1. |
| WLED AudioSync | UDP 11988 | AudioReactive V2 data for the engine's music visualizer |
| Virtual WLED client | HTTP port 80 or the engine port | Read `/json/info` or send commands to `/json/state`. The engine emulates a WLED controller. |

For DDP and Art-Net, follow **Registered Strands & Segment Order**. A 37-pixel virtual strand followed by one H6870 uses zero-based pixels 0–36 and 37–286. The engine handles the H6870's [shared addresses](PROTOCOL.md#datagram-size-and-pixel-mapping). Recheck the sender's ranges after reordering devices.

[Back to documentation](README.md) · [Troubleshooting](TROUBLESHOOTING.md)
