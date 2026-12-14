# Mobile lighting prototype

A browser-only exploration of everyday controls, spatial editing and display selection. “Light studio” is a working title. This directory runs separately from the engine, Home Assistant and production web assets. It sends no hardware commands.

## Run it

From the repository root, with Python 3.11 or newer, start the preview on the Mac’s Tailscale interface.

```sh
python3 prototypes/lighting/serve.py --bind "$(tailscale ip -4)"
```

Open the printed address on a phone connected to the same tailnet. The default port is 8113. Omit `--bind` for a loopback-only preview. Use repeated `--bind` options for additional trusted private interfaces. Stop the server with Ctrl+C. There is no sign-in. Anyone who can reach a bound address can view the preview and coordinates.

## Try the flows

- **Control** (`#control`) · A new preview opens directly on the Christmas tree. Pick a look, color or brightness. With more lights, tap the title to switch displays. **Choose several** changes them together for this session. **Save as room** gives that selection a name and makes it available after a reload.
- **Music** (`#music`) · Press Play to hear an original loop. Use the same chooser to decide which displays should follow the music. Switch visualizers or open Tune for sensitivity, smoothing and Sendspin timing.
- **Create** (`#create`, also `#designer`) · Try a motion, direction, speed, palette and audio response. Save as creates a reusable look in this browser.
- **Setup** (`#setup`) · Add the simulated reading lamp with one tap or choose several fixtures using Add lights. Each gets its own display. Combine parts of a single object to give them one name and one look. Tap a display to rename or separate it. Rooms keep displays independent. You can edit room membership, arrange lights spatially or inspect connected devices here.

### Try a temporary adjustment

Select the tree and reading lamp together. Start music, then tap the lamp in the room preview or use **Adjust one light**. Pick warm white and a duration. **Rejoin** restores the current frame without restarting playback. Timed and manual changes survive reloads. An adjustment set to end with the current effect also ends on a reload. Temporary changes apply to individual Hue lights. The two tree strands share a placement, and the preview treats the first and second halves of the scan as separate strands if you split the tree.

### Existing previews

The first load imports earlier browser settings, saved looks, names and coordinates. Existing Hue channels appear as a reading lamp, a table lamp and the remaining group. Fixture names and positions in the scene are examples. Use a private browsing window to try a fresh tree-only setup without clearing your existing preview.

Rooms share one spatial layout. In Setup, open a room and tap **Arrange in 3D** to work with its members, or use **Spatial layout** to see all added lights. Drag markers in Floor plan and select overlapping lights by name. Compare Example room and Bridge layout under Starting positions. Undo restores the previous placement.

Changes persist in local storage per browser and origin. Settings includes reduced motion and a reset for this preview. The room, dimensions, effect algorithms and initial Hue positions are illustrative. The renderer scales the scan into the example tree and projects normalized Hue coordinates into that room when Bridge layout is selected. The preview does not estimate real light output or physical room dimensions.

## Audio preview

The source menu offers two simulated bridge inputs and a local file picker. Music Assistant demonstrates Sendspin timing and album colors. WLED AudioSync demonstrates audio without that metadata. Neither connects to a real bridge. Choose a short browser-decodable audio file up to 24 MB to try your own track. The browser decodes it in memory. File names and contents stay out of storage and network requests.

Playback starts on a tap, loops and pauses when the page is hidden. Muting silences the speakers while keeping the lights reactive. A Web Audio analyzer measures the playing track in 16 bands. The Sendspin demo uses a second, inaudible playhead so negative offsets advance the visualization and positive offsets delay it. The six visualizer choices illustrate the interaction with the room, independently of the engine renderer.

In Create, choose an audio response, press Play to audition it and save the look. Music → My look uses that response. Changing the music target leaves the other display on its manual look. Pause to return to ordinary lighting.

## Optional geometry

The default scene uses generated data. Pass `--snapshot /path/to/snapshot.json` to load a local scan. Supply a JSON object with a `tree` array of 500 objects containing numeric `x`, `y`, `z` fields and a `points` array of ten numeric Hue XYZ triples. Keep the file outside the repository. Only these coordinates and the allowlisted static assets are served.

## Checks

```sh
python3 -m unittest discover -s prototypes/lighting
node --test prototypes/lighting/*.test.mjs
for file in prototypes/lighting/*.js; do node --check "$file" || exit 1; done
```

On a phone, verify that dragging a marker changes only that fixture, Undo restores its position and a saved look survives a reload. Try changing Hue while the tree is running a different look.
