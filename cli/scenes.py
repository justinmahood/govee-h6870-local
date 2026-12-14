#!/usr/bin/env python3
"""Compatibility launcher for apps/cli/scenes.py."""

from pathlib import Path
from runpy import run_path

if __name__ == "__main__":
    run_path(str(Path(__file__).resolve().parents[1] / "apps/cli/scenes.py"), run_name="__main__")
