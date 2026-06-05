"""``gjall spec`` subcommand — prints the Gjall protocol spec to stdout.

Discoverable from ``gjall --help``. No internet needed, no link rot.
Operators implementing Gjall in a non-Python language can pipe it to a
file, paste it into a chat, or just read it inline.

The spec content is bundled inside the SDK package at
``gjall/GJALL-spec.md`` (single source of truth: the canonical
version lives at ``docs/protocols/GJALL-spec.md`` in the gjall-sdk
repo and is copied into the SDK package on every release).
"""
from __future__ import annotations

import argparse
from importlib import resources


# Public so ``cli.py`` can import it without a private-name import.
def cmd_spec(_args: argparse.Namespace) -> int:
    """Print the Gjall protocol spec to stdout.

    Reads the bundled ``GJALL-spec.md`` via ``importlib.resources`` so it
    works inside the installed wheel (where the package directory is
    typically read-only and source files aren't laid out next to the
    Python modules).

    Falls back to a one-line URL pointer if the resource is missing —
    defensive against weird install conditions (zipapps, frozen
    installers, partial-install bugs). The fallback never crashes the
    CLI; operators get something actionable either way.
    """
    try:
        spec_text = resources.files("gjall").joinpath(
            "GJALL-spec.md",
        ).read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError, AttributeError):
        # Belt-and-suspenders: if the resource lookup fails for any
        # reason, point at the canonical online copy. Better to surface
        # SOMETHING than to crash.
        print(
            "  error: bundled Gjall spec not found in this install.\n"
            "  see the canonical spec at:\n"
            "  https://github.com/mattyu122/agentstore/blob/main/"
            "docs/protocols/GJALL-spec.md"
        )
        return 1
    print(spec_text)
    return 0
