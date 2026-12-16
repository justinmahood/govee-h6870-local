#!/usr/bin/env bash
# Run the installed server tests inside a local image without access to the LAN.
set -euo pipefail
unset CDPATH
cd -- "$(dirname "$0")/.."
image="${1:?Pass a locally built add-on image}"
runtime="${CONTAINER_RUNTIME:-docker}"
run=("$runtime" run --pull=never --rm --network=none)

"${run[@]}" --entrypoint wavefront-server "$image" --help >/dev/null
# Stream only the test files. A checkout mounted into the container could
# accidentally satisfy an import or asset missing from the installed wheel.
"${run[@]}" -i -e TEST_ADDON_RUN=/opt/wavefront/run.py --entrypoint python3 "$image" -I - < tests/test_addon_hue.py
# Exercise the real Hue SDK with only the physical bridge and transport mocked.
"${run[@]}" -i --entrypoint python3 "$image" -I - TestHueHost < tests/test_hue_driver.py
for suite in tests/test_server_entrypoints.py tests/test_server_ui.py tests/test_server_drivers.py; do
  "${run[@]}" -i --entrypoint python3 "$image" -I - < "$suite"
done

# Exercise the base image's real init and CMD, including their environment.
container="$("${run[@]}" --detach --tmpfs /data "$image")"
trap '"$runtime" stop --time=5 "$container" >/dev/null 2>&1 || true' EXIT
"$runtime" exec -i "$container" python3 -I - "${2:-}" <<'PY'
from importlib.metadata import version
import json
import time
import sys
from urllib.request import urlopen

base = "http://127.0.0.1:8099"
for _ in range(60):
    try:
        with urlopen(base + "/api/info", timeout=2) as response:
            info = json.load(response)
        break
    except OSError:
        time.sleep(0.5)
else:
    raise SystemExit("Wavefront did not start with the default container command")
assert info["version"] == version("govee-h6870")
assert info["source_revision"] == (sys.argv[1] or None), info["source_revision"]
assert {d["name"] for d in info["drivers"]} == {"h6870", "virtual"}
with urlopen(base + "/", timeout=2) as response:
    assert b"Wavefront" in response.read()
print("Wavefront", info["version"], "started with the default container command")
PY
