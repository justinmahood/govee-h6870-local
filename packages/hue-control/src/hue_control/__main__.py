"""Pair a bridge or inspect existing Entertainment areas without changing lights."""

import argparse
from pathlib import Path

from . import HueBridge, Pairing, pair


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, default=Path.home() / ".config/govee-h6870/hue-pairing.json")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("pair", help="press the link button first").add_argument("host", help="bridge IPv4 address")
    commands.add_parser("list", help="show Entertainment areas and channel counts")
    args = parser.parse_args()
    try:
        if args.action == "pair":
            if args.file.exists():
                parser.error("Pairing file already exists. Use another --file path.")
            pairing = pair(args.host)
            pairing.save(args.file)
            print(f"Saved Hue pairing to {args.file}")
            print(f"Pinned bridge certificate SHA-256: {pairing.fingerprint}")
        else:
            areas = HueBridge(Pairing.load(args.file)).areas()
            if not areas:
                print("No Entertainment areas. Create one in the Hue app.")
            for area in areas:
                status = "active" if area.active else "idle"
                print(f"{area.id}  {area.name!r}  {len(area.channels)} channels  {status}")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
