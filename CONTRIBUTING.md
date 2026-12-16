# Contributing

Develop each feature on a branch and merge it into `main` through a pull request.

Start with the [architecture overview](docs/ARCHITECTURE.md) for package boundaries or the [documentation index](docs/README.md) for user guides.

To [add a driver](docs/EXTENDING.md#add-a-driver) or [write a 2D or 3D effect](docs/EXTENDING.md#write-a-2d-or-3d-effect), start with the [hardware-free examples](docs/EXTENDING.md#try-the-python-examples). The guide covers output mapping, registration and previewing a new effect in Control.

## Working on playback

Read the [current playback architecture](docs/ARCHITECTURE.md#control-during-playback), the [client contract](docs/API.md#guarding-edits-and-stop) and the [extension guide](docs/EXTENDING.md#choose-an-integration-point). The [decision record](docs/ARCHITECTURE_RECOMMENDATION.md) explains the model. The [milestone record](docs/CONTROL_OWNERSHIP_PLAN.md) preserves failure cases and installation measurements.

For ownership changes, test the same effect started directly and through a named destination. Check the actions offered to the exact owner, a member and an alias. Exercise late packets, stale guards, interruption and release with a second display running. Assert playback IDs, driver writes and restoration as well as API responses. Start with [control](tests/test_control_contract.py), [music](tests/test_music_targets.py) and [show interruption](tests/test_program_playback.py). Keep live checks separate from deterministic tests. Record the tested revision, original configuration and restored state.

## Check a documentation change

Use the [standalone demo](docs/STANDALONE.md#try-a-virtual-tree) to follow a guide without hardware. The [API walkthrough](docs/API.md#try-the-api-without-hardware) checks the RGB values the engine sends to that same tree. For a change to playback across displays, [add a virtual lamp](docs/USER_GUIDE.md#try-it-on-the-virtual-tree) and check the time it takes the wave to reach it.

## Release checks

Push one unused version tag on a reviewed, tested commit from `main`. Check existing tags and choose the next beta number for the target version. The following example prompts for the full tag and refuses to replace an existing local tag.

```bash
git fetch origin main --tags
git tag --list 'v*' --sort=-version:refname | head
git log -1 --oneline origin/main
read -r -p 'Beta tag (vX.Y.ZbN) ' beta
if [[ $beta =~ ^v[0-9]+[.][0-9]+[.][0-9]+b[1-9][0-9]*$ ]]; then
  git tag "$beta" origin/main && git push origin "refs/tags/$beta"
fi
```

For a later stable promotion, tag the exact tested beta commit with the corresponding `vX.Y.Z` after validating that beta. Push only the stable tag in that separate release.

Lightweight and annotated tags both work. Push the tag itself and let [Release checks](.github/workflows/release-checks.yml) create the GitHub release. A branch push, an edited tag or a deleted tag cannot publish a release.

| Tag | GitHub | Home Assistant |
| --- | --- | --- |
| `vX.Y.ZbN` with N starting at 1 | Prerelease | Advances `beta` |
| `vX.Y.Z` | Stable release | Advances `stable` and also `beta` unless a newer beta is already available |

The workflow applies the version in a temporary checkout. The five libraries in `packages/` have independent versions. The source tag and `main` stay unchanged. Tests cover the server, browser, all six distributions, the integration on Home Assistant Core, the staged app and the source archive Supervisor will install. The Core job fails if the suite is empty or skips tests.

Only the final job can write to the repository. It verifies the remote tag still points at the tested commit on `main`, creates generated release notes, attaches the versioned HACS ZIP and updates the [app channels](docs/HOME_ASSISTANT.md#beta-releases-and-changing-channels) together. Keep these branches managed by Actions. The built-in token needs `contents: write` for this job. No personal token or PR permissions are needed.

If a job fails, inspect its logs and rerun the failed jobs for the same tag. If the code needs a fix, merge the fix and use a new version. Never move a published tag. A retry can finish publishing an existing release without duplicating the update.

Supervisor builds from the exact commit pinned in `WAVEFRONT_REF` and applies the same tag during installation. Verify `version` and `source_revision` in `/api/info`. The staged development build uses the local checkout and reports a null revision.

## Development workspace

From a checkout with uv, Python 3.12 or newer and Node.js, run the application checks below. The [workflow](.github/workflows/release-checks.yml) uses Python 3.14 and Node.js 22 and runs the Home Assistant Core tests in a separate job.

```bash
uv sync --locked --all-packages --extra hue
.venv/bin/python -m pytest -q --ignore=tests/test_ha_health.py
node --test tests/test_*.js
uv run --no-sync ./scripts/check_packages.sh
```

If your default interpreter is Python 3.11, select a newer one with
`uv sync --locked --all-packages --extra hue --python 3.12`.

The workspace installs all six distributions in editable mode.
The development group includes the server extra and test and build tools. The lock covers
all extras, including Sendspin, which requires Python 3.12 or newer. Run `uv lock` after
changing dependencies or workspace members and commit `uv.lock` alongside the change.
The package checks also build and test all six wheels in isolated environments. Home Assistant Core tests run when Core is installed.

For a pip-only installation, the application and libraries still support Python 3.11+
without Sendspin. Install the server extras to run the tests with unittest.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[server]"
python -m unittest discover -s tests -v
```

The HTTP and WebSocket tests open local sockets and mock the physical lights. To run only the standard-library tests, use `python -m unittest discover -s tests -p 'test_architecture.py' -v`. Install `.[server,sendspin]` for work on the Music Assistant bridge, or `.[all]` to include BLE support.

Run `node --check apps/server/src/server/static/app.js` after editing the browser code. Run `node --test tests/test_*.js` for the client tests. The registration and preview test uses an isolated headless Chrome profile with simulated HTTP and WebSocket messages. Set `CHROME_BIN` to the browser executable if Chrome or Chromium is outside the default paths. The browser test skips when no executable is found.

For live mapping changes, run `PYTHONPATH=. python scripts/benchmark_mapper.py`. The benchmark uses the same synthetic 13-view walk for both decoding policies. It assumes clear colors and models a continuing track with consecutive decodes. Use `--seed`, `--loss` and `--flip` to vary observations, missing slots and color misreads. Check decoded counts and wrong IDs alongside median, p95 and the number of placement errors over 0.10 canonical units. The reference cone has unit height and unit base radius. The score aligns yaw using multi-view points and counts each of the 486 raw addresses once. For image detection, tracking and resolution fallback, run `node --test tests/test_mapper_live.js`.

For a separate stress test, run `PYTHONPATH=. python scripts/benchmark_mapper.py --seed 21 --loss 0 --false-corrections 50`. This injects up to 50 incorrect one-bit corrections per view at random image positions using addresses missing from that view. Both policies get the same additions. The decoded totals and wrong ID counts are measured before injection. The skipped corrections and 3D placement errors include the injected readings. With zero loss and no misreads both policies produce the same solver input.

If you change English entity or config-flow strings, update both `custom_components/wavefront/strings.json` and `custom_components/wavefront/translations/en.json`.

For WLED performance changes, run `PYTHONPATH=. python scripts/benchmark_wled.py` with the server extras installed. It sends DDP to a 250-pixel virtual driver over loopback for five seconds at 40 FPS, then repeats with 100 state reads and 10 brightness writes per second. Compare delivered frames and the 95th percentile absolute deviation from the target frame interval on the same host. Use `--fps` and `--seconds` to vary the load. The 50 FPS engine limit can discard early frames when the sender runs near that limit.

### Replay a live scan

In **3D Map & Setup**, select **Download last scan** after finishing a scan. Run the production solver from the repository root. The output path must be new. This runs offline and leaves the active map and lights alone.

```sh
PYTHONPATH=. python scripts/replay_mapper.py live-scan.json --output solved.json
PYTHONPATH=. python scripts/replay_mapper.py solved.json --reference positions.json
```

Use **Download scan** in Home to replay an area or space scan with the same `--output` command. Area results contain measured and unresolved channels. Space scans use anonymous display numbers in membership order and return placements and per-display fit errors. The independent pixel check below needs a wired tree map.

For an independent check, measure lights from a fixed camera. Use one pixel location per zero-based raw controller address in original scan order across all strands. For example, the entry for address zero looks like `{"positions":{"0":{"x":140,"y":210}}}`. Include at least five addresses spread across the display, with enough depth variation to fit a camera after excluding any one address. Record a paired light once. The script averages the corresponding 3D coordinates.

For each address the script fits an affine projection on the other addresses and measures the held-out distance in pixels. Compare the median and p95 using the same reference lights, camera and resolution. Perspective and measurement errors also affect this score. You can pass `--reference` directly on a replay or on a saved coordinate map. Add `--h6870` only for all-H6870 maps that lack wiring data. Coordinates alone cannot recover the original keyframes. For older camera trails, the tool assumes adjacent view numbers were consecutive bursts. Treat jump warnings on these exports as estimates. Keep personal captures and reference files out of commits.

## Control, rendering and headless engine checks

Run `python -m unittest discover -s tests -p 'test_control.py' -v` for offline packet and catalog tests. Use `-p 'test_rendering.py'` for portable effects and layouts, or `-p 'test_outputs.py'` for bundled device capabilities and hardware mapping. Run `python -B -S -m unittest discover -s tests -p 'test_headless.py'` to exercise the embedded engine without site packages. Use `-p 'test_events.py'` for subscription delivery, slow readers and shutdown.

For packaging changes, build all six wheels from their source distributions and test them in fresh environments.

```bash
python -m pip install build "setuptools>=77" wheel
./scripts/check_packages.sh
```

The script uses the same [application staging script](scripts/stage_bundle.sh) as local Home Assistant deployment. It builds with the current Python tools and resolves dependencies from local wheels. It tests both control packages and rendering separately and runs `test_engine_consumer.py` and the external RGB driver example against the standalone engine before and after installing its `h6870` extra, and against the application bundle. It checks for file collisions when all six distributions are installed together and runs the [standalone streaming example](examples/standalone_engine.py) in that environment too.

To inspect the Python build context, run `./scripts/stage_bundle.sh DEST`
with a new or empty destination directory outside the source trees. Add
`--addon` to include the same Dockerfile and manifests used by local deployment.
Only the bundled server and its libraries go into the add-on. Checkout tools,
captures, tests and local environments stay out of the image.

### Test the installed Home Assistant add-on locally

From the repository root, stage a clean context and build an image without
deploying to Home Assistant. Choose a base image for your architecture from
[build.yaml](addon_wavefront/build.yaml) to match Supervisor.

```bash
context="$(mktemp -d)"
./scripts/stage_bundle.sh "$context" --addon
docker build --build-arg BUILD_FROM=ghcr.io/home-assistant/aarch64-base-python:3.12-alpine3.20 -t wavefront-test "$context"
./scripts/check_addon.sh wavefront-test
```

With Podman, use `podman build` and `CONTAINER_RUNTIME=podman ./scripts/check_addon.sh wavefront-test`.
The [image checks](scripts/check_addon.sh) run with networking disabled. They
exercise the installed entry points, browser assets, REST API and WebSocket
updates with a virtual device and a temporary data directory.

### Standalone and application imports

The standalone bridges build from `packages/bridges/`. The standalone `_bindings.py` imports the engine and rendering packages. The application keeps its own local bindings. Keep optional HTTP and Sendspin imports lazy and the Supervisor speech adapter in the bundle. `test_bridge_consumer.py` and `test_bridge_identity.py` exercise the bundled bridges and the standalone wheel, first without control and again with the engine's `h6870` extra. Keep the bridge bindings independent of control so these inputs work with third-party drivers.

The engine builds from `packages/engine` with standard setuptools package discovery.
Its `src/wavefront_engine` tree includes the runtime, drivers, solvers and lightweight
imports of the standalone renderer and optional control package. The application
keeps the legacy server launcher and its own compatibility exports. Its
[build command](setup.py) and [checkout imports](wavefront/_workspace.py) share a
source map so they use the same runtime files. The packaging checks exercise
both default and strict editable installs. They start with the application in
one environment and the standalone bridges in another, then install all six
projects together and check which engine each bridge uses.

In a fresh environment use `python -m pip install -e ./packages/rendering -e ./packages/engine -e ./packages/bridges` to test the standalone engine and bridges without control. The root application still supports `pip install -e ".[server]"`.

## Where changes belong

Each project under `packages/` owns its source tree. The root `pyproject.toml` lists
the application packages and their data files. In `wavefront/_workspace.py`,
`PACKAGE_DIRS` maps whole packages and `SHARED_MODULES` maps directories that
contribute Python modules alongside application code. Application modules and
complete packages take precedence over standalone adapters. The architecture
tests check for unintended name collisions. Shared contract tests stay in
`tests/` and run against the application and the individual wheels.

- Keep device protocols, onboard scenes and physical pixel mapping in `packages/govee-h6870-control/src/protocol/`. Use relative imports within it and keep Bluetooth dependencies in `ble.py`.
- Keep geometry, effects, audio features, preset rendering and logical frame interfaces in `packages/rendering/src/rendering/`. Use relative imports for its own modules. Derive frame length from the points. Keep its `colors.py` in sync with `protocol/colors.py`. Use `FrameOutput` for frame-only consumers.
- Keep camera solvers in `packages/engine/src/wavefront_engine/effects/` and the historical map format in `packages/engine/src/wavefront_engine/_legacy_calibration.py`. Use the renderer directly for new effects. Audio acquisition belongs in bridges and preset persistence belongs in the engine.
- Keep managed device contracts in `packages/engine/src/wavefront_engine/devices.py` and the public output imports in `packages/engine/src/wavefront_engine/outputs.py`. Keep the optional H6870 adapter in `packages/engine/src/wavefront_engine/_h6870_output.py`. In `packages/engine/src/wavefront_engine/engine/`, keep inventory validation in `registration.py`, application factory registration in `driver_registry.py` and built-in factories and catalog selection in `builtin_drivers.py`. Run `test_drivers.py`, `test_driver_registry.py` and `test_runtime_drivers.py` when changing controller sequencing, registration or lifecycle handling.
- Keep direct-control tools and probes in [apps/cli](apps/cli/). The root `cli/` directory preserves script paths and module imports. Run `tests/test_cli_entrypoints.py` when moving an entry point.
- Route server-mode frame sources through the device engine so bridges share the same arbitration policy.
- Keep the aiohttp application, HTTP routes, WebSocket sessions and browser files in `apps/server/src/server/`. Use the public `wavefront.engine` exports. Keep `wavefront/engine/server.py` as a compatibility entry point and keep server dependencies out of headless imports.
- Keep Home Assistant imports in `custom_components/wavefront/`. The add-on runs the bundled server.
- Use the existing JSON write helpers for persisted settings. The Web UI is served as HTML, CSS, and JavaScript without a build step.

See [Architecture](docs/ARCHITECTURE.md) for the data flow and [Protocol notes](docs/PROTOCOL.md) for packet formats.

When reporting a hardware issue, include the strand model, firmware versions, mode, and steps to reproduce. Say which behavior you saw on hardware or in a test. Remove personal addresses, device identifiers, and pairing tokens from shared logs and captures.
