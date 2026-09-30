"""``gjallar init`` refuses a target that exists and is not a directory.

pip crashed there with a ``NotADirectoryError`` traceback, from looking for
an existing project inside a file. npm's dry run reported success, and its
real run failed only at its mkdir, after the framework prompt. Both now print
one error line and exit 1 as soon as the target is known: after the name,
which ``--force-new`` names it after, and before the framework prompt and the
dry-run report. ``typescript/tests/initFileTarget.test.ts`` locks the same
for npm.
"""

from __future__ import annotations

import pytest

from gjallar import cli

# The two ways to name a target, and the path each one resolves to.
FILE_TARGETS = [
    pytest.param(["--dir", "somefile"], "somefile", id="dir"),
    pytest.param(["--force-new"], "old-bot", id="force-new"),
]
MODES = [pytest.param([], id="real-run"), pytest.param(["--dry-run"], id="dry-run")]


@pytest.fixture(autouse=True)
def _forbid_prompts(monkeypatch):
    """Every case here is refused before init asks anything."""

    def _prompt(msg: str, default: str = "", **_kw: object) -> str:
        raise AssertionError(f"unexpected prompt: {msg}")

    monkeypatch.setattr(cli, "_prompt", _prompt)


def _init(*argv: str) -> int:
    """Run ``gjallar init`` through the real argparse parser."""
    return cli.main(["init", "--name", "Old Bot", *argv])


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("target_flags", "target"), FILE_TARGETS)
def test_init_refuses_a_file_target(tmp_path, monkeypatch, capsys, target_flags, target, mode):
    monkeypatch.chdir(tmp_path)
    (tmp_path / target).write_text("keep me\n")

    assert _init("--framework", "custom", *target_flags, *mode) == 1

    out = capsys.readouterr().out
    assert f"  error: {target} exists and is not a directory.\n" in out
    assert "--dry-run:" not in out
    assert [p.name for p in tmp_path.iterdir()] == [target]
    assert (tmp_path / target).read_text() == "keep me\n"


@pytest.mark.parametrize("mode", MODES)
def test_init_refuses_a_file_target_before_the_framework_prompt(
    tmp_path, monkeypatch, capsys, mode
):
    """Without ``--framework`` the next step would be the prompt, which an
    operator should not have to answer for a run that cannot succeed."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "somefile").write_text("keep me\n")

    assert _init("--dir", "somefile", *mode) == 1
    assert "  error: somefile exists and is not a directory.\n" in capsys.readouterr().out


@pytest.mark.parametrize(("target_flags", "target"), FILE_TARGETS)
def test_without_a_name_only_the_name_is_asked_before_the_refusal(
    tmp_path, monkeypatch, capsys, target_flags, target
):
    """``--force-new`` names its target after the agent, so the name comes
    first; nothing after it is asked. npm: initFileTarget.test.ts."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / target).write_text("keep me\n")
    asked: list[str] = []

    def _prompt(msg: str, default: str = "", **_kw: object) -> str:
        asked.append(msg)
        return "Old Bot"

    monkeypatch.setattr(cli, "_prompt", _prompt)
    assert cli.main(["init", *target_flags]) == 1
    assert asked == ["Name"]
    assert f"  error: {target} exists and is not a directory.\n" in capsys.readouterr().out
