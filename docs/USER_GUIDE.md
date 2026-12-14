# Use the lights

[Documentation](README.md) / Web UI

Open the engine's Web UI through [Home Assistant](HOME_ASSISTANT.md) or the [standalone server](STANDALONE.md). The selector at the top chooses the strand or group that receives commands. Check it before turning on a stream or starting a scan.

## Connect an H6870

1. Enable **LAN Control** for the strand in Govee Home. Stop other controllers that are sending it commands.
2. Select **Discover LAN**. If the strand doesn't appear, open **3D Map & Setup → Add a device**, choose **H6870 LAN**, enter the strand's IP address and select **Add Device**.
3. Select the strand and turn it on in the top bar. Under **Control → Music & External Sync**, choose **Off (Manual)** while testing.
4. Pick a color, select **Apply RGB** and adjust brightness. For white light, set a temperature between 2000 and 9000 K and select **Apply White**. Both controls apply to the entire strand.

If you have a [virtual tree](STANDALONE.md#try-a-virtual-tree), start at step 3 and use RGB. The virtual driver supports 1–4096 pixels, streams, groups and Designer previews. It has no onboard scenes, white temperature control or lights for the camera to track.

### Other drivers

**Add a device** lists the drivers enabled by the host. If the host provides an [application driver](../apps/server/README.md#register-a-custom-driver), enter a stable device ID and the settings it requests. Some drivers accept a JSON object. The engine stores options in plain text, so keep credentials out of the form. If several drivers support discovery, use **Scan selected driver** for one or **Discover devices** for all.

## Try a scene and a stream

| Try this | What to expect |
| --- | --- |
| Open **Scenes** and choose **Classic Christmas**. | The H6870 runs the animation itself. Try **Christmas Stripe B** to change the colors and speed of a customizable scene. |
| Under **Control → 3D & 2D Live Streams**, choose **3D: Double Helix**. | The engine continuously sends RGB frames. The default cone layout works without a camera scan. |
| Adjust **Effect Speed**, then **Stream FPS**. | Speed changes the motion. FPS changes the rate of frame delivery. Start at 30 FPS and lower it if playback stutters. The configured cap, host and LAN all affect the actual rate. |
| Select **Stop** in the top bar. | The strand returns to its last solid RGB or white setting. |

For an animation of your own, [start with a Designer template](PRESETS.md#try-a-starter-template).

## Combine strands

Open **3D Map & Setup → Registered Strands & Segment Order**. Check each strand's direction and set **Turns** to the number of wraps on the tree. Use **Top-Down** for a strand wound from the top, or **Reverse** to flip the pixel order. Save the changes and test a moving effect. Use **Facing Angle** under **Control** to rotate the rendered view.

Under **Unified 3D Canvas Groups**, name the group, select the strands to combine, choose one of the first three layouts and select **Create Unified Canvas**.

| Arrangement | Use it for |
| --- | --- |
| Interleaved | Multiple strands covering the same tree |
| Stacked | Strands covering successive sections from bottom to top |
| Side-by-Side | Adjacent trees that should share one animation |
| Joint Camera Map | A group you have scanned together from the same viewpoints |

Select the group at the top and start a stream. The engine renders one effect across the layout. After scanning the group together, you can use **Joint Camera Map**. White temperature is available only when the members share a supported range. Changing the layout leaves the [external pixel order](#connect-an-external-sender) unchanged.

## Map a tree

A camera map helps when the lights are unevenly spaced or the display isn't cone-shaped. The scan flashes the LEDs in patterns. Choose a time when those flashes won't disturb anyone. For a phone, open the UI over HTTPS and allow camera access.

1. Choose the physical strand or group. First set each member to **Off (Manual)** under **Music & External Sync**. Leave power on and make sure the intended target is still selected.
2. Open **3D Map & Setup → Scan Tree in 3D**. Keep the tree in view and move slowly around it, overlapping consecutive views. Watch the tracking indicators and pause to let the camera pick up more lights.
3. When **Done** becomes available and you have covered the tree, select it to solve and save the map.
4. Inspect **Current 3D LED Map** from the front, side and top. Run a stream to check the result. Use **Download .xmodel** for xLights or **Download .json** for the coordinates.

The live counter shows how many independently controlled lights the camera has decoded in at least two views, before filtering. Two bulbs that always light together count once. **Done** means the engine has enough observations to try a solve. Keep scanning from different angles if important areas are still missing.

On the saved map, **2+ views** counts LEDs triangulated from multiple views, including those adjusted during depth repair. **1 view** means the engine estimated depth from nearby lights. **Interpolated** means the engine filled in a position along the strand. A high interpolated count is a reason to try another angle, even when the error is small.

**Unconfirmed readings skipped** counts individual corrected light IDs the engine could not verify in a neighboring burst. A light can have multiple skipped readings. **Depth repairs** counts LEDs adjusted using nearby lights on the same strand because the camera saw them from nearly the same angle. Pause briefly at each viewpoint, then move slowly to a different angle.

**Final error** measures how closely the saved positions line up with the accepted multi-view observations, as a percentage of camera frame height. The median describes the middle observation. The **p95** value means 95% of these observations have that much error or less. Older scans show the solver median from before the final position adjustments.

After you select **Done**, the engine may take extra time to reconstruct a scan with a large gap between camera positions and a high final error. **Camera fit improved on second pass** means it found a smoother path with lower error while keeping at least as many camera views and triangulated LEDs. Both passes use the light positions from the same scan.

If you see **Camera jump**, move more slowly and keep the same lights visible across consecutive views. The engine can skip an isolated bad view and try again. If the final camera path is still inconsistent, the previous map stays active. **Skipped views** counts the views removed for a camera jump. **Positions protected** counts proposed adjustments the engine skipped to preserve observed positions.

Use **Download last scan** to [replay a capture offline](../CONTRIBUTING.md#replay-a-live-scan). Each strand or group keeps one finished live scan with at least two usable views, even if the solver rejected it. Download it before finishing another scan. The file contains decoded light positions and wiring, without photos or video. Cancelling leaves the previous scan intact. Older maps have coordinates only.

For fixed views, open **Advanced Settings & Classic Tripod Mode → Start Tripod Camera**. Start at 0°, hold the camera still through **Capture Angle**, then move to the next indicated angle. Repeat from several sides and select **Solve & Save 3D Map**.

**Clear Captures** clears the tripod observations. **Revert to Cone Spiral** removes the saved map and last live scan. Download both before reverting if you want to keep them.

## Choose a live input

In **Control → Music & External Sync**, select the priority for each strand. Home Assistant calls this **Live Sync Priority**.

- **Sendspin (Clock + Art)** gives [Music Assistant](../addon_h6870_engine/DOCS.md#sendspin) first priority, followed by DDP or Art-Net, then WLED AudioSync.
- **WLED Sync / DDP** lets external pixels take priority over AudioSync and excludes Sendspin.
- **Off (Manual)** blocks automatic takeover. Explicit commands, including Virtual WLED JSON writes, still work. The group setting controls group music only. Set individual members to manual to block automatic inputs on those strands.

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
