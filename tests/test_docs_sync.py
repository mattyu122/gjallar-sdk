"""Lock the human-facing framework tables to ``ADAPTER_TEMPLATES``.

The README ships verbatim as the PyPI long description (``readme =
"README.md"`` in pyproject.toml), and its "Supported frameworks" table was
hand-maintained: the ``http`` row survived ten releases after the target was
removed in 0.9.0, while four newer templates never got a row at all. These
tests parse the first-column ``--framework`` keys out of the README table and
the wrap guide's detection table and require them to equal the registry's
keys, in registry order — so adding, removing, or reordering a template
without updating the docs fails the suite instead of shipping stale docs.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from gjallar.adapters import SUPPORTED_FRAMEWORKS

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# (file, the literal line immediately preceding the table to lock)
_DOC_TABLES = [
    pytest.param(
        _REPO_ROOT / "README.md",
        "Supported frameworks (`--framework`):",
        id="readme",
    ),
    pytest.param(
        _REPO_ROOT / "docs" / "guides" / "07-existing-agents.md",
        "| `--framework` | Detected from |",
        id="existing-agents-guide",
    ),
]

_ROW_KEY_RE = re.compile(r"\|\s*`([a-z0-9-]+)`\s*\|")


def _table_keys_after(path: pathlib.Path, anchor: str) -> list[str]:
    """First-column backticked keys of the markdown table following *anchor*.

    Skips any non-table lines (blank lines, HTML comments, the header and
    separator rows) between the anchor and the first key row, then stops at
    the first non-table line once rows have started.
    """
    text = path.read_text(encoding="utf-8")
    assert anchor in text, f"anchor line missing from {path.name}: {anchor!r}"
    keys: list[str] = []
    for line in text.split(anchor, 1)[1].splitlines():
        match = _ROW_KEY_RE.match(line)
        if match:
            keys.append(match.group(1))
        elif keys and not line.strip().startswith("|"):
            break
    return keys


@pytest.mark.parametrize(("path", "anchor"), _DOC_TABLES)
def test_framework_table_matches_registry(path, anchor):
    assert _table_keys_after(path, anchor) == list(SUPPORTED_FRAMEWORKS)


# --- the coding-agent skill ---------------------------------------------------
# ``skills/gjallar-agent/SKILL.md`` is the website's "hand it to your coding
# agent" prompt, installable into Claude Code or Codex. It must name the
# missing-detail contract by the names this package actually exports, or a
# developer's agent is told to call something that does not exist.

_SKILL = _REPO_ROOT / "skills" / "gjallar-agent" / "SKILL.md"


def test_skill_names_the_missing_detail_contract_the_sdk_exports():
    import gjallar
    from gjallar import NEED_INPUT_TOOL_NAME

    # The marker is not a root export in either package (typescript/src/index.ts
    # leaves it in needs.ts as well); the tool name is one since 0.29.1.
    from gjallar.needs import NEED_MARKER

    text = _SKILL.read_text(encoding="utf-8")
    assert text.startswith("---\nname: gjallar-agent\ndescription: "), "Agent Skills frontmatter"
    for exported in ("need_input(", "need_input_tool()", "auto_needs=True", 'ctx.answer("city")'):
        assert exported in text, exported
    for typescript in ("needInput(", "autoNeeds: true", 'answerFor(ctx, "city")'):
        assert typescript in text, typescript
    assert NEED_INPUT_TOOL_NAME in text
    assert NEED_MARKER.strip() in text
    assert callable(gjallar.need_input) and callable(gjallar.need_input_tool)
