"""Keep cli.* imports and python -m cli.<tool> on the application sources."""

from pathlib import Path

__path__[:] = [str(Path(__file__).resolve().parents[1] / "apps" / "cli")]
