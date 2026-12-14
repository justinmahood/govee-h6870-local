# Checkout tools

Run these scripts from the repository root with Python 3.11+. The application wheel and Home Assistant app exclude the checkout tools. To control an already running engine, use the [HTTP API](../../docs/API.md).

## Explore offline

List festival scenes and export a tree model for xLights. Choose an unused output path.

```bash
python apps/cli/scenes.py list --category Festival
python apps/cli/tree_3d.py export-xlights --out ./tree.xmodel
```

## Control an H6870 directly

Enable **LAN Control** in Govee Home. Stop other engines and controllers for this strand first. Replace the IP address in both commands. The first reads status and the second starts an onboard scene.

```bash
python apps/cli/probes/probe_lan.py status --ip 192.168.1.50
python apps/cli/scenes.py --ip 192.168.1.50 play "Classic Christmas"
```

The probe takes its address after the subcommand. The scene tool takes its address before the subcommand. Use `python apps/cli/scenes.py play --help` for color and speed overrides.

## Other tools

| Tool | Purpose |
| --- | --- |
| [animations.py](animations.py) and [tree_3d.py](tree_3d.py) | Stream a 2D or 3D animation |
| [mapper_server.py](mapper_server.py) | Run the standalone camera mapper |
| [ddp_bridge.py](ddp_bridge.py) | Forward external pixel data directly to strands |
| [ble.py](ble.py) | Use Bluetooth after installing `python -m pip install -e ".[ble]"` |

Use `--help` on each tool for its options. The original `cli/` launchers, imports such as `from cli.ddp_bridge import StrandOutput` and `python -m cli.scenes` still use these implementations.

The checkout mapper stores captures in `cli/captures_2d.json` and coordinates in `cli/tree_map_3d.json`. It and the 3D tool default to `exports/Govee_H6870_Tree_3D.xmodel` for export. The [server data directory](../../docs/ARCHITECTURE.md#runtime-and-storage) is separate.
