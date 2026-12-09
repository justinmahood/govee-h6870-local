# Contributing to govee-h6870-local

Contributions, bug reports, protocol findings, and custom visualizer templates are welcome.

---

## Repository Layout

```text
govee-h6870-local/
├── govee_h6870/                    # Standalone Python package (PEP 561 typed)
│   ├── protocol/                   # lan.py (stdlib), ble.py (optional [ble])
│   ├── scenes/                     # catalog.py + scenes_h6870_raw.json (161 scenes)
│   ├── effects/                    # spatial.py, audio.py, composer.py (all stdlib)
│   ├── bridges/                    # ddp.py, wled.py ([server]), sendspin.py ([sendspin])
│   └── engine/                     # config.py, arbiter.py, presets.py, device_manager.py,
│                                   # server.py, static/{index.html,styles.css,app.js}
├── addon_h6870_engine/             # HA Supervisor Add-on wrapper (Dockerfile, config.yaml, build.yaml, DOCS.md)
├── custom_components/govee_h6870/  # Thin HACS integration (light, select, number, sensor, button)
├── cli/                            # Standalone CLI scripts importing govee_h6870
├── docs/                           # ARCHITECTURE.md, PRESETS.md, PROTOCOL.md
└── tests/                          # unittest suite (test_architecture.py, test_addon.py, test_composer.py)
```

---

## Architectural Rules

Keep these boundaries intact when making changes:

1. **Zero external dependencies in the core library.**
   `govee_h6870/protocol/lan.py`, `govee_h6870/scenes/`, `govee_h6870/effects/`, and the non-HTTP engine modules (`config.py`, `arbiter.py`, `presets.py`, `device_manager.py`) must use only the Python 3.11+ standard library.
2. **No `homeassistant` imports inside `govee_h6870/`.**
   The Python library and standalone server must work without Home Assistant installed. All Home Assistant code lives under `custom_components/govee_h6870/`.
3. **No cross-bridge coupling.**
   `bridges/sendspin.py`, `bridges/wled.py`, and `bridges/ddp.py` must not import or read each other's state. Arbitrate hardware access through `FrameArbiter` and publish state changes via `DeviceManager.broadcast()`.
4. **Atomic persistence.**
   Write all files under `<data_dir>` using `atomic_write_json()` or `atomic_write_text()` from `govee_h6870/engine/config.py`.
5. **No frontend build pipeline.**
   The Web UI in `govee_h6870/engine/static/{index.html,styles.css,app.js}` is vanilla HTML/CSS/JS served directly by `server.py` with no bundler or npm build step.

---

## Local Development Setup

Requires Python 3.11+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[server,sendspin]"
# Or include BLE dependencies:
# pip install -e ".[all]"
```

Run the standalone engine locally against a temporary state directory:

```bash
govee-h6870-server --port 8099 --data-dir ./state --no-sendspin
```

---

## Testing & Verification

Run the full `unittest` suite (requires `[server]` extras for HTTP/WebSocket tests):

```bash
python3 -m unittest discover -s tests -v
```

To verify stdlib-only core tests without optional extras installed:

```bash
python3 -m unittest tests/test_architecture.py -v
```

If you modify the Web UI JavaScript, check syntax with Node.js:

```bash
node --check govee_h6870/engine/static/app.js
```

If you modify Home Assistant integration translation strings, keep `custom_components/govee_h6870/strings.json` and `custom_components/govee_h6870/translations/en.json` identical and valid JSON.

---

## Opening a Pull Request

- Keep PRs focused on a single concern (e.g., protocol fix, UI update, HA entity change, or docs).
- Add or update unit tests in `tests/` when changing engine, composer, arbiter, or API behavior.
- Update relevant documentation (`README.md`, `docs/*.md`, `addon_h6870_engine/DOCS.md`) when adding options, routes, generators, or HA entities.
- Never commit personal LAN IPs, real MAC addresses, BLE device UUIDs, `.env` files, or Sendspin pairing tokens. Use safe placeholders such as `192.168.1.50`.
