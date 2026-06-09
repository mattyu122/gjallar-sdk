"""Terminal color + line-formatter helpers for the CLI surface.

Extracted from ``cli.py`` so multiple CLI submodules (e.g.
``_proposal_editor``) can share the ANSI codes + formatter helpers
without re-importing the entire ``cli`` module (which would invite
circular imports as the file grows).

Zero external dependencies — ANSI codes work on every modern terminal
(macOS, Linux, Windows Terminal, iTerm2). When stdout isn't a TTY (piped
to file, redirected to log), ``NO_COLOR`` is set, or ``TERM=dumb``, the
color constants degrade to empty strings so downstream tools (grep, log
readers, CI) don't see escape garbage.

Public API (re-exported from ``cli`` for tests that import from
``gjallar.cli`` directly):

- Constants: ``_USE_COLOR``, ``_RED``, ``_GREEN``, ``_YELLOW``,
  ``_BLUE``, ``_MAGENTA``, ``_CYAN``, ``_BOLD``, ``_DIM``, ``_RESET``
- Formatters: ``_ok``, ``_warn``, ``_err``, ``_hint``, ``_strip_ansi``
"""
from __future__ import annotations

import os
import re
import sys

_USE_COLOR: bool = (
    sys.stdout.isatty()
    and os.environ.get("NO_COLOR") is None
    and os.environ.get("TERM", "") != "dumb"
)

# Foreground colors
_RED     = "\033[31m" if _USE_COLOR else ""
_GREEN   = "\033[32m" if _USE_COLOR else ""
_YELLOW  = "\033[33m" if _USE_COLOR else ""
_BLUE    = "\033[34m" if _USE_COLOR else ""
_MAGENTA = "\033[35m" if _USE_COLOR else ""
_CYAN    = "\033[36m" if _USE_COLOR else ""
# Styles
_BOLD    = "\033[1m" if _USE_COLOR else ""
_DIM     = "\033[2m" if _USE_COLOR else ""
_RESET   = "\033[0m" if _USE_COLOR else ""


def _ok(msg: str) -> str:
    """Format a success line: green check + message."""
    return f"  {_GREEN}✓{_RESET} {msg}"


def _warn(msg: str) -> str:
    """Format a warning line: yellow ⚠ + message."""
    return f"  {_YELLOW}⚠{_RESET} {msg}"


def _err(msg: str) -> str:
    """Format an error line: red ✗ + message."""
    return f"  {_RED}✗{_RESET} {msg}"


def _hint(msg: str) -> str:
    """Format a hint line: cyan 💡 + message."""
    return f"  {_CYAN}💡{_RESET} {msg}"


def _strip_ansi(s: str) -> str:
    """Remove ANSI escape codes from a string — used in tests."""
    return re.sub(r"\033\[[0-9;]*m", "", s)
