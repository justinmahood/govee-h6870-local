# Spatial lighting roadmap

[Documentation](README.md) / Spatial lighting

The engine owns the positions that effects sample. A driver tells it which outputs it can address, how to reach them and, when available, their initial coordinates. Changing a room layout must never rearrange a vendor's configuration.

## Start with a single display

The first two increments are available in this checkout. Place the channels of an existing Hue Entertainment area in the [visual editor](USER_GUIDE.md#place-individual-lights) or through the [layout API](API.md#display-geometry). Other drivers can opt in by supplying stable output IDs. A position belongs to the physical output, even when two bulbs have identical default coordinates. Editing a position leaves color, power and transport settings alone.

The engine keeps local coordinates in the existing rendering convention. X runs left to right and Y runs back to front, both from −1 to 1. Height Z spans 0 to 1. These are relative coordinates. A camera scan and a Hue area have independent origins and scales until someone places them in a common space.

## Boundaries

| Concept | Owns | Example |
| --- | --- | --- |
| Device | Connection, capabilities and ordered output addresses | One Hue Entertainment area |
| Display | Local geometry and the binding from each sample to an output | A fixture, a strip, or a tree spanning two controllers |
| Space | Shared axes, physical dimensions and each display's position, orientation and size | A room containing the tree and lamps |
| Effect | Color as a function of time and local or shared coordinates | A wave moving across the room |

Today, editable displays follow the device boundary. Existing group arrangements still compose devices. Keep control groups useful for power and brightness even when their members belong to different spatial arrangements.

## Delivery order

Each increment should be usable on its own. Keep the default behavior for installations that have never edited a layout.

| Increment | What someone can do | Acceptance check |
| --- | --- | --- |
| 1. Local positions | Save, inspect and reset a driver's default positions through Python and HTTP. | Reorder channels, restart the engine and verify positions still follow the lights. Reject an outdated save. |
| 2. Visual editor | Place named lights in a top view, adjust elevation and inspect a 3D preview. | Separate coincident fixtures, preview without output, save and see a running spatial effect update. |
| 3. Displays and routing | Define a bulb, a strip path or a cloud of lights independently of device boundaries. | Split a Hue area into fixtures and bind a tree to two strands. Detect missing and conflicting bindings before playback. |
| 4. Room coordinates | Place displays in meters using translation, rotation and scale. | Move a calibrated tree beside a strip without rewriting either local layout. Reopen the room and reproduce its geometry. |
| 5. Effects across devices | Select a display or room for playback and set a wave speed in meters per second. | Verify arrival times on virtual outputs, then check Hue and Govee together. Keep device pacing independent. |
| 6. Calibration and import | Use scans and imported models as replaceable sources for local geometry. | Compare against known 3D fixtures and independent views. Preserve placement and output bindings when replacing a scan. |

## Next step for existing layouts

Introduce a display with its own stable ID, local points and bindings to device outputs. Start with a default display per device so an existing layout opens unchanged. Then let an operator select a subset of the area, name it and preview it independently. A two-channel strip and a lamp can share one Hue connection even when they belong to separate displays. Keep the physical connection and stream lifecycle on the device. Resolve a display's bindings before playback and report any missing or multiply assigned output.

## Keeping playback predictable

Resolve identities when opening an output. Validate and persist an edit before publishing its geometry. Rebuild transformed points and routing when a layout changes. Keep file access, Bridge queries and matching by name or identity out of the frame loop. Manual changes affect engine-rendered effects. Existing raw RGB senders keep their original frame order.

Keep camera observations, manually edited positions and room transforms separate. Future migrations should read existing maps and overrides without rewriting originals. Use virtual fixtures to test reordering, replacement, reversal and mixed-device timing before a release reaches a physical installation.
