# Stable abstractions for Wavefront

**Phase 1 recommendation · 16 December 2026 · Baseline at `e069409` · [M4 progress](CONTROL_OWNERSHIP_PLAN.md#m4-implementation-checkpoint)**

[Product model](#the-product-model) · [Take control](#who-controls-the-tree) · [Code evidence](#what-the-code-tells-us) · [Engine contracts](#three-contracts-to-stabilize) · [Milestones](#delivery-plan) · [Proving exercises](#three-proving-exercises) · [Exit criteria](#when-to-stop-rearchitecting)

## The decision

**A display is the object you control. A controller expresses intent. An effect describes how Wavefront turns geometry, time, settings and inputs into light.** These decisions are independent. A space coordinates displays while preserving the identity and geometry of each one.

The easiest way to see the distinction is to play Bass Pulse on Christmas Tree twice. First, select it in Wavefront and feed it audio from Sendspin. Then, in a separate trial, add Christmas Tree to a playing Music Assistant group that uses the same Bass Pulse settings. The two trials could produce identical pixels. In the first, you control the effect directly. In the second, Music Assistant controls the display for the lifetime of its playback session. The phone needs to offer different actions.

> **An active external session controls the display until playback ends or you choose Take control.** Taking control removes the destination from that session. The other speakers keep playing.

Make that the visible rule for enabled destinations. Keep the current headless engine, packages, inventory, geometry compiler and driver contracts. Put ownership decisions in the engine, keep protocol details in the bridges and let the same Wavefront player run one effect or a timed show. A new input provider should be able to feed any compatible effect. A new driver should be able to join a space once it passes a common set of tests. The [implementation plan and component diagram](CONTROL_OWNERSHIP_PLAN.md#where-this-fits-in-the-stack) cover migration, failure cases and rollback.

## The product model

### Three independent questions

| Experience | Who directs playback? | Who computes the colors? | What reaches Wavefront? |
|---|---|---|---|
| I play Rings on the tree | Direct command from Control | Wavefront | Time, geometry and settings |
| I start a holiday show in Living Room | One direct command from Control or a scheduler | Wavefront | Timed cues, looks, target geometry and any bound inputs |
| An HA automation plays Rings | Direct command from Home Assistant (HA) | Wavefront | The same effect and settings |
| I play Bass Pulse using a live audio feed | Direct command from Control | Wavefront | Audio features and timed beat events |
| I add Tree to a Music Assistant group using Bass Pulse | External session from Music Assistant | Wavefront | Session activity plus those same signals via Sendspin |
| I configure Rings for that group | External session from Music Assistant | Wavefront | Session activity. Rings can ignore the audio. |
| xLights streams pixels over DDP | External session inferred by the bridge | xLights | Finished RGB frames |
| I select a supported onboard scene | Direct command from a client | Device firmware | A scene selection and settings |

[Direct playback](API.md#direct-audio-inputs) now accepts separate effect and input choices. The timed show is an internal fixture. M4 adds scoped takeover and reclaim. The [installation checks](CONTROL_OWNERSHIP_PLAN.md#m4-installation-checks) cover live group departure and reselection. A direct command survives the client closing. An external controller retains an ongoing relationship with the target. A microphone or a passive Sendspin feed can influence the colors without requesting that relationship.

### What belongs in the product

| Concept | Stable meaning | What may vary |
|---|---|---|
| Device and outputs | One independently controlled endpoint with capabilities and ordered logical outputs. Drivers translate to vendor addresses. | Connection, protocol, pairing, supported color modes, physical rate, groups of LEDs sharing an address. Multiple Hue fixtures can share one [transport](../wavefront/_hue_session.py). |
| Display | A durable lighting object with one local geometry and bindings from ordered samples to outputs. One device gets an automatic display. | Point, path or volume. Whole devices, mixed platforms or a fixed map. Shape may come from defaults, a scan, manual editing or import. |
| Space | References to independently meaningful displays with a transform per display in a shared coordinate system. | Placement, measurement method and whether the selection is temporary or saved. A display can have different positions in two spaces. |
| Controller | The party expressing intent about a target. A client can issue a command or an integration can maintain an external session. | Control, HA, Python, WLED JSON, Music Assistant or xLights. One integration can play multiple roles. |
| Effect | An algorithm that computes colors in sample order. It can keep state across ticks. | Time-driven, optionally modulated, or dependent on an input. Built-in code and Designer presets use the same contract. |
| Input | Information an effect can consume. Supplying data grants no control rights. | Audio levels, spectrum, beats, album colors and synthetic preview data. |
| Look | A reusable choice of effect, settings and optional input bindings. | Palette, speed, origin and modulation. Applying the look chooses a target separately. |
| Show | A timed arrangement of looks or effects across a display or space. | Simultaneous effects, transitions, cue timing and which display each cue covers. |
| Playback | The experience on a display or space. | A Wavefront effect or show, externally rendered pixels or a native scene. A solid color and Off are settled state. |
| External session | The interval during which an authorized external controller directs a particular destination. | A named Music Assistant destination or a one-way sender whose activity the bridge observes. |

**Keep “program” and “run” internal.** A program is the content Wavefront can execute against a resolved target. It may wrap one effect or compose several effects into a show. A run is one execution, with an identity the engine can stop safely. Playing the same show twice creates two runs. Changing cues within it keeps the same run. An external session can continue across tracks and content changes. Existing APIs may expose opaque handles for guarded operations.

Drop the catch-all **Source** from the product model. Use qualified terms such as *audio input*, *external controller* or *frame stream*. Move Wavefront clients to explicit control, input bindings and guarded actions together. Remove the ambiguous fields as their callers move. A WLED JSON command is direct control. WLED AudioSync supplies audio features. A physical WLED output would be a driver.

### One effects system

An effect receives a view of the selected geometry, time, settings and bound inputs. It emits ordered colors. Wavefront owns the clock and routes each sample to the correct device. Preserve time-stamped events between output ticks so a short beat can launch a traveling pulse even on a slow output.

| Input needs | Example | Behavior when data stops |
|---|---|---|
| None | Rings | Continue on the current clock. |
| Optional | Candy Cane Vortex with bass controlling speed | Use the declared fallback and keep phase. |
| Required | Bass Pulse | Wait for a usable signal or return to waiting. Show the missing input and release live delivery during a prolonged gap. |

For direct playback, an input becoming available can make an already requested effect ready. It cannot displace an unrelated effect. For external playback, the controller's session determines when to release the display. A quiet passage is still playback. Music can remain a useful filter, setup page and destination picker. Existing presets keep their `stream`, `music` and `both` discovery tags during migration. Defer a universal modulation editor until a concrete interaction needs one.

### One playback for a whole show

Imagine Tree playing Rings while Spot pulses amber. Over two seconds both fade into a single wave traveling through Living Room. The phone should show one show with one Stop action. If Music Assistant takes over halfway through the fade, Wavefront has one playback to suspend.

Resolve the show's full target and capture its return state once. At each sampled tick the program evaluates the active cues against the appropriate display spans, blends any transition and returns one ordered frame for the space. Device writers can run at different rates. A scheduler can start the show with one Play request. Cue changes stay inside the program and never issue Play, Stop or device commands.

For the [first exercise](CONTROL_OWNERSHIP_PLAN.md#t27-a-30-second-show), let show time advance during interruption, just as a delayed device rejoins an animation at the current tick. Reclaim before the end rejoins the current cue. If the show has already ended, return to the eligible pre-show lighting. Use a hardcoded example to test this choice before designing a show editor or a saved show format.

## Who controls the tree

Start with a two-strand Christmas Tree playing Rings. Spot is a separate Hue light. Both can be placed in Living Room. Merely saving the space or publishing a music destination leaves the lights alone.

| User action | What Wavefront does |
|---|---|
| Add Tree to an active Music Assistant group | Suspend direct Rings on Tree, render the configured effect and show **Controlled by Music Assistant**. Spot remains independent. |
| Dim Tree or change the destination's visualizer | Apply the edit within that session. Preserve group membership and the underlying Rings settings. Carry the new brightness through restoration for lights that were on. |
| Pause or stop the group, or remove Tree from it | Return to Rings if it is still eligible. Keep the destination configured. Pause can leave the grouping intact for a later Play. |
| Choose **Take control** while the group is playing | Revoke this session locally, request that Tree leave the group and return to Rings. Keep Tree available for future selection. If departure cannot be confirmed, show that separately. |
| Select Tree again in Music Assistant | A fresh session can take control again. Delayed packets from the old session cannot. |
| Switch Tree off | Reclaim and turn it off. Cancel resume and block automatic wake until explicitly turned on. |

**Scope follows the destination.** If Living Room joined the group, show “Controlled through Living Room” on Tree. Offer to manage Living Room and name the affected displays before leaving it. A member or an alternate layout cannot quietly remove a whole space. An explicit Off still turns off the addressed lights. End an indivisible external session as needed and restore only eligible peers. If an adapter cannot identify the destination safely, report the conflict.

**Keep v1 small.** Use one foreground controller and at most one suspended direct playback per affected output. An eligible external session has precedence over direct playback. Use current Live Sync permissions, named-space precedence and transport tie-breaking for competing external requests. A displaced external session has to qualify again. Use existing scoped permissions for calibration, speech and preview. Skip configurable priorities, user-authored activation rules and stacks of interrupted sessions.

The **Take control** action is explicit. I recommend ordinary Play, color and scene requests during external control explain who is in charge and offer that action. Brightness remains available. Stop effect addresses direct playback. It never leaves a group. These defaults avoid guessing whether a background automation intended to disconnect a speaker group.

For a named Sendspin destination, Wavefront requests departure with [`client/leave` in the protocol specification, §10.13](https://www.sendspin-audio.com/spec/1.0.0-rc2/). The request applies to the sending client. Wavefront confirms exit only when it observes a different stopped group on the same connection. Otherwise the local action stands and remote departure is unconfirmed. For a one-way DDP or Art-Net sender, ignore the current stream on the reclaimed outputs until it goes quiet. No remote group exists to leave.

## What the code tells us

### Rendering and control are already partly separable

- [Candy Cane Vortex](../packages/rendering/src/rendering/composer.py#L984) is tagged `both`. I ran its [composed renderer](../packages/rendering/src/rendering/composer.py#L514) for 90 ticks on 500 virtual points. With no audio it matched a silent reference. During the middle second bass changed all 500 samples by tick 60. After audio stopped it retained its accumulated phase. A neutral fallback matched supplying no audio throughout the quiet intervals. This was a renderer experiment.
- At the baseline `audio_source` selected both the renderer and control behavior. In M3 [effect binding](../packages/engine/src/wavefront_engine/engine/spaces.py) defines the renderer and its audio requirement. [Playback admission](../packages/engine/src/wavefront_engine/engine/playback.py) validates the chosen provider separately. A direct request can play the preset with or without audio. The M4 destination picker also offers animations such as Rings and dual-purpose Designer presets.
- [Named listeners](../packages/bridges/src/wavefront_bridges/music_targets.py#L103) bind individual destinations. [The Sendspin bridge](../packages/bridges/src/wavefront_bridges/sendspin.py) converts active visualizer traffic into a call to [TargetAudioInput.begin](../packages/engine/src/wavefront_engine/engine/target_audio.py). Later samples carry that session ID. A group pause, stop or disconnect releases the lights. Take control drains delivery and requests departure once through the original connection, subject to the observed group and interval still matching.
- [External RGB delivery](../packages/bridges/src/wavefront_bridges/ddp.py#L97) already supplies finished frames. [Native scenes](../packages/engine/src/wavefront_engine/engine/device_manager.py#L828) call the driver. Both need the same permission checks as a Wavefront effect, with their own execution paths.

### Where extension work should live

| Extension | What exists today | Change to make now |
|---|---|---|
| Wavefront shows | [The timeline](../packages/engine/src/wavefront_engine/engine/playback.py#L31) distinguishes ordinary animation from spatial music. [PlaybackPlan](../packages/engine/src/wavefront_engine/engine/spaces.py#L35) already preserves the display spans and room coordinates a show needs. | Let the timeline sample a program. Preserve one clock, one frame per sampled tick and one set of writers even when several effects overlap. |
| Audio providers | [AudioInput](../packages/engine/src/wavefront_engine/engine/inputs.py#L19) and [EngineRuntime.audio_input](../packages/engine/src/wavefront_engine/engine/runtime.py#L663) both name the permitted transports. | Let a host register named feeds of a supported signal type. Effects declare what data they consume. The user chooses a compatible feed. Adding another audio provider should change only its adapter and host setup. |
| Lighting hardware | [DriverRegistry](../packages/engine/src/wavefront_engine/engine/driver_registry.py#L114) already supports application factories, and the [standalone RGB example](../examples/rgb_output.py#L38) implements the public contract. | Keep those interfaces. Collect the common behavioral checks into a reusable suite so the next driver can demonstrate correct delivery, recovery and cleanup in a mixed space. |

### Keep the spatial foundations

I exercised the headless engine with two virtual 250-pixel strands, a one-pixel Spot and a disposable inventory. These are engine observations. They make no claims about physical capture accuracy, bridge timing or which entities a particular HA installation has enabled.

| Experiment | Observed at this revision | Implication |
|---|---|---|
| Interleave the strands into Tree. Place Tree and Spot in Living Room. | The space compiled to 501 samples, with Tree at indices 0–499 and Spot at 500. It retained three device routes. Spot landed at (3, 1, 1.4) and Tree's local points were unchanged. | Keep [DisplayDefinition](../packages/engine/src/wavefront_engine/engine/display_definition.py#L130), [DisplayPlan](../packages/engine/src/wavefront_engine/engine/displays.py#L30) and [PlaybackPlan](../packages/engine/src/wavefront_engine/engine/spaces.py#L35). The essential spatial abstraction works. |
| Create “Alternate Tree” with the same strands stacked. Then create “Top and spot” with one shared strand. | Both trees were primary in the display catalog. The light API picked Tree. Music offered both trees by default. With the third layout, the light API returned “Christmas Tree” and “Top and spot” even though compiling them together failed. | [Catalog visibility](../packages/engine/src/wavefront_engine/engine/displays.py#L137), [light defaults](../packages/engine/src/wavefront_engine/engine/spaces.py#L198) and [music defaults](../packages/engine/src/wavefront_engine/engine/spaces.py#L220) need one starting point. A list of defaults cannot serve as an ownership check. |
| Dim Tree once with each command API while counting preset lookups. | The selection command called `list_presets()` once. The live command called it zero times. [Selection resolution](../packages/engine/src/wavefront_engine/engine/runtime.py#L776) calls [a compiler that copies stream presets](../packages/engine/src/wavefront_engine/engine/spaces.py#L265). | Dimming can skip effect preparation entirely. This probe counted calls. It did not measure latency. |
| Start Spin, then push green to the upper strand through the engine pixel input. Repeat with the other start API. | At 220 ms both trials reported `mixed`. After a live start the lower strand kept streaming and the coordinated player was idle. After a playback start the lower strand returned to color and the player failed with `Control changed on upper`. | [Direct delivery](../packages/engine/src/wavefront_engine/engine/display_runtime.py#L414) and [coordinated delivery](../packages/engine/src/wavefront_engine/engine/playback.py#L321) implement different interruption policies. A client cannot recover intent from [the current frame sources](../packages/engine/src/wavefront_engine/engine/sources.py#L42). |
| Explicitly remove the upper strand from inventory. | Living Room kept the same display references, reported no issue and compiled to 251 samples. [Removing a device](../packages/engine/src/wavefront_engine/engine/device_manager.py#L2107) shrinks a whole-device assembly. Fixed maps retain missing bindings. | A replacement workflow must preserve what the user built. Keep intentional reduction separate from repair. An outage needs a separate test. |

The earlier Stop, stale takeover and stalled-output failures reinforce the same diagnosis. Their reproduction steps and expected results are [T01–T17](CONTROL_OWNERSHIP_PLAN.md#reproductions-and-release-gates). The strongest reusable code is the display compiler, the [per-run timeline](../packages/engine/src/wavefront_engine/engine/playback.py#L31), the [driver contract](../packages/engine/src/wavefront_engine/devices.py#L201) and the [priority and expiry mechanism](../packages/engine/src/wavefront_engine/engine/arbiter.py#L81).

### Identity rules worth settling now

1. **Preserve public IDs.** Keep `device:…` as the automatic display ID, `display:…` for configured displays and current space IDs at existing boundaries. Internally use a tagged target for display, space or temporary selection. Translate wire prefixes in adapters. Device setup, diagnostics and raw protocol addressing still need device IDs. A single lamp uses the same lighting semantics as a 500-point display.
2. **Give a display continuity.** Rename, rescan, move and explicitly rebind in place. Keep HA entity IDs, saved space references and music preferences. An alternate arrangement gets a separate ID. Matching hardware never transfers edit rights. A new registration with a reused device ID invalidates old write permissions.
3. **Keep one everyday choice per device.** I recommend a non-overlapping set of complete primary displays. For a new setup, prefer explicitly chosen complete displays, then eligible assemblies in stable inventory order, then eligible fixed maps, then automatic displays for uncovered devices. Take a candidate only when all its devices are free. Offer other layouts in Advanced and by explicit selection. Never silently redirect an existing reference. Space destinations remain a separate option.
4. **Keep discovery separate.** Leave discovery defaults, HA enablement, saved destinations and pairings alone during the control migration. Evaluate the proposed primary selection against overlapping layouts in tests. Review any user-visible changes separately. Primary governs discovery only. Bulk commands resolve their own scope, deduplicate and check conflicts.
5. **Distinguish offline, replace and remove.** An outage changes health. Replace previews affected maps and spaces, verifies output identity and calibration compatibility, then commits a rebind. If identity is missing or ambiguous, require a mapping decision. Remove should show the resulting shrink or deletion before the user chooses it. Do not implement Replace as delete followed by add.

### Geometry is replaceable

Keep local points, physical binding and space placement independently editable. Reuse the existing [local layout](../packages/engine/src/wavefront_engine/engine/display_definition.py#L206) and [space transform](../packages/rendering/src/rendering/geometry.py#L42). Treat capture as an authoring tool that proposes changes. A phone, webcam or importer should submit a draft with a target ID, expected binding revision, coordinate convention, matched outputs, missing samples and evidence of quality. Preview the difference, reject stale drafts, then apply through the existing edit and persistence boundary. Keep the previous good map recoverable.

Local reconstruction answers “where are the lights on this object?” A [survey](../packages/engine/src/wavefront_engine/engine/survey.py#L97) answers “where is the object in this room?” Record scale and placement provenance separately. A tree scan with normalized height, a hand-entered height and a fitted placement provide different evidence. Mark the [illustrative 2.5 m spacing](../packages/engine/src/wavefront_engine/engine/spaces.py#L117) as estimated. Let people play immediately. Reserve claims of measured distance for calibrated data. A changed anchor, scale or output set should flag affected placements for review.

Keep the actual capture algorithms, model formats and confidence thresholds open. Current [survey constraints](../packages/engine/src/wavefront_engine/engine/survey.py#L37) and [joint-map restrictions](../packages/engine/src/wavefront_engine/engine/display_definition.py#L181) still apply. P0 needs a test that a new geometry can be supplied without changing playback. Universal mixed-device scanning can follow.

## Three contracts to stabilize

These are responsibilities inside the current engine. The names below are illustrative. Keep the implementation private until a second real feature has exercised it. Change [Python](../packages/engine/src/wavefront_engine/engine/_api.py), HTTP and their callers in the same milestone wherever it simplifies the design.

### 1. Resolve a target once

**Which object did the user select, which outputs does it cover, and what can they do with it?**

Extract a shared resolver from [display compilation](../packages/engine/src/wavefront_engine/engine/displays.py#L317), [space compilation](../packages/engine/src/wavefront_engine/engine/spaces.py#L268) and [playback admission](../packages/engine/src/wavefront_engine/engine/playback.py#L420). It reads one committed inventory snapshot. Give it three levels of work.

| Caller | Required result | Work avoided |
|---|---|---|
| Pick a light, dim it, check eligibility | Exact target, display IDs, pinned registrations, coverage, conflicts, common capabilities and binding revision | Renderer construction, preset reads, camera files, hardware polling and walking unrelated device I/O locks |
| Preview, render, export or address logical pixels | Add ordered samples, separate display spans, local or placed coordinates, transforms and sample-to-device routes using the existing plans | Acquiring outputs during preview, looking up devices by name or repeating binding per frame |
| Play an effect or show | Resolve only the referenced content, settings and display spans. Validate units and pin the revisions used for preview. | Copying the entire effect library into every command or recompiling at each cue |

Publish immutable membership and route data after a successful [inventory commit](../packages/engine/src/wavefront_engine/engine/inventory.py#L146). Initially build the smaller binding result from the same snapshot as the existing compiler and compare their outputs in tests. Add a reusable index where needed for isolation. Check that preview and execution use the same routes. Never introduce a second editable inventory.

Answer capability questions at the selected scope. A mixed tree and Hue light can share an RGB animation even if one cannot play a native scene. Use [combined capabilities](../packages/engine/src/wavefront_engine/devices.py#L170) plus coverage and operation-specific checks. Distinguish “unsupported”, “missing output”, “busy” and “manual Off”. Allow a partial map to be inspected. Keep whole-device commands restricted to full coverage and require explicit blackout consent for supported partial playback. Reserve the entire affected writer even if only two pixels are selected.

### 2. Separate control from execution

Put one `ControlCoordinator` and one internal `RunRegistry` per manager behind [EngineRuntime](../packages/engine/src/wavefront_engine/engine/runtime.py#L477). Both synchronous and asynchronous entry points use the same decisions. Extract [SpacePlayback's reservation logic](../packages/engine/src/wavefront_engine/engine/playback.py#L378). Keep execution state with the existing workers during migration.

| Boundary | Responsible for | Kept outside |
|---|---|---|
| Controller adapter | Translate a direct command, or signal the start and end of an external session on a destination. Implement the protocol's leave behavior. | Selecting competing owners, restoring lights |
| Input provider | Register a feed by stable ID and signal type. Deliver fresh, timed features or events to explicitly bound consumers. | Starting playback, requesting control or assigning priority |
| Coordinator | Validate the target, authorize a transition, reserve the affected registrations and decide what can resume. | Cue timing, provider names, protocol packets and vendor behavior |
| Wavefront player | Sample one program on a shared clock and feed its composed frame to independently paced device writers. | Choosing the owner, interpreting bridge packets or calling a driver from a cue |
| External frame delivery | Route the sender's finished colors using its declared order. | Running a Wavefront effect or synthesizing a clock for the sender |
| Device driver | Apply commands and native scenes, write frames and restore native settings. | Choosing a target or controller |

The same bridge can implement two responsibilities. A Sendspin destination translates a playing stream into a session request and also supplies timestamped analysis. A different binding can consume analysis alone. The engine should be able to test either role independently. An existing Live Sync subscription that intentionally follows playback remains an explicit opt-in to the session behavior. Keep eligibility and precedence on that controller path. A feed registration on its own grants no authority to start playback.

Keep [FrameArbiter](../packages/engine/src/wavefront_engine/engine/arbiter.py#L81) for device eligibility, leases and expiry. Only a permitted writer can enter [serialized delivery](../packages/engine/src/wavefront_engine/engine/device_manager.py#L1032). Only a successful frame renews its lease. Block old generations during handoff, including when a delayed audio sample arrives after Take control. Admission and cleanup occur outside the frame loop. Never wait for driver or bridge I/O under an inventory or registry lock.

Pin the original registrations and return state before the first mutation. Retain the underlying direct playback during a temporary interruption. On release, resume it only if the target, permissions and intent still match and the program is still active. Otherwise restore eligible prior state once. A later Off takes precedence over pending cleanup. One stalled output must leave other displays controllable.

### 3. Publish one control view

Build the view in [sources.py](../packages/engine/src/wavefront_engine/engine/sources.py) from engine decisions and detached member observations. Give every adapter the [same facts and permitted actions](CONTROL_OWNERSHIP_PLAN.md#4-publish-control-and-playback). Some protocols can display only a subset.

| What the second phone needs to know | Example |
|---|---|
| Who has control and over what scope? | Music Assistant controls Christmas Tree through its own destination. |
| What is playing? | Wavefront renders Bass Pulse with Sendspin audio. |
| What can I change? | Dim, edit the destination effect, Take control or switch off. |
| What happens when I take control? | Tree leaves the group and resumes Rings at the adjusted brightness. |
| What has actually happened? | Upper is unreachable. Local control has returned. Group departure is pending. |

Keep controller identity, effect settings, delivered frames, last valid [hardware observation](../packages/engine/src/wavefront_engine/engine/readback.py) and saved preferences separate. A partial delivery failure cannot hide the active controller. Use boot identity and a monotonic sequence for updates. Recover from a fresh snapshot after a connection loss. The UI never needs to infer takeover from a remembered color or a stream label.

## Delivery plan

**Deliver four working milestones on one coordinated version of Wavefront.** Change the engine, bridges, browser and Home Assistant (HA) integration together. Remove superseded paths as each replacement passes its checks. Preserve the installation, including IDs, geometry, placements, presets and pairings. Keep third-party protocol semantics intact.

| Milestone | What becomes possible | Evidence needed to move on |
|---|---|---|
| M1 · One owner per display | Start in HA, inspect and stop from a phone, then reverse the clients. | An off lamp receives zero writes. A stale Stop cannot end a replacement. Both clients identify the owning target even if a strand fails. |
| M2 · One playback and delivery path | Direct effects on devices and displays share the frame clock, scheduling and driver write path with spaces. | A blocked strand cannot stall healthy outputs. Dim and Stop restore the right states on a real Govee tree and Hue fixtures. See [M2 measurements](CONTROL_OWNERSHIP_PLAN.md#m2-hardware-repeat). |
| M3 · Extensible programs and inputs | The same player runs an effect or a timed show. A host can supply a new audio feed or driver. | The direct show, provider swap and mixed-driver trials in [T27–T29](#three-proving-exercises) pass without fixture-specific engine changes. See [M3 results](CONTROL_OWNERSHIP_PLAN.md#m3-implementation-checkpoint). |
| M4 · External control and reclaim | Music Assistant can borrow a display or space. Take control restores eligible playback. One-way senders respect reclaim. | [M4 results](CONTROL_OWNERSHIP_PLAN.md#m4-installation-checks) cover group exit, continuous player state, reselection and restart. Both driver setups pass the interrupted show. Physical speaker audio was outside the test. |

The [implementation plan](CONTROL_OWNERSHIP_PLAN.md#what-should-ship) maps the eight engineering steps and regression tests to these milestones. Use virtual devices to force races and real hardware for timing, native restoration and membership. Keep a [recoverable deployment](CONTROL_OWNERSHIP_PLAN.md#rollout) between milestones. Defer portable look storage, hardware replacement UI and changes to discovery defaults.

### Three proving exercises

Before closing P0, prove that a contributor can extend the system in three places independently. These are proposed automated tests. Keep their example content, providers and fault injection in tests.

| Exercise | What must work | What would signal a design problem |
|---|---|---|
| [T27 · Miniature show](CONTROL_OWNERSHIP_PLAN.md#t27-a-30-second-show) | Run the 30-second Tree and Spot show. Interrupt the crossfade and reclaim. Verify the current wave and a single final restoration. | A cue needs its own ownership, client command or device writer. |
| [T28 · Second audio provider](CONTROL_OWNERSHIP_PLAN.md#t28-a-second-audio-provider) | Register a synthetic feed outside the engine. Switch a live effect between Sendspin and that feed without changing who controls it. | A provider needs a new engine branch, an arbitration priority or a custom effect. |
| [T29 · Independent driver](CONTROL_OWNERSHIP_PLAN.md#t29-an-independent-driver) | Register a 17-pixel RGB driver beside the virtual tree. Run the same show and controls with delays, failures and limited capabilities. | The player, spatial compiler, UI or coordinator needs the vendor name. |

### The independent frame test

**Bypass Wavefront rendering.** I encoded each sample index as a unique RGB value and passed it through `DisplayPlan.scatter`. All 500 values reached the correct alternating strand slots in memory. All 501 matched when I included Spot. Extend this to a test producer sending finished logical frames to an explicitly selected display or space, with a pinned route, permission checks and a stale-session test. Leave the [raw pixel API](../packages/engine/src/wavefront_engine/engine/inputs.py#L138) and [DDP receiver](../packages/bridges/src/wavefront_bridges/ddp.py#L72) in their existing device order. A public logical frame API can follow.

### The independent geometry test

**Already verified.** I copied the tree into a fixed map, placed it in a second space and moved sample 120 through the [display edit API](../packages/engine/src/wavefront_engine/engine/displays.py#L283). Only that sample changed position in the compiled space. The display references, placements and routes remained identical. A stale revision and a missing output were both rejected. The last good plan still compiled unchanged.

Keep this as a regression test through the migration. Extend it to compare preview and rendered output at a fixed tick and to prove that a changed physical binding invalidates old delivery permission.

This test checks the future phone, webcam and importer boundary without requiring a new capture solver. Add a separate assembly rescan test through the supported joint calibration path. Never convert a fixed map into an assembly implicitly.

## When to stop rearchitecting

Use the next product changes as a test of how localized development has become.

| Feature | Where I expect work | Unexpected dependencies |
|---|---|---|
| A new spatial effect | Renderer, catalog metadata, fixed-time samples | Special cases in each client, device manager or control policy |
| Another lighting platform | Driver, transport, enrollment and conformance tests | Changes to the room compiler, renderer or ownership rules for vendor names |
| Webcam mapping or model import | Capture adapter, geometry draft, review UI | New display type throughout the stack or a new output writer |
| A music visualizer | Effect renderer, input requirements and catalog | A dedicated player or new Stop logic |
| Save a look on a phone and play it from HA | Engine library, portable content references, client authoring and recall | A new execution path for saved content |
| Another audio bridge | Provider adapter, host registration and signal validation tests | Provider-specific branches in the effect player, coordinator or arbiter |
| Native show | Cue composition, preview and authoring | Reacquiring outputs between cues or changing drivers to support transitions |
| Scheduled show | Scheduler launches the saved show once | A scheduler that dispatches individual cues or manages restoration |

For each feature, record time to first working virtual example, which subsystems changed, and how many copies of a product rule changed. Review the first three features together. A new behavior may legitimately need a new contract. Require a concrete use case and a regression example before widening one. Count duplicate decisions and time lost to cross-cutting changes. Raw file counts alone punish good tests and documentation.

**Stop the migration when** all three proving exercises and the effect, external frame and geometry checks pass, a second client can explain and safely control the interrupted tree, and each migrated decision has one implementation. Verify the [hardware and rollback gates](CONTROL_OWNERSHIP_PLAN.md#rollout) separately.

**My next product bet would be engine-saved looks.** Keep a stable content ID through renames and a separate content revision for preview and playback. [Browser looks](../apps/server/src/server/static/home_looks.js) currently reference entries in a [content-derived stream catalog](../packages/engine/src/wavefront_engine/engine/spaces.py#L176), while the [preset store](../packages/engine/src/wavefront_engine/engine/presets.py#L40) already has IDs. Preserve old shortcuts when they resolve unambiguously. Handle unreadable storage before accepting new saves. A look supplies effect settings and input bindings to the same Play operation. A show can later reference those same looks as cues in one program.

Leave a public plugin SDK, a production show editor and scheduler, a general scene graph, sub-device concurrency, arbitrary blending, process splitting and a new storage system out of P0. Revisit those when a specific user experience requires them. The [current package boundaries](ARCHITECTURE.md#component-boundaries) already give independent places to innovate.
