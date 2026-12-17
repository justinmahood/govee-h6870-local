# Parallel client migration

The responsive client at `/next` uses the [server API](API.md) and the installation-relative WebSocket. Keep `/`, `/home`, `/advanced` and their deep links in service until a single client covers the tasks below. The [review walkthrough](../apps/server/README.md#review-the-new-control-page) uses a virtual engine. On a physical installation, Control changes the selected lights.

## Available in Control

- Select a display, device or saved Space. Inspect individual outputs, the current owner, an interrupted effect and saved geometry. Follow an owner and return using browser history.
- Drive complete live selections with power, brightness, RGB, effects, speed and palettes. A capable display also offers white temperature or onboard scenes. Assemblies can recall a solid or retry an unsaved preference.
- Edit an existing animation on its original playback session. Stop the selected session or a guarded direct run. Review an overlapping run before switching between a Space and individual playback. Reclaim an external feed from its owner.
- Edit the selected Music Assistant destination’s effect, palette, available speed and pulse origin. Preferences persist when the bridge is disabled. Changing a playing destination also updates its response. Visibility, pairing and input policy remain in destination settings.

## Command boundaries

Opening Control, choosing a target or browsing effects sends no light commands. Check the selection, catalog revisions, affected outputs, owner and session again at dispatch. Pass the observed guard or playback ID to the server. Reject a stale edit and show partial results. Never retry with a fresh guard.

A takeover stops the reviewed program for the whole group. Other members return to their previous states. Starting a replacement is a second request. If the selection changes or the start fails, show what stopped. A Space has no single-member detach operation. Some operations, including a solid or power change on a Space, have a layout revision but no playback precondition. A fresh read reduces the race with another client but cannot make those requests atomic.

## Before changing routes

- [ ] **Playback and inputs.** Cover temporary sets, partial outputs with explicit consent, detached and recent sessions, input binding, direct audio, live policy, bridge status and pairing. Verify waiting, restoration, delivery failures, mixed devices and simultaneous clients.
- [ ] **Library.** Edit a private copy, preview, compare, save, favorite and use it on a chosen target. Migrate saved looks without losing custom palettes or presets. Port layered Designer and separate any hardware tests from private preview.
- [ ] **Maps and devices.** Replace links to existing tools with discovery, inventory, health, stream settings, display assembly, fixed layouts, calibration, camera mapping, replay, export and Space placement. Retain stable identities, wiring order and the distinction between saved geometry and running playback.
- [ ] **Specialized controls.** Verify native scene browsing, speech, per-device diagnostics, recovery and remaining driver-specific options against the existing clients.
- [ ] **Cutover.** Exercise the complete journeys on phone and desktop, both standalone and behind Home Assistant ingress, using a packaged build. Verify old bookmarks, browser history, reconnect, saved data and rollback before changing the entry points. Remove superseded assets only after these checks pass.

## Future milestone · Isometric space preview

Keep the indoor and outdoor reference scenes and working room renderer in the design handoff. Adapt them to saved placements, calibrated coordinates and display selection. This milestone is separate from route migration.
