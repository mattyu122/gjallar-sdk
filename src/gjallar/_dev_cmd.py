"""``gjallar dev`` subcommand — runs the user's agent entry script.

Trivially small but moved out of ``cli.py`` for symmetry with the
``init`` and ``verify`` modules.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def cmd_dev(args: argparse.Namespace) -> int:
    """Exec the user's agent entry script in the current directory."""
    entry = Path(args.entry)
    if not entry.exists():
        print(
            f"  error: {entry} not found.\n"
            "  run `gjallar init` first, or pass --entry path/to/main.py."
        )
        return 1
    return subprocess.call([sys.executable, str(entry)])
