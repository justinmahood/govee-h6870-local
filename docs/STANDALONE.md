# Run the standalone server

[Documentation](README.md) / Standalone server

The server runs the engine, Web UI and network inputs in one process. Start here for a computer, a dedicated host or a server alongside Home Assistant Container. For Home Assistant OS, you can [install the app](HOME_ASSISTANT.md#install-the-engine) instead.

[Install](#install-from-a-checkout) · [Try a virtual tree](#try-a-virtual-tree) · [Connect an H6870](#connect-a-physical-strand) · [Pair Hue](HUE.md) · [Enable inputs](#enable-only-the-inputs-you-use) · [Upgrade](#configuration-and-upgrades)

## Install from a checkout

Use Git and Python 3.11 or newer. **Music Assistant requires Python 3.12+** for the Sendspin dependency. Run the server with `wavefront-server`.

Clone once. If you already have the repository, open its root directory and use your existing checkout.

```bash
git clone https://github.com/justinmahood/wavefront.git
cd wavefront
```

On **macOS or Linux**, create an environment and install the server.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install ".[server]"
```

On **Windows**, use PowerShell.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install ".[server]"
```

Run the remaining commands from the checkout with that environment active. In a new terminal, repeat just the activation line. The server prints its listening address and data directory at startup. Use **Ctrl+C** before changing configurations.

## Try a virtual tree

![Wavefront previewing a wave across a single 500-pixel virtual tree](images/wavefront.png)

[`examples/virtual-tree.json`](../examples/virtual-tree.json) creates a 500-pixel tree and keeps its state in `./demo-state`. It binds HTTP to this computer and disables discovery, Sendspin, WLED, DDP and Art-Net. Use a clean shell if you already have `WAVEFRONT_*`, `H6870_*` or `GOVEE_H6870_IP` variables set. They can override the demo settings or load physical devices.

```bash
wavefront-server --config examples/virtual-tree.json
```

1. Open [Wavefront](http://127.0.0.1:8099). **Living room tree** should appear in **Control**. Select **Effects → Wave**. Drag to rotate the preview.
2. Turn on the tree and press **Play on lights**. Open [Advanced controls](http://127.0.0.1:8099/advanced#control) in another tab to see the colors reaching the virtual strand. The strip shows the engine's output even when you pause the 3D preview.
3. In the original tab, choose **Stop**. Leave the server running for the [API walkthrough](API.md#try-the-api-without-hardware), or stop it with **Ctrl+C** before connecting hardware.

Next, [add a virtual lamp and send a wave from the tree to the lamp](USER_GUIDE.md#try-it-on-the-virtual-tree). To start with a clean inventory, append `--data-dir ./another-demo` with a new directory name.

## Connect a physical strand

Enable **LAN Control** in Govee Home. Stop any other engine driving this strand. Use a separate data directory for your real lights. The command below connects to one H6870 by IP with external inputs and discovery disabled. Replace `192.168.1.50` with the strand address.

```bash
wavefront-server --host 127.0.0.1 --data-dir ./lights-state --ip 192.168.1.50 --no-discover --no-sendspin --no-wled --ddp-port 0 --artnet-port 0
```

Open [the Web UI](http://127.0.0.1:8099) and [test a solid color](USER_GUIDE.md#connect-an-h6870). For startup discovery, omit both `--ip 192.168.1.50` and `--no-discover`. You can also repeat `--ip` for additional strands or register devices in **Setup → Add lights**.

Keep using the same `--data-dir` on subsequent launches. For a service, use an absolute path on persistent storage. By default the engine uses `/data` if it exists and otherwise `/tmp/wavefront_data` for new installations. The operating system can clear temporary files.

## Connect from another host

Each address belongs to a different part of the setup. For example, suppose the engine runs on a computer at `192.168.1.20`.

| Setting | Example | Which address to use |
| --- | --- | --- |
| `--host` | `192.168.1.20` | LAN address of the computer running Wavefront. Use `127.0.0.1` for local access only. |
| Browser or [Home Assistant integration](HOME_ASSISTANT.md#choose-the-engine-url) | `http://192.168.1.20:8099` | Engine host and API port |
| `--ip` | `192.168.1.50` | Govee strand |
| `--sendspin-url` | `ws://192.168.1.30:8927/sendspin` | Music Assistant server |

The direct HTTP, WebSocket and Virtual WLED interfaces accept commands without a login. Keep them on a trusted network. The HTTP bind address leaves separate UDP listeners unaffected. For [phone mapping](MAPPING.md), open the UI over HTTPS, for example through an HTTPS reverse proxy that forwards WebSocket upgrades.

## Enable only the inputs you use

Start with the [physical strand command](#connect-a-physical-strand). Stop the server, make the changes below and restart. These examples assume the default ports. For the virtual demo, change the corresponding JSON values in a copy of the file. Removing a disabling flag only works if the underlying configuration enables that input.

| Input | Server changes | In Wavefront |
| --- | --- | --- |
| Music Assistant | Install `python -m pip install ".[server,sendspin]"`. Replace `--no-sendspin` with `--sendspin-url ws://192.168.1.30:8927/sendspin` using your Music Assistant host. | [Pair a display or space](USER_GUIDE.md#sync-a-display-or-space-to-music) under **Setup → Music Assistant**. |
| DDP | Replace `--ddp-port 0` with `--ddp-port 4048`. | Select **WLED Sync / DDP** and check [pixel order](USER_GUIDE.md#connect-an-external-sender). |
| Art-Net | Replace `--artnet-port 0` with `--artnet-port 6454`. | Select **WLED Sync / DDP** and start at universe 0. |
| Virtual WLED and AudioSync | Replace `--no-wled` with `--wled-port 0` to share the API port. This also enables mDNS and UDP AudioSync by default. | Check `/json/info` on the engine port. Select **WLED Sync / DDP** for AudioSync. |

Use `--no-wled-mdns` to disable advertisement and `--wled-audiosync-port 0` to disable AudioSync. To stream **to Hue lights**, install the [Hue extra and pair the Bridge](HUE.md#pair-once).

## Configuration and upgrades

- **Inspect settings.** Run `wavefront-server --help`. Both `python -m wavefront.server` and `python -m wavefront.engine.server` launch the same server.
- **Choose a configuration.** Command-line flags override environment variables, which override JSON and then defaults. `--config` selects a file. Otherwise the server checks `WAVEFRONT_OPTIONS_FILE` or `/data/options.json`. Relative paths resolve from the working directory. Check the startup logs if the file is missing or unreadable.
- **Environment variables.** Use `WAVEFRONT_*` for server options such as `WAVEFRONT_DATA_DIR`, `WAVEFRONT_API_PORT` and `WAVEFRONT_BUILTIN_DRIVERS`. Each setting falls back to the corresponding `H6870_*` variable when the new name is absent. An explicitly empty new variable suppresses its legacy value.
- **Check device sources.** `WAVEFRONT_IP` and repeated `--ip` flags add addresses. Without `WAVEFRONT_IP`, the server still reads both `H6870_IP` and `GOVEE_H6870_IP`. `--no-discover` still loads saved and configured devices. [Driver selection](ARCHITECTURE.md#select-built-in-drivers) limits which types can open.
- **Upgrade.** Stop the engine and [back up the entire data directory](INVENTORY.md), your configuration and any separate [Hue pairing file](HUE.md#pair-once). Keep these private. For older WLED pairings, [save the existing identity](ARCHITECTURE.md#virtual-wled) first. Update the checkout, repeat the install command with your chosen extras and restart with the same data directory. Verify the inventory before resuming playback.

### Upgrading to the Wavefront names

Stop the old server and back up the entire data directory before switching. Use the [Home Assistant migration](HOME_ASSISTANT.md#upgrading-an-existing-installation) for an app or integration install.

1. [Install from the updated checkout](#install-from-a-checkout) in a fresh virtual environment with the same extras. Update service files and scripts from `govee-h6870-server` to `wavefront-server`. Change any Python dependencies and imports together using the table below. The old command and package paths have been removed.
2. Keep any explicit data directory. If you used `/tmp/h6870_data`, copy the **entire** directory to a new private location on persistent storage and set `WAVEFRONT_DATA_DIR` to that path. When neither `/data` nor `/tmp/wavefront_data` exists, the default still recognizes an old inventory, WLED MAC or Sendspin identity in place. Wavefront never merges directories.
3. If you used the old Hue CLI default, copy `~/.config/govee-h6870/hue-pairing.json` to `~/.config/wavefront/hue-pairing.json` with owner-only permissions. Keep any existing destination file intact. You can also keep the original file and select it with `--file` before the Hue subcommand. Set `WAVEFRONT_HUE_PAIRING_FILE` to the chosen path for the server. No new pairing is needed.
4. Start one server and check your devices and maps. Update saved WLED hostnames from `govee-h6870-<suffix>.local` to `wavefront-<suffix>.local` or rediscover the controller. Keeping `wled_identity.json` preserves the MAC and suffix. Custom hostname prefixes stay unchanged.

| Previous distribution | New distribution | Import change |
| --- | --- | --- |
| `govee-h6870` | `wavefront` | `govee_h6870` → `wavefront` |
| `govee-h6870-engine` | `wavefront-engine` | `govee_h6870_engine` → `wavefront_engine` |
| `govee-h6870-rendering` | `wavefront-rendering` | `govee_h6870_rendering` → `wavefront_rendering` |
| `govee-h6870-bridges` | `wavefront-bridges` | `govee_h6870_bridges` → `wavefront_bridges` |

Use `ManagedDevice` in place of the old `H6870Device` alias. The hardware packages `govee-h6870-control` and `hue-area-control` keep their names and imports.

[Use the Web UI](USER_GUIDE.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Embed the engine in Python](PYTHON.md)
