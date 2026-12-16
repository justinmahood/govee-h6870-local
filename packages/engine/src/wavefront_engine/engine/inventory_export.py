"""Export one committed engine inventory in the portable JSON formats."""

from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from .config import atomic_write_json
from .display_storage import DisplayRecords
from .inventory import read_inventory
from .spaces import space_records


def export_inventory(directory: Path, destination: Path) -> None:
    """Publish all three files as a new directory. Never edit an installation."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Choose a new export directory. {destination} already exists.")
    saved = read_inventory(directory)
    displays = DisplayRecords(saved.displays).to_json()
    spaces = {"version": 1, "spaces": space_records(saved.spaces)}
    with TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp) / "inventory"
        stage.mkdir(mode=0o700)
        for name, data in (("devices", saved.devices), ("displays", displays), ("spaces", spaces)):
            atomic_write_json(stage / f"{name}.json", data)
        stage.rename(destination)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path, help="Wavefront data directory")
    parser.add_argument("destination", type=Path, help="New directory for the three inventory files")
    args = parser.parse_args()
    try:
        export_inventory(args.data_dir, args.destination)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
