"""The lines ``gjallar init`` prints, which npm prints the same.

pip is the source of truth for them; ``typescript/tests/initMessages.test.ts``
pins the same strings for npm. The next steps name each ecosystem's own
commands (``pip install``, ``python``) and the framework lists hold each
SDK's own keys; everything else here is one line in both SDKs.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import gjallar
from gjallar import cli
from gjallar.adapters import ADAPTER_TEMPLATES, SUPPORTED_FRAMEWORKS

BANNER = "\n  gjallar init — scaffold an agent\n\n"


def no_input_hint(framework: str) -> str:
    """What init prints once a prompt reads no answer, after the newline that
    ends the prompt's own line."""
    return (
        "\n"
        "  could not read an answer — pass the values as flags:\n"
        f'    gjallar init --name "My Agent" --framework {framework}\n'
        "\n"
    )


def _init(*argv: str) -> int:
    """``gjallar init`` through the real argparse parser."""
    return cli.main(["init", *argv])


def _run_init(cwd: Path, *argv: str, stdin: str) -> subprocess.CompletedProcess[str]:
    """``gjallar init`` in a new interpreter, so ``input()`` reads a real
    pipe, from the ``gjallar`` this suite imports."""
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(gjallar.__file__).resolve().parents[1]),
        "GJALLAR_NO_UPDATE_CHECK": "1",
        "NO_COLOR": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    return subprocess.run(
        [sys.executable, "-m", "gjallar", "init", *argv],
        cwd=cwd,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


@pytest.fixture
def in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


# --- banner and the deprecated --provider ------------------------------------


def test_banner(in_tmp, capsys):
    assert _init("--name", "A", "--framework", "custom") == 0
    assert capsys.readouterr().out.startswith(BANNER)


def test_provider_prints_one_deprecation_warning(in_tmp, capsys):
    assert _init("--name", "A", "--provider", "claude") == 0
    out = capsys.readouterr().out
    assert out.startswith(
        BANNER + "  warning: --provider is deprecated and will be removed in the next "
        "release; use --framework anthropic instead.\n"
    )


def test_provider_in_any_case_reaches_the_alias(in_tmp, capsys):
    """No argparse ``choices=``: it compared case-sensitively and answered
    with its own usage error, before init's own line could run."""
    assert _init("--name", "A", "--provider", "CLAUDE") == 0
    assert 'os.environ["ANTHROPIC_API_KEY"]' in (in_tmp / "gjallar_deploy.py").read_text()
    assert "use --framework anthropic instead." in capsys.readouterr().out


def test_unknown_provider_names_the_aliases_and_the_frameworks(in_tmp, capsys):
    assert _init("--name", "A", "--provider", "Bogus", "--dir", "x") == 1
    frameworks = "|".join(sorted(ADAPTER_TEMPLATES))
    assert capsys.readouterr().out == BANNER + (
        "  error: unknown provider 'Bogus'. use claude, custom, openai — or, better, "
        f"--framework <{frameworks}>.\n"
    )
    assert list(in_tmp.iterdir()) == []


def test_help_still_lists_the_provider_aliases(capsys):
    with pytest.raises(SystemExit):
        _init("--help")
    assert "--provider {claude,custom,openai}" in capsys.readouterr().out


def test_framework_and_provider_together_are_refused(in_tmp, capsys):
    assert _init("--name", "A", "--framework", "custom", "--provider", "claude") == 1
    assert capsys.readouterr().out == BANNER + (
        "  error: pass --framework only; --provider is a deprecated alias for it.\n"
    )
    assert list(in_tmp.iterdir()) == []


def test_an_unknown_framework_is_refused_before_the_name_is_asked(in_tmp, monkeypatch, capsys):
    def no_prompt(msg, default="", **kw):
        raise AssertionError(f"unexpected prompt: {msg}")

    monkeypatch.setattr(cli, "_prompt", no_prompt)
    assert _init("--framework", "bogus") == 1
    assert "  error: unknown framework 'bogus'." in capsys.readouterr().out


def test_yes_is_not_a_flag(in_tmp, capsys):
    """npm accepted ``--yes`` and ignored it, left over from the ``wrap``
    command merged into init in 0.23.0; neither SDK takes it now."""
    with pytest.raises(SystemExit) as exited:
        _init("--name", "A", "--framework", "custom", "--yes")
    assert exited.value.code == 2
    assert "unrecognized arguments: --yes" in capsys.readouterr().err
    assert list(in_tmp.iterdir()) == []


# --- the framework prompt and the detection hint ------------------------------


def test_the_framework_prompt_lists_the_choose_only_keys_sorted(in_tmp, monkeypatch):
    asked: list[str] = []

    def prompt(msg, default="", **kw):
        asked.append(msg)
        return default

    monkeypatch.setattr(cli, "_prompt", prompt)
    assert _init("--name", "A") == 0
    assert asked == ["Framework (anthropic/custom/openai/openrouter)"]


def test_the_framework_prompt_refuses_a_provider_alias(in_tmp, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_prompt", lambda msg, default="", **kw: "claude")
    assert _init("--name", "A") == 1
    assert "  error: unknown framework 'claude'." in capsys.readouterr().out
    assert not (in_tmp / "gjallar_deploy.py").exists()


def test_the_detection_hint_lists_every_framework_sorted(in_tmp, capsys):
    (in_tmp / "requirements.txt").write_text("crewai\n")
    assert _init("--name", "A") == 0
    frameworks = "|".join(sorted(SUPPORTED_FRAMEWORKS))
    assert (
        "  detected: crewai\n"
        f"  (override with: gjallar init --framework {frameworks})\n" in capsys.readouterr().out
    )


# --- a prompt with no answer to read ------------------------------------------


def test_piped_answers_are_read(tmp_path):
    result = _run_init(tmp_path, stdin="Piped Bot\ncustom\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "name='Piped Bot'" in (tmp_path / "gjallar_deploy.py").read_text()


def test_no_answer_to_the_name_prompt_prints_the_hint(tmp_path):
    result = _run_init(tmp_path, "--framework", "custom", stdin="")
    assert result.returncode == 130
    assert result.stdout == BANNER + "  Name [My Agent]: \n" + no_input_hint("custom")
    assert list(tmp_path.iterdir()) == []


def test_no_answer_to_the_framework_prompt_prints_the_hint(tmp_path):
    result = _run_init(tmp_path, "--name", "A", stdin="")
    assert result.returncode == 130
    assert result.stdout.endswith(
        "  Framework (anthropic/custom/openai/openrouter) [anthropic]: \n"
        + no_input_hint("anthropic")
    )
    assert list(tmp_path.iterdir()) == []


# --- the file lines -----------------------------------------------------------


def _file_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith(("  wrote ", "  kept "))]


def test_file_lines_name_the_target_directory(in_tmp, capsys):
    assert _init("--name", "A", "--framework", "custom", "--dir", "./x//y/") == 0
    out = capsys.readouterr().out
    assert _file_lines(out) == [
        "  wrote  x/y/gjallar_deploy.py",
        "  wrote  x/y/requirements.txt",
        "  wrote  x/y/Dockerfile",
        "  wrote  x/y/.env.example",
        "  wrote  x/y/.gitignore",
        # The skill's lines are named within the target.
        "  wrote     .claude/skills/gjallar-agent/SKILL.md",
        "  wrote     .agents/skills/gjallar-agent/SKILL.md",
    ]
    assert "\n  scaffolded x/y/\n  next:\n    1. cd x/y\n" in out


def test_a_kept_entry_file_is_named_within_the_target_path(in_tmp, capsys):
    assert _init("--name", "A", "--framework", "custom", "--force-new") == 0
    capsys.readouterr()
    assert _init("--name", "A", "--framework", "custom", "--force-new") == 0
    out = capsys.readouterr().out
    assert (
        "  kept   a/gjallar_deploy.py  (already present, left untouched)\n"
        "         pass --force to overwrite it, or --out to write elsewhere.\n" in out
    )
    # Each kept file says so on its own line, and nothing sums them up after.
    assert "kept existing" not in out


def test_the_output_ends_with_one_blank_line(in_tmp, capsys):
    assert _init("--name", "A", "--framework", "custom") == 0
    out = capsys.readouterr().out
    assert out.endswith("    6. gjallar publish <your https url> --email you@biz.com\n\n")
    assert "echo handler" not in out


def test_a_warning_sits_right_under_the_file_it_is_about(in_tmp, capsys):
    """npm: typescript/tests/initMessages.test.ts, for a package.json with no
    ``"type"``."""
    (in_tmp / "requirements.txt").write_bytes(b"caf\xe9\n")
    assert _init("--name", "A", "--framework", "custom") == 0
    assert (
        "  kept   requirements.txt  (already present, left untouched)\n"
        "  ⚠ requirements.txt is not UTF-8" in capsys.readouterr().out
    )


def test_a_failed_write_is_named_within_the_target_path(in_tmp, monkeypatch, capsys):
    """npm: init.test.ts, "a failed write"."""
    import errno
    import pathlib

    real_write_text = pathlib.Path.write_text

    def full_disk_at_the_dockerfile(self, *args, **kwargs):
        if self.name.startswith("Dockerfile"):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "write_text", full_disk_at_the_dockerfile)
    assert _init("--name", "A", "--framework", "custom", "--dir", "x") == 1
    assert "  error: could not write x/Dockerfile: No space left on device\n" in (
        capsys.readouterr().out
    )


# --- how a directory is named -------------------------------------------------

# The table typescript/tests/initMessages.test.ts pins for npm's
# ``pathlibForm``, which prints paths as pathlib does.
PATHLIB_FORMS = [
    ("", "."),
    (".", "."),
    ("./", "."),
    ("./x/", "x"),
    ("x//y", "x/y"),
    ("x/./y/", "x/y"),
    ("x/../y", "x/../y"),
    ("/abs/x/", "/abs/x"),
    ("/", "/"),
    ("//x", "//x"),
    ("///x", "/x"),
]


@pytest.mark.parametrize(("given", "shown"), PATHLIB_FORMS)
def test_pathlib_names_a_directory_as_npm_does(given, shown):
    from pathlib import PurePosixPath

    assert str(PurePosixPath(given)) == shown
