#!/usr/bin/env python3
"""Compatibility launcher for apps/cli/ddp_test_sender.py."""

from pathlib import Path
from runpy import run_path

if __name__ == "__main__":
    run_path(str(Path(__file__).resolve().parents[1] / "apps/cli/ddp_test_sender.py"), run_name="__main__")
