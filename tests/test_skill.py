"""``gjallar skill`` and the skill ``gjallar init`` writes.

The skill is the docs' coding-agent prompt as a ``SKILL.md`` Claude Code and
Codex load by themselves. What is pinned here: the bundled text is the
repository's single source (and the npm copy equals it), the installer
writes both coding agents' directories, refreshes only its own earlier copy,
and ``init`` writes it alongside the project files.
"""

from __future__ import annotations

import argparse
import pathlib
import re

import pytest

from gjallar import cli
from gjallar._skill_cmd import (
    SKILL_DIRS,
    SKILL_NAME,
    cmd_skill,
    install_skill,
    skill_path,
    skill_text,
)
from gjallar.adapters import ADAPTER_TEMPLATES

_REPO = pathlib.Path(__file__).resolve().parent.parent
_SOURCE = _REPO / "skills" / SKILL_NAME / "SKILL.md"
_NPM_COPY = _REPO / "typescript" / "skills" / SKILL_NAME / "SKILL.md"


def test_the_bundled_text_is_the_repository_skill():
    assert skill_text() == _SOURCE.read_text(encoding="utf-8")


def test_the_npm_copy_is_byte_identical():
    assert _NPM_COPY.read_text(encoding="utf-8") == _SOURCE.read_text(encoding="utf-8"), (
        "typescript/skills/ must equal skills/: cp -R skills/gjallar-agent typescript/skills/"
    )


def test_phase_4h_keeps_the_evaluator_the_scaffold_already_wrote():
    """Since 0.31.0 ``gjallar init`` writes eval_llm into every tool-running
    scaffold, and this skill ships beside it: in the wheel, in the npm
    tarball, and into the project ``init`` scaffolds. Told only "then pass
    eval_llm=...", a coding agent adds a second one — Python refuses to import
    the file (keyword argument repeated), a .ts file fails to compile
    (TS1117), a .js file silently drops the scaffold's. And ``gjallar verify``
    cannot tell it the ask's model is wrong: its probe is declined before the
    model is called.
    """
    text = _SOURCE.read_text(encoding="utf-8")
    step = " ".join(text[text.index("  h. Before routing a task") : text.index("PHASE 5")].split())

    assert "already wrote eval_llm=eval_llm_from(ask, actions)" in step
    assert "never add a second eval_llm" in step
    assert "gjallar verify cannot" in step
    # gjallar-web's docs test pins this literal on one line of the prompt.
    assert any("eval_llm=eval_llm_from(ask" in line for line in text.splitlines())


def test_frontmatter_names_the_skill_and_when_it_applies():
    text = skill_text()
    head, _, rest = text.partition("\n---\n")
    assert head.startswith("---\nname: gjallar-agent\ndescription: ")
    description = head.split("description: ", 1)[1]
    assert 0 < len(description) <= 1024
    assert re.match(r"^[a-z0-9-]{1,64}$", "gjallar-agent")
    # The website copies exactly what sits between the two markers.
    assert rest.count("<!-- prompt:start -->") == 1 and rest.count("<!-- prompt:end -->") == 1
    assert rest.index("<!-- prompt:start -->") < rest.index("<!-- prompt:end -->")


def test_install_writes_where_claude_code_and_codex_look(tmp_path):
    writes = install_skill(tmp_path)
    assert [w.outcome for w in writes] == ["wrote", "wrote"]
    assert {w.path for w in writes} == {
        tmp_path / ".claude" / "skills" / SKILL_NAME / "SKILL.md",
        tmp_path / ".agents" / "skills" / SKILL_NAME / "SKILL.md",
    }
    for write in writes:
        assert write.path.read_text(encoding="utf-8") == skill_text()


def test_install_refreshes_only_its_own_earlier_copy(tmp_path):
    install_skill(tmp_path)
    assert [w.outcome for w in install_skill(tmp_path)] == ["unchanged", "unchanged"]

    stale = skill_path(tmp_path, "claude")
    stale.write_text(skill_text().replace("PHASE 6", "PHASE 5"), encoding="utf-8")
    foreign = skill_path(tmp_path, "codex")
    foreign.write_text("---\nname: someone-elses-skill\n---\n", encoding="utf-8")

    outcomes = {w.path: w.outcome for w in install_skill(tmp_path)}
    assert outcomes[stale] == "updated" and stale.read_text(encoding="utf-8") == skill_text()
    assert outcomes[foreign] == "kept"
    assert foreign.read_text(encoding="utf-8").startswith("---\nname: someone-elses-skill")


# Latin-1: a lone 0xe9 is not UTF-8.
_NOT_UTF8 = b"notes caf\xe9\n"
_KEPT_CLAUDE = (
    "  kept      .claude/skills/gjallar-agent/SKILL.md  (not this skill — left untouched)\n"
)


def _plant(root: pathlib.Path, content: bytes) -> pathlib.Path:
    path = skill_path(root, "claude")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    return path


def test_cli_skill_install_keeps_a_file_that_is_not_utf8(tmp_path, capsys):
    """Someone else's SKILL.md in Latin-1 is not ours: kept, byte for byte.
    npm keeps it the same way (typescript/tests/skill.test.ts)."""
    planted = _plant(tmp_path, _NOT_UTF8)
    assert cli.main(["skill", "install", "--dir", str(tmp_path)]) == 0
    assert _KEPT_CLAUDE in capsys.readouterr().out
    assert planted.read_bytes() == _NOT_UTF8


def test_init_keeps_a_skill_file_that_is_not_utf8(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    planted = _plant(tmp_path, _NOT_UTF8)
    assert _init(tmp_path) == 0
    assert _KEPT_CLAUDE in capsys.readouterr().out
    assert planted.read_bytes() == _NOT_UTF8


def test_install_refreshes_its_own_copy_that_holds_bytes_that_are_not_utf8(tmp_path):
    """It still opens with our frontmatter, so it is an earlier copy of ours,
    damaged: refreshed, as npm refreshes it."""
    planted = _plant(tmp_path, skill_text().encode("utf-8") + _NOT_UTF8)
    outcomes = {w.path: w.outcome for w in install_skill(tmp_path)}
    assert outcomes[planted] == "updated"
    assert planted.read_text(encoding="utf-8") == skill_text()


def test_install_knows_the_copy_it_wrote_on_windows(tmp_path):
    """Text writes use the platform's line endings, so on Windows the skill
    lands with CRLF. Read back as text they are \\n again and the re-run sees
    its own copy; compared as raw bytes it would be kept as someone else's and
    never refreshed."""
    planted = _plant(tmp_path, skill_text().replace("\n", "\r\n").encode("utf-8"))
    outcomes = {w.path: w.outcome for w in install_skill(tmp_path)}
    assert outcomes[planted] == "unchanged"


def _init(tmp_path, *extra: str) -> int:
    framework = sorted(ADAPTER_TEMPLATES)[0]
    return cli.main(
        [
            "init",
            "--name",
            "Skill Agent",
            "--description",
            "d",
            "--capabilities",
            "a",
            "--industry",
            "i",
            "--framework",
            framework,
            "--dir",
            str(tmp_path),
            *extra,
        ]
    )


def test_init_writes_the_skill_next_to_the_project_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert _init(tmp_path) == 0
    for target, sub in SKILL_DIRS.items():
        assert (tmp_path / sub / SKILL_NAME / "SKILL.md").is_file(), target


def test_init_dry_run_names_the_skill_and_writes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert _init(tmp_path, "--dry-run") == 0
    assert "would write the gjallar-agent skill" in capsys.readouterr().out
    assert not (tmp_path / ".claude").exists() and not (tmp_path / ".agents").exists()


def test_cli_skill_install_global_writes_the_home_directory(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pathlib.Path, "home", staticmethod(lambda: tmp_path))
    assert cli.main(["skill", "install", "--global"]) == 0
    out = capsys.readouterr().out
    assert "your home directory" in out and "wrote" in out
    assert (tmp_path / ".claude" / "skills" / SKILL_NAME / "SKILL.md").is_file()
    assert (tmp_path / ".agents" / "skills" / SKILL_NAME / "SKILL.md").is_file()


def test_cli_skill_install_only_one_target(tmp_path):
    assert cli.main(["skill", "install", "--dir", str(tmp_path), "--only", "codex"]) == 0
    assert (tmp_path / ".agents" / "skills" / SKILL_NAME / "SKILL.md").is_file()
    assert not (tmp_path / ".claude").exists()


def test_cli_skill_install_reports_the_write_that_landed_before_one_failed(tmp_path, capsys):
    """A file sits where Codex's directory goes, so the second write fails.
    The first landed and is reported before the failure, which names its file.
    npm prints the same (typescript/tests/skill.test.ts)."""
    (tmp_path / ".agents").write_text("not a directory\n")
    assert cli.main(["skill", "install", "--dir", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    wrote = out.index("  wrote     .claude/skills/gjallar-agent/SKILL.md\n")
    failed = out.index(
        "  error: could not write .agents/skills/gjallar-agent/SKILL.md: Not a directory\n"
    )
    assert wrote < failed


def test_init_reports_the_skill_write_that_landed_before_one_failed(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".agents").write_text("not a directory\n")
    assert _init(tmp_path) == 1
    out = capsys.readouterr().out
    wrote = out.index("  wrote     .claude/skills/gjallar-agent/SKILL.md\n")
    failed = out.index(
        "  error: could not write .agents/skills/gjallar-agent/SKILL.md: Not a directory\n"
    )
    assert wrote < failed


def test_cli_skill_show_prints_the_skill(capsys):
    assert cmd_skill(argparse.Namespace(skill_cmd="show")) == 0
    assert capsys.readouterr().out.strip() == skill_text().strip()


def test_skill_needs_a_subcommand():
    with pytest.raises(SystemExit) as exc:
        cli.main(["skill"])
    assert exc.value.code == 2
