# Wavefront documentation

Wavefront lets you combine lights from different hardware platforms into virtual displays and arrange them in 3D spaces. [See how Wavefront works](../README.md#how-wavefront-works), [mix a Govee strand with Hue lamps](USER_GUIDE.md#combine-govee-and-hue) or [try a virtual display](STANDALONE.md#try-a-virtual-tree) without hardware.

## Get started

| Where you're starting | What to do |
| --- | --- |
| Home Assistant OS | [Install the Wavefront app](HOME_ASSISTANT.md#install-the-engine), review [app options and ports](../addon_wavefront/DOCS.md) and [add the integration](HOME_ASSISTANT.md#install-the-integration) for automations. |
| A computer or Home Assistant Container | [Install the standalone server](STANDALONE.md) and choose [who can reach it](STANDALONE.md#connect-from-another-host). |
| An existing installation | [Back up or restore the inventory](INVENTORY.md). Check [Home Assistant upgrade notes](HOME_ASSISTANT.md#upgrading-an-existing-installation), [standalone backups](STANDALONE.md#configuration-and-upgrades) or [migration from a Hue area](HUE.md#upgrading-from-an-area). |
| The Web UI is open | Add a [Govee H6870](USER_GUIDE.md#connect-an-h6870), [Philips Hue lights](HUE.md) (experimental) or a [virtual device](USER_GUIDE.md#add-a-virtual-tree). |

## Use the lights

| Task | Guide |
| --- | --- |
| Change color or play an animation | [Control a display](USER_GUIDE.md#control-a-display) · [Onboard scenes and streams](USER_GUIDE.md#try-a-scene-and-a-stream) · [Stop a session](USER_GUIDE.md#play-on-lights) |
| Play one effect across different brands | [Build a virtual display or a shared space](USER_GUIDE.md#combine-govee-and-hue) · [How the engine routes each pixel](SPATIAL.md#how-layouts-survive-changes) |
| Wrap two strands around one tree | [Combine strands](USER_GUIDE.md#combine-strands) → [Scan the tree](MAPPING.md#map-a-tree) → [Check the results](MAPPING.md#read-the-scan-results) |
| Run a wave from the tree to a lamp | [Try two virtual displays](USER_GUIDE.md#try-it-on-the-virtual-tree) · [Arrange a space](USER_GUIDE.md#arrange-a-space) · [Measure distances with your phone](MAPPING.md#scan-displays-together) |
| Save or share an effect | [Save a look in this browser](USER_GUIDE.md#save-a-look) · [Build a layered preset on the engine](PRESETS.md#try-a-starter-template) |
| Sync with music or speech | [Pair a Music Assistant destination](USER_GUIDE.md#sync-a-display-or-space-to-music) · [Choose an input](USER_GUIDE.md#choose-a-live-input) · [Talking Tree](HOME_ASSISTANT.md#talking-tree) |
| Connect xLights, LedFx or WLED | [Export a map](MAPPING.md#export-or-reset-a-map) · [Set ports and pixel order](USER_GUIDE.md#connect-an-external-sender) |
| Automate Home Assistant | [Check available entities](HOME_ASSISTANT.md#entities) · [Use actions and YAML examples](HOME_ASSISTANT.md#actions) |

**Something isn't working?** Start with [troubleshooting](TROUBLESHOOTING.md) for [missing lights](TROUBLESHOOTING.md#a-strand-is-missing-or-unavailable), [preview-only selections](TROUBLESHOOTING.md#the-preview-works-but-the-lights-do-not-change) or [music that stopped after a restart](TROUBLESHOOTING.md#music-or-speech-is-silent).

## Build on the project

Start with [Extend Wavefront](EXTENDING.md) to try a custom driver and two spatial effects without hardware.

| Goal | Start here |
| --- | --- |
| Control a running server | [REST walkthrough](API.md#try-the-api-without-hardware) · [Target IDs and revisions](API.md#choose-a-target) · [WebSocket events](API.md#websocket-events) |
| Change playback or ownership | [Current architecture](ARCHITECTURE.md#control-during-playback) · [Guarded commands](API.md#guarding-edits-and-stop) · [Take control](API.md#reclaim-an-external-destination) · [Regression tests and installation results](CONTROL_OWNERSHIP_PLAN.md#m4-implementation-checkpoint) |
| Run the engine inside Python | [Virtual engine](PYTHON.md#run-a-virtual-engine) · [Display playback](PYTHON.md#play-one-display) · [Audio](PYTHON.md#supply-live-audio) · [RGB frames](PYTHON.md#supply-rgb-frames) |
| Add an input or extend playback | [Integration points](EXTENDING.md#choose-an-integration-point) · [Register audio](PYTHON.md#register-an-audio-input) · [Controller and effect model](ARCHITECTURE_RECOMMENDATION.md#the-product-model) |
| Add a hardware driver | [Write and register a driver](EXTENDING.md#add-a-driver) · [Give the lights positions](EXTENDING.md#give-the-lights-positions) · [Serve it in the Web UI](../apps/server/README.md#register-a-custom-driver) |
| Write an effect in Python | [2D diagonal sweep](EXTENDING.md#2d-diagonal-sweep) · [3D spherical ripple](EXTENDING.md#3d-spherical-ripple) · [Add it to the picker](EXTENDING.md#add-an-effect-to-the-picker) |
| Work directly with hardware | [Checkout CLI tools](../apps/cli/README.md) · [H6870 protocol](PROTOCOL.md) · [Hue client](../packages/hue-control/README.md). Stop other controllers for the same lights first. |
| Understand the implementation | [Architecture and packages](ARCHITECTURE.md) · [Spatial coordinates and playback](SPATIAL.md) · [Preset schema](PRESETS.md#preset-schema) |
| Contribute | [Roadmap](ROADMAP.md) · [Development and release checks](../CONTRIBUTING.md) · [Replay a scan](../CONTRIBUTING.md#replay-a-live-scan) |

[Project home](../README.md) · [Open issues](https://github.com/justinmahood/wavefront/issues)
