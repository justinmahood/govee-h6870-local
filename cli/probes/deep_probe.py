#!/usr/bin/env python3
"""Compatibility launcher for apps/cli/probes/deep_probe.py."""

from pathlib import Path
from runpy import run_path

if __name__ == "__main__":
    run_path(str(Path(__file__).resolve().parents[2] / "apps/cli/probes/deep_probe.py"), run_name="__main__")
