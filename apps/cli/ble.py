#!/usr/bin/env python3
"""Standalone CLI entrypoint for encrypted Govee H6870 BLE control & capture decryption."""

from __future__ import annotations

from pathlib import Path
import sys

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

try:
    from govee_h6870.protocol.ble import main
except ImportError as exc:
    print(
        f"Missing optional BLE dependency ({exc.name}). Install with:\n"
        "  pip install -e '.[ble]'",
        file=sys.stderr,
    )
    sys.exit(1)

if __name__ == "__main__":
    raise SystemExit(main())
