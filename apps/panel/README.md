# Wavefront Next for Home Assistant

This local app serves the [parallel UI](../../docs/UI_MIGRATION.md) through Home Assistant ingress. It connects to an existing Wavefront server at `http://homeassistant:8099` on the same host. It has no light drivers, saved inventory, host port or Home Assistant API token. The existing engine owns all output and state.

## Install beside an existing engine

1. Check that the existing engine serves the current display, Space, playback and WebSocket APIs on port 8099 from the app network. Only Home Assistant Supervisor at `172.30.32.2` may open the panel.
2. Run the checks below from the repository root. Choose a fresh staging directory outside the checkout.

```bash
python -m pytest -q tests/test_panel.py tests/test_server_ui.py
node --test tests/test_*.js
stage="$(mktemp -d)"
bash apps/panel/stage.sh "$stage"
```

3. Copy the contents of that directory to a new `wavefront_next` folder under Home Assistant's local apps. The template becomes the app manifest only during staging. Refresh the app store, install **Wavefront Next** and start it. Enable **Show in sidebar**.
4. Look for the startup check in the app log. It reads the engine inventory and the first WebSocket snapshot without sending lighting commands. If the engine starts later, the browser reconnects automatically.
5. Open **Wavefront Next** in the sidebar. Verify the selected name, status and saved map. To check without writing to hardware, open Library and edit a private copy. Return to Control without choosing **Use on**.

The panel forwards the engine API and the three WebSocket routes. It does not forward browser cookies or Home Assistant credentials to the engine. Control, calibration, input configuration and Designer live output can affect real hardware. For camera access, use a secure Home Assistant connection and allow camera permission.

## Updates and rollback

Bump the version in `config.yaml.in`, stage a fresh copy and update only the local panel through the app store. Keep the previous bundle for rollback. Stopping the panel disconnects its browser sessions, including active Designer or mapping connections. The original Wavefront app, its launch route and its stored data remain available. Saved looks are local to each browser and installation path. Designer presets and layouts come from the existing engine.
