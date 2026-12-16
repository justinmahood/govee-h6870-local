# Wavefront product and architecture roadmap

[Documentation](README.md) / Roadmap

**Next up** — Verify the [Phase 1B inventory upgrade](INVENTORY.md) on the Home Assistant installation. Compare the tree map, Hue layouts and music destinations before and after a restart. Then move to reproducible releases in Phase 1C.

Wavefront started as a Home Assistant add-on for Govee H6870 strands. The standalone engine now runs across hardware families. Keep the [current package boundaries](ARCHITECTURE.md#component-boundaries) in the monorepo and let the next product milestones guide further changes.

## The experience we want

Start with one light. Add two strands and see one tree. Scan it with a phone. Play an animation on the tree while other lights react to music. When you want them to work together, put them in a space and send a pulse from the tree across the house or yard.

| Concept | What it owns |
| --- | --- |
| Device | Hardware connection, capabilities and addressable outputs. The driver handles vendor details such as Hue Entertainment areas. |
| Display | The thing you control. It has an identity, local geometry and bindings to physical outputs. A single device gets one automatically. |
| Space | Optional coordination of displays, with positions, orientations and dimensions in meters. |
| Effect | How light changes with time, position and inputs such as audio. |
| Input | What drives playback, from Sendspin audio to external pixel streams. |

## What works today

The [unified display model](https://github.com/justinmahood/wavefront/pull/212) now uses a [transactional inventory](ARCHITECTURE.md#saved-files) shared by the standalone engine and the Home Assistant app.

| Area | Available today | Remaining work |
| --- | --- | --- |
| Architecture | The server and Python applications can run the headless engine. Home Assistant is optional. Hardware control, rendering and streaming bridges have separate packages. | Verify the [migration to Wavefront packages and storage paths](STANDALONE.md#upgrading-to-the-wavefront-names) with existing clients. |
| Hardware | Govee H6870, virtual outputs and experimental [Philips Hue](HUE.md) support through a shared driver interface. | Exercise outages and recovery on physical devices. |
| Playback | Displays replaced the legacy Group resource. Independent animations on a mapped tree and Hue lights have run together on hardware, with separate stops and state restoration. | Recheck independent stops and state restoration after the inventory upgrade. |
| Spatial lighting | The first five [spatial milestones](SPATIAL.md#delivery-order) work, from editing positions to shared effects. Phone scans and joint surveys are available. | Measure accuracy and repeatability. Finish calibration and model import. |
| Creation and music | Mobile controls, palettes, [layered presets](PRESETS.md), browser-saved looks and [Music Assistant destinations](USER_GUIDE.md#sync-a-display-or-space-to-music) for displays and spaces. | Make looks portable across clients and build shows from them. |
| Distribution | [Release checks](../CONTRIBUTING.md#release-checks) exercise packages, the app image and Home Assistant. | Publish versioned builds and verify upgrades and rollbacks. |

## Phase 1 — Make the platform dependable

1. **1A. Unify display controls.** The [display catalog](API.md#logical-displays) includes whole-device arrangements and saved output maps. Complete displays share the [live inventory](API.md#websocket-events) and [Home Assistant controls](HOME_ASSISTANT.md#entities). [Virtual integration tests](../tests/test_ha_health.py) cover combined commands and cross-client brightness updates. The two-strand tree and Hue layouts have also been exercised on hardware.
2. **1B. Make inventory changes atomic.** The engine imports devices, displays and spaces into [SQLite (#196)](https://github.com/justinmahood/wavefront/issues/196). [Recovery tests](../tests/test_inventory_recovery.py) interrupt migration and device removal, reopen the inventory and check JSON round trips. Validate the upgrade against the live installation before release.
3. **1C. Make installs reproducible.** Publish [versioned multi-architecture images (#198)](https://github.com/justinmahood/wavefront/issues/198). Exercise a clean install, upgrade and rollback.
4. **1D. Test recovery.** Interrupt Hue Bridge connectivity during playback. Reproduce [missed color changes](https://github.com/justinmahood/wavefront/issues/84), [stale brightness](https://github.com/justinmahood/wavefront/issues/104) and [probe timeouts](https://github.com/justinmahood/wavefront/issues/116) on H6870.

**First acceptance test** — Compare a two-strand tree and a fixed layout covering whole Hue lights. Verify that both clients offer the same supported power, brightness, color and playback controls for each display. Change brightness in one client and watch the other update. Run two animations, stop either independently and reject a competing session on the same controller. Check that a partial layout cannot silently change unselected lights.

**Done when** an upgrade, restart or interrupted edit preserves a consistent installation. A failed device leaves unrelated playback running, and users can see when restoration was incomplete.

## Phase 2 — Make spatial setup reliable from a phone

Use the phone for detailed calibration and keep manual placement available for coarse adjustments. Compare repeated scans against known geometry and [independent camera views](../CONTRIBUTING.md#replay-a-live-scan). Count identified and misidentified lights. Report median and 95th percentile placement errors. Show uncertain areas so users know where another view would help.

**Done when** someone can map a tree, place it with Hue bulbs and a strip in a saved space, preview a wave and play synchronized music across all three displays. Replacing a scan or reconnecting equivalent hardware preserves placement and lets the user repair bindings without rebuilding the space.

## Phase 3 — Build shows from reusable looks

Save looks in the engine so a phone, another browser and an automation can recall the same effect, palette, speed and audio settings. Build transitions, timed cues, schedules and sharing on top of existing Designer presets.

**Done when** someone can compose a show on one client, run it from another after a restart and stop it cleanly without disturbing other displays.

## Phase 4 — Expand hardware support

Use a native WLED output driver as the next candidate. Today's [virtual WLED interface](ARCHITECTURE.md#virtual-wled) lets external clients drive Wavefront. A physical driver would let Wavefront drive WLED hardware. Document the [driver interface](ARCHITECTURE.md#register-an-application-driver) and reusable tests along the way.

**Done when** a new driver can join a mixed space without vendor-specific UI or effect code. Verify independent frame pacing under load with virtual fixtures and physical hardware.

## Keeping the roadmap current

For each iteration, pick a user-visible outcome and a way to verify it. Keep implementation details in the relevant issue or PR. When a milestone lands, link the evidence here and update the baseline and next step. Distinguish automated checks from physical validation.
