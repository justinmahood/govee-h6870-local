#!/usr/bin/env python3
"""Compatibility launcher for apps/cli/mapper_server.py."""

from pathlib import Path
from runpy import run_path

if __name__ == "__main__":
    run_path(str(Path(__file__).resolve().parents[1] / "apps/cli/mapper_server.py"), run_name="__main__")
