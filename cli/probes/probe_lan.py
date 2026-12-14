#!/usr/bin/env python3
"""Compatibility launcher for apps/cli/probes/probe_lan.py."""

from pathlib import Path
from runpy import run_path

if __name__ == "__main__":
    run_path(str(Path(__file__).resolve().parents[2] / "apps/cli/probes/probe_lan.py"), run_name="__main__")
