# Lighting bridges

Use DDP, Art-Net, WLED AudioSync, the WLED HTTP API or Sendspin with the
standalone engine in a Python 3.11+ host. Install from the repository root.

```bash
python -m pip install ./packages/rendering ./packages/engine ./packages/bridges
```

**Upgrading from 0.1** — Bridges 0.2 requires engine 0.2. A fresh install
includes the renderer and engine for virtual and custom outputs. Hosts using
Govee LAN devices should declare `wavefront-engine[h6870]` explicitly.
From a checkout, install all four projects together.

```bash
python -m pip install ./packages/govee-h6870-control ./packages/rendering "./packages/engine[h6870]" ./packages/bridges
```

An existing control installation still enables H6870 discovery by default.
To restrict a host to virtual and custom drivers, pass
`drivers=DriverRegistry(builtins=("virtual",))` to `EngineRuntime`.

Use `"./packages/bridges[server]"` for WLED HTTP and mDNS support, or
`"./packages/bridges[sendspin]"` for Music Assistant (Python 3.12+). DDP, Art-Net and
AudioSync need no extras. The Home Assistant speech adapter stays in the app.

To publish logical Music Assistant displays from an embedded host, pass
`publish_targets=True` to `BridgeServices(runtime, config, publish_targets=True)`
with Sendspin enabled. While the service is running, `await services.targets.catalog()`
lists the independent clients. The application server enables this automatically.
The original whole-engine client keeps its identity. External producers can use
`async with runtime.target_audio_input(target_id) as channel` to feed a destination
that is not already reserved. Get IDs from `await runtime.music_catalog()`.

This example opens only a DDP listener on UDP port 4048 for ten seconds.
Use a trusted network. Incoming frames drive a temporary virtual strand.

```python
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from wavefront_bridges import BridgeConfig, BridgeServices
from wavefront_engine import EngineRuntime, RuntimeConfig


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

## Controller identification

Embedded hosts can supply one `BridgeIdentity` to the enabled bridges.

```python
from wavefront_bridges import BridgeConfig, BridgeIdentity

config = BridgeConfig(
    identity=BridgeIdentity(
        name="Studio lights", manufacturer="Example", model="RGB panel", mdns_prefix="studio",
    ),
    ddp_port=4048, wled_enabled=True, wled_port=8080, wled_mdns=True,
)
```

DDP reports the manufacturer and model. Sendspin uses them in its device
information. Set `sendspin_name` separately for the name shown in Music Assistant.
It defaults to `Christmas Tree Lights` even with a custom identity. WLED uses
the model as its product and the name for the controller, leaving real segment
names intact. Its mDNS hostname adds the last six MAC digits to the prefix.
Use a host label of at most 56 ASCII letters, digits and internal hyphens.
The other fields accept nonblank printable text up to 128 UTF-8 bytes each,
without leading or trailing whitespace.

By default, the bridges report Wavefront as the manufacturer and Wavefront Engine
as the product. The default WLED hostname is `wavefront-<last six MAC digits>.local`. WLED uses the first registered device’s name when available.
Changing these labels preserves the saved WLED MAC and Sendspin pairing identity. Direct bridge constructors also accept `identity=`.

## Lifecycle

Construct a fresh service for each lifetime. Exit its context before closing
the runtime so workers can finish and release the active inputs. To use the
application bundle instead, change both imports to `wavefront.bridges` and
`wavefront.engine` respectively. Always pair bridges with their matching
runtime, including when both distributions are installed.
