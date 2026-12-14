# Lighting bridges

Use DDP, Art-Net, WLED AudioSync, the WLED HTTP API or Sendspin with the
standalone engine in a Python 3.11+ host. Install from the repository root.

```bash
python -m pip install ./govee_h6870/protocol ./govee_h6870/rendering ./govee_h6870 ./govee_h6870/bridges
```

The bridges require engine 0.2 and currently install the control library,
which enables the H6870 driver by default. Pass `DriverRegistry(builtins=("virtual",))`
to the runtime as `drivers` for virtual and custom drivers only.

Use `"./govee_h6870/bridges[server]"` for WLED HTTP and mDNS support, or
`"./govee_h6870/bridges[sendspin]"` for Music Assistant. DDP, Art-Net and
AudioSync need no extras. The Home Assistant speech adapter stays in the app.

This example opens only a DDP listener on UDP port 4048 for ten seconds.
Use a trusted network. Incoming frames drive a temporary virtual strand.

```python
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from govee_h6870_bridges import BridgeConfig, BridgeServices
from govee_h6870_engine import EngineRuntime, RuntimeConfig


async def main():
    with TemporaryDirectory() as folder:
        config = RuntimeConfig(
            data_dir=Path(folder), auto_discover=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 37}],
        )
        async with EngineRuntime(config) as engine:
            await engine.devices["desk"].command({"on": True})
            services = BridgeServices(engine, BridgeConfig(ddp_port=4048))
            async with services.running():
                await asyncio.sleep(10)


asyncio.run(main())
```

Construct a fresh service for each lifetime. Exit its context before closing
the runtime so workers can finish and release the active inputs. To use the
application bundle instead, change both imports to `govee_h6870.bridges` and
`govee_h6870.engine` respectively. Always pair bridges with their matching
runtime, including when both distributions are installed.
