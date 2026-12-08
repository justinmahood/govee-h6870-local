ARG BUILD_FROM=python:3.12-alpine
FROM ${BUILD_FROM}

WORKDIR /opt/h6870

RUN apk add --no-cache python3 py3-pip py3-cryptography \
 && pip3 install --no-cache-dir --prefer-binary --break-system-packages \
      "aiohttp>=3.14.3,<4.0" "aiosendspin>=13.0.0,<14.0"

COPY pyproject.toml ./
COPY govee_h6870 ./govee_h6870
RUN pip3 install --no-cache-dir --no-deps --break-system-packages .

ENV H6870_DATA_DIR=/data \
    H6870_OPTIONS_FILE=/data/options.json

EXPOSE 80 8099 4048/udp 6454/udp 11988/udp

CMD ["python3", "-m", "govee_h6870.engine.server"]
