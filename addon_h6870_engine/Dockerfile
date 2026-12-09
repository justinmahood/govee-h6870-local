ARG BUILD_FROM=python:3.12-alpine
FROM ${BUILD_FROM}

ARG GOVEE_H6870_REF=main
WORKDIR /opt/h6870

RUN apk add --no-cache python3 py3-pip py3-cryptography \
 && pip3 install --no-cache-dir --prefer-binary --break-system-packages \
      "aiohttp>=3.14.3,<4.0" "zeroconf>=0.131.0" "aiosendspin>=13.0.0,<14.0"

# Install from the local build context when staged (deploy_ha.sh / repo-root docker build),
# or fetch the package archive from GitHub when HA Supervisor builds addon_h6870_engine/ alone.
COPY . /tmp/h6870_ctx
RUN if [ -f /tmp/h6870_ctx/pyproject.toml ] && [ -d /tmp/h6870_ctx/govee_h6870 ]; then \
      pip3 install --no-cache-dir --no-deps --break-system-packages /tmp/h6870_ctx; \
    else \
      pip3 install --no-cache-dir --no-deps --break-system-packages \
        "https://github.com/justinmahood/govee-h6870-local/archive/${GOVEE_H6870_REF}.tar.gz"; \
    fi \
 && rm -rf /tmp/h6870_ctx

ENV H6870_DATA_DIR=/data \
    H6870_OPTIONS_FILE=/data/options.json

EXPOSE 80 8099 4048/udp 6454/udp 11988/udp

CMD ["python3", "-m", "govee_h6870.engine.server"]
