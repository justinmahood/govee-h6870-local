# Wavefront documentation

The engine owns the lights. The Web UI, Home Assistant and external senders can all share it. For a direct script that controls the same strand, stop the engine first.

## Get started

| I want to… | Start here |
| --- | --- |
| See the effects before connecting lights | [Try a virtual tree](../README.md#run-standalone) |
| Install on Home Assistant OS | [Install the engine and integration](HOME_ASSISTANT.md#install-the-engine) · [App options and ports](../addon_h6870_engine/DOCS.md) |
| Run on a computer or alongside Home Assistant Container | [Standalone server](STANDALONE.md) |
| Add Philips Hue color bulbs and strips | [Pair a Hue Bridge and select lights](HUE.md) |
| Control one light from a script | [Engine HTTP API](API.md#try-the-api-without-hardware) or [direct CLI tools](../apps/cli/README.md) |
| Upgrade, back up, export or restore the inventory | [Inventory recovery](INVENTORY.md) |
| Diagnose a missing strand or a command that didn't stick | [Troubleshooting](TROUBLESHOOTING.md) |

## Use the lights

- [Connect an H6870 and run your first effect](USER_GUIDE.md#connect-an-h6870)
- [Build and share a Designer preset](PRESETS.md#try-a-starter-template)
- [Combine strands](USER_GUIDE.md#combine-strands) and [scan the layout](USER_GUIDE.md#map-a-tree)
- [Choose a live input](USER_GUIDE.md#choose-a-live-input), [pair Music Assistant](../addon_h6870_engine/DOCS.md#sendspin) or [send pixels from xLights](USER_GUIDE.md#connect-an-external-sender)
- [Use Home Assistant actions](HOME_ASSISTANT.md#actions) and [Talking Tree](HOME_ASSISTANT.md#talking-tree)

## Build on the project

| Guide | What's inside |
| --- | --- |
| [Product and architecture roadmap](ROADMAP.md) | See what works today, what comes next and how to verify each milestone. |
| [Python API](PYTHON.md) | Embed the engine, send audio or pixels, build a mapper and subscribe to changes. |
| [REST and WebSockets](API.md) | Register devices, create displays, send commands and interpret responses. |
| [Architecture](ARCHITECTURE.md) | Choose packages, implement a driver, understand frame timing and command recovery. |
| [Spatial lighting roadmap](SPATIAL.md) | Follow the steps from editable output positions to effects across a room. |
| [Preset format](PRESETS.md#preset-schema) | Layer generators, blending, modulation and preview messages. |
| [H6870 protocol](PROTOCOL.md) | LAN packets, physical LED mapping, onboard scene formats and BLE. |
| [Contributing](../CONTRIBUTING.md) | Set up the workspace, test installations and check streaming performance. |

[Project home](../README.md) · [Open issues](https://github.com/justinmahood/wavefront/issues)
