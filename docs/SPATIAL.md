# Spatial lighting and playback

[Documentation](README.md) / Spatial lighting

For hands-on setup, [map your lights](MAPPING.md) or [arrange a space](USER_GUIDE.md#arrange-a-space). This reference explains how the engine turns the layout into frames. See the [roadmap](ROADMAP.md) for planned work.

A [driver](EXTENDING.md#give-the-lights-positions) tells the engine which outputs it can address, how to reach them and, when available, their initial coordinates. Wavefront stores the positions used by [2D and 3D effects](EXTENDING.md#write-a-2d-or-3d-effect) separately from the vendor configuration.

## Start with a single display

Place individual Hue lights in the [visual editor](MAPPING.md#place-individual-lights) or through the [layout API](API.md#display-geometry). Then [build a display](USER_GUIDE.md#build-a-display) from the lights you want to [play together](USER_GUIDE.md#play-on-lights). Other drivers can opt in by supplying stable output IDs. A position belongs to the physical output, even when two bulbs have identical default coordinates. Editing a position leaves color, power and transport settings alone.

The engine keeps local coordinates in the existing rendering convention. X runs left to right and Y runs back to front, both from −1 to 1. Height Z spans 0 to 1. These are relative coordinates. A camera scan and a Hue light have independent origins and scales until someone places them in a common space.

## Boundaries

| Concept | Owns | Example |
| --- | --- | --- |
| Device | Connection, capabilities and ordered output addresses | One Hue bulb |
| Display | Local geometry and the binding from each sample to an output | A fixture, a strip, or a tree spanning two controllers |
| Space | Shared axes, physical dimensions and each display's position, orientation and size | A yard containing a tree and path lights |
| Effect | Color as a function of time and local or shared coordinates | A wave moving across the yard |

The [display catalog](API.md#logical-displays) separates geometry from connections. A saved display can use a subset of a device or span several devices. Displays covering all outputs of their devices support power, brightness and live playback. A joint tree scan can also supply the starting positions for an independent map.

## Delivery order

The first five increments are available. [Phone scans](MAPPING.md) are available too. Work on calibration accuracy and model import continues. These checks describe what each increment should preserve.

| Increment | What someone can do | Acceptance check |
| --- | --- | --- |
| 1. Local positions | Save, inspect and reset a driver's default positions through Python and HTTP. | Reorder channels, restart the engine and verify positions still follow the lights. Reject an outdated save. |
| 2. Visual editor | Place named lights in a top view, adjust elevation and inspect a 3D preview. | Separate coincident fixtures, preview without output, save and see a running spatial effect update. |
| 3. Displays and routing | Define a bulb, a strip path or a cloud of lights independently of device boundaries. | Combine multiple Hue lights and bind a tree to two strands. Detect missing and conflicting bindings before playback. |
| 4. Space coordinates | Place displays in meters using translation, rotation and scale. | Move a calibrated tree beside a strip without rewriting either local layout. Reopen the space and reproduce its geometry. |
| 5. Effects across devices | Select a display or space for playback and set a wave speed in meters per second. | Verify arrival times on virtual outputs, then check Hue and Govee together. Keep device pacing independent. |
| 6. Calibration and import | Use scans and imported models as replaceable sources for local geometry. | Compare against known 3D fixtures and independent views. Preserve placement and output bindings when replacing a scan. |

## How layouts survive changes

Each device has an automatic display. A display built from whole devices follows their arrangement, including new joint scans. You can include a driver without stable output IDs as a whole device. Its individual channels cannot be copied to a fixed layout. A display cannot share a selection with its own members or a copy using the same lights. Fixed layouts copy positions when created. Later edits to a device or assembly leave those copies intact. A Hue output follows its light UUID through renaming and channel reordering. A virtual or H6870 strand uses its registered identity, logical length and slot before reversal. H6870 includes a hardware ID when available. A strand registered without one cannot distinguish identical replacements at the same registration. The controller still averages its seven paired LED addresses.

The [routing plan](PYTHON.md#bind-a-logical-display) resolves opaque output IDs to logical frame slots. A missing output stays visible for repair. An overlap blocks compilation. Effect previews render in memory. You can [try a selection](USER_GUIDE.md#arrange-a-space) or save [a space](API.md#spaces) before placing any of its displays. A space groups independent displays. Combining strands into one tree instead gives them a single local map and identity.

## Joint camera survey

Calibrate each display locally first. A space scan emits synchronized optical codes across the selected outputs. It collapses paired hardware addresses before fitting the corresponding local samples. The phone sees all displays in a common frame, which requires overlapping views with enough light IDs and depth variation. A measured vertical span on one reference display converts that frame to meters.

The initial fit assumes upright, stationary displays. It estimates bottom-center position, yaw, a common horizontal scale and an independent vertical scale. Older tree maps use a different depth convention, so the solver compares a reflected Y fit and keeps it only for a substantial improvement. The transform preserves the original map and output order. The reference display starts at the origin. Single-channel displays contribute a point. A multi-channel display needs at least four matched positions. A poor fit rejects the proposal. Reported residuals describe consistency with reconstructed samples. Absolute accuracy also depends on camera coverage and the reference measurement.

## Placement in a space

Each space has its own meter coordinates and no required walls or bounds. A display can have different placements in different spaces. Unplaced displays start in a centered row, 2.5 m apart in selection order. An individual point starts at 1 m elevation and a larger display starts at ground level. These are preview defaults. Explicit placements follow their display IDs as the selection changes.

The [transform](API.md#place-and-preview-displays) anchors the center of the local X/Y bounding box at its lowest Z. The renderer scales along local axes, optionally mirrors Y for a surveyed layout, applies right-handed rotations around X, Y and Z in that order, then moves the anchor to the requested position. A point lands exactly at its position. Scaling a scan or moving a tree leaves its source map and output order intact.

One compiled set of points feeds the effect across all selected displays. The wave travels along positive X, repeating every four meters. It defaults to one meter per second. [Playback](PYTHON.md#play-a-display-or-space) accepts a saved space or a temporary selection of one or more displays.

### Playback sessions

The engine checks for conflicts using the devices in each compiled route. Separate displays and spaces can play at once if their routes use different devices. Each animation has its own clock and failure handling. A partial strand still receives a full frame, so it needs exclusive use of the strand.

Playback freezes the plan at start. Each output requests the current animation tick after opening its stream. Workers share one renderer and cache just the most recent frame. Each controller keeps its own rate and writes outside the renderer lock. A slow output skips elapsed ticks while other outputs continue. Network latency and the time lights take to show a received frame can still differ.

A named Music Assistant destination can temporarily borrow a whole space. Select that space to reclaim it. A member display can show the controlling space but cannot remove it from the group. Automatic audio can take over an individual display, and DDP or Art-Net can take over just one physical device. Other outputs keep advancing. The original program keeps its clock and resumes at the current tick on release if it is still running. Use [Take control](API.md#reclaim-an-external-destination) on the exact owner to return early.

Changing the layout takes effect on the next start. Reversing a route, losing an output or explicitly replacing the direct program can end the session. The engine attempts to restore its previous power, color or effect on the devices it still owns. It cannot reconstruct individual bulb colors last set by another app. Drivers that fail to acquire an idle output without changing it can raise `StreamUnavailableError` to suppress restoration commands.

## Music in shared coordinates

**Wave and Bass Pulse use different distances.** With a tree anchored at (0, 0, 0) and a lamp at (3, 4, 0), Wave travels three meters along X to reach the lamp from the tree's center. Bass Pulse starts at the tree's base and travels five meters to the same lamp. At 1 m/s the delays are three seconds and five seconds respectively.

With a [direct audio input](USER_GUIDE.md#choose-an-audio-input-for-direct-playback) or [Music Assistant destination](USER_GUIDE.md#sync-a-display-or-space-to-music), one beat can reach lights at different times. Bass Pulse uses the selected display's placement anchor as its origin. Each sample's delay is the three-dimensional distance to that anchor divided by the selected speed. Lights the same distance away share the same phase across controllers. The renderer timestamps incoming beats before the outputs request frames, so a delayed device joins a pulse already in flight. It stores at most 512 recent beats. Very long travel times can outlast this history.

Changing the [audio binding](API.md#direct-audio-inputs) on a direct session clears the previous feed’s beat history. The origin, placed points, speed and playback clock stay in place. A second display listening to the original feed keeps its own history.

## Keeping playback predictable

Resolve identities when opening an output. Validate and persist an edit before publishing its geometry. Rebuild transformed points and routing when a layout changes. Keep file access, Bridge queries and matching by name or identity out of the frame loop. Manual changes affect engine-rendered effects. Existing raw RGB senders keep their original frame order.

Keep camera observations, manually edited positions and space transforms separate. Future migrations should read existing maps and overrides without rewriting originals. Use virtual fixtures to test reordering, replacement, reversal and mixed-device timing before a release reaches a physical installation.
