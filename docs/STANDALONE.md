# Run the standalone server

[Documentation](README.md) / Standalone server

The server includes the engine, Web UI, H6870 and virtual drivers, and network bridges. It runs without Home Assistant. To use individual Hue lights or an existing Entertainment area, follow the [Hue Bridge guide](HUE.md). For Python embedding without a server, use the [headless engine](PYTHON.md).

## Install from a checkout

If you already have a checkout, run `git remote set-url origin https://github.com/justinmahood/wavefront.git` inside it. Keep your current directory, Python environment and engine data. The Python package and commands still use their original names.

Use Python 3.11 or newer. Choose **Python 3.12+** if you plan to use Music Assistant. In a new terminal, clone the repository once.

```bash
git clone https://github.com/justinmahood/wavefront.git
cd wavefront
```

On macOS or Linux, create and activate a virtual environment.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install ".[server]"
```

On Windows, use PowerShell.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install ".[server]"
```

The commands below use the activated environment. These instructions match the code in this checkout. If you are previewing a pull request, install from its branch before using new configuration options. If you installed from the [README](../README.md#run-standalone), you already have the server.

## Try a virtual tree

Clear any `H6870_IP` and `GOVEE_H6870_IP` environment variables first. Save the following as `demo.json` in a working directory and use an empty `demo-state` folder. The server creates the folder if needed. A dedicated directory keeps this demo separate from saved physical devices.

```json
{
  "api_host": "127.0.0.1",
  "data_dir": "./demo-state",
  "builtin_drivers": ["virtual"],
  "auto_discover": false,
  "sendspin_enabled": false,
  "wled_enabled": false,
  "ddp_port": 0,
  "artnet_port": 0,
  "devices": [
    {"driver": "virtual", "device_id": "desk", "name": "Desk", "pixel_count": 37}
  ]
}
```

```bash
govee-h6870-server --config demo.json
```

Open [the Web UI](http://127.0.0.1:8099). You should see **Desk** in **Control**. Turn the light on, choose **Effects** and **Wave**, then press **Play on lights**. Open **Setup → Advanced** to view the 37-pixel preview strip and advanced controls (the **Scenes** tab stays hidden because virtual strands have no onboard scenes).

Open [the device inventory](http://127.0.0.1:8099/api/devices) in a browser or try the [API walkthrough](API.md#try-the-api-without-hardware) in a second terminal. Use **Ctrl+C** in the server terminal before starting another instance.

## Connect a physical strand

Enable **LAN Control** in Govee Home. Start with external inputs disabled. Replace the example address with the strand's IP. Omit `--ip 192.168.1.50` to rely on startup discovery, or add `--no-discover` to use only saved and configured devices.

```bash
govee-h6870-server --host 127.0.0.1 --data-dir ./lights-state --ip 192.168.1.50 --no-sendspin --no-wled --ddp-port 0 --artnet-port 0
```

Open [the Web UI](http://127.0.0.1:8099) and [test a color and a scene](USER_GUIDE.md#connect-an-h6870). The engine uses the directory you choose for its inventory and presets. Keep using that directory on subsequent launches.

## Connect from another host

`127.0.0.1` limits HTTP access to the server computer. For a phone or Home Assistant on another host, replace it with the **server computer's LAN address**, for example `--host 192.168.1.20`. Open `http://192.168.1.20:8099` from the client. The strand's IP belongs in `--ip`.

The server and Virtual WLED endpoints accept commands without a login. Keep them on a trusted network. The HTTP bind address does not restrict the separate UDP listeners. For phone camera access, use an HTTPS origin such as Home Assistant Ingress on an HTTPS installation.

## Enable only the inputs you use

Start with the flags above. Stop the server, adjust the flags, then start it again. These examples use the default ports.

| Input | Change | Check |
| --- | --- | --- |
| DDP | Replace `--ddp-port 0` with `--ddp-port 4048`. | Send RGB to UDP 4048 on the engine host. |
| Art-Net | Replace `--artnet-port 0` with `--artnet-port 6454`. | Send ArtDMX to UDP 6454 on the engine host. |
| Virtual WLED | Replace `--no-wled` with `--wled-port 0`. | Open `/json/info` on the engine port. This also enables mDNS and AudioSync by default. |
| Music Assistant | Install `python -m pip install ".[server,sendspin]"` from the checkout. Replace `--no-sendspin` with `--sendspin-url ws://192.168.1.30:8927/sendspin`, using the Music Assistant host. | [Pair the visualizer](../addon_h6870_engine/DOCS.md#sendspin) and group it with a speaker. |

For Virtual WLED, `--wled-port 0` shares the API port. Use `--no-wled-mdns` to disable advertisement and `--wled-audiosync-port 0` to disable AudioSync. See [input priority and pixel order](USER_GUIDE.md#choose-a-live-input).

## Configuration and upgrades

- Run `govee-h6870-server --help` for all flags. Both `python -m govee_h6870.server` and the older `python -m govee_h6870.engine.server` launch the same server.
- Settings apply in increasing priority from defaults through JSON, environment variables and command-line arguments. `--config` selects a JSON file. The server otherwise checks `H6870_OPTIONS_FILE` or `/data/options.json`. Relative paths resolve from the working directory.
- `H6870_IP`, `GOVEE_H6870_IP` and repeated `--ip` flags add device addresses. Remove any such environment variables before a virtual-only demo. `--no-discover` still loads saved devices. Use [built-in driver selection](ARCHITECTURE.md#select-built-in-drivers) to restrict the available drivers.
- Before upgrading, stop the engine and back up its [data directory](ARCHITECTURE.md#runtime-and-storage). It contains maps, settings and private pairing information. Keep the same directory when moving the server. For older WLED pairings, [save the current identity](ARCHITECTURE.md#virtual-wled) first.

[Using the Web UI](USER_GUIDE.md) · [Troubleshooting](TROUBLESHOOTING.md)
