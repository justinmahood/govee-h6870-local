ARG BUILD_FROM=python:3.12-alpine
FROM ${BUILD_FROM}

ARG WAVEFRONT_REF=6b595cbedaec689e8c30438deaff804f073fcaa8
ARG WAVEFRONT_TAG=v0.4.0b10
WORKDIR /opt/wavefront

RUN apk add --no-cache python3 py3-pip py3-cryptography \
 && pip3 install --no-cache-dir --prefer-binary --break-system-packages \
      "aiohttp>=3.14.3,<4.0" "zeroconf>=0.131.0" "aiosendspin>=13.0.0,<14.0" \
      "hue-entertainment>=0.7,<0.8"

# Only the Supervisor's add-on-only context needs the GitHub archive.
# A partial local context must fail instead of silently installing another revision.
COPY . /tmp/wavefront_ctx
RUN set -eu; \
    package=/tmp/wavefront_ctx; \
    if [ ! -f "$package/pyproject.toml" ] && [ ! -d "$package/wavefront" ] && [ ! -d "$package/apps" ]; then \
      echo "$WAVEFRONT_REF" | grep -Eq '^[a-f0-9]{40}$' || \
        { echo "Install a Wavefront release channel or run scripts/stage_bundle.sh DEST --addon for a local build" >&2; exit 1; }; \
      printf '%s' "$WAVEFRONT_REF" > /opt/wavefront/revision; \
      package="https://github.com/justinmahood/wavefront/archive/$WAVEFRONT_REF.tar.gz"; \
      if [ -n "$WAVEFRONT_TAG" ]; then \
        python3 -I -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], "/tmp/wavefront.tar.gz")' "$package"; \
        package=/tmp/wavefront-src; \
        mkdir "$package"; \
        tar -xzf /tmp/wavefront.tar.gz -C "$package" --strip-components=1; \
        (cd "$package" && python3 -I scripts/release.py stage "$WAVEFRONT_TAG" "$WAVEFRONT_REF"); \
      fi; \
    fi; \
    pip3 install --no-cache-dir --no-deps --break-system-packages "$package" \
 && python3 -I -c 'from hue_entertainment import HueDtlsStreamer; from wavefront.server import STATIC_DIR, create_app; (STATIC_DIR / "home.html").stat(); (STATIC_DIR / "index.html").stat()' \
 && version="$(python3 -I -c 'from wavefront.server import VERSION; print(VERSION)')" \
 && { grep -Fxq "version: \"$version\"" /tmp/wavefront_ctx/config.yaml || \
      { echo "Installed Wavefront $version does not match the app manifest" >&2; exit 1; }; } \
 && rm -rf /tmp/wavefront_ctx /tmp/wavefront-src /tmp/wavefront.tar.gz

COPY run.py /opt/wavefront/run.py

ENV WAVEFRONT_DATA_DIR=/data \
    WAVEFRONT_OPTIONS_FILE=/data/options.json

EXPOSE 80 8099 4048/udp 6454/udp 11988/udp

CMD ["python3", "-I", "/opt/wavefront/run.py"]
