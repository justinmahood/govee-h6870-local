# Parallel client migration

The responsive client at `/next` uses the [server API](API.md) and the installation-relative WebSocket. Keep `/`, `/home`, `/advanced` and their deep links in service until a single client covers the tasks below. Follow the [review walkthrough](../apps/server/README.md#review-the-new-control-page) or install the [UI-only panel](../apps/panel/README.md) alongside an existing Home Assistant app. Control changes the selected lights.

## Available in Control

- Select a display, device or saved Space. Inspect individual outputs, the current owner, an interrupted effect and saved geometry. Follow an owner and return using browser history.
- Drive complete live selections with power, brightness, RGB, effects, speed and palettes. A capable display also offers white temperature or onboard scenes. Assemblies can recall a solid or retry an unsaved preference.
- Edit an existing animation on its original playback session. Stop the selected session or a guarded direct run. Review an overlapping run before switching between a Space and individual playback. Reclaim an external feed from its owner.
- Switch between **Effects** for immediate playback and **Music effects** for the selected Music Assistant destination. The music grid and search use only audio-reactive effects. **Ignore music** keeps the destination visible and connected while preventing music sent to it from claiming lights. Select an effect to respond again. The initial tab follows the exact owner. A later change in playback leaves the tab alone. Edit the destination’s effect, palette, available speed and pulse origin. Preferences persist when the bridge is disabled. Changing a playing destination also updates its response. Visibility, pairing and input policy remain in destination settings.

## Command boundaries

Opening Control, choosing a target or browsing effects sends no light commands. Check the selection, catalog revisions, affected outputs, owner and session again at dispatch. Pass the observed guard or playback ID to the server. Reject a stale edit and show partial results. Never retry with a fresh guard.

A takeover stops the reviewed program for the whole group. Other members return to their previous states. Starting a replacement is a second request. If the selection changes or the start fails, show what stopped. A Space has no single-member detach operation. Some operations, including a solid or power change on a Space, have a layout revision but no playback precondition. A fresh read reduces the race with another client but cannot make those requests atomic.

## Library and setup

- **Edit a copy** takes the current effect into Library. Changes there request preview frames from the engine. The draft is scoped to a target in this tab. Save a look on this browser or use it on the named selection. Designer saves layered presets on the engine and labels its live hardware switch with the destination.
- **Maps & devices** lists displays, Spaces and their underlying devices. Add lights, configure drivers, build a display, edit positions, scan and export a map, place displays in a Space or inspect diagnostics. Camera work and calibration patterns can affect hardware.
- **Playback & inputs** exposes temporary selections, partial outputs, active and recent sessions and input binding. Music Assistant destinations, pairing, direct inputs, stream settings, onboard scenes and speech have their own tools.
- A tool can inspect a different device using `focus`. Returning to Control uses the original `target`. Reusing the existing tool implementations keeps their hardware capabilities available while the layout evolves.

## Before changing routes

- [ ] Verify external audio arrival and restoration, competing clients, delivery failures, partial outputs and playback after changing a running layout on supported hardware.
- [ ] Verify discovery, camera permissions, calibration, recovery, speech and native scenes across drivers on phone and desktop.
- [ ] Check saved looks across installations. A separate ingress panel has a separate browser storage path. Engine presets remain shared.
- [ ] Recheck bookmarks, browser history, reconnect and rollback in packaged standalone and Home Assistant installations. Keep the original routes until the replacement has passed these checks.

## Future milestone · Isometric space preview

Keep the indoor and outdoor reference scenes and working room renderer in the design handoff. Adapt them to saved placements, calibrated coordinates and display selection. This milestone is separate from route migration.
