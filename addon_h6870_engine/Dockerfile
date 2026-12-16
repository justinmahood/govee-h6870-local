ARG BUILD_FROM=python:3.12-alpine
FROM ${BUILD_FROM}

ARG GOVEE_H6870_REF=84fe5536581a1607166fa363a1a1dce579793f34
WORKDIR /opt/h6870

RUN apk add --no-cache python3 py3-pip py3-cryptography \
 && pip3 install --no-cache-dir --prefer-binary --break-system-packages \
      "aiohttp>=3.14.3,<4.0" "zeroconf>=0.131.0" "aiosendspin>=13.0.0,<14.0" \
      "hue-entertainment>=0.7,<0.8"

# Only the Supervisor's add-on-only context needs the GitHub archive.
# A partial local context must fail instead of silently installing another revision.
COPY . /tmp/h6870_ctx
RUN if [ -f /tmp/h6870_ctx/pyproject.toml ] || [ -d /tmp/h6870_ctx/govee_h6870 ] || [ -d /tmp/h6870_ctx/apps ]; then \
      pip3 install --no-cache-dir --no-deps --break-system-packages /tmp/h6870_ctx; \
    else \
      echo "$GOVEE_H6870_REF" | grep -Eq '^[a-f0-9]{40}$' && \
      printf '%s' "$GOVEE_H6870_REF" > /opt/h6870/revision && \
      pip3 install --no-cache-dir --no-deps --break-system-packages \
        "https://github.com/justinmahood/wavefront/archive/${GOVEE_H6870_REF}.tar.gz"; \
    fi \
 && python3 -I -c 'from hue_entertainment import HueDtlsStreamer; from govee_h6870.server import STATIC_DIR, create_app; (STATIC_DIR / "home.html").stat(); (STATIC_DIR / "index.html").stat()' \
 && version="$(python3 -I -c 'from govee_h6870.server import VERSION; print(VERSION)')" \
 && { grep -Fxq "version: \"$version\"" /tmp/h6870_ctx/config.yaml || \
      { echo "Installed Wavefront $version does not match the app manifest" >&2; exit 1; }; } \
 && rm -rf /tmp/h6870_ctx

COPY run.py /opt/h6870/run.py

ENV H6870_DATA_DIR=/data \
    H6870_OPTIONS_FILE=/data/options.json

EXPOSE 80 8099 4048/udp 6454/udp 11988/udp

CMD ["python3", "-I", "/opt/h6870/run.py"]
