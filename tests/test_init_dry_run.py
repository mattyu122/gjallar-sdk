"""``gjallar init --dry-run`` reports what a real run would do, and creates
nothing on disk until it writes a file.

``--dry-run`` promises to report what would be written without writing it,
yet a dry run of ``--force-new`` or of a new ``--dir`` used to leave that
directory behind, empty: it was created before the dry-run check. A run that
stops before its first write, at the framework prompt, left one the same way.

The report named a character count as bytes, and said it would overwrite an
entry file that a run without ``--force`` keeps.
``typescript/tests/initDryRun.test.ts`` locks the same for npm; the npm
counterpart of the test that stops at the framework prompt is init.test.ts's
"exits 130 with scripting guidance when no answer can be read".
"""

from __future__ import annotations

import re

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


# The dry run's line for an entry file it would write: the path, then its size.
_WOULD_WRITE = re.compile(r"  --dry-run: would write (\S+) \((\d+) bytes\)\n")


@pytest.mark.parametrize(
    "flags",
    [
        pytest.param([], id="cwd"),
        pytest.param(["--force-new"], id="force-new"),
        pytest.param(["--dir", "x"], id="dir"),
        pytest.param(["--out", "deploy/agent.py"], id="nested-out"),
    ],
)
def test_dry_run_names_the_entry_file_a_real_run_writes_and_its_size(
    tmp_path, monkeypatch, capsys, flags
):
    """The size is the file's, in bytes. It used to be a count of characters,
    which falls short of a UTF-8 file that is not all ASCII."""
    monkeypatch.chdir(tmp_path)
    assert _init("--dry-run", "--framework", "custom", *flags) == 0
    reported = _WOULD_WRITE.search(capsys.readouterr().out)
    assert reported is not None

    assert _init("--framework", "custom", *flags) == 0
    written = (tmp_path / reported[1]).read_bytes()
    assert len(written) == int(reported[2])
    # What makes a character count wrong, so the case stays worth checking.
    assert not written.isascii()


def test_dry_run_keeps_an_entry_file_that_is_already_there(tmp_path, monkeypatch, capsys):
    """A run without ``--force`` keeps it, so the dry run must not say it
    would overwrite it."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gjallar_deploy.py").write_text("# my agent\n")
    assert _init("--dry-run", "--framework", "custom") == 0
    out = capsys.readouterr().out
    assert (
        "  --dry-run: would keep gjallar_deploy.py (already present; pass --force to overwrite it)\n"
        in out
    )
    assert "would overwrite" not in out


def test_dry_run_with_force_overwrites_an_entry_file_that_is_already_there(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gjallar_deploy.py").write_text("# my agent\n")
    assert _init("--dry-run", "--force", "--framework", "custom") == 0
    assert re.search(
        r"  --dry-run: would overwrite gjallar_deploy\.py \(\d+ bytes\)\n",
        capsys.readouterr().out,
    )


@pytest.mark.parametrize(
    ("flags", "where"),
    [
        pytest.param([], ".claude/skills and .agents/skills", id="cwd"),
        pytest.param(
            ["--force-new"], "old-bot/.claude/skills and old-bot/.agents/skills", id="force-new"
        ),
        pytest.param(["--dir", "x"], "x/.claude/skills and x/.agents/skills", id="dir"),
    ],
)
def test_dry_run_names_the_skill_directories_inside_the_target(
    tmp_path, monkeypatch, capsys, flags, where
):
    """Where a real run writes the skill: under the target, not the current
    directory. npm's line named the current directory's for every target."""
    monkeypatch.chdir(tmp_path)
    assert _init("--dry-run", "--framework", "custom", *flags) == 0
    line = f"  --dry-run: would write the gjallar-agent skill under {where}\n"
    assert line in capsys.readouterr().out
