"""Proposal preview / editor surface for ``gjallar wrap --review``.

Extracted from ``cli.py`` so the file stays focused on the wrap/init/dev
flow and this self-contained cluster (preview rendering, TOML round-trip,
$EDITOR invocation, Y/n/e/? prompt loop) lives by itself.

Public API (re-exported from ``cli`` for tests that import from
``gjallar.cli`` directly):

- ``_confidence_banner(confidence)`` — colored "high/medium/low" banner
- ``_render_proposal_preview(proposal)`` — multi-line preview string
- ``_resolve_editor_command(path)`` — $EDITOR / $VISUAL command + GUI wait flag
- ``_proposal_to_toml(proposal)`` — serialize the 5 editable fields
- ``_proposal_from_toml(text, fallback)`` — parse + validate, fall back on missing keys
- ``_edit_proposal_in_editor(proposal)`` — open $EDITOR loop with re-parse
- ``_prompt_accept_proposal(proposal)`` — top-level Y/n/e/? prompt

All functions are pure-ish (one subprocess call into $EDITOR; otherwise
no side effects beyond prints). No network, no auth.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import tomllib  # Python 3.11+ stdlib
from pathlib import Path

from gjallar.analyzer import AnalysisProposal
from gjallar._term import (
    _BOLD,
    _CYAN,
    _DIM,
    _GREEN,
    _RED,
    _RESET,
    _YELLOW,
)


def _confidence_banner(confidence: float) -> str:
    """Return the spec §4.8 confidence band line, colorized by band."""
    if confidence >= 0.7:
        return f"  {_GREEN}analysis complete (high confidence){_RESET}"
    if confidence >= 0.5:
        return (
            f"  {_YELLOW}analysis complete (medium confidence){_RESET}"
            f" {_DIM}— review the values{_RESET}"
        )
    return (
        f"  {_YELLOW}⚠{_RESET} analysis complete "
        f"({_RED}low confidence: {confidence:.2f}{_RESET})"
        f" {_DIM}— review carefully{_RESET}"
    )


def _render_proposal_preview(p: AnalysisProposal) -> str:
    """Format an AnalysisProposal for terminal display (spec §4.1 shape).

    Note: system_prompt is intentionally omitted from this preview because
    it is NOT rendered into the generated file (the SDK's serve() does
    not accept a system= kwarg). The TOML edit flow still exposes
    system_prompt so the operator can refine the analyzer's suggestion
    as documentation, but the rendered file would not pick it up. Keep
    the preview honest about what actually ships to the file.
    """
    import textwrap

    caps_str = ",\n      ".join(repr(c) for c in p.capabilities)
    desc_wrapped = textwrap.fill(
        p.description, width=58,
        initial_indent="", subsequent_indent="                   ",
    )
    return (
        f"\n  {_BOLD}Generated gjallar_deploy.py:{_RESET}\n\n"
        f"    {_CYAN}name{_RESET}        = {p.name!r}\n"
        f"    {_CYAN}description{_RESET} = \"{desc_wrapped}\"\n"
        f"    {_CYAN}industry{_RESET}    = {p.industry!r}\n"
        f"    {_CYAN}capabilities{_RESET} = [\n      {caps_str},\n    ]\n"
    )


# GUI editors that fork and return immediately need a wait flag — otherwise
# subprocess.run() returns before the user has saved, and the CLI reads back
# the unedited tempfile. Mapping is by command basename (case-insensitive).
_GUI_EDITOR_WAIT_FLAGS: dict[str, list[str]] = {
    "code": ["--wait"],
    "code-insiders": ["--wait"],
    "codium": ["--wait"],
    "subl": ["-w"],
    "sublime_text": ["-w"],
    "atom": ["--wait"],
    "idea": ["--wait"],
    "pycharm": ["--wait"],
    "rstudio": ["--wait"],
    "mate": ["-w"],
}


def _resolve_editor_command(filepath: Path) -> list[str]:
    """Build the editor invocation command, adding GUI wait-flags as needed.

    Order of preference: $EDITOR → $VISUAL → "vi" on POSIX / "notepad" on
    Windows. The chosen editor command may include arguments already (e.g.
    EDITOR="code --new-window") — shlex preserves them, and we append the
    wait-flag only if it's missing.
    """
    editor = os.environ.get("EDITOR") or os.environ.get("VISUAL")
    if not editor:
        editor = "notepad" if sys.platform == "win32" else "vi"

    parts = shlex.split(editor)
    if not parts:
        # Pathological case: EDITOR="" — fall back to vi/notepad
        parts = ["notepad" if sys.platform == "win32" else "vi"]

    basename = Path(parts[0]).name.lower()
    # Drop ".exe" suffix on Windows for lookup
    if basename.endswith(".exe"):
        basename = basename[:-4]

    wait_flags = _GUI_EDITOR_WAIT_FLAGS.get(basename, [])
    # Avoid double-adding if the user already included it
    if wait_flags and any(f in parts for f in wait_flags):
        wait_flags = []

    return parts + wait_flags + [str(filepath)]


def _proposal_to_toml(proposal: AnalysisProposal) -> str:
    """Serialize the 4 editable fields as TOML.

    JSON string literals are valid TOML basic strings (both quote with ",
    both escape \\n / \\\\ / \\" the same way), so json.dumps() per field is
    safe. Confidence + reasoning + version are intentionally omitted —
    diagnostic, not user metadata. ``system_prompt`` is also omitted as
    of 0.7.0a3 because the rendered file no longer accepts it (see
    AnalysisProposal docstring).
    """
    caps_lines = ",\n".join(f"    {json.dumps(c)}" for c in proposal.capabilities)
    return (
        "# Edit the 4 fields below, save, and close the editor.\n"
        "# Save an EMPTY file to abort.\n"
        "\n"
        f"name = {json.dumps(proposal.name)}\n"
        f"description = {json.dumps(proposal.description)}\n"
        f"industry = {json.dumps(proposal.industry)}\n"
        "capabilities = [\n"
        f"{caps_lines},\n"
        "]\n"
    )


def _proposal_from_toml(
    text: str, *, fallback: AnalysisProposal,
) -> AnalysisProposal:
    """Parse TOML and build a new AnalysisProposal.

    Diagnostic fields (confidence, reasoning, model_version, prompt_version)
    are carried over from `fallback` since the user can't edit them.

    Raises:
        tomllib.TOMLDecodeError: if the TOML is malformed.
        pydantic.ValidationError: if a field violates AnalysisProposal constraints.
    """
    data = tomllib.loads(text)
    return AnalysisProposal(
        name=data.get("name", fallback.name),
        description=data.get("description", fallback.description),
        industry=data.get("industry", fallback.industry),
        capabilities=data.get("capabilities", list(fallback.capabilities)),
        system_prompt=data.get("system_prompt", fallback.system_prompt),
        confidence=fallback.confidence,
        reasoning=fallback.reasoning,
        model_version=fallback.model_version,
        prompt_version=fallback.prompt_version,
    )


def _edit_proposal_in_editor(
    proposal: AnalysisProposal,
) -> AnalysisProposal | None:
    """Open $EDITOR on a TOML tempfile of the proposal; parse and validate.

    Returns:
        - A new AnalysisProposal with edited values.
        - None if the user saved an empty file, cancelled re-edit on parse
          error, or hit Ctrl-C / EOF at a re-edit prompt.

    Loops on parse / validation errors so the user can fix and retry.
    """
    current_text = _proposal_to_toml(proposal)
    while True:
        tmppath: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                suffix=".toml", mode="w", delete=False, encoding="utf-8",
            ) as tf:
                tf.write(current_text)
                tmppath = Path(tf.name)
            cmd = _resolve_editor_command(tmppath)
            try:
                subprocess.run(cmd, check=True)
            except FileNotFoundError:
                print(f"  ⚠ editor not found: {cmd[0]}. Set $EDITOR=your-editor.")
                return None
            except subprocess.CalledProcessError as exc:
                print(f"  ⚠ editor exited with error ({exc.returncode}); aborting.")
                return None
            saved = tmppath.read_text(encoding="utf-8")
        finally:
            if tmppath is not None:
                tmppath.unlink(missing_ok=True)

        if not saved.strip():
            print("  empty TOML; aborting.")
            return None

        try:
            return _proposal_from_toml(saved, fallback=proposal)
        except tomllib.TOMLDecodeError as exc:
            print(f"  ⚠ couldn't parse TOML: {exc}")
        except Exception as exc:  # noqa: BLE001 — surface any validation failure
            # Pydantic ValidationError or anything else from AnalysisProposal
            print(f"  ⚠ validation failed: {type(exc).__name__}: {exc}")

        try:
            ans = input("  Re-open editor with your edits? [Y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if ans in ("n", "no"):
            return None
        # Re-open with the user's (broken) edits so they don't lose work
        current_text = saved


def _prompt_accept_proposal(proposal: AnalysisProposal) -> AnalysisProposal | None:
    """Show the proposal, prompt ``[Y/n/e/?]``.

    Returns the (possibly edited) proposal if accepted, None if declined.
    """
    print(_render_proposal_preview(proposal))
    current = proposal
    while True:
        try:
            ans = input("  Accept and write file? [Y/n/e/?]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if ans in ("", "y", "yes"):
            return current
        if ans in ("n", "no"):
            return None
        if ans == "?":
            print(f"\n  Reasoning: {current.reasoning}\n")
            continue
        if ans == "e":
            edited = _edit_proposal_in_editor(current)
            if edited is None:
                print("  (edit cancelled; returning to prompt)")
                continue
            current = edited
            print(_render_proposal_preview(current))
            continue
        print(f"  (didn't understand '{ans}' — press Y, n, e, or ?)")
