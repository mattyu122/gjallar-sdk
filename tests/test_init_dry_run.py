"""``gjallar init`` creates nothing on disk until it writes a file.

``--dry-run`` promises to report what would be written without writing it,
yet a dry run of ``--force-new`` or of a new ``--dir`` used to leave that
directory behind, empty: it was created before the dry-run check. A run that
stops before its first write, at the framework prompt, left one the same way.
``typescript/tests/initDryRun.test.ts`` locks the same for npm; the npm
counterpart of the last test is init.test.ts's "exits 130 with scripting
guidance when there is no TTY".
"""

from __future__ import annotations

import pytest

from gjallar import cli

# The two ways to name a target that does not exist yet, with the entry-file
# path the dry-run report names for each.
NEW_TARGETS = [
    pytest.param(["--force-new"], "old-bot/gjallar_deploy.py", id="force-new"),
    pytest.param(["--dir", "some/new/path"], "some/new/path/gjallar_deploy.py", id="new-dir"),
]


def _init(*argv: str) -> int:
    """Run ``gjallar init`` through the real argparse parser."""
    return cli.main(["init", "--name", "Old Bot", *argv])


@pytest.mark.parametrize(("target_flags", "entry"), NEW_TARGETS)
def test_dry_run_creates_no_directory(tmp_path, monkeypatch, capsys, target_flags, entry):
    monkeypatch.chdir(tmp_path)
    assert _init("--dry-run", "--framework", "custom", *target_flags) == 0
    assert f"--dry-run: would write {entry}" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("target_flags", "entry"), NEW_TARGETS)
def test_dry_run_without_a_framework_still_creates_nothing(
    tmp_path, monkeypatch, capsys, target_flags, entry
):
    """Without ``--framework``, detection reads the target before the prompt,
    so it has to cope with a directory that is not there rather than have it
    created to look inside."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_prompt", lambda msg, default="", **kw: default)
    assert _init("--dry-run", *target_flags) == 0
    assert f"--dry-run: would write {entry}" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def test_init_that_stops_at_the_framework_prompt_creates_nothing(tmp_path, monkeypatch):
    """No answer to the framework prompt: init exits 130 before its first
    write, so it must not leave the target directory behind either."""
    monkeypatch.chdir(tmp_path)

    def _no_stdin(_prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", _no_stdin)
    with pytest.raises(SystemExit) as exited:
        _init("--dir", "x")
    assert exited.value.code == 130
    assert list(tmp_path.iterdir()) == []
