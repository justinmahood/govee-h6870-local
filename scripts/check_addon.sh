#!/usr/bin/env bash
# Run the installed server tests inside a local image without access to the LAN.
set -euo pipefail
unset CDPATH
cd -- "$(dirname "$0")/.."
image="${1:?Pass a locally built add-on image}"
runtime="${CONTAINER_RUNTIME:-docker}"
run=("$runtime" run --pull=never --rm --network=none)

"${run[@]}" --entrypoint govee-h6870-server "$image" --help >/dev/null
# Stream only the test files. A checkout mounted into the container could
# accidentally satisfy an import or asset missing from the installed wheel.
for suite in tests/test_server_entrypoints.py tests/test_server_ui.py tests/test_server_drivers.py; do
  "${run[@]}" -i --entrypoint python3 "$image" -I - < "$suite"
done
