# Checkout tools

Run the scripts in this directory from a source checkout. The original
`cli/` launchers, imports such as `from cli.ddp_bridge import StrandOutput`
and `python -m cli.scenes` still use these implementations. The application
wheel and Home Assistant add-on exclude these direct-control tools.

From the repository root, try the offline commands first.

```bash
python3 apps/cli/scenes.py list --category Festival
python3 apps/cli/tree_3d.py export-xlights --out ./tree.xmodel
```

Use `--help` for the animation tools, mapper, DDP bridge and probes. Install
`python3 -m pip install -e ".[ble]"` for the Bluetooth tools. Stop other
controllers before sending commands to a physical strand.

The mapper still stores captures in `cli/captures_2d.json` and coordinates in
`cli/tree_map_3d.json`. Both the mapper and the 3D tool default to
`exports/Govee_H6870_Tree_3D.xmodel` for export. Existing data can stay in place.
