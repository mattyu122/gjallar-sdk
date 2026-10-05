"""Tests for the `gjallar` CLI — init scaffold, verify, login/logout, spec, publish."""

from __future__ import annotations

import argparse
import ast
import codecs
import errno
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import UUID

import httpx
import pytest

from gjallar import cli
from gjallar import telemetry as telemetry_mod
from gjallar.cli import (
    _AGENT_IMPORT_FALLBACK_BLOCKS,
    _ensure_login,
    _err,
    _hint,
    _ok,
    _render_agent_import_block,
    _strip_ansi,
    _warn,
    cmd_init,
    cmd_login,
    cmd_logout,
)

# ---------------------------------------------------------------------------
# python -m gjallar entry point
# ---------------------------------------------------------------------------
#
# Why this matters: ``pip install gjallar`` writes the CLI shim
# (``gjallar``) into the active venv's ``bin/``. The moment the operator
# deactivates the venv — or moves to a different shell — the shim
# disappears from PATH and they hit ``zsh: command not found: gjallar``.
# ``python -m gjallar`` is the PATH-independent escape hatch, works
# anywhere the package is importable. Anti-regression: do NOT remove
# ``__main__.py`` without a replacement.


def test_gjallar_spec_prints_ahp_spec(capsys):
    """``gjallar spec`` must print the bundled Gjallar spec markdown so
    operators implementing Gjallar in a non-Python language have an offline
    reference. Anti-regression: do NOT remove the bundled
    ``GJALLAR-spec.md`` resource from the wheel without a replacement
    discovery mechanism.
    """
    from gjallar._spec_cmd import cmd_spec

    rc = cmd_spec(argparse.Namespace())
    out = capsys.readouterr().out

    assert rc == 0
    # The spec is markdown — verify the canonical headings + key route
    # paths appear so we know the content (not just an empty file) made
    # it into the install.
    assert "Gjallar Protocol — Specification" in out
    assert "/.well-known/gjallar.json" in out
    assert "POST /a2a" in out
    assert "message/send" in out
    assert "-32601" in out
    # Reference implementations must be included — Go + Node.
    assert "func main()" in out
    assert "http.createServer" in out


def test_framework_http_removed_helpful_error(capsys):
    """``--framework http`` was removed in 0.9.0. Anyone
    still invoking it gets a migration-specific error message (NOT just
    the generic "unknown framework" boilerplate), so operators landing
    here from old docs / tutorials / muscle memory understand WHAT
    happened and where to go next.

    Anti-regression: do NOT drop ``http`` from
    ``_retired_frameworks.RETIRED_FRAMEWORKS`` or the retired-key check in
    ``_validate_framework_flag``. The helpful error is the migration story
    for the foreseeable future; tests/test_retired_frameworks.py drives the
    same message through the real parser.
    """

    from gjallar.cli import _validate_framework_flag

    rc = _validate_framework_flag("http")
    out = capsys.readouterr().out

    # Returns exit code 1 — the framework is gone.
    assert rc == 1
    # The error must surface the three migration paths AND the guide.
    assert "removed in 0.9.0" in out
    assert "Mount Gjallar routes" in out
    assert "Implement the Gjallar spec" in out
    assert "GJALLAR-migration-http-shim.md" in out
    # ``http`` MUST be absent from the supported-frameworks list shown
    # in the third migration path.
    list_section = out.split("framework-native template")[1]
    assert " http " not in list_section and "<http>" not in list_section


def test_framework_openai_assistants_retired_helpful_error(capsys):
    """``--framework openai-assistants`` was retired in 0.31.0.

    OpenAI shut the Assistants API down on 2026-08-26 (/v1/threads answers
    404), so the template scaffolded an agent whose every task failed. Like
    ``http``, the flag gets a what-to-do-instead error, not "unknown
    framework": the Agents SDK is OpenAI's successor for tool-running agents.
    """
    from gjallar.adapters import ADAPTER_TEMPLATES, SUPPORTED_FRAMEWORKS
    from gjallar.cli import _validate_framework_flag

    rc = _validate_framework_flag("openai-assistants")
    out = capsys.readouterr().out

    assert rc == 1
    assert "--framework openai-assistants was removed" in out
    assert "2026-08-26" in out
    assert "--framework openai-agents" in out
    assert "openai-assistants" not in SUPPORTED_FRAMEWORKS
    assert "openai-assistants" not in ADAPTER_TEMPLATES


def test_cmd_init_refuses_a_project_on_the_retired_assistants_api(tmp_path, monkeypatch, capsys):
    """A project still calling ``beta.threads`` is told why, not handed the
    blank ``custom`` template as though nothing were detected."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    (tmp_path / "assistant.py").write_text(
        "from openai import AsyncOpenAI\nthread = await AsyncOpenAI().beta.threads.create()\n"
    )
    args = _args(
        name="X", description="Y", capabilities="", framework=None, provider=None, dir=None
    )

    assert cli.cmd_init(args) == 1
    out = capsys.readouterr().out
    assert "2026-08-26" in out
    assert "assistant.py:2" in out  # the dead call, by file and line
    assert "--framework openai-agents" in out
    assert not (tmp_path / "gjallar_deploy.py").exists()


def test_supported_frameworks_does_not_include_http():
    """0.9.0 dropped ``http`` from ``SUPPORTED_FRAMEWORKS``. ``init``
    renders from ADAPTER_TEMPLATES, so leaking ``http`` back in would
    silently reactivate the removed flag."""
    from gjallar.adapters import ADAPTER_TEMPLATES, SUPPORTED_FRAMEWORKS

    assert "http" not in SUPPORTED_FRAMEWORKS
    assert "http" not in ADAPTER_TEMPLATES


def test_python_dash_m_gjallar_runs_cli():
    """``python -m gjallar --help`` must work — it's the fallback
    path when the ``gjallar`` console-script shim isn't on PATH.
    """
    import subprocess

    result = subprocess.run(
        [sys.executable, "-m", "gjallar", "--help"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (
        f"`python -m gjallar --help` failed (stderr: {result.stderr.strip()})"
    )
    # Same surface as the ``gjallar`` shim — the help text should list
    # the subcommands an operator expects.
    out = result.stdout
    assert "gjallar" in out.lower()
    for subcmd in ("login", "logout", "init", "verify", "spec", "publish"):
        assert subcmd in out, f"`{subcmd}` subcommand missing from --help"


# ---------------------------------------------------------------------------
# slug + scaffold shape
# ---------------------------------------------------------------------------


def test_slug_normalizes_name():
    assert cli._slug("Bella Italia") == "bella-italia"
    assert cli._slug("Mario's Barbershop!") == "mario-s-barbershop"
    assert cli._slug("") == "agent"


# ---------------------------------------------------------------------------
# init — the entry file, plus the project files
# ---------------------------------------------------------------------------
# 0.22.0 unified the two scaffolds and 0.23.0 removed the second name.
# ``init`` renders ``gjallar_deploy.py`` through
# ``adapters.render_adapter_source`` and adds the project files around it
# (tests/test_scaffold.py covers what it writes). The tests here pin what is
# specific to the command wiring: the ``--provider`` alias, the
# additive/idempotent file handling, detection reuse, and the TODO
# placeholders.

_PROJECT_FILES = (
    "requirements.txt",
    "Dockerfile",
    ".env.example",
    ".gitignore",
)


def test_cmd_init_scaffolds_anthropic_via_the_deprecated_provider_alias(
    tmp_path,
    monkeypatch,
    capsys,
):
    monkeypatch.chdir(tmp_path)
    args = _args(
        name="Bella Italia",
        description="Italian restaurant",
        capabilities="reservations,menu",
        provider="claude",
        dir="bella-italia",
    )
    code = cli.cmd_init(args)
    assert code == 0
    target = tmp_path / "bella-italia"
    assert target.is_dir()
    entry = (target / "gjallar_deploy.py").read_text()
    assert "from gjallar import Action, claude, define_agent" in entry
    assert "name='Bella Italia'" in entry
    # The first capability is promoted to a full Action, the rest render as
    # routable ids.
    assert "id='reservations'" in entry
    assert "'menu'," in entry
    for f in _PROJECT_FILES:
        assert (target / f).exists(), f"missing {f}"
    assert not (target / "main.py").exists(), "init no longer writes a second entry file"
    # ``--provider`` is an alias for one release and says so, once.
    out = capsys.readouterr().out
    assert out.count("--provider is deprecated") == 1
    assert "--framework anthropic" in out
    # 0.8.0a4: we no longer ship host-specific configs in the default
    # scaffold. fly.toml / render.yaml / railway.json bias the operator
    # into one host; operators who want them run the host's own init
    # against the container themselves. Regression guard so a future
    # contributor doesn't quietly re-add a host config.
    assert not (target / "fly.toml").exists(), (
        "fly.toml must not ship by default — see _init_cmd.py comment"
    )
    # 0.8.0a4: scaffold reads $PORT so PaaS hosts (Render / Railway /
    # Cloud Run / Heroku) work out-of-the-box. Without this, those hosts
    # inject $PORT and the app fails to bind because the entry file listens
    # on the hardcoded 8080. Regression guard.
    assert 'os.environ.get("PORT"' in entry, (
        "the entry file must respect $PORT for PaaS hosts that inject it"
    )


def test_cmd_init_framework_anthropic_writes_the_claude_brain(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    args = _args(name="X", description="Y", capabilities="", framework="anthropic", dir="x")
    assert cli.cmd_init(args) == 0
    entry = (tmp_path / "x" / "gjallar_deploy.py").read_text()
    assert "handler = claude(" in entry
    assert 'os.environ["ANTHROPIC_API_KEY"]' in entry
    assert "brain=handler" in entry
    assert "deprecated" not in capsys.readouterr().out


def test_cmd_init_openai_template_imports_openai(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = _args(name="X", description="Y", capabilities="", framework="openai", dir="x")
    assert cli.cmd_init(args) == 0
    entry = (tmp_path / "x" / "gjallar_deploy.py").read_text()
    assert "from gjallar import Action, define_agent, openai" in entry
    assert 'os.environ["OPENAI_API_KEY"]' in entry


@pytest.mark.parametrize("framework", ["anthropic", "openai", "openrouter"])
def test_cmd_init_marks_the_system_prompt_as_a_todo(tmp_path, monkeypatch, framework):
    """The scaffold's own docstring promises that any value starting with
    ``TODO:`` still needs the operator's attention. Until 0.20.0 the system
    prompt — the one field that shapes every single response — shipped as a
    finished-looking ``"You are X."`` and was therefore the one field the
    promise did not cover. It is now the same TypeScript ports emit."""
    monkeypatch.chdir(tmp_path)
    args = _args(name="Bella", description="Y", capabilities="", framework=framework, dir="x")
    assert cli.cmd_init(args) == 0
    entry = (tmp_path / "x" / "gjallar_deploy.py").read_text()
    # repr() picks double quotes here because of the apostrophe in "agent's".
    assert 'system="TODO: You are Bella. Add 2-3 sentences' in entry
    assert "TODO:" in entry
    ast.parse(entry)


def test_cmd_init_system_flag_lands_on_the_provider_backed_brain(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = _args(
        name="Bella",
        description="Y",
        capabilities="",
        framework="anthropic",
        dir="x",
        system="You book tables. Never quote prices.",
    )
    assert cli.cmd_init(args) == 0
    entry = (tmp_path / "x" / "gjallar_deploy.py").read_text()
    assert "system='You book tables. Never quote prices.'" in entry


def test_cmd_init_custom_template_has_handler_stub(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = _args(name="X", description="Y", capabilities="", framework="custom", dir="x")
    assert cli.cmd_init(args) == 0
    entry = (tmp_path / "x" / "gjallar_deploy.py").read_text()
    assert "async def handler" in entry


def test_cmd_init_rejects_unknown_provider(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    args = _args(name="X", description="Y", capabilities="", provider="bogus", dir="x")
    assert cli.cmd_init(args) == 1
    out = capsys.readouterr().out
    assert "unknown provider" in out
    assert not (tmp_path / "x" / "gjallar_deploy.py").exists()


def test_cmd_init_rejects_unknown_framework(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    args = _args(name="X", description="Y", capabilities="", framework="bogus", dir="x")
    assert cli.cmd_init(args) == 1
    assert "unknown framework" in capsys.readouterr().out


def test_cmd_init_rejects_provider_and_framework_together(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    args = _args(
        name="X",
        description="Y",
        capabilities="",
        framework="custom",
        provider="claude",
        dir="x",
    )
    assert cli.cmd_init(args) == 1
    assert "--provider is a deprecated alias" in capsys.readouterr().out


def test_cmd_init_accepts_any_table_key_as_framework(tmp_path, monkeypatch):
    """``--framework`` is not limited to the old provider trio: every
    ADAPTER_TEMPLATES key works, and each writes that template's entry file."""
    from gjallar.adapters import SUPPORTED_FRAMEWORKS

    monkeypatch.chdir(tmp_path)
    for framework in SUPPORTED_FRAMEWORKS:
        args = _args(
            name="X", description="Y", capabilities="a", framework=framework, dir=framework
        )
        assert cli.cmd_init(args) == 0, framework
        ast.parse((tmp_path / framework / "gjallar_deploy.py").read_text())


def test_cmd_init_defaults_to_cwd_when_no_dir_flag(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = _args(
        name="My Agent",
        description="test",
        capabilities="x",
        framework="custom",
        dir=None,
    )
    assert cli.cmd_init(args) == 0
    assert (tmp_path / "gjallar_deploy.py").exists()
    assert (tmp_path / "requirements.txt").exists()
    assert not (tmp_path / "my-agent").exists()


def test_cmd_init_ignores_hidden_files_when_choosing_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("venv/\n")
    args = _args(
        name="X",
        description="something",
        capabilities="x",
        framework="custom",
        dir=None,
    )
    assert cli.cmd_init(args) == 0
    assert (tmp_path / "gjallar_deploy.py").exists()
    assert (tmp_path / ".git").exists()
    # An existing dotfile is kept, not replaced by the scaffold's own.
    assert (tmp_path / ".gitignore").read_text() == "venv/\n"


def test_cmd_init_with_force_new_scaffolds_into_subdir_when_cwd_has_code(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "existing.py").write_text("# not ours\n")
    args = _args(
        name="New Agent",
        description="something",
        capabilities="x",
        framework="custom",
        dir=None,
        force_new=True,
    )
    assert cli.cmd_init(args) == 0
    assert (tmp_path / "new-agent" / "gjallar_deploy.py").exists()
    assert not (tmp_path / "gjallar_deploy.py").exists()
    assert (tmp_path / "existing.py").read_text() == "# not ours\n"


def test_cmd_init_adds_to_a_nonempty_dir_without_clobbering(tmp_path, monkeypatch, capsys):
    """init is additive: a target that already has files gets the missing
    Gjallar files next to them and nothing of the operator's is touched.
    (Until 0.22.0 this case refused with "not empty".)"""
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "x"
    target.mkdir()
    (target / "existing.txt").write_text("do not overwrite")
    (target / "README.md").write_text("# theirs\n")
    args = _args(name="X", description="Y", capabilities="", provider="claude", dir="x")
    assert cli.cmd_init(args) == 0
    assert (target / "existing.txt").read_text() == "do not overwrite"
    assert (target / "README.md").read_text() == "# theirs\n"
    assert (target / "gjallar_deploy.py").exists()
    assert (target / "Dockerfile").exists()
    # Their README is untouched because no README is written at all now.
    assert "README.md" not in capsys.readouterr().out


def test_cmd_init_never_overwrites_an_existing_entry_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    args = _args(name="X", description="Y", capabilities="", framework="custom", dir=None)
    assert cli.cmd_init(args) == 0
    (tmp_path / "gjallar_deploy.py").write_text("# edited by hand\n")
    assert cli.cmd_init(args) == 0
    assert (tmp_path / "gjallar_deploy.py").read_text() == "# edited by hand\n"
    assert "kept   gjallar_deploy.py" in capsys.readouterr().out


def test_cmd_init_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = _args(name="X", description="Y", capabilities="a", framework="custom", dir=None)
    assert cli.cmd_init(args) == 0
    first = {f.name: f.read_bytes() for f in tmp_path.iterdir() if f.is_file()}
    assert cli.cmd_init(args) == 0
    second = {f.name: f.read_bytes() for f in tmp_path.iterdir() if f.is_file()}
    assert first == second


def test_cmd_init_appends_gjallar_to_an_existing_requirements(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("httpx>=0.27\n")
    args = _args(name="X", description="Y", capabilities="", framework="custom", dir=None)
    assert cli.cmd_init(args) == 0
    reqs = (tmp_path / "requirements.txt").read_text()
    assert reqs.startswith("httpx>=0.27\n")
    assert "gjallar" in reqs.splitlines()


def test_cmd_init_reports_a_requirements_txt_it_added_to_as_updated(tmp_path, monkeypatch, capsys):
    """The operator's requirements.txt gains a line, so its line says
    ``updated`` — not "kept ... left untouched", which it said while the file
    was being edited. npm says ``updated`` for the package.json and .gitignore
    it adds to (typescript/tests/init.test.ts)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("httpx>=0.27\n")
    args = _args(name="X", description="Y", capabilities="", framework="custom", dir=None)
    assert cli.cmd_init(args) == 0
    out = capsys.readouterr().out
    assert "  updated requirements.txt\n" in out
    assert "kept   requirements.txt" not in out


def test_cmd_init_keeps_a_requirements_txt_that_already_lists_gjallar(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("gjallar>=0.1\n")
    args = _args(name="X", description="Y", capabilities="", framework="custom", dir=None)
    assert cli.cmd_init(args) == 0
    out = capsys.readouterr().out
    assert "  kept   requirements.txt  (already present, left untouched)\n" in out
    assert "updated requirements.txt" not in out


def test_cmd_init_does_not_promise_an_existing_project_is_unchanged(tmp_path, monkeypatch, capsys):
    """A non-empty requirements.txt marks an existing project, and init then
    adds gjallar to that very file: the header must not say nothing already
    there is changed. npm prints the same second line."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("httpx>=0.27\n")
    args = _args(name="X", description="Y", capabilities="", framework="custom", dir=None)
    assert cli.cmd_init(args) == 0
    out = capsys.readouterr().out
    assert "existing Python project detected" in out
    assert "nothing that is already there is changed" not in out
    assert "  Gjallar files next to it. Each line below says what happened to one file.\n" in out


def test_cmd_init_creates_requirements_with_the_extra_deps_of_the_framework(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = _args(name="X", description="Y", capabilities="", framework="langgraph", dir=None)
    assert cli.cmd_init(args) == 0
    lines = (tmp_path / "requirements.txt").read_text().splitlines()
    assert lines[0].startswith("gjallar>=")
    assert "langgraph" in lines


def test_cmd_init_auto_detects_the_framework(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("langgraph>=0.2\n")
    args = _args(
        name="X", description="Y", capabilities="", framework=None, provider=None, dir=None
    )
    assert cli.cmd_init(args) == 0
    out = capsys.readouterr().out
    assert "detected: langgraph" in out
    assert "gjallar init --framework" in out
    # The hint must spell a command that still exists.
    assert "gjallar wrap" not in out
    assert "LangGraph" in (tmp_path / "gjallar_deploy.py").read_text()


def test_cmd_init_refuses_to_guess_on_ambiguous_detection(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("google-adk>=0.2\nlanggraph>=0.2\n")
    args = _args(
        name="X", description="Y", capabilities="", framework=None, provider=None, dir=None
    )
    assert cli.cmd_init(args) == 1
    assert "multiple frameworks detected" in capsys.readouterr().out
    assert not (tmp_path / "gjallar_deploy.py").exists()


def test_cmd_init_prompts_for_framework_with_the_old_default_when_nothing_detected(
    tmp_path,
    monkeypatch,
):
    """Empty directory, no flags: the operator is asked which template to
    write, and Enter gives what ``--provider claude`` used to give."""
    monkeypatch.chdir(tmp_path)
    prompts: list[tuple[str, str]] = []

    def fake_prompt(msg: str, default: str = "", **kwargs):
        prompts.append((msg, default))
        return default

    monkeypatch.setattr(cli, "_prompt", fake_prompt)
    args = _args(
        name="X", description="Y", capabilities="", framework=None, provider=None, dir=None
    )
    assert cli.cmd_init(args) == 0
    framework_prompts = [(m, d) for m, d in prompts if m.startswith("Framework")]
    assert len(framework_prompts) == 1
    assert framework_prompts[0][1] == "anthropic"
    assert "anthropic" in framework_prompts[0][0] and "custom" in framework_prompts[0][0]
    assert 'os.environ["ANTHROPIC_API_KEY"]' in (tmp_path / "gjallar_deploy.py").read_text()


def test_cmd_init_in_an_existing_project_adds_alongside_instead_of_refusing(
    tmp_path,
    monkeypatch,
    capsys,
):
    """Until 0.22.0 init refused here and pointed at a second command. It now
    writes the entry file and adds the missing project files."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "existing.py").write_text("# my agent\n")
    args = _args(
        name="My Agent",
        description="test",
        capabilities="x",
        framework="custom",
        dir=None,
        force_new=False,
    )
    assert cli.cmd_init(args) == 0
    out = capsys.readouterr().out
    assert "existing Python project detected: Python source (existing.py)" in out
    assert (tmp_path / "gjallar_deploy.py").exists()
    assert (tmp_path / "Dockerfile").exists()
    assert not (tmp_path / "my-agent").exists()
    assert (tmp_path / "existing.py").read_text() == "# my agent\n"


@pytest.mark.parametrize(
    ("target_dir", "force_new"),
    [pytest.param("proj", False, id="dir"), pytest.param(None, True, id="force-new")],
)
def test_cmd_init_announces_an_existing_project_whatever_names_the_target(
    tmp_path, monkeypatch, capsys, target_dir, force_new
):
    """``--dir`` and ``--force-new`` can name a directory that already holds
    code, and init says so there too, as it does for the current directory.
    npm's init used to look only at the current directory."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "app.py").write_text("# my agent\n")
    args = _args(
        name="Proj",
        description="Y",
        capabilities="",
        framework="custom",
        dir=target_dir,
        force_new=force_new,
    )
    assert cli.cmd_init(args) == 0
    out = capsys.readouterr().out
    assert "  existing Python project detected: Python source (app.py) — adding the\n" in out


# ---------------------------------------------------------------------------
# init TODO-placeholder behavior (0.7.0a4)
# ---------------------------------------------------------------------------
# When the operator does NOT pass --description / --capabilities / --industry,
# the scaffold ships with TODO placeholders rather than prompting for invented
# metadata. There's no code yet for the analyzer to read, so asking the user
# to guess produces vague guesswork. Better: ship the TODO and let them fill
# in by hand later once the handler exists.


def test_cmd_init_uses_todo_placeholders_when_no_metadata_flags(tmp_path, monkeypatch):
    """Without --description / --capabilities / --industry flags, the
    generated entry file contains visible TODO placeholders the operator
    can't miss."""
    monkeypatch.chdir(tmp_path)
    args = _args(
        name="My Agent",
        description=None,
        capabilities=None,
        industry=None,
        framework="anthropic",
        dir="my-agent",
    )
    assert cli.cmd_init(args) == 0
    entry = (tmp_path / "my-agent" / "gjallar_deploy.py").read_text()
    assert "description='TODO:" in entry, (
        "description should be a TODO placeholder when --description was not passed"
    )
    # No capabilities -> one placeholder Action, with TODO description and
    # tags.
    assert "id='your_capability_id'" in entry
    assert 'description="TODO: what your_capability_id does' in entry
    assert "industry='TODO:" in entry, (
        "industry should be a TODO placeholder when --industry was not passed"
    )
    # No README is generated, so the entry file is the only place the TODOs
    # live — which is why the assertions above check it directly.
    assert not (tmp_path / "my-agent" / "README.md").exists()


def test_cmd_init_does_not_prompt_for_metadata(tmp_path, monkeypatch):
    """Init only prompts for name + framework — not description / capabilities /
    industry. Regression for the 0.7.0a4 friction-reduction change: if a future
    edit re-introduces a metadata prompt, this test fails because the prompt
    blocks on no stdin available."""
    monkeypatch.chdir(tmp_path)

    prompt_calls: list[str] = []

    def fake_prompt(msg: str, default: str = "", **kwargs):
        prompt_calls.append(msg)
        # Return a default so init can proceed; if init somehow calls
        # _prompt for description/capabilities/industry the assertion
        # below catches it.
        return default or "fallback"

    monkeypatch.setattr(cli, "_prompt", fake_prompt)

    args = _args(
        name=None,  # forces prompt for name
        description=None,
        capabilities=None,
        industry=None,
        framework=None,  # forces prompt for framework
        provider=None,
        dir="any-agent",
    )
    assert cli.cmd_init(args) == 0

    metadata_prompts = [
        msg
        for msg in prompt_calls
        if "solve" in msg.lower() or "capabilities" in msg.lower() or "industry" in msg.lower()
    ]
    assert not metadata_prompts, f"init should not prompt for metadata; got: {metadata_prompts}"


def test_cmd_init_industry_flag_overrides_todo(tmp_path, monkeypatch):
    """When --industry is passed, the explicit value lands in the entry file
    instead of the TODO placeholder."""
    monkeypatch.chdir(tmp_path)
    args = _args(
        name="Acme",
        description="Italian restaurant",
        capabilities="reservations,menu",
        industry="restaurant",
        framework="anthropic",
        dir="acme",
    )
    assert cli.cmd_init(args) == 0
    entry = (tmp_path / "acme" / "gjallar_deploy.py").read_text()
    assert "industry='restaurant'" in entry
    assert "TODO" not in entry.split("industry=")[1].split("\n")[0]


# ---------------------------------------------------------------------------
# verify against a mock server — unified Gjallar /a2a contract
# ---------------------------------------------------------------------------


class _Args:
    """argparse.Namespace stand-in for verify tests."""

    def __init__(self, url: str):
        self.url = url


def _good_card_body() -> dict:
    return {
        "gjallar": "1.0",
        "agent_id": "test-agent",
        "name": "Test",
        "description": "Test agent",
        "capabilities": [{"id": "x", "name": "X"}],
        "endpoints": {"invoke": "https://verify.example.com/a2a"},
        "version": "1.0.0",
    }


def _make_handler(
    *,
    card_body=None,
    card_status=200,
    card_delay_s=0.0,
    self_eval_status=200,
    self_eval_body=None,
    self_eval_delay_s=0.0,
    message_send_status=200,
    message_send_body=None,
    unknown_method_body=None,
):
    card_body = card_body if card_body is not None else _good_card_body()
    self_eval_body = (
        self_eval_body
        if self_eval_body is not None
        else {
            "jsonrpc": "2.0",
            "id": "_",
            "result": {"confidence": 0.7, "can_handle": True},
        }
    )
    message_send_body = (
        message_send_body
        if message_send_body is not None
        else {
            "jsonrpc": "2.0",
            "id": "_",
            "result": {
                "taskId": "t",
                "status": {"state": "completed"},
                "artifacts": [{"parts": [{"type": "text", "text": "OK"}]}],
            },
        }
    )
    unknown_method_body = (
        unknown_method_body
        if unknown_method_body is not None
        else {
            "jsonrpc": "2.0",
            "id": "_",
            "error": {"code": -32601, "message": "Method not found: nonexistent/foo"},
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/gjallar.json":
            if card_delay_s:
                time.sleep(card_delay_s)
            return httpx.Response(card_status, json=card_body)
        if request.url.path == "/.well-known/agent-card.json":
            # The A2A card a healthy agent serves beside gjallar.json. Built
            # from the good card so a test breaking gjallar.json on purpose
            # does not also break this one.
            from gjallar.a2a_card import build_a2a_card

            return httpx.Response(200, json=build_a2a_card(_good_card_body()))
        if request.url.path == "/a2a":
            body = json.loads(request.content)
            method = body.get("method")
            if method == "message/send":
                # Registration's self-evaluation call is a message/send flagged
                # intent=self_evaluate; an SDK agent routes it to eval_llm.
                meta = (body.get("params") or {}).get("metadata") or {}
                if (meta.get("gjallar") or {}).get("intent") == "self_evaluate":
                    if self_eval_delay_s:
                        time.sleep(self_eval_delay_s)
                    return httpx.Response(self_eval_status, json=self_eval_body)
                return httpx.Response(message_send_status, json=message_send_body)
            return httpx.Response(200, json=unknown_method_body)
        return httpx.Response(404, json={"error": "not found"})

    return handler


def _run_verify(url, mock_handler, capsys, *, mock_clock: bool = False):
    import time as _time
    from contextlib import ExitStack

    transport = httpx.MockTransport(mock_handler)
    real_client = httpx.Client(transport=transport)

    def _get(*args, **kw):
        kw.pop("timeout", None)
        return real_client.get(*args, **kw)

    def _post(*args, **kw):
        kw.pop("timeout", None)
        return real_client.post(*args, **kw)

    with ExitStack() as stack:
        stack.enter_context(patch.object(httpx, "get", _get))
        stack.enter_context(patch.object(httpx, "post", _post))
        if mock_clock:
            clock = [0.0]

            def _fake_sleep(seconds: float) -> None:
                clock[0] += seconds

            def _fake_monotonic() -> float:
                return clock[0]

            stack.enter_context(patch.object(_time, "sleep", _fake_sleep))
            stack.enter_context(patch.object(_time, "monotonic", _fake_monotonic))
        rc = cli.cmd_verify(_Args(url))
    out = capsys.readouterr().out
    return rc, out


def test_verify_passes_on_conformant_agent(capsys):
    rc, out = _run_verify("https://verify.example.com", _make_handler(), capsys)
    assert rc == 0
    assert "[PASS] card" in out
    assert "[PASS] replies to a real message" in out
    assert "[PASS] answers registration's self-evaluation check" in out
    # As of 0.8.0, agenthub/self_evaluate is no longer a separate method
    # — verify no longer probes it.
    assert "agenthub/self_evaluate" not in out
    assert "[PASS] speaks the Gjallar protocol" in out


def test_verify_does_not_probe_removed_self_evaluate_method(capsys):
    """Regression: 0.8.0 removed agenthub/self_evaluate as a JSON-RPC method.
    Verify must NOT call it — agents that don't implement it (none, since
    we removed it) shouldn't get spurious warnings or pass/fail noise.
    Self-evaluation is checked the way registration checks it: a
    message/send flagged intent=self_evaluate."""
    methods: list[str] = []
    inner = _make_handler()

    def recording(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a2a":
            methods.append(json.loads(request.content).get("method"))
        return inner(request)

    rc, out = _run_verify("https://verify.example.com", recording, capsys)
    assert rc == 0
    assert "agenthub/self_evaluate" not in methods
    assert "agenthub/self_evaluate" not in out


def test_verify_fails_when_registrations_self_evaluation_call_fails(capsys):
    """The smoke probe answering is not enough: registration's own call is
    flagged for eval_llm, and registration fails an agent that errors on it."""
    handler = _make_handler(
        self_eval_body={
            "jsonrpc": "2.0",
            "id": "probe",
            "error": {"code": -32000, "message": "Internal handler error (RuntimeError)"},
        },
    )
    rc, out = _run_verify("https://verify.example.com", handler, capsys)
    assert rc == 1
    assert "[PASS] replies to a real message" in out
    assert "[FAIL] answers registration's self-evaluation check" in out
    assert "JSON-RPC error -32000" in out


def test_verify_fails_when_card_missing_endpoints_invoke(capsys):
    bad_card = _good_card_body()
    bad_card["endpoints"] = {"signal": "https://verify.example.com/gjallar/signal"}
    rc, out = _run_verify(
        "https://verify.example.com",
        _make_handler(card_body=bad_card),
        capsys,
    )
    assert rc == 1
    assert "[FAIL] agent card loads" in out
    assert "endpoints.invoke" in out


def test_verify_fails_when_unknown_method_does_not_return_minus_32601(capsys):
    handler = _make_handler(
        unknown_method_body={"jsonrpc": "2.0", "id": "_", "result": {}},
    )
    rc, out = _run_verify("https://verify.example.com", handler, capsys)
    assert rc == 1
    assert "[FAIL] speaks the Gjallar protocol" in out


def test_verify_skips_https_check_on_localhost(capsys):
    localhost_card = _good_card_body()
    localhost_card["endpoints"]["invoke"] = "http://localhost:8080/a2a"
    rc, out = _run_verify("http://localhost:8080", _make_handler(card_body=localhost_card), capsys)
    assert rc == 0
    assert "skipped — localhost" in out


def test_verify_fails_on_http_against_remote(capsys):
    bad_card = _good_card_body()
    bad_card["endpoints"]["invoke"] = "http://verify.example.com/a2a"
    rc, out = _run_verify(
        "http://verify.example.com",
        _make_handler(card_body=bad_card),
        capsys,
    )
    assert rc == 1
    assert "HTTPS" in out


def test_verify_fails_when_card_origin_does_not_match_invoke_origin(capsys):
    bad_card = _good_card_body()
    bad_card["endpoints"]["invoke"] = "https://other.example.com/a2a"
    rc, out = _run_verify(
        "https://verify.example.com",
        _make_handler(card_body=bad_card),
        capsys,
    )
    assert rc == 1
    assert "points back to this same address" in out.lower()


def test_verify_does_not_crash_on_html_404_responses(capsys):
    """Regression: ``gjallar verify`` against a host that 404s every route
    (operator's agent isn't running, but some other process — Vite,
    nginx default, a stale dev server — is on the port) must NOT raise
    ``JSONDecodeError``. It must exit cleanly with rc=1 and print the
    summary so the operator sees what failed and gets the friendly hint.

    Real-world trace this guards against:
        Traceback ... File ".../_verify_cmd.py", line 147, in cmd_verify
            body = r.json()
        json.decoder.JSONDecodeError: Expecting value: line 1 column 1

    The unknown-method probe (formerly line 147) called ``r.json()``
    without try/except — a 200/404 with HTML body crashed the CLI.
    """

    def html_404_handler(request: httpx.Request) -> httpx.Response:
        # All routes return HTML 404 — the most common symptom when the
        # operator's agent process isn't running but something else
        # owns the port.
        return httpx.Response(
            404,
            content=b"<!doctype html><html><body>Not Found</body></html>",
            headers={"content-type": "text/html"},
        )

    rc, out = _run_verify("http://localhost:8080", html_404_handler, capsys)
    assert rc == 1
    # All probes must emit FAIL — none crashed mid-flight.
    assert "[FAIL] agent card loads" in out
    assert "[FAIL] replies to a real message" in out
    assert "[FAIL] speaks the Gjallar protocol" in out
    # The summary line must print (proves no exception escaped).
    assert "verify:" in out and "failed" in out
    # Updated in 0.8.0a4: an HTML 404 means a process IS on the port
    # but it isn't a Gjallar agent. The hint should call out the squatter
    # explicitly and tell the operator how to find/kill it — operators
    # keep wasting cycles trying to "start the agent harder" when the
    # actual fix is ``lsof -i :8080`` to identify the squatter.
    assert "NOT your agent" in out
    assert "lsof -i :8080" in out
    assert "different port" in out


def test_verify_hint_distinguishes_no_server_from_wrong_server(capsys):
    """When no process is on the port at all (ConnectError on every
    probe — NOT an HTML 404), the hint should be the "is your agent
    running? start it in another terminal" variant, NOT the squatter
    variant. The two cases need different fixes.
    """

    def connect_refused_handler(request: httpx.Request) -> httpx.Response:
        # MockTransport doesn't have a direct "raise ConnectError" hook
        # — but a 500 with empty body is a close-enough proxy for "no
        # Gjallar server here", and importantly, it's NOT an HTML 404 so
        # the wrong-server hint should NOT trigger.
        return httpx.Response(
            500, content=b"", headers={"content-type": "application/octet-stream"}
        )

    rc, out = _run_verify("http://localhost:8080", connect_refused_handler, capsys)
    assert rc == 1
    # Both probes fail.
    assert "[FAIL] agent card loads" in out
    assert "[FAIL] replies to a real message" in out
    # The "no server" hint should fire, NOT the squatter hint.
    assert "long-lived foreground process" in out
    assert "SECOND terminal" in out
    # Squatter-specific copy must NOT appear here (this isn't a squatter).
    assert "NOT your agent" not in out
    assert "kill the squatter" not in out.lower()


def test_verify_does_not_crash_on_message_send_html_200(capsys):
    """Edge case: the message/send probe receives HTTP 200 with HTML
    body (e.g., operator put a static-file server on the port). The
    JSON parse must fail gracefully, not crash the CLI.
    """

    def html_200_handler(request: httpx.Request) -> httpx.Response:
        # Card fetch returns a valid card so probes 2+3 run.
        if request.url.path == "/.well-known/gjallar.json":
            return httpx.Response(200, json=_good_card_body())
        # Everything else: 200 OK with HTML body.
        return httpx.Response(
            200,
            content=b"<!doctype html><html><body>hello</body></html>",
            headers={"content-type": "text/html"},
        )

    rc, out = _run_verify("https://verify.example.com", html_200_handler, capsys)
    assert rc == 1
    # message/send must FAIL gracefully (non-JSON response).
    assert "[FAIL] replies to a real message" in out
    assert "non-JSON" in out
    # Summary still prints — proves the CLI didn't crash.
    assert "verify:" in out


# ---------------------------------------------------------------------------
# the entry file itself, across every framework template
# ---------------------------------------------------------------------------


def _forbid_input(monkeypatch, *, reason: str) -> None:
    """Replace ``builtins.input`` with a guard that fails the test if
    called. Used by every test that asserts the scaffolding command must
    NOT fall through to manual Name/Description/Capabilities prompts after
    auto-generate was the user's stated intent.

    Centralised so future tests share the idiom (and so the trick of
    making input() raise mid-call lives in one named place rather than
    being inlined as ``(_ for _ in ()).throw(...)`` in each test).
    """

    def _boom(*_a, **_kw):
        raise AssertionError(f"manual input prompt fired: {reason}")

    monkeypatch.setattr("builtins.input", _boom)


def _init_args(**kw) -> object:
    defaults = dict(
        framework="custom",
        name="Existing Agent",
        description="Handles widgets",
        capabilities="widgets",
        industry=None,
        system=None,
        no_llm=False,
        review=False,
        dry_run=False,
        out=None,
        force=False,
    )
    defaults.update(kw)
    return _args(**defaults)


@pytest.mark.parametrize(
    "framework",
    # ``http`` removed in 0.9.0 — see test_framework_http_removed_helpful_error
    ["google-adk", "langgraph", "crewai", "bedrock", "custom"],
)
def test_cmd_init_all_frameworks_render(tmp_path, monkeypatch, framework):
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_init(_init_args(framework=framework)) == 0
    out = tmp_path / "gjallar_deploy.py"
    assert out.exists(), f"{framework} did not write the adapter file"
    text = out.read_text()
    assert "from gjallar import Action, define_agent" in text
    assert "name='Existing Agent'" in text
    # The capability is promoted to a full Action, not a bare list.
    assert "id='widgets'" in text
    assert "description=" in text
    assert "tags=" in text
    assert "Probe" not in text
    # No silent default: an unset --industry leaves a TODO for the operator
    # rather than publishing a guess. (One of the two scaffolders used to
    # substitute 'general'.)
    assert "industry='TODO:" in text
    # None of these frameworks renders a system prompt: each forwards to an
    # agent the operator already configured, so that agent's own prompt is the
    # live one and anything written here would override it. openrouter is the
    # exception and is covered separately below. ask() is not one: the system
    # it hands its model is Gjallar's evaluation prompt, passed in by the SDK.
    ask = next(
        (
            node
            for node in ast.parse(text).body
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == "ask"
        ),
        None,
    )
    outside_ask = text if ask is None else text.replace(ast.get_source_segment(text, ask), "")
    assert "system=" not in outside_ask, (
        "Generated file should not carry a system prompt for a framework "
        "that forwards to the operator's own agent; see tests/test_adapters."
        "py::test_wrapping_templates_render_no_system_prompt."
    )


def test_cmd_init_openrouter_renders_system_prompt_todo(tmp_path, monkeypatch):
    """openrouter's generated file IS the agent, so gjallar owns its system
    prompt — and with no --system given it must say out loud that the prompt
    is still owed rather than silently publishing the SDK's stock persona."""
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_init(_init_args(framework="openrouter")) == 0
    text = (tmp_path / "gjallar_deploy.py").read_text()
    # repr() picks double quotes here because the placeholder contains an
    # apostrophe ("this agent's role") — that is the point of repr-rendering.
    assert 'system="TODO: You are Existing Agent.' in text
    ast.parse(text)


def test_cmd_init_openrouter_renders_the_supplied_system_prompt(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = _init_args(framework="openrouter", system="Book tables. Never guess.")
    assert cli.cmd_init(args) == 0
    text = (tmp_path / "gjallar_deploy.py").read_text()
    assert "system='Book tables. Never guess.'" in text
    assert "TODO: You are" not in text
    ast.parse(text)


def test_cmd_init_system_flag_on_other_framework_warns_and_still_succeeds(
    tmp_path, monkeypatch, capsys
):
    """Until 0.20.0 this dropped the value on the floor with exit 0 and no
    output. Silence was the bug — the operator believed they had set a
    personality. The file is still correct, so the exit code is unchanged;
    what changes is that they are told where the prompt actually lives."""
    monkeypatch.chdir(tmp_path)
    args = _init_args(framework="crewai", system="You are a helpful bot.")
    assert cli.cmd_init(args) == 0
    out = capsys.readouterr().out
    assert "--system is not used for crewai" in out
    assert "that agent's own configuration" in out
    text = (tmp_path / "gjallar_deploy.py").read_text()
    assert "system=" not in text
    assert "You are a helpful bot." not in text


def test_cmd_init_without_system_flag_stays_quiet(tmp_path, monkeypatch, capsys):
    """The warning must fire on a passed --system, not on every scaffold."""
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_init(_init_args(framework="crewai")) == 0
    assert "--system is not used" not in capsys.readouterr().out


def test_system_help_names_its_scope():
    """The help text is where an operator learns the flag is narrow. It used
    to read 'system prompt (agent personality)' while the value was silently
    discarded for all ten frameworks."""
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), pytest.raises(SystemExit):
        cli.main(["init", "--help"])
    help_text = buf.getvalue()
    assert "openrouter only" in help_text
    assert "the agent it forwards to" in help_text


def test_cmd_init_force_overwrites(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "gjallar_deploy.py"
    target.write_text("# stale\n")
    assert cli.cmd_init(_init_args(force=True)) == 0
    assert "from gjallar import Action, define_agent" in target.read_text()


def test_cmd_init_force_reports_wrote_then_replaced(tmp_path, monkeypatch, capsys):
    """``wrote`` for a new entry file, ``replaced`` for one --force overwrote:
    the operator can tell whether a file of theirs went. npm prints the same
    two words (typescript/tests/init.test.ts)."""
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_init(_init_args(force=True)) == 0
    first = capsys.readouterr().out
    assert "wrote  gjallar_deploy.py" in first
    assert "replaced gjallar_deploy.py" not in first
    assert cli.cmd_init(_init_args(force=True)) == 0
    second = capsys.readouterr().out
    assert "replaced gjallar_deploy.py" in second
    assert "wrote  gjallar_deploy.py" not in second


def test_cmd_init_force_keeps_old_entry_when_write_dies(tmp_path, monkeypatch, capsys):
    """test_atomic_write_no_partial_file_on_interrupt proves the helper never
    half-writes its target; this proves init writes the entry file through it.
    Only the rename onto the entry file fails, so an earlier write failing
    cannot make this pass. npm locks the same (typescript/tests/init.test.ts)."""
    import errno
    import os

    monkeypatch.chdir(tmp_path)
    entry = tmp_path / "gjallar_deploy.py"
    entry.write_text("# mine\n")
    real_replace = os.replace

    def die_on_the_entry_file(src, dst):
        if os.path.basename(dst) == "gjallar_deploy.py":
            raise InterruptedError(errno.EINTR, os.strerror(errno.EINTR))
        real_replace(src, dst)

    monkeypatch.setattr("os.replace", die_on_the_entry_file)
    assert cli.cmd_init(_init_args(force=True)) == 1
    assert entry.read_text() == "# mine\n"
    out = capsys.readouterr().out
    assert "replaced gjallar_deploy.py" not in out
    assert "  error: could not write gjallar_deploy.py: Interrupted system call\n" in out


def test_cmd_init_names_the_file_a_failed_write_was_for(tmp_path, monkeypatch, capsys):
    """A full disk fails the write itself, and that error names no file. init
    names it, says the files listed above it are in place, exits 1 and prints
    no next steps. npm prints the same lines (typescript/tests/init.test.ts).
    Matches ``Dockerfile.tmp`` too, so a write that goes through a sibling
    ``.tmp`` fails the same way."""
    import errno
    import os
    import pathlib

    monkeypatch.chdir(tmp_path)
    real_write_text = pathlib.Path.write_text

    def full_disk_at_the_dockerfile(self, *args, **kwargs):
        if self.name.startswith("Dockerfile"):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "write_text", full_disk_at_the_dockerfile)
    assert cli.cmd_init(_init_args()) == 1
    out = capsys.readouterr().out
    assert "  wrote  gjallar_deploy.py\n" in out
    assert "  error: could not write Dockerfile: No space left on device\n" in out
    assert (
        "  every file listed above is in place; running the same command again writes the rest.\n"
    ) in out
    assert "next:" not in out


def _run_in_legacy_locale(cwd, *argv: str):
    """Run ``python *argv`` with a non-UTF-8 default text encoding.

    ``LC_ALL=C`` makes it ASCII on Linux and macOS once UTF-8 mode and C-locale
    coercion, which would each turn it back into UTF-8, are off. Windows
    ignores ``LC_ALL`` and keeps its ANSI code page. Only a new interpreter
    can do this: patching ``locale`` in-process changes what ``locale``
    reports, not what ``open()`` defaults to. Output stays UTF-8 so that
    printing is not what fails.
    """
    import os
    import subprocess

    env = {
        **os.environ,
        "LC_ALL": "C",
        "PYTHONUTF8": "0",
        "PYTHONCOERCECLOCALE": "0",
        "PYTHONIOENCODING": "utf-8",
        "GJALLAR_NO_UPDATE_CHECK": "1",
    }
    return subprocess.run(
        [sys.executable, *argv],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        stdin=subprocess.DEVNULL,
    )


@pytest.fixture(scope="module")
def legacy_locale(tmp_path_factory):
    """``_run_in_legacy_locale``, or a skip where the default stays UTF-8
    anyway (a Windows box set to "Use Unicode UTF-8"), since a pass there
    would prove nothing."""
    probe = _run_in_legacy_locale(
        tmp_path_factory.mktemp("probe"), "-c", "import locale; print(locale.getencoding())"
    )
    if probe.stdout.strip().lower().replace("-", "") in {"utf8", "cp65001"}:
        pytest.skip("this platform keeps a UTF-8 default under LC_ALL=C")
    return _run_in_legacy_locale


def test_cmd_init_entry_file_is_utf8_whatever_the_locale(tmp_path, legacy_locale):
    """Python reads a source file as UTF-8 (PEP 3120), so the entry file has to
    be UTF-8 on every machine init runs on. Every template carries an em dash
    and ``--name`` and friends carry the operator's own text. Written in the
    locale's encoding, Windows cp1252 turned the dash into byte 0x97, which
    ``python gjallar_deploy.py`` refuses, and a code page with no dash at all
    (cp932, or ASCII here) made init itself crash. npm writes UTF-8 always
    (typescript/tests/init.test.ts)."""
    result = legacy_locale(
        tmp_path, "-m", "gjallar", "init", "--framework", "anthropic", "--name", "Probe"
    )

    assert result.returncode == 0, result.stderr
    raw = (tmp_path / "gjallar_deploy.py").read_bytes()
    assert "—".encode() in raw
    compile(raw, "gjallar_deploy.py", "exec")


@pytest.mark.parametrize(
    ("filename", "content", "reason"),
    [
        (
            "pyproject.toml",
            '[project]\nname = "x"\nauthors = [{name = "服部"}]\ndependencies = []\n',
            "pyproject.toml with dependencies",
        ),
        ("requirements.txt", "# 客服 deps\nrequests\n", "non-empty requirements.txt"),
    ],
)
def test_cmd_init_reads_an_existing_project_whatever_the_locale(
    tmp_path, legacy_locale, filename, content, reason
):
    """init looks at the project before it writes anything, so a file it
    could not decode crashed it with nothing written, on the files of any
    project whose author or comments are not ASCII. pyproject.toml is UTF-8 by
    the TOML spec. Neither read needs more than whether the file names
    dependencies or has content, which any encoding answers. npm reads
    package.json as UTF-8."""
    (tmp_path / filename).write_bytes(content.encode())

    result = legacy_locale(
        tmp_path, "-m", "gjallar", "init", "--framework", "custom", "--name", "Probe", "--dry-run"
    )

    assert result.returncode == 0, result.stderr
    assert f"existing Python project detected: {reason}" in result.stdout


def test_cmd_init_appends_to_a_utf8_requirements_txt_whatever_the_locale(tmp_path, legacy_locale):
    """pip reads requirements.txt as UTF-8 before anything else, and so does
    init now: a UTF-8 comment the locale could not decode crashed it."""
    (tmp_path / "requirements.txt").write_bytes("# 客服 deps\nrequests\n".encode())

    result = legacy_locale(
        tmp_path, "-m", "gjallar", "init", "--framework", "bedrock", "--name", "Probe"
    )

    assert result.returncode == 0, result.stderr
    text = (tmp_path / "requirements.txt").read_bytes().decode("utf-8")
    assert text.splitlines() == ["# 客服 deps", "requests", "gjallar", "boto3"]


@pytest.mark.parametrize(
    "raw",
    [
        # Windows PowerShell 5.1 saves ``pip freeze > requirements.txt`` so.
        codecs.BOM_UTF16_LE + "requests==2.32.3\r\n".encode("utf-16-le"),
        "# café deps\nrequests\n".encode("cp1252"),
    ],
    ids=["utf-16", "cp1252"],
)
def test_cmd_init_leaves_a_requirements_txt_that_is_not_utf8_as_it_is(
    tmp_path, monkeypatch, capsys, raw
):
    """Rewriting a file init cannot decode corrupts it: ASCII appended to a
    UTF-16 file is a file pip can no longer read. So init leaves it alone and
    says once what to add, and scaffolds the rest."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_bytes(raw)

    assert cli.cmd_init(_init_args(framework="bedrock")) == 0

    assert (tmp_path / "requirements.txt").read_bytes() == raw
    out = _strip_ansi(capsys.readouterr().out)
    assert out.count("requirements.txt is not UTF-8") == 1
    assert "Add any of these it lacks: gjallar, boto3" in out
    assert (tmp_path / "gjallar_deploy.py").exists()


def test_write_if_absent_writes_utf8_whatever_the_locale(tmp_path, legacy_locale):
    """The Dockerfile, .env.example and .gitignore templates are ASCII, but the
    Dockerfile's CMD names the entry file, and ``--out`` can name it anything.
    Docker, python-dotenv and git read UTF-8; npm writes it."""
    # The name travels as an escape the child decodes: Linux reads a command
    # line in this locale as ASCII, so a literal 服 arrives as surrogates and
    # the child stops before it runs a line.
    result = legacy_locale(
        tmp_path,
        "-c",
        r"from pathlib import Path; from gjallar._init_cmd import _write_if_absent; "
        r"from gjallar._init_templates import dockerfile; "
        r"_write_if_absent(Path('Dockerfile'), dockerfile('\u670d.py'))",
    )

    assert result.returncode == 0, result.stderr
    assert "服.py".encode() in (tmp_path / "Dockerfile").read_bytes()


def test_cmd_init_respects_custom_out_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_init(_init_args(out="foo.py")) == 0
    assert (tmp_path / "foo.py").exists()
    assert cli.cmd_init(_init_args(out="deploy/gjallar.py")) == 0
    assert (tmp_path / "deploy" / "gjallar.py").exists()


def test_cmd_init_appends_gjallar_to_existing_requirements(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    req = tmp_path / "requirements.txt"
    req.write_text("fastapi==0.110.0\nhttpx>=0.25\n")
    assert cli.cmd_init(_init_args(framework="google-adk")) == 0
    text = req.read_text()
    assert "fastapi==0.110.0" in text
    assert "httpx>=0.25" in text
    assert "gjallar" in text
    assert "google-adk" in text


def test_cmd_init_does_not_duplicate_existing_pin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    req = tmp_path / "requirements.txt"
    req.write_text("gjallar==0.1.0\n")
    assert cli.cmd_init(_init_args(framework="custom")) == 0
    lines = [ln for ln in req.read_text().splitlines() if "gjallar" in ln]
    assert len(lines) == 1, f"duplicated pin: {lines}"


def test_scaffold_creates_requirements_when_absent(tmp_path, monkeypatch):
    """Behaviour change: the second scaffolder left requirements.txt alone
    when it did not exist, `init` created it, and they are now one command.
    The merged rule is `init`'s — a repository that has an agent but no
    requirements.txt gets one naming gjallar, which is what makes the
    generated Dockerfile build."""
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_init(_init_args()) == 0
    reqs = tmp_path / "requirements.txt"
    assert reqs.exists()
    assert "gjallar" in reqs.read_text()


def _fail_replace_onto(monkeypatch, name: str) -> None:
    """Make the swap onto any file called ``name`` fail, as a kill or a full
    disk would stop it; every other ``os.replace`` goes through. npm's
    ``failRenameOnto`` does the same (typescript/tests/init.test.ts)."""
    real_replace = os.replace

    def replace(src, dst):
        if os.path.basename(dst) == name:
            raise InterruptedError("simulated kill")
        real_replace(src, dst)

    monkeypatch.setattr("os.replace", replace)


def test_cmd_init_keeps_requirements_whole_when_the_rewrite_dies(tmp_path, monkeypatch, capsys):
    """Adding gjallar to an existing requirements.txt rewrites the operator's
    file without --force, so the new text goes in with one swap: stopped
    before it, the file is exactly what they had, never a truncated copy. npm
    locks the same for package.json (typescript/tests/init.test.ts)."""
    monkeypatch.chdir(tmp_path)
    req = tmp_path / "requirements.txt"
    req.write_text("httpx>=0.27\n")
    _fail_replace_onto(monkeypatch, "requirements.txt")
    assert cli.cmd_init(_init_args()) == 1
    assert "could not write" in capsys.readouterr().out
    assert req.read_text() == "httpx>=0.27\n"


def test_cmd_init_leaves_no_tmp_file_when_a_rewrite_dies(tmp_path, monkeypatch, capsys):
    """A rewrite stopped before its swap takes its ``.tmp`` with it: nothing
    of ours is left in the operator's project to find, delete, or commit by
    mistake. (A kill can still leave one; the next rewrite replaces it.)"""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("httpx>=0.27\n")
    _fail_replace_onto(monkeypatch, "requirements.txt")
    assert cli.cmd_init(_init_args()) == 1
    assert "could not write" in capsys.readouterr().out
    assert list(tmp_path.rglob("*.tmp")) == []


def test_cmd_init_writes_a_new_dockerfile_whole_or_not_at_all(tmp_path, monkeypatch, capsys):
    """A Dockerfile cut short would be kept by every later run ("already
    present, left untouched"), so re-running would never repair it. Stopped
    before its swap, there is no Dockerfile, and the next run writes one.
    npm locks the same (typescript/tests/init.test.ts)."""
    monkeypatch.chdir(tmp_path)
    _fail_replace_onto(monkeypatch, "Dockerfile")
    assert cli.cmd_init(_init_args()) == 1
    assert "could not write" in capsys.readouterr().out
    assert not (tmp_path / "Dockerfile").exists()


def test_cmd_init_writes_through_a_symlinked_requirements(tmp_path, monkeypatch):
    """Some projects link ``requirements.txt`` to ``requirements/base.txt``.
    The swap lands on the file the link points at, as a plain write did, so
    the link stays a link and base.txt gets gjallar. Swapping onto the link
    itself would turn it into a regular file and leave base.txt without.
    npm locks the same for package.json (typescript/tests/init.test.ts)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements").mkdir()
    base = tmp_path / "requirements" / "base.txt"
    base.write_text("httpx>=0.27\n")
    req = tmp_path / "requirements.txt"
    req.symlink_to("requirements/base.txt")
    assert cli.cmd_init(_init_args()) == 0
    assert req.is_symlink()
    assert "gjallar" in base.read_text()


def test_cmd_init_writes_through_a_link_to_an_entry_file_not_there_yet(tmp_path, monkeypatch):
    """``gjallar_deploy.py -> agent/deploy.py`` before agent/deploy.py exists:
    a plain write creates agent/deploy.py and keeps the link, so the swap
    must too, not put a regular file where the link was. npm locks the same
    (typescript/tests/init.test.ts)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "agent").mkdir()
    entry = tmp_path / "gjallar_deploy.py"
    entry.symlink_to("agent/deploy.py")
    assert cli.cmd_init(_init_args()) == 0
    assert entry.is_symlink()
    assert "define_agent" in (tmp_path / "agent" / "deploy.py").read_text()


def test_cmd_init_fails_on_a_link_loop_as_a_plain_write_does(tmp_path, monkeypatch, capsys):
    """``gjallar_deploy.py -> loop -> gjallar_deploy.py``: a plain write fails
    with ELOOP and leaves both links alone, so the swap must too — as an
    OSError, not the RuntimeError ``Path.resolve()`` raises on 3.11/3.12 (and
    3.13's ``resolve()`` raises nothing, which would replace the link). npm
    locks the same (typescript/tests/init.test.ts)."""
    import errno

    monkeypatch.chdir(tmp_path)
    entry = tmp_path / "gjallar_deploy.py"
    entry.symlink_to("loop")
    (tmp_path / "loop").symlink_to("gjallar_deploy.py")
    assert cli.cmd_init(_init_args()) == 1
    assert os.strerror(errno.ELOOP) in capsys.readouterr().out
    assert entry.is_symlink()


def test_cmd_init_keeps_the_permission_bits_of_requirements(tmp_path, monkeypatch):
    """The swap puts a new file where the operator's was, and a new file gets
    the umask's mode, not theirs, so theirs is copied across. 0o750 carries
    execute bits a freshly created file never has: only the copy can explain
    it surviving. npm locks the same (typescript/tests/init.test.ts)."""
    monkeypatch.chdir(tmp_path)
    req = tmp_path / "requirements.txt"
    req.write_text("httpx>=0.27\n")
    req.chmod(0o750)
    assert cli.cmd_init(_init_args()) == 0
    assert "gjallar" in req.read_text()
    assert req.stat().st_mode & 0o777 == 0o750


def test_cmd_init_force_keeps_the_permission_bits_of_the_entry_file(tmp_path, monkeypatch):
    """--force replaces the entry file's text, not its mode: an operator who
    made it executable keeps the bit."""
    monkeypatch.chdir(tmp_path)
    entry = tmp_path / "gjallar_deploy.py"
    entry.write_text("# mine\n")
    entry.chmod(0o750)
    assert cli.cmd_init(_init_args(force=True)) == 0
    assert entry.read_text() != "# mine\n"
    assert entry.stat().st_mode & 0o777 == 0o750


@pytest.mark.skipif(
    getattr(os, "geteuid", lambda: -1)() == 0, reason="root writes read-only files anyway"
)
def test_cmd_init_refuses_a_read_only_requirements(tmp_path, monkeypatch, capsys):
    """A plain write refuses a file the operator made read-only, and the swap
    must not route around that: renaming over a file needs only the
    directory's permission, not the file's. So the file stays exactly as it
    was. npm locks the same (typescript/tests/init.test.ts)."""
    monkeypatch.chdir(tmp_path)
    req = tmp_path / "requirements.txt"
    req.write_text("httpx>=0.27\n")
    req.chmod(0o444)
    assert cli.cmd_init(_init_args()) == 1
    out = capsys.readouterr().out
    assert f"could not write requirements.txt: {os.strerror(errno.EACCES)}" in out
    assert ".tmp" not in out  # reported under its own name, not the swap file's
    assert req.read_text() == "httpx>=0.27\n"


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="needs BSD file flags (macOS)")
def test_cmd_init_refuses_an_immutable_requirements_with_a_plain_writes_error(
    tmp_path, monkeypatch, capsys
):
    """An immutable file (``chflags uchg``) keeps writable mode bits, yet a
    plain write to it fails with EPERM, not EACCES. The refusal is the one a
    plain write gets because the file is opened for writing first, not a
    reason the helper names itself. npm locks the same."""
    import errno
    import stat

    monkeypatch.chdir(tmp_path)
    req = tmp_path / "requirements.txt"
    req.write_text("httpx>=0.27\n")
    os.chflags(req, stat.UF_IMMUTABLE)
    try:
        assert cli.cmd_init(_init_args()) == 1
        out = capsys.readouterr().out
        assert f"could not write requirements.txt: {os.strerror(errno.EPERM)}" in out
        assert ".tmp" not in out
        assert req.read_text() == "httpx>=0.27\n"
    finally:
        os.chflags(req, 0)


@pytest.mark.parametrize(
    "before",
    ["---\nname: gjallar-agent\ndescription: an older copy\n---\n", None],
    ids=["refreshing-an-older-copy", "writing-the-first-copy"],
)
def test_cmd_init_leaves_the_skill_as_it_was_when_its_write_dies(
    tmp_path, monkeypatch, before, capsys
):
    """The skill is instructions a coding agent follows, and a copy cut short
    inside its first line no longer reads as ours, so no later run would
    refresh it. Stopped before the swap, what was there (an older copy, or
    nothing) is what is left. npm locks the same (typescript/tests/init.test.ts)."""
    from gjallar._skill_cmd import skill_path

    monkeypatch.chdir(tmp_path)
    skill = skill_path(tmp_path, "claude")
    if before is not None:
        skill.parent.mkdir(parents=True)
        skill.write_text(before, encoding="utf-8")
    _fail_replace_onto(monkeypatch, "SKILL.md")
    assert cli.cmd_init(_init_args()) == 1
    assert "could not write" in capsys.readouterr().out
    assert (skill.read_text(encoding="utf-8") if skill.exists() else None) == before


# ---------------------------------------------------------------------------
# dev
# ---------------------------------------------------------------------------


def test_init_parser_accepts_every_framework_and_the_provider_alias(tmp_path, monkeypatch, capsys):
    """Through argparse, not a hand-built namespace: ``--framework`` takes any
    table key and ``--provider`` still parses for one release."""
    from gjallar.adapters import SUPPORTED_FRAMEWORKS

    monkeypatch.chdir(tmp_path)
    assert (
        cli.main(
            [
                "init",
                "--name",
                "X",
                "--description",
                "d",
                "--capabilities",
                "a",
                "--framework",
                "bedrock",
                "--dir",
                "b",
            ]
        )
        == 0
    )
    assert "boto3" in (tmp_path / "b" / "gjallar_deploy.py").read_text()
    assert (
        cli.main(
            [
                "init",
                "--name",
                "X",
                "--description",
                "d",
                "--capabilities",
                "a",
                "--provider",
                "claude",
                "--dir",
                "c",
            ]
        )
        == 0
    )
    assert 'os.environ["ANTHROPIC_API_KEY"]' in (tmp_path / "c" / "gjallar_deploy.py").read_text()
    assert "--provider is deprecated" in capsys.readouterr().out
    # --help lists everything, choose-only keys included.
    with pytest.raises(SystemExit):
        cli.main(["init", "--help"])
    help_text = capsys.readouterr().out
    for framework in SUPPORTED_FRAMEWORKS:
        assert framework in help_text


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _args(**kw) -> object:
    class _NS:
        pass

    ns = _NS()
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


# ---------------------------------------------------------------------------
# existing-project detection + init redirect
# ---------------------------------------------------------------------------


def test_detect_existing_project_flags_pyproject_with_deps(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\ndependencies = ['requests']\n")
    assert cli._detect_existing_project(tmp_path) == "pyproject.toml with dependencies"


def test_detect_existing_project_flags_top_level_py(tmp_path):
    (tmp_path / "main.py").write_text("print('hi')\n")
    assert cli._detect_existing_project(tmp_path) == "Python source (main.py)"


def test_detect_existing_project_flags_nonempty_requirements(tmp_path):
    (tmp_path / "requirements.txt").write_text("httpx>=0.27\n")
    assert cli._detect_existing_project(tmp_path) == "non-empty requirements.txt"


def test_detect_existing_project_ignores_empty_dir(tmp_path):
    assert cli._detect_existing_project(tmp_path) is None


def test_detect_existing_project_ignores_pyproject_without_deps(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[build-system]\nrequires = ['hatchling']\n")
    assert cli._detect_existing_project(tmp_path) is None


def test_detect_existing_project_ignores_empty_requirements(tmp_path):
    (tmp_path / "requirements.txt").write_text("")
    assert cli._detect_existing_project(tmp_path) is None


def test_cmd_init_force_new_uses_a_subdir_even_when_cwd_is_empty(tmp_path, monkeypatch):
    """--force-new means "a new subdirectory named after the agent", full
    stop — it no longer depends on whether cwd happens to be empty."""
    monkeypatch.chdir(tmp_path)
    args = _args(
        name="My Agent",
        description="test",
        capabilities="x",
        framework="custom",
        dir=None,
        force_new=True,
    )
    assert cli.cmd_init(args) == 0
    assert (tmp_path / "my-agent" / "gjallar_deploy.py").exists()
    assert not (tmp_path / "gjallar_deploy.py").exists()


def test_cmd_init_force_new_detects_the_framework_of_the_target_not_the_cwd(
    tmp_path,
    monkeypatch,
    capsys,
):
    """Detection runs against the directory the files land in. A LangGraph
    project in cwd must not turn a fresh --force-new subproject into a
    LangGraph adapter importing from nowhere."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("langgraph>=0.2\n")
    monkeypatch.setattr(cli, "_prompt", lambda msg, default="", **kw: default)
    args = _args(
        name="Side Agent",
        description="d",
        capabilities="a",
        framework=None,
        provider=None,
        dir=None,
        force_new=True,
    )
    assert cli.cmd_init(args) == 0
    assert "detected: langgraph" not in capsys.readouterr().out
    entry = (tmp_path / "side-agent" / "gjallar_deploy.py").read_text()
    assert "LangGraph" not in entry
    assert (tmp_path / "requirements.txt").read_text() == "langgraph>=0.2\n"


# ─────────────────────────────────────────────────────────────────
# Telemetry wiring tests for cmd_init
# ─────────────────────────────────────────────────────────────────


def _telemetry_on_in_tmpdir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.delenv("GJALLAR_TELEMETRY", raising=False)
    cfg = telemetry_mod.Config(telemetry="on", installation_id=UUID(int=1))
    telemetry_mod.save_config(cfg)


def _capture_posts(monkeypatch):
    """Patch httpx.post and capture event bodies.

    Only intercepts telemetry posts. Sets a sentinel response for any
    other URL so accidental calls don't blow up.
    """
    posted = []

    class FakeResp:
        status_code = 204

        def json(self):
            return {}

    def fake_post(url, *, json, timeout, **kw):
        posted.append({"url": url, **json}) if not isinstance(json, list) else posted.append(json)
        # Telemetry callers do not pass headers/etc; keep a stable shape.
        return FakeResp()

    monkeypatch.setattr("httpx.post", fake_post)
    return posted


def test_cmd_init_does_not_emit_telemetry(tmp_path, monkeypatch):
    from gjallar.cli import cmd_init

    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    posted = _capture_posts(monkeypatch)

    args = argparse.Namespace(
        name="TestAgent",
        description="d",
        capabilities="a,b",
        provider="custom",
        dir=None,
        force_new=False,
    )
    cmd_init(args)
    assert posted == []


# ─────────────────────────────────────────────────────────────────
# Account gate wiring in cmd_init
# ─────────────────────────────────────────────────────────────────


def _make_init_namespace(**overrides) -> argparse.Namespace:
    """An argparse.Namespace shaped like the scaffolding command's.

    Kept separate from ``_init_args`` because these tests exercise the
    account gate and telemetry, where every metadata flag defaults to None.
    """
    defaults = dict(
        framework="custom",
        name=None,
        description=None,
        capabilities=None,
        out=None,
        force=False,
        industry=None,
        system=None,
        no_llm=False,
        dry_run=False,
        dir=None,
        force_new=False,
        provider=None,
    )
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _fake_token() -> object:
    """Build a fake AuthToken that's far from expiry."""
    from gjallar import auth

    return auth.AuthToken(
        access_token="ah_access_fake",
        refresh_token="ahr_refresh_fake",
        expires_at=datetime.now(UTC) + timedelta(days=30),
        account_id="00000000-0000-0000-0000-000000000001",
        email="user@example.com",
    )


def test_cmd_init_dry_run_does_not_write(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())

    (tmp_path / "README.md").write_text("x")
    rc = cmd_init(_make_init_namespace(name="Dry", description="d", capabilities="c"))
    assert rc == 0 and (tmp_path / "gjallar_deploy.py").exists()
    (tmp_path / "gjallar_deploy.py").unlink()

    rc = cmd_init(
        _make_init_namespace(
            name="Dry",
            description="d",
            capabilities="c",
            dry_run=True,
        )
    )
    assert rc == 0
    assert not (tmp_path / "gjallar_deploy.py").exists()


def test_cmd_init_never_uploads_project_files(tmp_path, monkeypatch):
    """The scaffolding command must not send the operator's source anywhere.

    Regression lock for the removed hosted analyzer, which walked the whole
    project tree and POSTed up to 120K chars of it to /api/v1/sdk/analyze.
    Its skip list matched directory components only, so top-level dotfiles
    were read: a ``.npmrc`` auth token, a ``.netrc`` password and a
    ``.envrc`` connection string all went up untouched. This test fails if
    any request body ever carries file content again.
    """
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)

    posted: list[tuple[str, object]] = []

    def fake_post(url, *, json=None, **kw):
        posted.append((url, json))

        class R:
            status_code = 204

            def json(self):
                return {}

        return R()

    monkeypatch.setattr("httpx.post", fake_post)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())

    secret = "//registry.npmjs.org/:_authToken=npm_notarealtokenbutlooksreal"
    (tmp_path / ".npmrc").write_text(secret)
    (tmp_path / ".netrc").write_text("machine x login y password hunter2hunter2")
    (tmp_path / "README.md").write_text("# a project")

    rc = cmd_init(
        _make_init_namespace(
            name="Quiet",
            description="d",
            capabilities="c",
        )
    )
    assert rc == 0

    assert all("/sdk/analyze" not in url for url, _ in posted)
    blob = repr(posted)
    assert secret not in blob, "init uploaded .npmrc contents"
    assert "hunter2hunter2" not in blob, "init uploaded .netrc contents"
    assert "# a project" not in blob, "init uploaded README contents"


def test_cmd_init_still_accepts_legacy_no_llm_flag(tmp_path, monkeypatch):
    """``--no-llm`` is a no-op now, but must not become an unknown-flag error.

    Older docs and CI scripts pass it to opt out of the hosted analyzer.
    Nothing calls one any more, so their intent is already satisfied —
    hard-failing on the flag would break them for no benefit.
    """
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())

    answers = iter(["X", "x", "a"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))

    rc = cmd_init(_make_init_namespace(no_llm=True))
    assert rc == 0
    assert "X" in (tmp_path / "gjallar_deploy.py").read_text()


def test_cmd_login_runs_device_flow(tmp_path, monkeypatch, capsys):
    """cmd_login calls auth.device_login and prints the email."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from gjallar import auth as auth_mod

    fake_token = auth_mod.AuthToken(
        access_token="ah_fake",
        refresh_token="ahr_fake",
        expires_at=datetime.now(UTC) + timedelta(days=30),
        account_id="uuid",
        email="user@example.com",
    )

    called = {}

    def fake_login(**kw):
        called.update(kw)
        return fake_token

    monkeypatch.setattr("gjallar.auth.device_login", fake_login)
    rc = cmd_login(argparse.Namespace())
    assert rc == 0
    out = capsys.readouterr().out
    assert "user@example.com" in out
    assert called["command_hint"] == "gjallar login"


def test_cmd_login_reports_failure(tmp_path, monkeypatch, capsys):
    """cmd_login surfaces AuthError reason and returns 1."""
    from gjallar import auth as auth_mod

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    def fake_login(**kw):
        raise auth_mod.AuthError("timeout", "no authorization within window")

    monkeypatch.setattr("gjallar.auth.device_login", fake_login)
    rc = cmd_login(argparse.Namespace())
    assert rc == 1
    out = capsys.readouterr().out
    assert "timeout" in out


def test_cmd_logout_clears_local(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from gjallar import auth as auth_mod

    fake_token = auth_mod.AuthToken(
        access_token="ah_fake",
        refresh_token="ahr_fake",
        expires_at=datetime.now(UTC) + timedelta(days=30),
        account_id="uuid",
        email=None,
    )
    auth_mod.save_token(fake_token)

    # Patch revoke to avoid real network call
    def fake_post(*a, **kw):
        class R:
            status_code = 204

        return R()

    monkeypatch.setattr("httpx.post", fake_post)

    rc = cmd_logout(argparse.Namespace())
    assert rc == 0
    assert not auth_mod._credentials_path().exists()


def test_cmd_logout_noop_when_not_signed_in(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    rc = cmd_logout(argparse.Namespace())
    assert rc == 0
    out = capsys.readouterr().out
    assert "not signed in" in out


def _save_fake_token(auth_mod):
    auth_mod.save_token(
        auth_mod.AuthToken(
            access_token="ah_fake",
            refresh_token="ahr_fake",
            expires_at=datetime.now(UTC) + timedelta(days=30),
            account_id="uuid",
            email=None,
        )
    )


def test_cmd_logout_does_not_claim_a_revoke_the_server_refused(
    tmp_path,
    monkeypatch,
    capsys,
):
    """It used to print "token revoked" for a 429 and exit 0."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from gjallar import auth as auth_mod

    _save_fake_token(auth_mod)

    class R:
        status_code = 429

    monkeypatch.setattr("httpx.post", lambda *a, **kw: R())

    rc = cmd_logout(argparse.Namespace())
    out = capsys.readouterr().out

    assert rc == 1
    assert "NOT revoked" in out
    assert "429" in out
    assert not auth_mod._credentials_path().exists()


def test_cmd_logout_says_the_env_var_is_still_set(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from gjallar import auth as auth_mod

    monkeypatch.setenv(auth_mod.TOKEN_ENV, "ah_injected_by_ci")
    _save_fake_token(auth_mod)

    class R:
        status_code = 204

    monkeypatch.setattr("httpx.post", lambda *a, **kw: R())

    rc = cmd_logout(argparse.Namespace())
    out = capsys.readouterr().out

    assert rc == 0
    assert auth_mod.TOKEN_ENV in out
    assert "left untouched" in out
    assert auth_mod._credentials_path().exists()


# ─────────────────────────────────────────────────────────────────
# Hosted-availability gate
# ─────────────────────────────────────────────────────────────────
#
# The standalone "hint" helper (``_print_hosted_unavailable_hint``) was
# removed when the gated commands started forcing an inline login instead
# of silently degrading to manual prompts. The auth-gate decision is now
# tested directly against ``_ensure_login`` below.


def test_atomic_write_no_partial_file_on_interrupt(tmp_path, monkeypatch):
    from gjallar._atomic_write import _atomic_write

    target = tmp_path / "test.py"
    target.write_text("ORIGINAL")

    def boom(*a, **kw):
        raise InterruptedError("simulated kill")

    monkeypatch.setattr("os.replace", boom)

    with pytest.raises(InterruptedError):
        _atomic_write(target, "NEW CONTENT")

    assert target.read_text() == "ORIGINAL"


def test_render_agent_import_falls_back_when_none():
    block = _render_agent_import_block("google-adk")
    assert "TODO (1 of 2)" in block
    assert "YOUR_MODULE" in block


def test_render_agent_import_unknown_framework_uses_custom_fallback():
    block = _render_agent_import_block("some-future-framework")
    assert "TODO (1 of 2)" in block


@pytest.mark.parametrize("framework", sorted(_AGENT_IMPORT_FALLBACK_BLOCKS.keys()))
def test_every_framework_has_a_fallback_block(framework):
    block = _AGENT_IMPORT_FALLBACK_BLOCKS[framework]
    assert "TODO (1 of 2)" in block


# ─────────────────────────────────────────────────────────────────
# Run-anywhere sys.path bootstrap regression test
# ─────────────────────────────────────────────────────────────────
#
# Voyager's first scaffold crashed at ``python gjallar_deploy.py``
# with ``ModuleNotFoundError: No module named 'voyager'`` — the
# generated file used a sibling import but ``python -m`` / ``runpy``
# launch modes don't auto-add the script's directory to sys.path. The
# bootstrap prepended by ``_render_agent_import_block`` ensures the
# script's own dir is on sys.path so sibling imports work everywhere.
#
# Anti-regression #1: do NOT remove the bootstrap entirely. Removing it
# breaks sibling imports under ``python -m`` and ``runpy.run_path``.
#
# Anti-regression #2: do NOT add ``_HERE.parent`` to sys.path. Doing so
# shadows installed packages when the parent is a shared workspace
# (e.g., ``deploy_agents/`` containing a legacy ``gjallar.py``
# stub). The shadow file silently wins over the real PyPI package and
# breaks ``from gjallar import serve``. We hit this exact bug —
# don't let it come back.


def test_render_agent_import_prepends_sys_path_bootstrap():
    """Bootstrap MUST appear in front of every rendered import block."""
    out = _render_agent_import_block("google-adk-handler")
    assert "_sys.path.insert" in out, (
        "bootstrap missing; sibling imports will fail under python -m / runpy launch modes"
    )
    assert "_Path(__file__).resolve().parent" in out


def test_render_agent_import_does_not_add_parent_to_sys_path():
    """Bootstrap must NOT inject the parent directory into sys.path.

    Voyager's deploy directory (``deploy_agents/``) shares a legacy
    ``gjallar.py`` stub across many agent subdirs. Adding the
    parent to sys.path[0] shadowed the real PyPI ``gjallar`` package
    and broke ``from gjallar import serve``. Anti-regression: do
    NOT bring back parent-injection without solving the shadow problem
    (e.g., appending parent at sys.path[-1] instead of inserting at 0,
    or rewriting package-prefixed imports to sibling style at render).
    """
    block = _render_agent_import_block("google-adk-handler")
    # Allowed: ``_HERE = _Path(__file__).resolve().parent`` (this is the
    # script's own dir, not the workspace parent — Python's ``.parent``
    # on a file path returns the containing dir).
    # NOT allowed: a loop or second insert that adds ``_HERE.parent``.
    assert "_HERE.parent" not in block, (
        "bootstrap must not add _HERE.parent — see anti-regression #2"
    )
    # Only ONE insert into sys.path (the script's own dir).
    assert block.count("_sys.path.insert") == 1, (
        "bootstrap should insert exactly one path (the script's own dir)"
    )


# ─────────────────────────────────────────────────────────────────
# Color helpers
# ─────────────────────────────────────────────────────────────────


def test_strip_ansi_removes_escape_codes():
    colored = "\033[32m✓\033[0m hello \033[1mworld\033[0m"
    assert _strip_ansi(colored) == "✓ hello world"


def test_strip_ansi_passthrough_for_plain_text():
    assert _strip_ansi("plain text") == "plain text"


def test_ok_warn_err_hint_helpers_produce_strings():
    assert isinstance(_ok("foo"), str) and "foo" in _ok("foo")
    assert isinstance(_warn("foo"), str) and "foo" in _warn("foo")
    assert isinstance(_err("foo"), str) and "foo" in _err("foo")
    assert isinstance(_hint("foo"), str) and "foo" in _hint("foo")


# --- verify: the --probes section was removed in 0.20.0 ---------------------
#
# The three flag-parsing tests here went with the flags. What replaces them is
# the assertion that the flags are GONE: a stale script or a stale doc that
# still passes --probes must fail loudly at the argument parser rather than be
# silently accepted and quietly do nothing.


def test_verify_rejects_the_removed_probes_flags():
    import pytest

    for argv in (
        ["verify", "http://127.0.0.1:1", "--probes"],
        ["verify", "--probes", "http://127.0.0.1:1"],
        ["verify", "--probes-from", "nope.module:agent", "http://127.0.0.1:1"],
    ):
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        assert exc.value.code != 0, f"{argv} must not be silently accepted"


def test_publish_rejects_the_removed_probes_from_flag():
    import pytest

    with pytest.raises(SystemExit) as exc:
        cli.main(
            [
                "publish",
                "http://127.0.0.1:1",
                "--email",
                "a@b.com",
                "--probes-from",
                "m:agent",
            ]
        )
    assert exc.value.code != 0


def test_scaffold_banner_points_at_verify_and_publish(capsys, tmp_path):
    """The banner has to carry the whole path, not stop at "it runs".

    Getting an agent listed needs `verify` and then `publish` with
    GJALLAR_PUBLIC_URL set, and those are exactly the steps operators
    skipped when the banner ended at `python <entry>`.
    """
    from pathlib import Path

    from gjallar._init_cmd import _print_next_steps

    _print_next_steps(Path("."), "custom", "gjallar_deploy.py")
    out = capsys.readouterr().out
    assert "gjallar verify" in out
    assert "gjallar publish" in out
    assert "GJALLAR_PUBLIC_URL" in out
    assert "--probes" not in out, "the banner must not advertise a removed flag"
    assert "publish" in out


# ─────────────────────────────────────────────────────────────────
# The account gate itself
#
# These were written against the scaffolder, which no longer has a gate:
# scaffolding is local, makes no request, and produces a file of TODOs, so
# there is nothing to attribute and nothing to authorise. `verify` and
# `publish` still gate, and they reach the same `_ensure_login`, so the
# behaviour is tested here directly instead of through a command.
# ─────────────────────────────────────────────────────────────────


@pytest.mark.auth_gate
def test_ensure_login_with_no_token_runs_the_device_flow(monkeypatch, capsys):
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)
    login_calls: list[dict] = []

    def fake_device_login(**kw):
        login_calls.append(kw)
        return _fake_token()

    monkeypatch.setattr("gjallar.auth.device_login", fake_device_login)

    assert _ensure_login("gjallar verify") is True
    out = capsys.readouterr().out
    assert len(login_calls) == 1, "device_login should have been called exactly once"
    assert login_calls[0]["command_hint"] == "gjallar verify"
    # The explanatory banner fired, naming the command that needs the account.
    assert "`gjallar verify` needs you to log in" in out


@pytest.mark.auth_gate
def test_ensure_login_returns_false_when_the_device_flow_fails(monkeypatch, capsys):
    """A failed login is a clean False, not an exception the caller must catch."""
    from gjallar import auth as auth_mod

    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)
    monkeypatch.setattr(
        "gjallar.auth.device_login",
        lambda **kw: (_ for _ in ()).throw(auth_mod.AuthError("timeout", "user did not authorize")),
    )
    assert _ensure_login("gjallar verify") is False
    assert "login failed" in capsys.readouterr().out


@pytest.mark.auth_gate
def test_ensure_login_retries_the_flow_when_the_stored_token_was_revoked(
    monkeypatch,
    capsys,
):
    """A stored-but-revoked token must not dead-end: refresh raises
    unauthorized, and the gate falls through to a fresh device login."""
    from gjallar import auth as auth_mod

    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    monkeypatch.setattr(
        "gjallar.auth.refresh_if_needed",
        lambda *_a, **_k: (_ for _ in ()).throw(
            auth_mod.AuthError("unauthorized", "token revoked")
        ),
    )
    retried: list[dict] = []

    def fake_device_login(**kw):
        retried.append(kw)
        return _fake_token()

    monkeypatch.setattr("gjallar.auth.device_login", fake_device_login)

    assert _ensure_login("gjallar verify") is True
    assert len(retried) == 1, "a revoked token should trigger one fresh login"


@pytest.mark.auth_gate
def test_ensure_login_network_error_on_the_default_url_names_the_hosted_api(
    monkeypatch,
    capsys,
):
    """A login failure must always say WHICH URL failed.

    Regression: the bare ``ConnectError: [Errno 8] nodename nor servname
    provided`` gave devs no actionable signal — they could not tell whether
    the SDK was hitting prod, staging, or local. With no env vars the default
    is the hosted API, so there is no local backend to boot and a "uvicorn"
    hint would be a red herring; the useful pointer is how to opt INTO
    localhost.
    """
    from gjallar import auth as auth_mod

    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    monkeypatch.delenv("GJALLAR_ENV", raising=False)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)
    monkeypatch.setattr(
        "gjallar.auth.device_login",
        lambda **kw: (_ for _ in ()).throw(
            auth_mod.AuthError("network-error", "could not reach Gjallar")
        ),
    )
    assert _ensure_login("gjallar verify") is False
    out = capsys.readouterr().out
    assert "tried: https://api.gjallarai.com" in out
    assert "GJALLAR_ENV=development" in out
    assert "uvicorn app.main:app --reload" not in out, (
        "no local backend is involved on the default path — do not send the operator to boot one"
    )


@pytest.mark.auth_gate
def test_ensure_login_network_error_on_localhost_hints_how_to_boot_the_backend(
    monkeypatch,
    capsys,
):
    from gjallar import auth as auth_mod

    monkeypatch.setenv("GJALLAR_ENV", "development")
    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)
    monkeypatch.setattr(
        "gjallar.auth.device_login",
        lambda **kw: (_ for _ in ()).throw(
            auth_mod.AuthError("network-error", "could not reach Gjallar")
        ),
    )
    assert _ensure_login("gjallar verify") is False
    out = capsys.readouterr().out
    assert "tried: http://localhost:8000" in out
    assert "uvicorn app.main:app --reload" in out


@pytest.mark.auth_gate
def test_ensure_login_network_error_suppresses_the_dev_hint_when_overridden(
    monkeypatch,
    capsys,
):
    """An explicit GJALLAR_API_BASE means the operator chose the target;
    telling them to boot a local backend would be noise."""
    from gjallar import auth as auth_mod

    monkeypatch.setenv("GJALLAR_API_BASE", "https://staging.example.com")
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)
    monkeypatch.setattr(
        "gjallar.auth.device_login",
        lambda **kw: (_ for _ in ()).throw(
            auth_mod.AuthError("network-error", "could not reach Gjallar")
        ),
    )
    assert _ensure_login("gjallar verify") is False
    out = capsys.readouterr().out
    assert "tried: https://staging.example.com" in out
    assert "uvicorn app.main:app --reload" not in out


# --- telling the operator a newer version exists ---------------------------
# An SDK cannot reach its users; they find out by going to look, which nobody
# does on a schedule. This says so once, after their command, and never gets
# in the way of it.


def test_a_newer_version_is_announced(monkeypatch):
    from gjallar._update_check import update_notice

    # Exercise the interactive behavior even when pytest itself runs in CI.
    for variable in ("GJALLAR_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI"):
        monkeypatch.delenv(variable, raising=False)
    out = update_notice(current="0.24.0", latest="0.25.0")
    assert "0.24.0 → 0.25.0" in out
    assert "pip install -U gjallar" in out


def test_nothing_is_said_when_current():
    from gjallar._update_check import update_notice

    assert update_notice(current="0.25.0", latest="0.25.0") == ""
    assert update_notice(current="0.26.0", latest="0.25.0") == ""


def test_an_unreachable_registry_says_nothing(monkeypatch, tmp_path):
    """Offline, slow, rate-limited — all of it must be silence."""
    from gjallar import _update_check

    monkeypatch.setattr(_update_check, "_CACHE", tmp_path / "c.json")

    def _boom():
        raise OSError("no network")

    assert _update_check.latest_version(fetch=_boom) == ""


@pytest.mark.parametrize("variable", ["GJALLAR_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI"])
def test_the_check_is_opt_out(monkeypatch, variable):
    from gjallar._update_check import update_notice

    for option in ("GJALLAR_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI"):
        monkeypatch.delenv(option, raising=False)
    monkeypatch.setenv(variable, "1")
    assert update_notice(current="0.1.0", latest="9.9.9") == ""


def test_a_fresh_cache_is_not_refetched(monkeypatch, tmp_path):
    """At most one request a day, so a CI loop cannot hammer PyPI."""
    import json as _json
    import time as _time

    from gjallar import _update_check

    cache = tmp_path / "c.json"
    cache.write_text(_json.dumps({"checked_at": _time.time(), "latest": "1.2.3"}))
    monkeypatch.setattr(_update_check, "_CACHE", cache)

    def _never():
        raise AssertionError("must not refetch within the interval")

    assert _update_check.latest_version(fetch=_never) == "1.2.3"
