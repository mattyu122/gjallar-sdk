"""``gjallar skill`` — the Gjallar skill for coding agents, and where it goes.

A *skill* is a folder holding a ``SKILL.md``: a frontmatter block that names
it and says when it applies, then the instructions. Claude Code reads
``.claude/skills/`` in a project and ``~/.claude/skills/`` for the user;
Codex reads ``.agents/skills/`` and ``~/.agents/skills/``. Both pick a skill
up by themselves when a request matches its ``description`` line, so a
developer who has this one installed can say "publish this agent on Gjallar"
and their coding agent knows the whole path — scaffold, card, missing
details, deploy, verify — without pasting anything.

The text is the prompt https://gjallarai.com/docs hands out under "Hand it
to your coding agent". It ships inside this package as
``gjallar/skills/gjallar-agent/SKILL.md`` (force-included from the
repository's ``skills/`` folder, the single source), so an install never
fetches it. ``gjallar init`` writes it into the project it scaffolds;
``gjallar skill install`` writes it anywhere else, ``--global`` for the home
directory; ``gjallar skill show`` prints it for a tool that takes a pasted
prompt instead.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Literal

from gjallar._atomic_write import _atomic_write
from gjallar._write_failure import WriteFailed, report_write_failure, writing

SKILL_NAME = "gjallar-agent"
SKILL_FILENAME = "SKILL.md"

SkillTarget = Literal["claude", "codex"]
SKILL_TARGETS: tuple[SkillTarget, ...] = ("claude", "codex")
# Where each coding agent looks, relative to a project root or to the home
# directory — the same two paths in both places.
SKILL_DIRS: dict[str, Path] = {
    "claude": Path(".claude") / "skills",
    "codex": Path(".agents") / "skills",
}

# Every copy of this skill opens with this frontmatter. The installer
# refreshes a file that starts this way — an earlier copy of ours — and
# leaves any other file at the same path alone.
_OURS = f"---\nname: {SKILL_NAME}\n"

Outcome = Literal["wrote", "updated", "unchanged", "kept"]


class SkillNotBundled(RuntimeError):
    """The install carries no skill file — a partial or unusual install."""


@dataclass(frozen=True)
class SkillWrite:
    path: Path
    outcome: Outcome


def skill_text() -> str:
    """The skill as bundled, or the repository's copy when run from a checkout."""
    try:
        return (
            resources.files("gjallar")
            .joinpath("skills", SKILL_NAME, SKILL_FILENAME)
            .read_text(encoding="utf-8")
        )
    except (FileNotFoundError, NotADirectoryError, ModuleNotFoundError, AttributeError):
        pass
    checkout = Path(__file__).resolve().parents[2] / "skills" / SKILL_NAME / SKILL_FILENAME
    if checkout.is_file():
        return checkout.read_text(encoding="utf-8")
    raise SkillNotBundled(
        "this install carries no gjallar-agent skill; reinstall gjallar, or copy "
        "the prompt from https://gjallarai.com/docs"
    )


def skill_path(root: Path, target: str) -> Path:
    return root / SKILL_DIRS[target] / SKILL_NAME / SKILL_FILENAME


def install_skill(
    root: Path,
    targets: tuple[str, ...] = SKILL_TARGETS,
    on_write: Callable[[SkillWrite], None] = lambda _write: None,
) -> tuple[SkillWrite, ...]:
    """Write the skill under ``root`` for each target, saying what happened
    to each file.

    ``on_write`` hears about each file as soon as it is written, so a caller
    that prints from it has reported every write that landed before one
    fails. A failure raises ``WriteFailed`` naming the file as ``describe``
    would.
    """
    text = skill_text()
    writes: list[SkillWrite] = []
    for target in targets:
        path = skill_path(root, target)
        with writing(_shown(path, root)):
            write = _write_one(path, text)
        on_write(write)
        writes.append(write)
    return tuple(writes)


def _write_one(path: Path, text: str) -> SkillWrite:
    """Both writes go in with one swap: a copy cut short inside its first line
    would no longer start with ``_OURS``, so no later run would refresh it.

    The file is read the way npm reads it: bytes that are not UTF-8 become
    U+FFFD instead of an error, so someone else's Latin-1 file is kept and a
    damaged copy of ours is refreshed. And as text, so line endings are not
    compared: git checks the skill out with CRLF on Windows
    (``core.autocrlf``, Git for Windows' default), whichever SDK wrote it,
    and that copy is ours and unchanged."""
    if path.exists():
        existing = path.read_text(encoding="utf-8", errors="replace")
        if not existing.startswith(_OURS):
            return SkillWrite(path, "kept")
        if existing == text:
            return SkillWrite(path, "unchanged")
        _atomic_write(path, text, encoding="utf-8")
        return SkillWrite(path, "updated")
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, text, encoding="utf-8")
    return SkillWrite(path, "wrote")


def _shown(path: Path, root: Path) -> Path:
    return path.relative_to(root) if path.is_relative_to(root) else path


def describe(write: SkillWrite, root: Path) -> str:
    """One line per file, in the voice of ``gjallar init``."""
    shown = _shown(write.path, root)
    if write.outcome == "kept":
        return f"  kept      {shown}  (not this skill — left untouched)"
    return f"  {write.outcome:<9} {shown}"


def cmd_skill(args: argparse.Namespace) -> int:
    try:
        if args.skill_cmd == "show":
            print(skill_text())
            return 0
        return _cmd_install(args)
    except SkillNotBundled as exc:
        print(f"  error: {exc}")
        return 1
    except WriteFailed as failure:
        return report_write_failure(failure)


def _cmd_install(args: argparse.Namespace) -> int:
    root = Path.home() if args.global_ else Path(args.dir or ".")
    targets: tuple[str, ...] = (args.only,) if args.only else SKILL_TARGETS
    where = "your home directory" if args.global_ else str(root)
    print(f"\n  gjallar skill — {SKILL_NAME} for Claude Code and Codex, in {where}\n")
    install_skill(root, targets, on_write=lambda write: print(describe(write, root)))
    print(
        "\n  From now on, asking Claude Code or Codex to put an agent on Gjallar "
        "loads it. `gjallar skill show` prints it for any other tool.\n"
    )
    return 0
