# Control, effects and playback across Wavefront clients

**Implementation and validation record · M1–M4 · 16 December 2026 · [Roadmap](ROADMAP.md)**

Start with the [current architecture](ARCHITECTURE.md#control-during-playback) and [client API](API.md#guarding-edits-and-stop). The checkpoints below record each milestone at the time it ran. For the latest results, see [M4 installation checks](#m4-installation-checks). The original proposal and test matrix below the checkpoints retain baseline observations, proposed interfaces and deferred checks.

[Product model](ARCHITECTURE_RECOMMENDATION.md) · [Milestones](#what-should-ship) · [Control contract](#control-contract) · [Engine design](#engine-design) · [Migration](#migration) · [Regression matrix](#regression-matrix) · [Proving exercises](#three-proving-exercises) · [Rollout](#rollout)

## Where this fits in the stack

The [current stack](images/wavefront-stack.svg) shows the journey from clients to lights. This comparison opens up the **Wavefront Engine** box. The control coordinator sits just inside the engine, where a command becomes a device write or a playback operation. The server, WLED bridge and Python hosts keep their existing entry points.

[![Baseline and target component paths inside the Wavefront engine](images/control-ownership.svg)](images/control-ownership.svg)

At the baseline, a fresh Spin from Home Assistant (HA) could start a display worker, while Play in Control used `SpacePlayback`. M1 keeps both renderers and puts [one control coordinator](../packages/engine/src/wavefront_engine/engine/control.py) above them. It records the owner even if a strand is unreachable. The [M2 checkpoint](#m2-implementation-checkpoint) shares frame sampling and scheduling under that coordinator. The [M3 checkpoint](#m3-implementation-checkpoint) adds timed programs and audio bindings to the same player. The [M4 checkpoint](#m4-implementation-checkpoint) covers external takeover and reclaim.

Read the right side in two steps. First the engine authorizes a direct command or external session. Then it selects an execution path. Wavefront executes a program using any bound inputs, xLights supplies finished RGB frames, and device firmware runs native scenes. Only the first path needs the Wavefront playback clock. Every physical write needs current permission. The diagram omits readback, inventory publication and temporary calibration work.

## What should ship

**One installation, one current contract.** Change the engine, Python callers, server, Control, Advanced, bridges and HA integration together. Drop old response parsers, API negotiation, mixed-version testing and the parallel player switch. Remove each superseded path once its replacement passes the relevant tests. Keep persistent data, entity identities, pairings and third-party protocols intact. Roll back a matched build and its data if necessary.

### Four architectural milestones

Use these as the review and deployment boundaries. The numbered steps below identify the engineering work. They can overlap inside a milestone. Test each change locally and carry its regression checks forward.

| Milestone | Implementation order | Acceptance check |
|---|---|---|
| M1 · One owner per display | Start with the two failing Stop cases. Extract only the target resolution and run identity needed from steps 3–4. Use them for steps 1–2, then complete the shared control view and guarded actions in step 4. | Start Spin from HA, dim from Control and stop from a second client with one strand failing. Reverse the clients. Verify the owner, no writes to an unrelated off light, no duplicate restores and no stale Stop or late frame overriding a new command. |
| M2 · One playback and delivery path | Step 5 plus the direct writers and renderer parity checks in 6d. Move the two-strand display first, then single devices. Keep the existing coordinated clock and route compiler. | A slow strand cannot hold up the other or an unrelated command. Verify current-tick recovery, failure reporting and exact return states. Test Govee and Hue together on the installation. Run the driver checks from T29. |
| M3 · Extensible programs and inputs | Steps 6a–6c and the remaining audio writers in 6d. Wrap existing effects first. Add only what the three proving exercises require. | Run the 30-second show, swap Sendspin for synthetic audio under direct control and replace Spot with the independent strip. Check T27–T29 without external interruption. No production show editor or plugin framework. |
| M4 · External control and reclaim | Steps 7–8. Connect session start, end and leave to the existing coordinator. Finish the interrupted-show trials in T27 and T29. | Verify the same Bass Pulse under direct and group control, natural release, Take control, lost confirmation, new group selection and continuous DDP traffic. Check real membership and speaker continuity. Restart and confirm the installation is intact. |

**Investigate the riskiest dependency during M1.** Exercise the Sendspin leave request with a fake client, then with a separately named test destination using a distinct identity and no physical outputs. Add it to a test playback group. Record what Music Assistant reports on departure and reselection, and whether the speakers keep playing. Never advertise a copy of a live destination. If confirmation is unreliable, preserve the local reclaim guarantee and explicit unconfirmed state in [7b](#7b-reclaim-one-destination). Complete this check before promising confirmed departure in the UI.

### M1 implementation and verification

The [control coordinator](../packages/engine/src/wavefront_engine/engine/control.py) tracks active runs against physical device registrations. A command can reserve the affected members and their peers without holding the registry lock during driver calls. [Output routing](../packages/engine/src/wavefront_engine/engine/displays.py) is shared with rendering. Portable dimming skips space placement and presets. [Control state](../packages/engine/src/wavefront_engine/engine/sources.py) travels with the live rows, separately from delivered frames.

- [Engine tests](../tests/test_control_contract.py) cover idle and repeated Stop, replacement and stale guards, duplicate targets, failed Off, partial restore errors and a delayed frame held across a real handoff. [Native scene tests](../tests/test_commands.py) cover partial uploads and changed membership.
- [HA integration tests](../tests/test_ha_health.py) use the HTTP server, WebSocket snapshots and virtual drivers. Start Spin via HA, reject a strand's writes, reconnect, dim to 42% through the Control endpoint and stop via its guard. Reverse the clients. The healthy member receives one restore and retains the new level. The broadcast test counts zero writes on an unrelated off light.
- [WLED](../tests/test_wled_runtime.py) checks the effective session style via GET and verbose POST, a stale Solid command and a member takeover. [Browser checks](../tests/test_device_ui.js) exercise degraded controls, pending edits and RGB with a remembered white temperature.
- [Sendspin probe](../tests/test_sendspin_targets.py) exercises the pinned client offline with a recording connection. It emits one `client/leave` and rejects a disconnected request. The live Music Assistant membership, reselection and speaker continuity checks remain open.

**Batch and reconnect.** The [current API](API.md#guarding-edits-and-stop) accepts an observed display ID and guard for each batch item. It validates the complete request, reserves eligible runs together, signals each worker and drains restorations concurrently. Snapshot and polling responses include one `active_runs` entry per direct run. A test removes a playing layout, reconnects and stops the original session using its captured ID and guard. Spaces and temporary selections still use the playback endpoint.

**Scope still open.** Clients use guard comparisons, request ordering and full resync. A shared boot identifier and monotonic event sequence across all clients remain open. M2 consolidates the writers and handles mixed return states and slow drivers. External controller sessions and Take control remain in M4.

### M1 hardware check · 16 December 2026

On Home Assistant OS with Core 2026.12.1, replaced the running store beta (`0.4.0b3`, `bcd1ff6`) with the local M1 working tree based on `e069409`. The unstamped development app reports `0.3.6` and a null revision. SHA-256 prefixes for the staged archives were `2ec83920f7693d88` (app) and `81fa727cd7b89202` (integration). Kept the beta stopped with manual startup and retained its data and previous integration for rollback.

After importing the installation, restarted the app without the import directory and restarted Core with the matching integration. Device and display mappings, including the 500-pixel tree, matched the baseline. All 198 Wavefront entity IDs, unique IDs and disabled settings matched. All three enabled Sendspin destinations reconnected.

| Exercise on the live engine | Observation |
|---|---|
| Start coordinated Spin through Control's API. Dim and stop from HA. | Both H6870 controllers reported 42% while playing and retained it after Stop. The other display sharing those strands had no Stop action and its Stop request returned 409. |
| Turn one Hue accent off. Send idle Stop twice, once with redundant power-on, then stop Spin. | A fresh Hue readback still showed off. Restoring power reproduced the starting brightness, temperature and color. The virtual test separately counts driver calls. |
| Start Spin from HA. Send the previous run's Stop and speed edit. Dim via Control and reconnect HA over WebSocket. | Both stale requests returned 409 and the batch reported stale. The new run kept its identity. Both controllers and the reconnected HA light showed 65%. Duplicate batch targets produced one stopped result, and a retry returned stale. |
| Override one strand with a solid color during a new Spin. | The peer returned to its prior solid. Both hardware readbacks held through a late Stop and a two-second observation. |

Restored the original coordinated Spin at 100% brightness, speed 50 and Default palette. All 13 device readbacks matched the starting snapshot. Both strand counters advanced past 2,000 frames with zero reported delivery errors. Frame counts measure sender progress. No visual synchronization or packet receipt measurement was made.

The first pass used a separate Core 2026.12.1 process running the integration's light and button methods over the LAN. Verified the installed integration and served Control and Advanced scripts by checksum. Failure injection used virtual drivers. Physical outages and Music Assistant group departure remain untested on the installation.

#### Signed-in dashboard follow-up

The live HA light dialog exposed a brightness regression across two runs. Dim Spin to 99% in HA, choose Rings, dim to 89% in Wavefront Control, reload HA, press the display's Stop Effect button and start Spin again in HA. Stop retained 89%, but the new effect reapplied the assembly's saved 99%. The first hardware pass had started the next effect after an HA dim, so the saved and live values still agreed.

Reproduced this in the [engine](../tests/test_control_contract.py) and [HA integration](../tests/test_ha_health.py). Updated [display commands](../packages/engine/src/wavefront_engine/engine/display_runtime.py) to use the common member level unless the request specifies a brightness. Mixed levels retain the previous saved-level fallback. Rebuilt the app with one changed module (SHA-256 prefix `17f14982cbcbd306`). The full server suite passed 1,182 tests and the separate HA suite passed 32.

On the repeat, the HA dialog, Control and both physical Govee readbacks stayed at 89% through the new Spin. Control also stopped the HA-started run and HA showed Effect Off. Starting coordinated Spin again from Control restored the original style and brightness. All 13 device readbacks, display geometries and playback settings matched the prior snapshot. HA reconnected automatically after the app rebuild. The already-open Control panel asked for a display catalog refresh and recovered with one click.

### M2 implementation checkpoint

**Branch** `codex/unified-playback-delivery` builds on M1 at `9b5b34e`. The local checks below use virtual devices, an independent example driver and a loopback HA client. The [hardware check](#m2-hardware-check) covers the first deployment at `7a71960` and the Hue follow-up.

| Exercise | Observed result |
|---|---|
| T07 and T10, slow delivery | A 120 ms delay on Upper previously limited Lower to 13 frames through live controls over 1.5 seconds. Lower now wrote 45 through live controls and 45 through coordinated playback. Maximum gaps were 44 ms and 43 ms respectively in one local run. The [gated tests](../tests/test_control_contract.py) require four advancing frames, an inventory refresh and an unrelated dim before unblocking Upper. |
| T02, T06 and T11, ownership and return | A first-frame transport refusal ends the direct display run. The healthy peer restores once. Mid-run loss reports the failed member while the peer advances. Stop preserves distinct member levels and an initially off light. Explicit Recall solid applies the display's saved color and brightness. Power cycling and replacing a member no longer launch a retired effect by name. |
| T08, delayed commands | [Manual dispatch](../packages/engine/src/wavefront_engine/engine/member_commands.py) gives group writes one deadline. Pending registrations reject conflicting commands until the call ends. Tests block one or two members, a single-output selection and Stop during a handshake. The final event carries the original operation ID. A separate save failure can be retried without light writes. |
| T14, renderer parity | [Fixed-tick tests](../tests/test_pacing.py) compare Spin, Rings, Barber, Wave and a custom preset across two coordinate scales. The local Spin orientation check preserves phase across a speed change. Saving a running preset changes the next start. |
| T29, independent hardware contract | [Shared driver checks](../tests/driver_contract.py) run on virtual output and the independent RGB strip. A [517-pixel space](../tests/test_driver_contract.py) combines two 250-pixel strands and a 17-pixel strip. During a blocked strip write, both tree outputs advance. The test also exercises recovery, retry exhaustion, dimming, restoration, a fresh start and close. |

**Implementation boundary.** [FrameSession](../packages/engine/src/wavefront_engine/engine/delivery.py) owns the timeline, per-output slots and paced delivery. The direct adapter handles device and display admission, cancellation and restoration. The coordinated adapter retains the space compiler, session IDs and audio lifecycle. Both use the same driver write path. An output that finishes a slow handshake samples the current frame. An explicit refusal leaves unacquired hardware untouched.

[Control tests](../tests/test_control_contract.py) exercise overlapping and disjoint starts, a rejected standalone acquisition, saved preferences after live edits, and route reuse after failed and successful geometry changes. Run settings stay visible even while a member is still connecting. The catalog caches immutable slot assignments and checks current registrations at command time.

**Local verification.** The application suite with the Hue fix passed 1,199 tests and 2,956 subtests. The separate HA Core suite passed 32 tests and Node passed 29. Package builds and isolated installation checks passed. Fault injection used virtual drivers. The composite show and external reclaim portions of T29 belong to M3 and M4.

#### M2 hardware check

On 16 December 2026, backed up the local Wavefront app and rebuilt it on Home Assistant. Verified source revision `7a719607e3bae583a91a0b329466b7935e83b1cd` through `/api/info`. Ran the integration's light and Stop Effect methods from an isolated HA Core 2026.12.1 process and sent Control API requests over the LAN. The test targeted the two Govee H6870 strands in MEGATREE and the two Hue Mantle accents. The nine Family Room lights stayed outside the selection.

| Spin start → Stop | First completed writes | Largest gap per output | Stop duration | Return state |
|---|---|---|---|---|
| HA → Control, tree | 119 / 120 ms | 42 / 41 ms | 94 ms | The strands retained 72% and 48%. Live speed 37 and Aurora reverted to the saved 65 and Christmas Classic. |
| Control → HA, tree | 115 / 116 ms | 38 / 38 ms | 91 ms | The previous Stop guard returned HTTP 409. HA dimmed both strands to 65% and both retained it. |
| HA → Control, Mantle | 2,650 / 2,650 ms | 34 / 34 ms | 2,567 ms | After a dim to 64%, the first light returned to native white at 6,061 K and 64%. The second went back off at its prior 100% setting. |
| Temporary coordinated selection, 502 pixels | Tree 114 / 115 ms, Hue 1,524 / 1,527 ms | Tree 37 / 38 ms, Hue 45 / 41 ms | 2,249 ms | Tree returned at 80%, Mantle at 60% in native white. |

All four runs reported zero delivery errors. The mixed run finished with 165 writes per strand and 123 per accent. Hue acquisition left the tree running for about 1.4 seconds before the first Hue write. The slowest Hue Stop took most of the three-second direct command budget. Timing measures driver completions at the engine. Fixed-tick tests check animation phase. Visible phase alignment and physical network loss were not measured on this installation.

**Delayed Hue regression.** Immediately after the mixed Stop, set both accents back to 100% and restore coordinated Spin on the tree. All 13 readbacks initially matched the starting snapshot. A second check over two minutes later found both Hue accents at 60% in color mode. The Bridge's initial response can reflect a cached setting. A brightness change just after Stop cleared Wavefront's pending white confirmation.

Restored 165 mirek and 100% through the native Home Assistant light entities. The [Hue regression test](../tests/test_hue_fixtures.py) failed for both exact and rounded brightness on the original driver. The fix preserves the original confirmation window after a changed level. A matching read allows one guarded write of that level and temperature. The bridge adapter rechecks the exact state immediately before writing. A failed command, missing or changed reading, explicit power or color command, new stream or expired window cancels the confirmation.

#### M2 hardware repeat

Deployed `92dff7ecc1c14b4e9ca7d5d7d0bce30632b72612` after the Hue change in `442f6a9`. The only changes in the deployed bundle were the Hue adapter and revision stamp. Verified the running revision and repeated all four cases. The stale guard again returned 409. Each direction retained the requested levels and the initially off accent went back off.

| Spin start → Stop | First completed writes | Largest gap per output | Stop duration |
|---|---|---|---|
| HA → Control, tree | 126 / 125 ms | 44 / 45 ms | 96 ms |
| Control → HA, tree | 114 / 115 ms | 35 / 35 ms | 92 ms |
| HA → Control, Mantle | 1,912 / 1,911 ms | 35 / 36 ms | 2,369 ms |
| Temporary coordinated selection, 502 pixels | Tree 117 / 117 ms, Hue 1,544 / 1,545 ms | Tree 41 / 40 ms, Hue 36 / 36 ms | 2,208 ms |

The mixed run accepted the request in 12 ms. The tree completed 166 writes per strand and Hue completed 123 per accent. All four outputs advanced after independent brightness edits. There were zero delivery errors. Stop restored 80% on the tree and 60% native white on the accents.

For a repeatable check, return the levels to 100% immediately after the first matching readback. Resume the original coordinated tree effect. Compare all device readbacks against the starting values for at least three minutes, including a check after 150 seconds. Verify advancing frame counts, delivery errors, active session count, layout data and music destinations. A single fresh Bridge reading right after Stop missed the original regression.

**Result.** All ten samples through 180 seconds matched the original 13 device readings. Both accents held 100% at 6,061 K. At 180 seconds Spin had advanced to 5,451 frames per strand without a delivery error. The final comparison confirmed all 13 devices reachable with newer readings, identical saved geometry and playback settings, three connected idle music destinations and one healthy tree run at 100%, speed 50 and Default palette. The local app remains on automatic startup.

### M3 implementation checkpoint

**Deployed app revision `2054141` on `codex/m3-programs-inputs`.** The [program](../packages/engine/src/wavefront_engine/engine/programs.py) computes one ordered frame from elapsed time, geometry and any bound audio. The [timeline](../packages/engine/src/wavefront_engine/engine/delivery.py) shares that sample across writers. The existing coordinator still determines who may write. Selecting an input on a direct run gives the provider no right to take over another display.

| Direct playback trial | Observed result |
|---|---|
| [T27 · Timed show](../tests/test_program_playback.py) | A 500-point Tree ran Rings alongside a pulsing amber Spot. From 10 to 12 seconds both faded into one placed Wave. Preview and routed samples matched at 0, 9, 10, 11, 12, 16 and 29 seconds. One admission, one playback ID and one baseline per output lasted across the cues. At 30 seconds each output restored once, including the edited brightness. Stop during the fade and a stale completion after a replacement were tested separately. |
| [T28 · Audio changes](../tests/test_input_providers.py) | With Live Sync off, Candy Cane Vortex switched from the normalized Sendspin feed to a host-registered feed, back and then to no audio. It kept phase and ownership. Bass Pulse waited on loss, accepted silence as a valid sample and resumed on fresh data. Old beats and invalid edits were rejected. A second display continued listening to its chosen feed. The tests supplied both feeds locally. |
| [T29 · Independent driver](../tests/test_driver_contract.py) | The same show ran with the [example RGB driver](../examples/rgb_output.py) over an in-memory transport. The test compared all 517 samples including strip order and dimming. When the strip connected at 16 seconds, its first frame was six seconds into Wave. The Tree continued while the strip waited. |

**Designer and Live Sync.** [Designer draft preview](../packages/engine/src/wavefront_engine/engine/designer.py) and saved playback share the [preset sampler](../packages/engine/src/wavefront_engine/engine/animations.py). A [parity test](../tests/test_runtime_designer.py) compares frames on out-of-range geometry, edits a draft with layers already moving, and reverses the geometry without restarting the animation.

Before this migration a single automatic audio update produced exactly one frame. A sparse producer could freeze the animation. [LiveSession](../packages/engine/src/wavefront_engine/engine/delivery.py) now shares the clock and per-output scheduling used by other programs. First delivery still resolves per-member eligibility synchronously, including individual speech and fallback. A slow initial connection can delay that first routing call. After admission, a [blocked writer](../tests/test_runtime_audio.py) cannot hold back its peer in either an assembly or separate displays. Further checks cover loss after 2.5 seconds, consuming flash edges once, failed writes, restoration, late completion after reuse of an input name, and cancellation during shutdown.

**Verification.** The application suite passed 1,214 tests and 2,991 subtests including the mixed-display regression. The separate Home Assistant Core 2026.12.1 suite passed 32 tests. All 29 Node tests and the isolated package builds and installation checks passed. The orientation test waits for each mocked strand to deliver before editing and requires both to advance afterward. The old fixed 120 ms delay could sample a display while only one writer was active.

**Scope.** The [input picker](../apps/server/src/server/static/spaces.js) uses the [direct inputs API](API.md#direct-audio-inputs). Existing opt-in Live Sync requests still use `audio_source`. The show is an internal test fixture. A public format, editor and scheduler are deferred. M4 covers external interruption, reclaim and confirmed group departure.

#### M3 hardware check

On 16 December 2026, took a Wavefront-only backup, preserved the M2 source bundle and rebuilt the local Wavefront app on Home Assistant. Verified `2054141396d7889c824b829e65b578a588093981` through `/api/info`. The HA integration was unchanged. Recorded saved layouts, placements, presets, Live Sync permissions, destinations, active playback and 13 device readbacks before the change.

| Trial | Observation |
|---|---|
| Live Designer draft | Sent Candy Cane Vortex to both MEGATREE strands via `/ws/designer`. Received 28 distinct 500-pixel frames before editing and 28 after editing. Both strands reflected the edited label and released on disconnect. The draft was never saved. |
| Automatic audio | Sent low-level synthetic WLED AudioSync packets by unicast to the installed app. Only the tree strands opted in. Both ran Center Burst and reached 57 deliveries each at the second sample. First writes took 113 and 114 ms. Largest gaps were 35 and 34 ms. The tree released after the packets ceased. |
| Direct audio | Started Bass Pulse on the tree with idle Sendspin. A stale input edit returned 409. Binding WLED started playback without a second automatic writer. Signal loss returned to waiting. Switching back to Sendspin kept the same session. Stop from waiting took 6 ms after 169 deliveries per strand. |
| Two independent displays | MEGATREE ran automatic Center Burst while Mantle ran direct 3D Spectrum on two Hue accents. Changed only Mantle from WLED to idle Sendspin and back in 7 and 8 ms. Both edits kept the playback ID and original first-write timestamps. Each Hue light advanced from 48 to 74 to 101 frames. The tree advanced from 103 to 130 to 156 per strand, then to 227 while Mantle took 2,358 ms to stop. The [automated regression](../tests/test_input_providers.py) repeats that ownership and progress check. |

All measured runs reported zero delivery errors. The numbers measure driver delivery and API response times. Visual alignment was not measured. The test used a real WLED receiver with generated input and a connected but idle Sendspin client. No speakers, playback groups or Music Assistant memberships were changed. The [M4 checks](#m4-installation-checks) cover active music, interruption and confirmed departure.

**Restoration.** Resumed the original coordinated Spin with speed 50 and the Default palette. Ten samples over 180 seconds matched the starting readbacks on all 13 reachable devices. Both Hue accents supplied fresh readings at each check. Each tree strand reached 5,696 frames with zero delivery errors. The final comparison found unchanged layouts, placements, presets, sync permissions and destination settings, with three enabled destinations connected and idle. The M3 app remains on automatic startup.

### M4 implementation checkpoint

The stack includes [effective state](https://github.com/justinmahood/wavefront/pull/221), [M1](https://github.com/justinmahood/wavefront/pull/222), [M2](https://github.com/justinmahood/wavefront/pull/224) and [M3](https://github.com/justinmahood/wavefront/pull/223). M4 builds on `dc9e7db`. See [installation checks](#m4-installation-checks) for the tested builds and restoration details.

The [coordinator](../packages/engine/src/wavefront_engine/engine/control.py) now indexes two things for each physical registration. A direct run records what can resume. The external session records who currently controls delivery. A named destination can cover several outputs. Each active DDP or Art-Net range belongs to one device. Automatic audio follows an inferred interval on the affected display or device. A passive audio feed carries no permission to take control.

| Trial | Local observation |
|---|---|
| [Interrupted show](../tests/test_program_playback.py) | Before the change the direct player reported `Control changed on upper` and failed. The trial lends the whole room to a music destination at 11 seconds, once with a one-pixel spot and once with the independent 17-pixel strip. At 16 seconds it verifies the original playback ID, six seconds of Wave, the edited brightness and no intermediate solid write. Stopping or reaching 30 seconds under the borrower prevents resumption and restores each device once on release. |
| [Admission and recovery](../tests/test_music_targets.py) | A room with a blocked member leaves an existing Tree session running. A failed first write on Spot releases the other outputs. Direct Rings, armed Bass Pulse, an audio gap and a dual-purpose preset exercise separate controller and input lifetimes. |
| [Group interaction](../tests/test_sendspin_targets.py) | A fake Music Assistant connection drives the real bridge clock and server. Duplicate reclaim coalesces. Old guards, queued frames and reconnect replay cannot take control back. A changed group prevents a delayed leave. The installed client wire test checks the leave message separately. |
| [Raw input](../tests/test_program_playback.py) | Upper yields to finished RGB while Lower advances. After reclaim, seven seconds of valid suppressed packets do no work on the light. A new update after three idle seconds receives a new session. A separate test sends 501 asymmetric samples in Spot-first order through the route compiler without binding a renderer. |
| [Clients](API.md#reclaim-an-external-destination) | Home and Advanced use the observed action and guard. HA requires a single exact target. WLED Solid, effect and color writes cannot implicitly reclaim a named destination. |
| [Automatic audio](../tests/test_runtime_audio.py) | Reclaim blocks the same feed on the exact recipients, including individual fallback. Another light continues. Release permits a fresh interval. The same samples remain available to an explicitly bound program. |
| Temporary tools | [Designer disconnect](../tests/test_runtime_designer.py) cannot revive a stopped run after Off or overwrite a new color. The suite also covers [camera replacement and cancellation](../tests/test_live_mapper.py), [survey interruption and Identify](../tests/test_hue_driver.py) and [speech expiry](../tests/test_arbitration.py). |

**Local verification.** The final build passed 1,235 application tests and 3,008 subtests. The isolated Home Assistant suite passed 33 tests and the Node suite passed 30. Package checks built and installed the engine, bridge variants and application. The local Sendspin wire test used aiosendspin 13.1.0. The arbitration tests caught a regression when Sendspin took over from DDP. Preserving the original DDP deadline allows a still-valid range to return on a policy change without extending its lifetime.

### M4 installation checks

Home Assistant Core 2026.12.1 ran the matching integration and local Wavefront app. Kept a pre-upgrade backup and checked the staged bundles by SHA-256. The first hardware pass used `46b8e8e`. The departure fix ran on `1e75c50`. The installed build `f035b74` adds clearer scope and result wording, with the same engine and bridge. The six changed web assets served by the app and the six changed integration files on the host matched the checkout. Automatic startup is enabled.

**What changed after the first pass.** Music Assistant reported that the tree had left, yet the Control page warned that it could not confirm departure. That message also persisted when the tree rejoined. The [bridge](../packages/bridges/src/wavefront_bridges/sendspin.py) now listens before sending leave. It confirms exit from an observed group only on a different stopped group on the same connection. A socket write, silence, pause or disconnect alone cannot confirm it. A change before dispatch prevents the send. [Control](../apps/server/src/server/static/home.js) clears old success feedback when another session takes over. [Advanced](../apps/server/src/server/static/light_commands.js) keeps the result scoped to the display across redraws and late replies.

| Trial | Observed on the installation |
|---|---|
| Named display | With MEGATREE selected in an idle Music Assistant group, Spin kept playing. Starting music drove Bass Pulse. Changing to Rings and back to Bass Pulse kept the same external session. Pause resumed Spin. Play started music again. Repeated Take control and reselection worked. The corrected bridge reported `confirmed` and Music Assistant independently showed MEGATREE unchecked. A new selection cleared the old success notice. |
| Independent displays | Grouped MEGATREE and Mantle as separate destinations. Reclaiming the tree through the HA Python client took 21 ms. Mantle stayed grouped and each Hue accent advanced 30 frames. Repeating in reverse through Control left MEGATREE playing Bass Pulse. Both displays had independent ownership even in one playback group. |
| Whole space | Created a temporary space containing both displays and selected it alone. All four devices received frames. The tree linked to the owning space and a member reclaim returned 409. The HA client reclaimed the space in 2,323 ms including the Hue release. The bridge reported `confirmed`. Music Assistant showed only the still-playing browser player. The original Spin session advanced again. Removed the test space and verified it disappeared from both selection lists. |
| One-way audio | Generated WLED AudioSync traffic interrupted Spin. A member reclaim and an ordinary effect replacement returned 409. Explicit HA client reclaim took 7 ms. Packets continued beyond the lease without reacquiring either strand. A new interval after a gap succeeded. |
| Finished frames | Generated DDP traffic targeted the first 250 pixels only. The other strand advanced 21 frames while the first stayed suspended. The final run reclaimed it in 8 ms. Continued packets stayed suppressed. After a quiet gap, Art-Net on the same range was admitted. An old guard returned 409. Silence restored the same Spin session. |
| Temporary tools | A live Designer preview sent 28 distinct frames before a draft edit and 28 after it. Disconnect restored both strands. An outdated Identify revision returned 409. Identifying one Hue accent and releasing it took 4.78 seconds while both tree strands advanced 143 frames. Fresh readings matched the two original accent states. |
| Restart | The app started without replaying transient sessions. Resumed Spin explicitly at speed 50 with its Default palette. A Stop with the pre-upgrade guard returned `stale` and left the new playback running. |

**Restoration.** Ten samples over 180 seconds found all 13 devices reachable with their original readbacks. Both Hue accents supplied fresh readings at every check. Each strand advanced more than 5,400 frames during the observation with zero delivery errors. The cumulative maximum gap includes the earlier intentional interruptions. Final checks matched the original display layouts, output order, spaces, placements, presets, sync policies and music settings. Three enabled destinations were connected with no streams. Spin remained active. The temporary player queue was cleared, its app mute setting restored and the original paused group reselected.

**Measurement limits.** The group used Music Assistant 2.11.0rc6 with its muted browser player and the actual Govee and Hue destinations. The browser player remained in the playing state across group departures. No household speakers joined the test. Audible continuity on Sonos, a physical phone and visible synchronization were not measured. Timing comes from client requests, driver counters and device readbacks. The installed app accepts aiosendspin 13.x. Its exact resolved patch version was unavailable from the host.

---

### First implementation check

**Historical baseline.** The following analysis and migration plan describe the work from `e069409`. Treat proposed schemas and sketches as design context. The [current command and event contracts](API.md) and [Python API](PYTHON.md) reflect the implementation.

**Baseline at `e069409` with discovery disabled.** These observations cover the engine on virtual outputs. HA and hardware require separate validation.

- **Idle Stop (T01 and T03).** Set a solid, switch off, send `{"stop_effect":true}` twice and repeat with redundant `"on":true`. Each first Stop woke the one-pixel Spot and, in a separate trial, both 250-pixel Tree strands. Each request called RGB once per device and brightness once per Tree strand, including the repeated Stop. The first change should make those counts zero on both targets and still stop an active effect exactly once.
- **Pacing (T10).** Run Spin at 30 fps with a 120 ms delay in Upper's virtual write. Count Lower's writes for 1.5 seconds from its first frame. Two runs each gave 13 via live display control and 45 via coordinated playback. Keep the event-controlled stall test as the pass condition. Use counts and frame gaps as diagnostics.

**Result after M1 changes.** The idle Stop trials now produce zero driver calls. Explicit color replacement and active Stop remain positive controls. The pacing comparison is still the baseline for M2.

### Engineering steps and test coverage

Follow the [architecture milestones](ARCHITECTURE_RECOMMENDATION.md#delivery-plan) for sequencing. Each step retains its test references. Run the relevant cases at each milestone, then the full set before closing M4.

| Step | Change | Exit tests |
|---|---|---|
| 1 | Contain unsafe Stop in HA and the engine. | T01 and idle T03 |
| 2 | Keep late direct frames from undoing a user's replacement command. | T04–T05 |
| 3 | Extract target resolution. Keep dimming independent of renderers. | T18 |
| 4 | Register existing execution, publish control state and ship guarded Stop. | T01–T03, read side of T09, T12 and T19 |
| 5 | Isolate slow writes, share admission and restoration, and extract reusable driver tests. | T04–T08, T11, T13, save failure in T17 and T29 driver checks |
| 6 | Run effects and composite programs on the same clock. Register audio providers independently. | T02, T10–T11, T14, T20–T21, T27 direct playback, T28 and T29 mixed space |
| 7 | Add external sessions, Take control and adapter support. Interrupt the show on both output configurations. | T09, T12, T15–T16, T19, T22–T26 and interruption in T27 and T29 |
| 8 | Verify the active deployment, restart and exercise recovery. | All applicable gates including T27–T29, packaging and field checks |

## Control contract

### Separate intent, execution and delivery

1. **Target.** Resolve an automatic or configured display, saved space or temporary selection against one revision. Keep the exact ID, coverage, routes and physical registrations. Identical member sets do not grant the same edit rights.
2. **Controller.** A direct command from a phone, HA, Python or WLED JSON leaves Wavefront responsible after the caller disappears. An external controller holds a session on a specific destination. A permitted active external session takes precedence until it ends or the user reclaims control.
3. **Execution.** Wavefront runs a program containing one effect or a timed composition. Other paths deliver a sender’s finished pixels or call a device’s native scene controls. Either kind of control can direct the same program. An input binding can change without changing control. Ordinary solids and Off are settled state.
4. **Delivery.** Each device has at most one permitted writer. A temporary lease, mixed delivery or a failed write cannot erase a session, its underlying direct playback or the user's ability to reclaim it. Keep requested state, delivery, readback, preferences and restoration separate.

At the baseline, clients had to infer ownership from delivered frames and separate workers. [Live commands and portable selections](../packages/engine/src/wavefront_engine/engine/runtime.py) now consult the same registration index. Client code should use the actions and guard from the returned control view.

### Decisions for all clients

The session rule above is the product direction. The precise action mappings, Stop scope, failure thresholds and API names below are proposed v1 defaults. Keep the existing portable command subset. Use the same meaning wherever a transport can express the intent.

| Intent | Rule |
|---|---|
| External session starts | Check destination eligibility, Live Sync, manual Off, conflicts and binding. Suspend overlapping direct delivery. A listening socket, saved destination, effect category or unbound audio sample grants no control. |
| Take control | Require the observed external session and exact owning destination. Revoke its permission, request departure where supported and resume still-valid direct playback or restore prior state. Leave pairing and future eligibility intact. |
| External session ends naturally | Resume or restore once. Send no leave on ordinary pause, stop or expiry. A short track boundary alone is not a new session. |
| Play, color or scene during external control | Return the owning destination and a Take control action. Apply no replacement until the user explicitly reclaims. Do not replay a rejected command automatically. |
| Brightness or destination effect edit | Dim without ending external control. Apply destination effect settings only to that session or its explicit saved configuration. Preserve the underlying direct effect. |
| Explicit power Off | Reclaim, invalidate resume for the addressed lights and switch them off. Suppress automatic wake. Never wait on remote confirmation to turn lights off. Finish indivisible sessions affected by Off and reconcile still-owned peers. |
| Stop an idle or off light | Succeed with no writes, no readback retry, no preference change and no power transition. Apply to normalized Stop aliases and HA's redundant `on: true` with effect Off. |
| Stop an active direct effect | Address the exact direct playback. Stop never sends a group leave. Cancel every writer before waiting for any. Restore only outputs it still owns. Return incomplete restoration explicitly. A duplicate cannot repeat hardware work. |
| Stop a scene | End only a known active native scene and restore its previous solid or off state. Track the devices that actually entered it. Never infer an active scene from a persisted label alone after restart. Offer explicit recall if current state is unknown. |
| Stop through a member or alias | Reject with the owning target and ID. Offer “Manage Tree” in the UI. A renamed or deleted layout must remain stoppable from the active run list by ID. |
| Untargeted HA Stop | Once per engine, stop eligible foreground direct device and display effects and native scenes, including degraded and nonprimary targets. Include directly controlled audio-reactive effects. Exclude external sessions, suspended playbacks, idle lights, aliases, spaces, temporary selections and tools. Use exact playback handles for spaces and temporary selections. Empty scope means no action. |
| RGB, white or native scene under direct control | Retire intersecting direct animations as a unit. Apply the replacement to selected members and restore still-owned peers once. Avoid flashing the old solid on selected lights. |
| Direct brightness | Update addressed levels without changing the clock, phase or run ID. Carry deliberate changes through Stop for lights that were on. An originally off member returns off. Level alone leaves an off lamp off. Respect explicit power plus brightness. |
| Start a direct effect | Pin the plan and capture each member's current state before changing power or level. Use current levels unless the request includes brightness. Reject overlapping starts, including aliases. Allow only an explicit user wake to override a manual Off. Add an optional `wake` flag to manual playback starts, default false. Map an explicit live effect with `on: true` to that choice. Offer “Turn on and play” when a manual Off blocks Play. External sessions cannot set `wake`. |
| Edit a direct effect | Require the exact target and run. Merge a live slider edit into current settings. Keep full replacement semantics for playback PATCH. Retain the baseline and writer reservations. Distinguish percentage speed from Wave's meters per second. |
| Power on or recall | Plain On wakes members using their own last stable settings. Provide explicit “Recall saved color” for a display's stored solid. Do not let a temporary playback label restart an effect after a power cycle. |
| Invalid or stale command | Reject before stopping, reserving or writing. A guard mismatch never triggers a retry against a new owner. A new explicit unguarded command targets current state at acceptance. |

**Combined commands need tests.** Validate the entire payload before interpreting it. Keep [normalization and capability checks](../packages/engine/src/wavefront_engine/engine/commands.py). `stop_effect + rgb` or Kelvin is an explicit replacement. `stop_effect + brightness` can change the return level but may not wake an idle lamp. An effect plus `on: true` from HA can explicitly wake the target. A brightness edit with a redundant On during active playback must preserve the run. Reject combinations the existing endpoint disallows. Never turn a malformed effect into Stop. During external control, a combined color replacement still requires explicit reclaim. HA effect Off and WLED `fx: 0` are Stop requests. Only an actual power-off command implies reclaim.

**Failure policy.** Use the existing coordinated player's strict start for all direct Wavefront programs. If one first write fails, stop the peers and restore acquired outputs. Once playing, keep healthy members moving during bounded retries and show exactly which outputs have failed. Retain the current manual retry delays of 50 and 100 ms for recoverable I/O. On exhaustion, terminate the whole run and report the failed member. A renderer error or explicit stream refusal is terminal. A later product option could allow indefinite partial playback. Leave it out of this migration. The direct display currently retries individual failures indefinitely while a peer succeeds, so the new default needs a release note.

**Scope matters.** A member of a controlled space links to the owning space. Show all affected displays before reclaim. An alias cannot detach the parent. Off may stop an indivisible session while turning off only the addressed lights. A specifically identified suspended direct playback may be cancelled without touching the external foreground. Require a current action and guard for that operation. A stale guarded Stop or a default broadcast cannot cancel it.

## Engine design

### Reuse the existing execution model

| Responsibility | Change in the engine | Existing behavior to preserve |
|---|---|---|
| Normalize and resolve | Add a small internal `control.py` with a synchronous `ControlCoordinator` per manager. Both async runtime calls and synchronous hosts delegate to it. | [commands.py](../packages/engine/src/wavefront_engine/engine/commands.py), exact target registration checks, combined capabilities and endpoint-specific validation |
| Decide who may act | Extract the reservation and lookup logic of [SpacePlayback](../packages/engine/src/wavefront_engine/engine/playback.py) into a manager-scoped `RunRegistry` in `ownership.py`. Index by internal run ID, external session and physical registration. Store references to execution objects, never a second writable copy of their lifecycle. | Exact target matching, exclusivity through restore, bounded detached recent results and disjoint sessions |
| Render Wavefront content | Generalize [the timeline and output worker](../packages/engine/src/wavefront_engine/engine/playback.py) to sample a single-effect or composite program. | One playback clock, one composed frame per sampled tick, sampling after connection, skipped elapsed ticks and independent device pacing |
| Supply inputs | Register named providers on the host and bind compatible feeds to a program. Preserve [sample validation](../packages/engine/src/wavefront_engine/engine/inputs.py). | Detached data, bounded input history and explicit producer lifetime. Grant control separately. |
| Handle external sessions | Bridge adapters translate protocol activity to begin, end and leave operations. Pass finished frames and feature samples on separate paths. | Named destination identities, scoped music status, external frame order and driver limits |
| Accept or reject a frame | Keep [FrameArbiter](../packages/engine/src/wavefront_engine/engine/arbiter.py) and [device delivery](../packages/engine/src/wavefront_engine/engine/device_manager.py). Only an authorized successful delivery renews a lease. | Policy, TTL, generation checks, native restoration, readback and hardware-specific recovery |
| Present state | Build detached control views in [sources.py](../packages/engine/src/wavefront_engine/engine/sources.py) from the registry, published member states and current settings. | Mixed member values, saved solids, readback age and labels, old response fields and [overflow resync](../packages/engine/src/wavefront_engine/engine/events.py) |

Create the coordinator and registry once at the manager composition boundary. Have [EngineRuntime](../packages/engine/src/wavefront_engine/engine/runtime.py) use that same instance. Inject plan compilation and callbacks after stores exist to avoid import cycles. Standalone manager hosts need the same services even without an asyncio loop. Register the current worker by reference until its start path moves to `SpacePlayback`. Delete that worker path in the same change. Never run both implementations for the same request.

Keep cue selection and blending in the program, sample formats in input adapters and transport quirks in drivers. The coordinator sees a bound target, an owner and the execution to start, suspend, resume or retire. It must never dispatch on a show title, audio provider ID or hardware vendor.

### State and identity

| Identifier | Lifetime and use |
|---|---|
| Target and binding revision | Stable display or space identity plus the resolved registrations. Pin slots, coverage and geometry for playback. Check before each transition. |
| External control session | Fresh opaque identity for one controller's active interval on one destination. Track the adapter's connection and group context. Reusing a name, effect, network endpoint or destination cannot identify a new interval. |
| Internal run | An execution record for a Wavefront program, external frame writer or known active native scene. Use an opaque playback handle for guarded edits and Stop. Store external ownership separately. |
| Input binding | A signal type and registered provider ID select a feed. A private generation identifies each subscription. Switching providers invalidates old samples without changing playback identity. |
| Control guard | Opaque token bound to boot, target, binding and current ownership generation. Rotate on takeover, release, resume, Off and replacement. A cue change, passive input swap, style edit or ordinary tick preserves the guard. |
| Delivery generation | Device registration, `_control_revision` and lease identity. Recheck immediately before hardware work. Discard late callbacks from retired generations. |

A controller session can outlive a track, a renderer or a settings change. Direct programs continue after the requesting client disconnects. Keep one foreground controller and at most one suspended direct playback per output. Registry reservations protect the handoff while the foreground has exclusive write permission. Preserve separate direct return records for disjoint displays covered by one external space. Displaced external controllers must qualify again. Never stack suspended external sessions.

- Pin registrations, binding identity, physical slot routes, target ID, original member IDs, plan revision and coverage at admission. Keep existing whole-device reservation and explicit `blackout_unselected` consent for partial playback. Two partial selections sharing one device conflict. Whole-output commands still require complete coverage. Keep individual Hue fixture identities separate from the shared Bridge transport.
- Use the existing session phases `starting → playing → stopping → stopped | failed`. Keep `waiting` and `pausing` for input-dependent playback. Represent degradation, blocked outputs and pending restoration separately from phase. Existing clients enumerate phases. Derive permitted actions from control and coverage even during mixed delivery. A stopping run shows progress and cannot be edited.

### Admission, takeover and cleanup

1. **Prepare without side effects.** Validate every field, preset, guard and capability. Compile the immutable plan or retrieve a complete cached route. Pin registrations before compilation. Recheck after it. For a multi-segment WLED request, validate every segment against the same captured order before executing the first.
2. **Decide once.** Under a short registry lock, check current registrations and conflicts, reserve the full set and record the transition. For takeover, include all affected runs and their peers. If two starts both passed preflight, only one can commit. Record all stop requests before waiting on cleanup. The reservation remains until the last affected in-flight operation is reconciled.
3. **Perform work outside the registry lock.** Signal pacers, then drain the prior writer on each affected device. Recheck the registration and generation under that device's serialization immediately before stream arm, after a blocking arm, before the frame write, and before restoration. Serialize device I/O. Do not wait for a worker, call a driver, publish callbacks or compile geometry while holding a registry or inventory lock.
4. **Transfer or restore once.** Pass a cleanup decision per output to [the worker's finally block](../packages/engine/src/wavefront_engine/engine/playback.py). For an addressed replacement, release the old lease without replaying the old solid. Keep its baseline until the new write succeeds. Restore still-owned peers normally. On a failed replacement, restore only if still eligible and report both outcomes. On a failed Off, never issue a compensating power-on. A removed, superseded or untouched refused output receives no restoration write.
5. **Publish the result.** Commit only if the recorded transition still matches. A stale completion can update diagnostics but cannot overwrite newer intent. Release reservations after cleanup, append a detached terminal summary and wake waiters. Repeated stop requests coalesce while draining. Preserve the existing expired-ID conflict on the session DELETE endpoint.

Use a per-device generation check in the serialized write path. Invalidate permission before cancelling old work. A write already inside a driver cannot be retracted. Never acknowledge a later conflicting write as complete ahead of it. Keep stop signalling independent of device locks. [Runtime cancellation and shutdown](../packages/engine/src/wavefront_engine/engine/runtime.py) must continue to track real work after a caller disconnects. Signal cancellation before waiting, drain workers before closing drivers and close each registration once.

## Migration

### 1. Fix idle Stop in both layers

- In [HA target resolution](../custom_components/wavefront/__init__.py), split scene selection from Stop selection. Resolve the user’s scope, then select eligible direct handles once from the engine control view. Honor explicit nonprimary owners, deduplicate aliases and exclude idle, suspended or external playbacks from broadcasts.
- Recheck inside the engine, under the target's existing synchronization, after normalization. Guard [the device solid write](../packages/engine/src/wavefront_engine/engine/device_manager.py) and [the display power-on payload](../packages/engine/src/wavefront_engine/engine/display_runtime.py). Use internal worker or active scene evidence, never the projected mixed mode alone. Keep explicit RGB and Kelvin intent intact.
- Amend [the existing HA default-actions test](../tests/test_ha_health.py), which currently expects idle primary rows even when stopping. Preserve its discovery and scene expectations. Test an HA broadcast through the actual dispatch helper and HTTP client.
- **Check both layers.** An empty HA selection dispatches nothing. A valid idle Stop delivered directly to the engine still makes zero writes. Recheck the exact run at acceptance to handle a delayed request.

### 2. Fix direct replacement before moving workers

- Extract the overlap and peer-release logic from `EngineRuntime._command_selection`. Invoke it from both selection and `RuntimeTarget._command` after validation. Apply this patch to direct playback for RGB, Kelvin, scene and Off. Handle external control in step 7. Detect coordinated conflicts against pinned registrations, including starting workers and indirect overlaps. Exact-target `source_for()` alone misses a parent run when the user selected its member.
- Add a targeted release mode to `_Session.request_stop` and worker cleanup. For direct workers reuse [yield_stream and finish_stream_yield](../packages/engine/src/wavefront_engine/engine/display_runtime.py). For both paths, signal and join outside target locks, recheck the plan and release every transition in a `finally` block. Preserve a selected lamp's latest intent through partial failure.
- Invalidate the retiring worker's delivery permission before its next `push_display_frame`. A worker waking from backoff must fail the generation check even if no lease is currently held. Prove this with a gated late frame. Use the same registry and generation check as steps 4–5.

### 3. Resolve targets once

- Extract the registration, coverage and capability checks shared by [selection commands](../packages/engine/src/wavefront_engine/engine/runtime.py) and [playback admission](../packages/engine/src/wavefront_engine/engine/playback.py). Resolve `device:…` as an automatic display for ordinary light commands. Retain device setup handles and explicit raw addressing.
- Use [the existing routing rules](../packages/engine/src/wavefront_engine/engine/displays.py) to build immutable membership from committed inventory. Test binding parity against `DisplayPlan.routes` before switching dimming. Add geometry and transforms only for callers that need them. For a program, pin exactly its referenced content, placements and display spans. Reject a cue outside the resolved target before reserving outputs. Keep current catalog revisions and public preview methods.
- Compute [proposed primary displays](ARCHITECTURE_RECOMMENDATION.md#identity-rules-worth-settling-now) beside existing defaults and compare overlap cases. Leave existing entity enablement, pairings and subscriptions unchanged during this migration. Discovery never grants ownership.

### 4. Publish control and playback

Register direct display and device starts before launching a thread. Reject an unregistered start before any write. Capture the run ID in the thread closure, distinct from the display's stable ID. Check the ID during status changes, terminal failure, replacement, Stop and close. Add native scene records only for successful members. Reference coordinated sessions directly. Move conflict checks and ownership lookup to one authoritative registry together. Remove the redundant writable index. Never duplicate writes or restores for comparison.

**Shared control contract.** Publish one compact control view on live rows and in [the polling inventory](../apps/server/src/server/app.py). Include a deduplicated list of active playbacks and external sessions for aliases, spaces and missing layouts. Mirror transitions over WebSocket. Include `take_control` in permitted actions once step 7 works end to end. The example shows the final state.

```json
{
  "control": {
    "target_id": "display:tree",
    "owner_target_id": "display:tree",
    "mode": "external",
    "controller": "Music Assistant",
    "control_session_id": "ext-47",
    "execution": "wavefront",
    "effect": "Bass Pulse",
    "inputs": {"audio": "sendspin"},
    "phase": "playing",
    "health": "healthy",
    "resume": {"effect": "3D: Rings"},
    "actions": ["dim", "edit_destination", "take_control", "off"],
    "guard": "opaque-owner-and-binding-token",
    "sequence": 87
  }
}
```

- With direct Bass Pulse, keep the same `execution`, `effect` and `inputs`. Report `mode: direct`, a null external session, a direct playback handle and its own actions. An external RGB stream reports `execution: external_frames` with no Wavefront effect. A native scene reports `execution: device_native`. Idle state has no playback. Show failed members, pending writes and return eligibility separately.
- Keep `execution: wavefront` for a composite program. The test harness should see one playback handle, one owning scope and one Stop action across cues. Preserve the existing single-effect projection. Keep ownership and editing at the playback level. A cue never appears as a separate playback. Defer the public show schema and authoring UI.
- A sibling alias references the owner without Stop, edit or reclaim rights. List all conflicts for targets spanning independent playbacks. Provide a link to the owning destination. Use a boot identity and monotonic sequence. Discard stale events and replace local state on full resync. Sequence transitions, never ordinary frames.
- Bind `if_control` to the exact target registration, current owner or idle generation, and binding identity. Require it for Wavefront playback edits and Stop. For an immediate protocol command that cannot carry a guard, resolve the current handle once at receipt. An idle Stop has no work to dispatch. Replace `if_source` checks in Wavefront clients and reject stale payloads before dispatch. A class label such as `direct` can never identify a particular execution.
- Add `EngineRuntime.stop_effects` and `POST /api/control/stop` for an explicit, nonempty list of direct playback handles and guards. Validate, deduplicate and mark only matching eligible direct playbacks stopping under one lock. Signal all before waiting. Return per-item results for stopped, unchanged, stale or failed restoration. An expired ID cannot refer to its successor. Single and batch Stop share this operation. A stale single handle returns 409. Stop never requests group departure.
- Move [HTTP](../apps/server/src/server/app.py), [socket commands](../apps/server/src/server/websockets.py), Python and the clients to the same control view. Remove duplicate response projections and client inference. Forward captured guards unchanged even if a cached row refreshes mid-command. Return the current target and reason for a 409, and per-member outcomes for a 502. Update payload and stripped-installation tests alongside serialization.

**M1 client check.** Wire Control, Advanced and HA to the direct Stop action. Show the owner even when a strand fails. Report external control where known. Reclaim arrives in M4. Test T02 again when migrating writers.

### 5. Isolate delivery and restoration

#### 5a. Remove unrelated lock waits and account for late writes

[Display catalog capture](../packages/engine/src/wavefront_engine/engine/displays.py) walks all device locks under the manager lock. [The space compiler](../packages/engine/src/wavefront_engine/engine/spaces.py) uses that catalog even for one dimmer. [Control and light snapshots](../packages/engine/src/wavefront_engine/engine/runtime.py) repeat the lock dependency. Changing the command path alone leaves the phone waiting on refresh.

1. Publish immutable registration, binding, output order and geometry records when they change. Build the step 3 route index on the inventory write side. Cache complete selection membership. Read transient brightness and sync eligibility separately. Invalidate for registration, removal, capability/layout, reversal, map or placement changes. Keep existing digest and revision semantics. Publish committed topology changes together. A failed storage transaction leaves the old index intact.
2. Publish detached per-device state on command, frame-source change, observed update and failure. Assemble inventory, WLED and HA views from a consistent snapshot without taking the state lock of a blocked device. Keep the last known state with a pending or stale indication. Check that snapshot and command execution still use the same bound objects. A stalled writer must not exhaust the executor needed for control and cleanup.
3. Replace [serial waits on futures](../packages/engine/src/wavefront_engine/engine/display_runtime.py) and the single-member inline exception with one monotonic operation deadline. Initially preserve the three-second display budget. Track unsettled writes after HTTP timeout or cancellation. Distinguish never started, failed, succeeded and still executing. Only cancel work which has not started. Keep a device with in-flight I/O fenced against a conflicting successor until the call finishes or the transport is safely closed.
4. Attach an operation ID and member outcomes to incomplete commands. Report failures and pending members separately. Emit the reconciled result under the same ID. Never retry an entire group after partial success. If a blocked driver never returns, report a stuck output, retain its fence and let unrelated output continue. A timeout cannot promise that the light stayed unchanged.

#### 5b. Share admission and restoration

- Adapt [device ownership and release](../packages/engine/src/wavefront_engine/engine/device_manager.py) in place. Maintain **one authoritative return state per physical registration**. Capture on, manual-off veto, brightness, active solid mode, RGB or Kelvin, restorable scene identity and eligible native restore data before the first mutation. An unacquired output is untouched. Preserve `StreamUnavailableError` handling. Make the driver the authority for [Hue native restoration](../wavefront/hue.py). Test dimming against a restored native level and apply the deliberate level only when the driver restored an on light that still belongs to the run.
- Keep display recall preferences separate. Update a display's saved solid only on explicit whole-display edits that intentionally save it. Never propagate a member edit into every containing layout. Keep live style changes temporary unless explicitly saved. Before changing direct Stop, add a mutually exclusive `recall_saved_solid: true` live command and an equivalent Advanced action. Document it for automations. Accept it only when saved state is available. Resolve it to the usual guarded RGB or Kelvin command with saved brightness and current capabilities. Preserve read-only startup, versioned inventory and zero automatic animation replay.
- Replace recursive `apply_command` calls in [restore logic](../packages/engine/src/wavefront_engine/engine/device_manager.py) with private, validated restoration methods. A restored scene needs a fresh scene identity. Preserve its preceding solid. Remove deferred stream-name launches from power-on, preset cleanup, device reversal, display rebinding and music release. Only the coordinator may resume still-valid playback by its ID. A deleted preset or a replacement with the same name must never resurrect a worker.
- Carry the step 4 reservations through startup, delivery and cleanup. Keep `_control_revision` as the final device-level check. Route internal cleanup around the public coordinator entry to prevent recursive admission or joins under a device lock.
- Handle preference write failures at [the display persistence boundary](../packages/engine/src/wavefront_engine/engine/device_manager.py). Return separate delivery and persistence outcomes for commands that save preferences. Show “Applied, could not save” until resolved. A retry applies the newer saved preference only if its revision is still current and never replays the lighting command. Transient playback edits require no storage write.

#### 5c. Make driver checks reusable

Build a test helper in `tests/driver_contract.py` around a fresh driver factory, a way to observe its output and test-only controls for failure or delay. Reuse [registration validation](../packages/engine/src/wavefront_engine/engine/driver_registry.py), [external RGB assertions](../tests/test_external_driver.py) and [driver lifecycle tests](../tests/test_runtime_drivers.py). A new driver supplies the fixture. Keep test hooks out of [DeviceDriver](../packages/engine/src/wavefront_engine/devices.py).

- **Required behavior.** Check declared count against frame size, asymmetric pixel order, exactly one reversal, brightness without compounding, power, switching between solid and stream, failed writes, release and close. At the engine boundary check restoration, zero calls after close and rejection of stale registrations.
- **Capabilities.** Derive extra cases from advertised support for white, onboard scenes, calibration and readback. Use existing driver-specific fixtures for optional native restore and shared transport behavior. Fail on any call to an unsupported operation. Keep protocol-specific assertions in their original suites.
- **Adoption.** Run the common cases on [VirtualDriver](../packages/engine/src/wavefront_engine/outputs.py) and the independently supplied [RGBStreamDriver](../examples/rgb_output.py) with an instrumented in-memory transport. Keep the existing tests until the helper covers their assertions. Add the mixed-space portion of [T29](#t29-an-independent-driver) when the program fixture is ready.

### 6. Unify Wavefront programs and inputs

#### 6a. Run single effects and shows on the same clock

Change [`Timeline.sample`](../packages/engine/src/wavefront_engine/engine/delivery.py) to evaluate one bound program per sampled tick. Start by adapting today's single effects. Keep the current `SpacePlayback` entry points and the [output loop](../packages/engine/src/wavefront_engine/engine/playback.py). The only composite implementation needed for P0 is [T27](#t27-a-30-second-show).

1. **Bind once.** Compile the full selection and its [display spans and routes](../packages/engine/src/wavefront_engine/engine/spaces.py). Validate all referenced effects, inputs and cue scopes before mutation. Reserve the union of participating outputs and capture one baseline per registration. Give the program geometry and spans without device handles.
2. **Sample once.** A bound program accepts elapsed time and an input snapshot and returns one ordered logical frame. It may own several independent effect instances. Evaluate active cues in their declared coordinates and compose overlaps inside the program. Cache the result for all writers at that tick. Only the existing delivery path scatters it. No child workers, command calls, ownership changes or restoration between cues.
3. **Finish once.** Give the fixture a fixed duration. Use the playback clock for elapsed time and schedule one completion against the run ID, including while all writers are suspended. Recheck expiry before any resume. Natural completion, explicit Stop, replacement and failures share idempotent cleanup. Retire expired suspended work without disturbing the borrower. A late timer cannot end a replacement. Keep indefinite single effects unchanged.

A future scheduler issues one Play for a show. Defer a cue file format, scheduler, editor, public program API, arbitrary blending and general seek support. The fixture needs only a deterministic crossfade and effects that can be sampled at a specified time.

#### 6b. Separate effect requirements from provider selection

1. Add a small internal descriptor to [effect selection](../packages/engine/src/wavefront_engine/engine/animations.py). Resolve a stable effect or preset reference, content revision, supported controls, coordinate convention, required or optional inputs and a renderer factory. One catalog can still provide curated Music and Effects lists. Keep existing names, preset IDs and old serialized categories. Map `stream`, `music` and `both` to discovery defaults. Never use those tags to decide control rights.
2. Adapt [Animation](../packages/engine/src/wavefront_engine/engine/animations.py), [ComposedEffectRenderer](../packages/rendering/src/rendering/composer.py) and [SpatialMusicRenderer](../packages/rendering/src/rendering/audio.py) to one sampling contract. Supply pinned points and settings, time and a view of bound inputs. Preserve specialized algorithms. Maintain [Bass Pulse's timestamped beat history](../packages/rendering/src/rendering/audio.py), reset it at track boundaries and retain the clock and controller when appropriate. Construct instances per active effect in a program. Never duplicate the effect for each physical writer.
3. Give [the timeline](../packages/engine/src/wavefront_engine/engine/delivery.py) a way to receive optional inputs independently of controller transitions. Reuse normalized [AudioState](../packages/rendering/src/rendering/audio_features.py) and the existing detachment and validation in [inputs.py](../packages/engine/src/wavefront_engine/engine/inputs.py). Preserve timestamps, shaping, sensitivity, smoothing and album colors. Hold the latest continuous values and bounded timed events. Each subscribed effect sees an edge once, regardless of the number of writers. Reset input history on binding change so old beats cannot leak into a new feed.
4. Declare no input for Rings, optional audio with a neutral fallback for Candy Cane Vortex, and required audio for Bass Pulse. An optional input may appear, change or disappear without replacing the renderer or changing ownership. For required input, retain the explicit direct request in `waiting`, release live delivery after a real gap and allow Stop while waiting. Revalidate its guard and eligibility before resuming. Quiet samples are valid. A newer direct request or Off cancels the old wait.
5. Split [the current audio-dependent start branch](../packages/engine/src/wavefront_engine/engine/playback.py) into controller admission and effect binding. Replace [the HTTP audio field](../apps/server/src/server/app.py) and Python `audio_source` with an optional `inputs` binding such as `{"audio":"sendspin"}` for direct Play and preview. Migrate the call sites together. An input alone grants no control. Use the same descriptor for Designer previews with synthetic samples.

#### 6c. Register independent audio providers

Today [`AudioSource` and `AudioInput`](../packages/engine/src/wavefront_engine/engine/inputs.py) and [`EngineRuntime.audio_input`](../packages/engine/src/wavefront_engine/engine/runtime.py) enumerate two provider names. Preserve the [producer lifetime guarantees](../tests/test_runtime_audio.py). Use a small registration interface scoped to one runtime. Move built-in producers to that registration interface. A host that registers a passive feed needs no Live Sync policy entry.

1. **Register.** At startup the trusted host supplies a stable provider ID, display label and supported signal type. Start with normalized audio only. Expose only these descriptors and availability to capable clients. Build the input picker from the compatible entries. Reject duplicate IDs and unknown or incompatible bindings before touching active playback. A known provider with no fresh data follows the effect's waiting or fallback rule.
2. **Publish.** The host opens one producer per registered ID and submits detached, timestamped samples. Give each opening a fresh identity so a delayed close cannot disconnect its successor. Bind multiple consumers independently. Bridge existing Sendspin and WLED AudioSync producers to this path without opening a second connection. Keep transport decoding in the adapter. Closing a producer drains pending work, invalidates late samples and frees its slot. Runtime shutdown closes all producers.
3. **Swap.** Accept a binding edit against the direct playback handle and `if_control` guard. Validate the feed and switch the subscription at a tick boundary. Drop stale callbacks by subscription generation, clear old features and beat history, and retain the program, phase, controller and output permissions. Detach only that consumer on Stop. Verify with [T28](#t28-a-second-audio-provider).
4. **Keep activation separate.** A passive feed never claims an output or enters [the priority table](../packages/engine/src/wavefront_engine/engine/arbiter.py). Translate named destinations and existing, explicitly enabled Live Sync subscriptions into adapter-managed session requests on activity. Preserve the original opt-ins. Reusing a feed as both data and activity evidence cannot create duplicate writers.

Use an adapter supplied by the host for the second provider. Keep custom code loading, generic signal graphs and concurrent raw RGB producers out of this change. [Pixel input](../packages/engine/src/wavefront_engine/engine/runtime.py) retains its independent single-producer contract.

#### 6d. Move the writers

Move direct starts in M2, then audio-driven starts in M3. Use the existing timeline until 6a replaces its sampling contract.

**Assembled and mapped displays.** Change the effect branch in [ManagedDisplay](../packages/engine/src/wavefront_engine/engine/display_runtime.py) to build a `DisplaySelection` and launch the existing `_Session`. Stop sending an implicit saved brightness to every member. Eliminate the legacy frame barrier from animation delivery. Keep its other users, such as grouped commands and calibration, until individually migrated. Use the pinned physical route for fixed maps, reversed strands and partial-output blackout checks.

**Single devices.** Route [device stream starts](../packages/engine/src/wavefront_engine/engine/device_manager.py) to the same player for their automatic display. Route synchronous manager calls through the coordinator. Run the resolved device operation under serialization. Keep admission outside the existing `@serialized` section so it cannot wait for a worker that needs the same device lock. Retain a one-device binding for a standalone managed device. Audit the manager's preset reset, recovery, power-cycle and close paths for calls that bypass admission.

**Renderer parity.** Direct rendering uses local points, orientation and live preset updates. [PlaybackPlan.renderer](../packages/engine/src/wavefront_engine/engine/spaces.py) uses pinned points and content-keyed presets. Compare samples at fixed ticks for Spin, Rings, a generic spatial effect, Wave and a custom preset. Test normalized and metric coordinates, custom palettes, strand reversal once, mixed pixel counts and per-device FPS. Keep world placements and route bindings pinned. Make an explicit orientation edit update local rendering at a tick boundary without losing phase. Structural map and preset changes take effect on next start or explicit Apply. Preserve a live draft preview in Designer. Document the change from automatic direct preset hot reload.

Migrate one start path at a time, run the relevant contract tests and delete that path’s old animation loop immediately. Keep a known-good build for rollback. A failure after admission must never start a second writer.

Migrate the [existing display music renderer](../packages/engine/src/wavefront_engine/engine/display_runtime.py) and [remaining device fallback](../packages/engine/src/wavefront_engine/engine/device_manager.py) behind these same factories. Keep destination selection, global exclusions, speech timing and per-device eligibility. Replace renderer-type and `FrameSource.coordinated` branches in edit, route, reset and stop logic with explicit effect capabilities and controller mode. The execution decision alone selects Wavefront rendering, externally supplied frames or a native driver call.

### 7. External sessions and Take control

#### 7a. Make controller boundaries explicit

Use small adapter operations for **begin**, **end** and **leave**. The adapter identifies the destination, current connection and activity interval. The engine issues an opaque `control_session_id` on admission. A separate input path carries features or finished frames. Neither sample delivery nor a frame-rate tick can create a new control identity. A bridge that infers a start from data does so once at the edge of activity.

- Move the claim currently inside [TargetAudioInput.push](../packages/engine/src/wavefront_engine/engine/target_audio.py) to a session transition. Translate first-sample activation at the adapter boundary for destinations that require it. Bind each [named destination listener](../packages/bridges/src/wavefront_bridges/music_targets.py) to the shared registry. Use a narrow callback on its owning loop to request departure. Keep the engine independent of the bridge package. The shared registry must see the existing per-destination players before retiring their separate ownership indexes.
- A paired, connected or merely exposed destination is idle. Use the first [targeted active stream](../packages/bridges/src/wavefront_bridges/sendspin.py) as evidence of participation when no stronger start event is available. An unrelated group update or an audio level crossing zero cannot start playback. Record current group and playback observations where available. Keep [short track gaps](../packages/bridges/src/wavefront_bridges/sendspin.py) within the same session, including the existing 650 ms grace for eligible destinations. Pause, stop, confirmed removal, disconnect and [stream timeout](../packages/bridges/src/wavefront_bridges/sendspin.py) release local delivery. A normal end never calls leave.
- Reuse [Live Sync eligibility and priority](../packages/engine/src/wavefront_engine/engine/arbiter.py) and [space precedence with first claimant on ties](../packages/engine/src/wavefront_engine/engine/target_audio.py) among external contenders. Classify a passive binding on a direct effect as direct delivery even when it receives Sendspin data. Keep numeric priority internal. Check eligibility across a complete named destination before displacement. If a start fails after partial acquisition, release what was acquired and resume still-valid prior work without a competing writer.
- Fix an existing priority inversion during migration. For coordinated Sendspin playback, [`FrameSource.priority_for`](../packages/engine/src/wavefront_engine/engine/arbiter.py) adds three to the base priority for an explicitly armed player and two for a named destination. Decide external precedence before comparing transport priorities, then retire the suspended writer’s lease. Otherwise direct Bass Pulse can block a Music Assistant session using the very same feed.
- Replace [terminal cancellation on lost control](../packages/engine/src/wavefront_engine/engine/playback.py) with suspension only for recognized interruptions. Park affected direct writers without renewing their leases. Keep the original timeline, settings, level edits and per-device return state. On release, check registration, binding, policy, Off and intervening intent. Issue fresh write permission to eligible direct playback at its current tick if the program has time remaining. A finite program that ended while suspended cannot resume. If it was stopped during suspension, restore the underlying state once. Native restoration uses the existing driver hook. Removal and manual replacement still revoke old execution permanently.

#### 7b. Reclaim one destination

Expose `EngineRuntime.take_control(target_id, *, control_session_id, if_control)` and `POST /api/control/take`. Require the observed owner target, session and guard. The client sends the following for the example in step 4.

```json
{
  "target_id": "display:tree",
  "control_session_id": "ext-47",
  "if_control": "opaque-owner-and-binding-token"
}
```

1. **Validate scope.** Reject a stale guard, replacement session, alias or member of a larger destination with a conflict and the current owner. No bridge call or device work. Show the full scope before the user takes control of a space. Coalesce duplicates for an in-flight operation. A completed duplicate may return the prior result or a stale conflict without further side effects.
2. **Revoke locally first.** Under the registry lock mark the session retired, invalidate delivery and block its old activity interval from readmission. Signal all affected workers. Drain hardware work outside the lock. Restore or resume eligible direct playback. For Off, clear pending resume and enforce the off state instead. Discard frames, timeout callbacks and releases carrying retired permissions. Never reapply a pending color or scene from an earlier rejected request.
3. **Leave through the owning adapter.** Outside engine locks, dispatch once on the listener's owning loop. Immediately before sending, verify the captured connection, session and observed group are still current. For the [locked aiosendspin 13.1.0](../uv.lock#L193) client use `await client.send_leave()`. Check the supported [13.x dependency range](../packages/bridges/pyproject.toml#L20) in packaging tests. If the method is unavailable, report local reclaim and unsupported remote departure. Never issue group Stop, unpair, disable the destination, close another listener or leave a newly selected group. A leave on a space concerns the single advertised space client.
4. **Track the remote outcome separately.** [Sendspin §10.13](https://www.sendspin-audio.com/spec/1.0.0-rc2/) defines `client/leave` for the current group. It carries no expected group ID and does not itself terminate a stream. Sending it proves neither departure nor cancellation of queued frames. Observe a matching transition out of the prior group into a stopped solo state where available. Do not claim confirmation from a socket write, a pause alone or missing packets. A simultaneous server-side group change can race the send. Avoid blind retries against a different membership.
5. **Publish both outcomes.** Report local state, member restoration failures and `departure` as `pending`, `confirmed`, `unconfirmed` or `not_applicable`. Publish completion via the same operation ID after a bounded wait. On error or timeout keep direct control, show “You have control. Couldn’t confirm that Tree left Music Assistant.” Never report the whole operation as confirmed. Retry remote leave only with fresh user intent and a matching observed membership.
6. **Allow a genuine new start.** Clear the old block on an observed departure and new selection, a distinct group, or an observed end followed by a new playback interval. In ambiguous cases keep local control until a fresh start is established. A track boundary, repeated playing frames, reconnect replay or a late completion alone cannot reverse reclaim. Keep this state local to the affected destination. A clean later selection works without re-pairing.

Issue the same local revocation for explicit Off. If a display-level Off affects a larger indivisible session, end that destination once, leave other speakers alone and reconcile the unaffected peers. A command with only brightness and redundant On keeps the external session. Leave never doubles as Stop effect or changes persistent sync preferences.

#### 7c. One-way senders and temporary tools

For DDP and Art-Net keep [device-order ranges](../packages/bridges/src/wavefront_bridges/ddp.py), the captured [pixel target](../packages/engine/src/wavefront_engine/engine/inputs.py) and the existing [three-second DDP lease](../packages/engine/src/wavefront_engine/engine/device_manager.py). Identify activity per affected registration on the shared receiver. The first eligible complete update can signal an inferred external session. Never run a Wavefront renderer over those bytes. Raw Upper may interrupt only Upper while Lower keeps animating. Report mixed delivery and the affected controller explicitly.

After reclaim, ignore that interval's packets on the reclaimed outputs. Update last-seen time for valid suppressed traffic without acquiring, writing or refreshing a delivery lease. Use the same three-second idle duration to infer an end, then require fresh traffic. A cached output frame cannot extend activity. A continuous sender stays suppressed. Other outputs remain eligible. Without a session ID two senders on the same range may be indistinguishable. Expose local reclaim only and report remote departure as inapplicable. Apply equivalent interval tracking to legacy one-way automatic audio subscriptions, never to passive modulation.

Designer, mapper, survey, identify and speech retain scoped tokens, raw calibration order, eligibility and bounded expiry. A tool releases only its own permission. On expiry check current controller and generation. Never restore through a later Stop, Off or replacement. Some scans already require idle outputs. Keep that restriction. These are internal device-access rules, separate from the two user-facing control modes.

#### 7d. Migrate adapters

| Surface | Implementation work |
|---|---|
| [Control](../apps/server/src/server/static/home.js) and [Advanced](../apps/server/src/server/static/app.js) | Share one JS reader for the control view. Display controller, effect, affected scope, return behavior and departure outcome. Show Take control for the exact external destination, Stop for eligible direct playback and Manage for aliases. Preserve drafts, deep links and RGB versus remembered Kelvin. |
| [Home Assistant](../custom_components/wavefront/coordinator.py) | Resolve entity, area and label filters first. Capture direct handles and guards once per engine for Stop. Add an explicitly targeted `wavefront.take_control` action. Require an exact destination. Never broadcast leave or upgrade an empty selection to all lights. Preserve entity IDs, optional space lights, observation age and per-engine failure reporting. |
| [HTTP](../apps/server/src/server/app.py), WebSocket and Python | Use the coordinator for commands and playback. Publish permitted actions in snapshots and events. Clients can invoke the guarded HTTP action after a socket update. Use one response schema and retain validation. Keep the engine usable without a bridge installed. |
| [WLED JSON](../packages/bridges/src/wavefront_bridges/wled.py) | Both synchronous `apply_wled_state` and async `_apply` use the coordinator. Keep global-field merging, original segment order, bound handles and complete validation. Treat `fx: 0` as Stop and `fx: 0` plus a color as replacement. A segment cannot silently edit a parent animation or reclaim by sending an ordinary effect. Return a compatible busy result when the protocol lacks explicit reclaim. Project active speed and palette into `control_snapshot`. Preserve JSON shape, numeric scaling, effect indexes and verbose refresh. |
| [Sendspin settings](../packages/bridges/src/wavefront_bridges/music_targets.py) | Replace the spatial-music-only filter with compatible Wavefront effects, including input-free Rings and dual-purpose presets. Keep old saved names and pairings resolvable. Update the active destination effect [in place](../packages/engine/src/wavefront_engine/engine/target_audio.py) without recreating the listener or sending leave. Use one validated catalog across clients. |

Standalone hardware tools such as [the CLI DDP bridge](../apps/cli/ddp_bridge.py) can address devices without entering the engine. Document that limitation and point users to the engine's pixel input while Wavefront owns the installation. A separate process cannot be fenced by these changes.

## Regression matrix

### Test harness

Create `tests/test_control_contract.py` for intent and ownership, `tests/test_control_interleavings.py` for races and `tests/control_fixtures.py` for the recording driver. Reuse the current virtual runtime, [lock helpers](../tests/lock_helpers.py), [playback tests](../tests/test_space_playback.py), [arbiter tests](../tests/test_arbitration.py) and [HA harness](../tests/test_ha_health.py). For existing defects, demonstrate failure on the affected old behavior before the fix. T27–T29 specify new capabilities. Keep the failing reproduction and its fix in the same mergeable change. Retain tests that already pass.

Use `left` and `right` for Desk, two 250-pixel strands for the interleaved Tree scenario, a one-pixel Spot, a second arrangement with the same outputs, a deliberately off lamp, and an independently animated lamp. Add a saved space and a partial layout. Extend the virtual output to record registration identity, operation, monotonic sequence, arguments, entry, exit and exception. Correlate writes with the engine's run and generation from a test hook at the delivery boundary. Record power and arm calls as well as frames. Clear the history after fixture setup.

Gate stream opening, sampling, the first and later frame writes, solid writes, restore and close with events. Inject a monotonic test clock for pacing, retry and expiry. Use timeouts only as deadlock watchdogs in correctness tests. Release gates in cleanup even on assertion failure. After each test assert no unexpected writer, reservation, lease, pending task or post-close write. The original timed probes are useful for comparison. The suite should use event order for pass or fail.

Run one shared scenario through each supported adapter pair. At minimum exercise HA start → Control dim → Advanced Stop, Control start → HA edit → Python Stop, Python start → socket edit → HA Stop, and WLED start → Control edit → WLED Stop. Include an HTTP-only run over the same target. Compare the normalized action, addressed members, output history and final state across pairs. Preserve transport-specific encoding and validation. Include a delayed request carrying a pre-restart guard.

Add a fake external controller that independently emits session transitions, timed audio samples, raw frames and delayed departure results. Record every leave call with the destination, connection and group observed at send time. Test the real bridge handlers with a fake Sendspin client as well as the coordinator in isolation. Prove the rule with the same effect across two controllers and with two effects under one controller.

### Reproductions and release gates

| ID | Trigger | Required evidence |
|---|---|---|
| T01 · Broadcast | Start direct Spin on Desk. Explicitly turn the unrelated lamp off. Invoke HA `wavefront.stop_effect` without targets, then repeat. Run through the actual HA dispatch helper, HTTP client and loopback app. | Exactly one termination for Desk. No power, color, brightness, stream-arm or frame call on the off lamp. An alias does not double-stop. A targeted Stop leaves the independent run unchanged. Untargeted Stop ends every eligible run once. |
| T02 · Degraded owner | Reproduce the old failure by rejecting the left member's first frame. Also start healthy, then block a retry on the left. Reconnect Control and HA while the right member writes. | In M1 the active owner remains stoppable despite mixed delivery. From M2, first-frame failure ends the run and restores the right member. During later transient failure both clients show the failed member and Stop. After Stop, unblock the retry and verify zero further frames. |
| T03 · Late Stop | Capture a direct guard, issue Off elsewhere, deliver the old Stop. Repeat with run A replaced by B on the same target, and with a second pending Stop. | Idle case produces no writes. A stale exact guard yields 409. A stale batch ID is unchanged. No stale request wakes a lamp, stops B or restores twice. Exercise HA effect Off, null scene, WLED `fx: 0` and a stale `if_control`. |
| T04 · Manual takeover | Pause an old frame after rendering. Apply red to the left through live command, portable selection, Python, socket, HA and WLED in separate runs. Release the frame and advance several ticks. | Last output stays red. No old-generation arm or frame after acceptance. Desk retires, right restores once, independent playback keeps advancing. Repeat with Kelvin, native scene, Off and an invalid command that must leave playback intact. |
| T05 · Overlap | Start a space or display, take over one member, then try a guarded edit from a second layout with identical devices. Include a failed replacement and partial coverage. | Exact-owner edit is allowed. Alias edit and Stop conflict without writes. Takeover touches only the requested output and required peers. No unauthorized blackout. Newer intent wins over cleanup. |
| T06 · Return state | Save blue at 80% through live control. Set red at 20% through selection. Start Spin without a level. Stop from the opposite client. Repeat with a 42% edit, mixed white/RGB, a native scene and one previously off lamp. | Start stays at 20%. Stop restores red at 20% or the edited 42%. Verify red pixels at 20% equal `(51, 0, 0)` on the virtual driver. Mixed baselines and original Off survive. Explicit recall remains separately testable. |
| T07 · Unrelated stall | Hold the left RGB driver call open. Dim right to 45% live and 15% via selection. Request light inventory, socket resync, a WLED poll and a Control refresh with a stalled music lookup. | All unrelated operations finish **before releasing left**. Right reaches 15%. The blocked row reports last known state and a pending outcome. Repeat with enough blocked devices to exercise executor isolation. |
| T08 · Late hardware write | Hold one of two RGB writes beyond the deadline. Submit a conflicting Off on the same output. Allow the original call to finish. Repeat with one member and with two slow members. | One common deadline, pending member identified, successful peer receives no duplicate. A late driver completion must precede the acknowledged Off. Reconciliation and readback select the latest intent. No stale success replaces newer UI state. |
| T09 · Divergent clients | Start a session over stored speed 7 and Winter Ice with speed 81 and Christmas Classic. Also set pure red on a device that remembers 2700 K. | Runtime, WLED input snapshot and actual WLED JSON GET/verbose POST agree after unit conversion. Home shows `#ff0000` and clears the incorrect Candle selection. HA shows active RGB or white correctly and distinguishes stale observations. An unsent browser edit survives a poll. |
| T10 · Pacing | At 30 fps delay one output by 120 ms, testing live display start, playback start and a client edit. Hold the slow output across several simulated ticks. | Fast output advances independently. Slow output rejoins the current tick. The program produces one frame per sampled tick. No queued catch-up frames. Also rerun the 1.5-second benchmark where the original paths delivered 13 versus 45–46 fast writes. Report counts and frame gaps outside the deterministic gate. |
| T11 · Failure and restore | Inject a first-write refusal, a recoverable mid-run error, retry exhaustion, renderer error and restore exception individually. Stop during retry. | Unacquired hardware is untouched. A recovered peer clears its warning. Exhaustion releases remaining writers, preserves failure detail and permits the next start. No leaked ownership after failed restore. No Stop-induced spurious delivery failure. |
| T12 · Reconnect | Start in one client, overflow the 64-event buffer, rename or delete a layout, reconnect another client and deliver a stale HTTP reply after the socket update. | Snapshot alone identifies the current owner, permitted actions and failed members. Stop by ID still works. Old replies cannot reattach a retired owner. Refresh never starts playback. |
| T13 · Races and lifecycle | Barrier two overlapping starts, then disjoint starts. Remove and recreate a device with the same ID during compilation. Reverse a route. Cancel a start or stop the engine during blocked restore. | Exactly one overlapping start wins. Disjoint runs survive. No writes to a replacement registration. Stop holds the route through restoration. Cancellation leaves no orphan run or deadlock. |
| T14 · Renderer parity | Compare the same plan at fixed ticks on virtual, reversed, assembled and fixed-map layouts. Change speed, palette, yaw, preset definition and placement. | Style and allowed orientation edits preserve phase. Delivery order and point counts match the plan. Pinned geometry and content change only on Apply or the next start. Preset deletion, rename or name reuse never silently selects a different definition. |
| T15 · Temporary preemption | Overlay Sendspin, Designer, DDP, speech and calibration in legal priority orders. Cancel a suspended direct playback by its exact guarded handle, expire a lease, switch policy, manually turn off and resume after a track gap. | The eligible winner alone writes. A valid suspended direct run resumes once. Stopped, superseded and manually off members stay retired. Release of a borrower never restores over a newer owner. Verify raw calibration address order, explicit speech wake and native level restoration. |
| T16 · Target scope and restart | Run a matched HA integration, browser and engine. Restart the engine with the browser still open. Exercise HA areas, labels, opt-in spaces, multiple engines, WLED reorder and synchronous manager hosts. | Reject pre-restart guards and resync. No duplicate effects, widened target, empty-list broadcast, registry-ID churn, segment redirection or replay of earlier successful writes. A failed engine cannot suppress a Stop on another engine. |
| T17 · Persistence | Fail the settings save after applying a level. Restart. Rename a preset, then truncate a separate disposable preset file and attempt another save. | The command distinguishes applied from persisted. Restart reads the prior committed preference without replaying a run. For the separate preset repair, retain the unreadable original and resolve shortcuts by stable ID while checking preview content separately. |
| T18 · Resolution | Assemble two strands, a second layout over both, one over Upper and Spot, a fixed map and a room. Dim both ways. Edit one point, then submit a stale or missing binding. | The same valid commands target the same members with no preset enumeration. Discoveries never broaden a command. Reject overlapping compilation. Moving one sample preserves all routes, room references and placements. Bad edits preserve the good plan. |
| T19 · Control view | Feed identical Bass Pulse samples to a direct request and then a simulated Music Assistant destination. Poll and reconnect from another phone. | Same rendered colors at fixed ticks, distinct controller, permitted actions and guard. A passive sample cannot preempt Rings. A direct audio effect is stoppable. A missed strand cannot hide the controlling destination. Only the exact external destination offers Take control. |
| T20 · Optional input | Render Candy Cane Vortex at 30 Hz on 500 points, 30 ticks each of no audio, bass and no audio. Swap a passive feed for synthetic samples. | The renderer keeps phase and playback identity. The middle interval modulates speed. Return matches a continuous neutral-fallback reference. No extra owner, arm, restoration, leaked subscription or group leave. |
| T21 · Required input | Start direct Bass Pulse without data. Inject a beat between frame ticks, quiet audio, a long gap and new data. Stop during a second wait. Repeat after Off. | Waiting is visible. Timed beat edges survive slow sampling once. Silence retains playback. A stale binding cannot resume after Stop or Off. UI and preview expose the same supported effects and settings. |
| T22 · External lifecycle | Play Rings. Start the Tree destination with Bass Pulse. Dim and switch its effect to Rings. Change tracks, pause, resume, stop and disconnect in separate trials. Repeat over directly armed Bass Pulse on the same Sendspin feed. | The named session takes precedence in both trials. One external session through the effect edit and short gap. No leave on natural release. Restore or resume the prior direct effect once at the edited brightness. An idle peer stays dark. A failed start cannot strand a writer. |
| T23 · Take control | During group playback press Take control twice. Queue older samples and a delayed end. Report departure, select Tree again and submit the earlier guard. | One leave to the correct destination, zero group Stops, no unpair or persistent settings changes. Direct control returns once. Stale frames and actions cannot affect the new session. A fresh selection succeeds. |
| T24 · Failed or raced departure | Delay or reject leave, drop the connection, reuse an ID, change groups before send, omit confirmation and replay packets after reconnect. | A stale command issues no leave. Local reclaim survives uncertainty. Report pending or unconfirmed. Never claim confirmation on send alone. No retry into a different group, no reacquisition from replay and no wait on an unrelated output. |
| T25 · One-way control | Deliver DDP or Art-Net only to Upper over direct Tree. Reclaim it, send continuously past the lease duration, then pause for the idle threshold and resume. Also send 501 asymmetric samples through a logical test producer. | Lower keeps advancing. Suppressed packets cannot renew delivery. Only a fresh interval takes over. No remote leave. Raw order stays intact. Logical frames scatter correctly across Tree and Spot with no Wavefront renderer. |
| T26 · Scope and client intent | Start a room session over Tree and Spot. Try reclaim through an alias, an HA broadcast, power Off, redundant On plus dim, WLED Solid and a guarded space reclaim. Exercise competing destinations. | Only an explicit exact reclaim or real Off triggers departure. Scope is visible. Off keeps addressed outputs dark and restores eligible peers. Dimming preserves membership. A space wins over member music destinations, equal peers retain first claimant and a rejected claim never expands. |
| T27 · Composite program | [Run a 30-second show](#t27-a-30-second-show), interrupt a crossfade, reclaim and let it expire. | One playback across cues, correct room samples, no duplicate acquisition or stale resume. |
| T28 · Registered provider | [Switch passive feeds](#t28-a-second-audio-provider) while a direct effect plays. Disconnect and replay stale samples. | Only the selected input contributes. Control and phase survive. No provider-specific engine changes. |
| T29 · Driver conformance | [Register an independent RGB strip](#t29-an-independent-driver) and repeat T27 with limited capabilities, delays and outages. | The same show, controls and recovery rules work across drivers. Healthy outputs stay responsive during retries. |

**Test ownership.** Put T01–T03 and T16 adapter cases in [test_ha_health.py](../tests/test_ha_health.py) and [test_server_drivers.py](../tests/test_server_drivers.py). Extend [test_device_ui.js](../tests/test_device_ui.js) and [test_light_commands.js](../tests/test_light_commands.js) for the actual button, drafts, errors and late replies. Exercise T09 and T16 through [test_wled_runtime.py](../tests/test_wled_runtime.py). Keep T10–T15 beside [stream failure](../tests/test_stream_failures.py), [ownership](../tests/test_ownership.py), [music](../tests/test_music_targets.py), [pixel](../tests/test_runtime_pixels.py) and [readback](../tests/test_readback_concurrency.py) coverage. T17 belongs with inventory and preset recovery. The corrupt-file and shortcut fixes can ship independently of the player migration. Treat those two T17 assertions as gates for the separate preset repair only.

Replace assertions about `_stream_thread`, a literal display ID as lease owner and direct-source dictionaries with observable equivalents **after** the corresponding writer migrates. Keep competing layouts, no-write-on-validation, native restore, phase, exact output, retry and shutdown assertions. Explicitly revise the old restart-in-scene and continuing-on-first-member-failure expectations. Each changed expectation should link to the contract above.

**New coverage.** Place T18 beside [space playback](../tests/test_space_playback.py), T19 in the shared control harness and client suites, T20–T21 in [composition](../tests/test_composer.py) and [runtime audio](../tests/test_runtime_audio.py), T22–T24 and T26 in [Sendspin destinations](../tests/test_sendspin_targets.py) and [target audio](../tests/test_music_targets.py), and T25 in [pixel input](../tests/test_runtime_pixels.py). Include T23–T26 in the HTTP and HA paths wherever supported. Distinguish newly proposed tests from earlier reproductions.

## Three proving exercises

These are new acceptance tests for the [extension points](ARCHITECTURE_RECOMMENDATION.md#three-proving-exercises). Use the shared fake clock and event gates. Put example cues, the synthetic provider and the instrumented transport outside production packages. Review the changes required to add each fixture after implementing the general contract. Flag any conditional in core code that exists only for a particular fixture.

### T27. A 30-second show

In `tests/test_program_playback.py`, bind one direct playback to Living Room with the 500-point Tree and a one-point Spot. Give them distinguishable starting colors and levels. Compile one test program with two named display spans. Use display-local coordinates for the opening effects and placed coordinates for the wave.

| Elapsed time | Expected frame |
|---|---|
| 0 to 10 s | Rings on Tree and a pulsing amber effect on Spot, evaluated simultaneously. |
| 10 to 12 s | Crossfade both spans into one Wave across the room. Start Wave at 10 s. At 11 s each channel is the midpoint of its outgoing and incoming values, within one RGB unit. |
| 12 to 30 s | Only the shared Wave remains. A delayed device samples the current wave position. |
| 30 s | End once. Restore eligible prior lighting at any deliberately edited levels. |

**Step 6.** Check logical samples against independently computed expectations before, during and after the transition, then verify each device's routed frame. Assert one direct admission, one clock, one baseline per output and one handle across cues. Check that crossing a cue boundary never causes Stop, rearming or restoration. Compare a preview with the same fixed ticks without opening drivers. In separate runs, Stop during overlap and reject a cue naming a display outside the room before any write.

**Step 7.** At 11 s, let the fake external controller borrow the entire room. Take control at 16 s. The original direct run resumes with fresh write permission, six seconds into Wave. Discard queued frames from the retired session. In separate trials, hold the room past 30 s or cancel the suspended run by its exact guard. Neither event may touch the borrower. On release restore eligible prior state once. Check that a delayed completion cannot stop a successor.

### T28. A second audio provider

In `tests/test_input_providers.py`, implement a host-side synthetic producer using the same registration and sample API as passive Sendspin. Give the feeds distinguishable levels and beat timestamps. Keep automatic Live Sync off for the passive trial.

1. Bind direct Candy Cane Vortex to Sendspin. Publish on both feeds, switch to the synthetic ID at a known tick and switch back. Compare against a reference renderer fed only the selected samples. Assert continuous phase, one subscription for that binding, the same playback handle and controller, and zero extra arms or group actions.
2. Queue a late beat from the old binding. Repeat with required-input Bass Pulse, including quiet samples, loss, waiting, reconnect and Stop. Check that only fresh selected edges appear. Keep a second consumer on the original feed to prove that changing one binding leaves its peer intact.
3. Reject a duplicate provider, a second simultaneous producer for one ID and an invalid binding without disturbing playback. Close and reopen a producer, replay a stale callback, then shut down. Verify all subscriptions and producer slots drain. The synthetic ID must appear only in host setup and tests. No new effect branch, priority entry or provider-specific client code.

### T29. An independent driver

In `tests/test_driver_contract.py`, register the [external RGB example](../examples/rgb_output.py) through [DriverRegistry](../packages/engine/src/wavefront_engine/engine/driver_registry.py) with 17 pixels and a test transport that records bytes, blocks or raises on demand. It must use only public engine contracts. Disable real discovery. Run the [common driver checks](#5c-make-driver-checks-reusable) in step 5.

In step 6, create a second space with Tree and the strip. Bind the strip to Spot’s role in T27. Keep the same cue logic. Expect 517 routed samples, including all 17 in the correct order and at the correct brightness. Repeat dim and guarded Stop, then the step 7 takeover and reclaim. Unsupported white and scene requests must fail before any member is changed.

Gate one strip write across several ticks. Verify that Tree advances and the next strip frame joins the current tick. Inject a recoverable outage and a separate retry exhaustion per T11. Check restoration attempts, reported failures, clean shutdown and a successful fresh start. Replace the registration under the same ID and reject late writes. The driver and its test transport are the only components that should need to understand the byte format.

## Rollout

### 8. Verify the installation and recovery

Start these checks at the milestone where they first give useful evidence. Save the build revision, environment, requested action, observed state and outcome. When a field failure is reproducible with a fake clock or driver, capture it as a regression before fixing it. Keep credentials, device addresses and raw data out of the repository.

1. **Before a live change.** Identify the actual running build and host. Compare a restart on the baseline with the [Phase 1B inventory checks](ROADMAP.md#phase-1--make-the-platform-dependable) if that upgrade is still pending. Follow [inventory recovery](INVENTORY.md#before-and-after-an-upgrade). Retain the matched application, HA integration, complete data directory, configuration, maps and separate pairing files. Record device order, display bindings, placements and music destinations. Run one writer per installation.
2. **M1 · Cross-client control.** First use a loopback app, current HA integration and virtual devices for Stop, replacement and reconnect. Rehearse departure with an isolated Sendspin client. If live verification is needed, use one named target and an idle witness light. Avoid broadcast fault testing on the installation. Check [server info](../CONTRIBUTING.md#release-checks) for the version and revision. A staged development build reports a null revision, so record the checkout and local changes when staging. On HA OS the [deployment script](../scripts/deploy_ha.sh) replaces the staged app and integration and requests an app update or rebuild. Restart Core to load the integration and refresh the browser assets before testing a matched set.
3. **M2 · Hardware.** Run the same animation from HA and Control on the two Govee strands and Hue fixtures. Compare phase, dimming and restoration, including native white and an initially off member. Verify slow writes, outages and late callbacks with virtual gates first. Use a scoped real device outage if transport recovery remains uncertain. Record healthy frame gaps, Stop latency, member failures and reported versus observed state.
4. **M3 · Composition.** Keep the cue and ownership trace, provider switch history and conformance results for T27–T29. Use deterministic virtual outputs for exact pixel and tick assertions. Run a mixed-device visual check if pacing or synchronization is unclear. Reject any fixture-specific branch in the production coordinator, player or arbiter.
5. **M4 · Music Assistant and restart.** With a test speaker group, add only Tree, change the visualizer and take control from the phone. Verify group membership in Music Assistant, uninterrupted speakers, restored Tree and unaffected Spot. Confirm fresh reselection, ordinary pause and the whole-space case. Simulate lost confirmation and verify honest status. Record server and SDK versions. Restart Wavefront and compare inventory, settings, permissions and observed hardware. Confirm no transient playback restarts.
6. **Stop or roll back.** Stop a trial on an unintended write, lost binding, competing writer or falsely reported restoration. Drain and reconcile outstanding I/O before starting another build. Restore the previous matched build, using its matching backup if data changed. Confirm one active engine and verify identities, idle Stop, a new effect and restoration. Rehearse this on disposable data before the first live cutover.
7. **Close P0.** Run the full applicable suite, including all three extension exercises, with field results reported separately. Remove remaining duplicate decisions. Update the [API](API.md), [Python](PYTHON.md), [architecture](ARCHITECTURE.md), [Home Assistant](HOME_ASSISTANT.md), [spatial playback](SPATIAL.md) and [user guide](USER_GUIDE.md) as each contract changes.

### Commands for implementation reviews

From the repository root with the locked environment and Hue extra installed, use the project checks below after adding the proposed tests. Run the HA suite in its separate Core environment. Follow the [release workflow](../.github/workflows/release-checks.yml#L31) for the pinned versions, no-skips check, packaging and image jobs.

```sh
.venv/bin/python -m pytest -q tests/test_control_contract.py tests/test_control_interleavings.py
.venv/bin/python -m pytest -q tests/test_program_playback.py tests/test_input_providers.py tests/test_driver_contract.py
.venv/bin/python -m pytest -q tests/test_external_driver.py tests/test_driver_registry.py tests/test_runtime_drivers.py tests/test_stream_failures.py
.venv/bin/python -m pytest -q tests/test_composer.py tests/test_space_playback.py tests/test_runtime_audio.py tests/test_music_targets.py tests/test_sendspin_targets.py tests/test_runtime_pixels.py tests/test_arbitration.py
.venv/bin/python -m pytest -q --ignore=tests/test_ha_health.py
node --test tests/test_*.js
uv run --no-sync ./scripts/check_packages.sh
```

```sh
python -m unittest discover -s tests -p 'test_ha_health.py' -v
```

The earlier review at `e069409` recorded 1,164 passing application tests, 2,846 subtests, 30 HA tests and 29 JavaScript tests. Those results predate this proposal. A green baseline alone did not exercise the reproduced sequences.
