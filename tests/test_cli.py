"""Tests for the `gjallar` CLI — init scaffold, dev, verify, login/logout, wrap."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import httpx
import pytest

from gjallar import cli
from gjallar import telemetry as telemetry_mod
from gjallar.analyzer import AnalysisProposal
from gjallar.cli import (
    _AGENT_IMPORT_FALLBACK_BLOCKS,
    _edit_proposal_in_editor,
    _ok,
    _warn,
    _err,
    _hint,
    _proposal_from_toml,
    _proposal_to_toml,
    _render_agent_import_block,
    _resolve_editor_command,
    _strip_ansi,
    cmd_login,
    cmd_logout,
    cmd_wrap,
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


def test_wrap_framework_http_removed_helpful_error(capsys):
    """``gjallar wrap --framework http`` was removed in 0.9.0. Anyone
    still invoking it gets a migration-specific error message (NOT just
    the generic "unknown framework" boilerplate), so operators landing
    here from old docs / tutorials / muscle memory understand WHAT
    happened and where to go next.

    Anti-regression: do NOT delete ``_print_http_framework_removed_error``
    or its early-exit call site in ``_resolve_framework``. The helpful
    error is the migration story for the foreseeable future.
    """
    from argparse import Namespace

    from gjallar.cli import _resolve_framework

    rc = _resolve_framework(Namespace(framework="http"))
    out = capsys.readouterr().out

    # Returns exit code 1 — the framework is gone.
    assert rc == 1
    # The error must surface the three migration paths AND the guide.
    assert "removed in 0.9.0" in out
    assert "Mount Gjallar routes" in out
    assert "Implement the Gjallar spec" in out
    assert "Gjallar-migration-http-shim.md" in out
    # ``http`` MUST be absent from the supported-frameworks list shown
    # in the third migration path.
    list_section = out.split("framework-native template")[1]
    assert " http " not in list_section and "<http>" not in list_section


def test_supported_frameworks_does_not_include_http():
    """0.9.0 dropped ``http`` from ``SUPPORTED_FRAMEWORKS``. The CLI
    --framework argparse choices use this tuple, so leaking ``http``
    back in would silently reactivate the removed flag."""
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
        f"`python -m gjallar --help` failed "
        f"(stderr: {result.stderr.strip()})"
    )
    # Same surface as the ``gjallar`` shim — the help text should list
    # the subcommands an operator expects.
    out = result.stdout
    assert "gjallar" in out.lower()
    for subcmd in ("init", "wrap", "verify", "dev"):
        assert subcmd in out, f"`{subcmd}` subcommand missing from --help"


# ---------------------------------------------------------------------------
# slug + scaffold shape
# ---------------------------------------------------------------------------


def test_slug_normalizes_name():
    assert cli._slug("Bella Italia") == "bella-italia"
    assert cli._slug("Mario's Barbershop!") == "mario-s-barbershop"
    assert cli._slug("") == "agent"


def test_cmd_init_scaffolds_claude_template(tmp_path, monkeypatch):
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
    main_py = (target / "main.py").read_text()
    assert "from gjallar import serve, claude" in main_py
    assert 'name="Bella Italia"' in main_py
    assert "['reservations', 'menu']" in main_py
    for f in ("requirements.txt", "Dockerfile", ".env.example", ".gitignore", "README.md"):
        assert (target / f).exists(), f"missing {f}"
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
    # inject $PORT and the app fails to bind because main.py listens on
    # the hardcoded 8080. Regression guard.
    assert 'os.environ.get("PORT"' in main_py, (
        "main.py must respect $PORT for PaaS hosts that inject it"
    )


def test_cmd_init_openai_template_imports_openai(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = _args(name="X", description="Y", capabilities="", provider="openai", dir="x")
    assert cli.cmd_init(args) == 0
    main_py = (tmp_path / "x" / "main.py").read_text()
    assert "from gjallar import serve, openai" in main_py
    assert "OPENAI_API_KEY" in main_py


def test_cmd_init_custom_template_has_handler_stub(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = _args(name="X", description="Y", capabilities="", provider="custom", dir="x")
    assert cli.cmd_init(args) == 0
    main_py = (tmp_path / "x" / "main.py").read_text()
    assert "async def handler" in main_py


def test_cmd_init_rejects_unknown_provider(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    args = _args(name="X", description="Y", capabilities="", provider="bogus", dir="x")
    assert cli.cmd_init(args) == 1
    out = capsys.readouterr().out
    assert "unknown provider" in out


def test_cmd_init_defaults_to_cwd_when_empty_and_no_dir_flag(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = _args(
        name="My Agent",
        description="test",
        capabilities="x",
        provider="custom",
        dir=None,
    )
    assert cli.cmd_init(args) == 0
    assert (tmp_path / "main.py").exists()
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
        provider="custom",
        dir=None,
    )
    assert cli.cmd_init(args) == 0
    assert (tmp_path / "main.py").exists()
    assert (tmp_path / ".git").exists()
    assert (tmp_path / ".gitignore").exists()


def test_cmd_init_with_force_new_falls_back_to_subdir_when_cwd_has_code(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "existing.py").write_text("# not ours\n")
    args = _args(
        name="New Agent",
        description="something",
        capabilities="x",
        provider="custom",
        dir=None,
        force_new=True,
    )
    assert cli.cmd_init(args) == 0
    assert (tmp_path / "new-agent" / "main.py").exists()
    assert (tmp_path / "existing.py").read_text() == "# not ours\n"


def test_cmd_init_refuses_to_clobber_nonempty_dir(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "x"
    target.mkdir()
    (target / "existing.txt").write_text("do not overwrite")
    args = _args(name="X", description="Y", capabilities="", provider="claude", dir="x")
    assert cli.cmd_init(args) == 1
    assert "not empty" in capsys.readouterr().out
    assert (target / "existing.txt").read_text() == "do not overwrite"


# ---------------------------------------------------------------------------
# init TODO-placeholder behavior (0.7.0a4)
# ---------------------------------------------------------------------------
# When the operator does NOT pass --description / --capabilities / --industry,
# the scaffold ships with TODO placeholders rather than prompting for invented
# metadata. There's no code yet for the analyzer to read, so asking the user
# to guess produces vague guesswork. Better: ship the TODO and let them fill
# in by hand later or via `gjallar wrap` once the handler exists.


def test_cmd_init_uses_todo_placeholders_when_no_metadata_flags(tmp_path, monkeypatch):
    """Without --description / --capabilities / --industry flags, the
    generated main.py contains visible TODO placeholders the operator
    can't miss."""
    monkeypatch.chdir(tmp_path)
    args = _args(
        name="My Agent",
        description=None,
        capabilities=None,
        industry=None,
        provider="claude",
        dir="my-agent",
    )
    assert cli.cmd_init(args) == 0
    main_py = (tmp_path / "my-agent" / "main.py").read_text()
    assert 'description="TODO:' in main_py, (
        "description should be a TODO placeholder when --description was not passed"
    )
    assert "TODO:" in main_py and "capabilities" in main_py.lower(), (
        "capabilities should contain a TODO placeholder list"
    )
    assert 'industry="TODO:' in main_py, (
        "industry should be a TODO placeholder when --industry was not passed"
    )
    # README should make the TODO description visible too — not silent.
    readme = (tmp_path / "my-agent" / "README.md").read_text()
    assert "TODO" in readme


def test_cmd_init_does_not_prompt_for_metadata(tmp_path, monkeypatch):
    """Init only prompts for name + provider — not description / capabilities /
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
        name=None,         # forces prompt for name
        description=None,
        capabilities=None,
        industry=None,
        provider=None,     # forces prompt for provider
        dir="any-agent",
    )
    assert cli.cmd_init(args) == 0

    metadata_prompts = [
        msg for msg in prompt_calls
        if "solve" in msg.lower()
        or "capabilities" in msg.lower()
        or "industry" in msg.lower()
    ]
    assert not metadata_prompts, (
        f"init should not prompt for metadata; got: {metadata_prompts}"
    )


def test_cmd_init_industry_flag_overrides_todo(tmp_path, monkeypatch):
    """When --industry is passed, the explicit value lands in main.py
    instead of the TODO placeholder."""
    monkeypatch.chdir(tmp_path)
    args = _args(
        name="Acme",
        description="Italian restaurant",
        capabilities="reservations,menu",
        industry="restaurant",
        provider="claude",
        dir="acme",
    )
    assert cli.cmd_init(args) == 0
    main_py = (tmp_path / "acme" / "main.py").read_text()
    assert 'industry="restaurant"' in main_py
    assert "TODO" not in main_py.split("industry=")[1].split("\n")[0]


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
    self_eval_body = self_eval_body if self_eval_body is not None else {
        "jsonrpc": "2.0",
        "id": "_",
        "result": {"confidence": 0.7, "can_handle": True},
    }
    message_send_body = message_send_body if message_send_body is not None else {
        "jsonrpc": "2.0",
        "id": "_",
        "result": {
            "taskId": "t",
            "status": {"state": "completed"},
            "artifacts": [{"parts": [{"type": "text", "text": "OK"}]}],
        },
    }
    unknown_method_body = unknown_method_body if unknown_method_body is not None else {
        "jsonrpc": "2.0",
        "id": "_",
        "error": {"code": -32601, "message": "Method not found: nonexistent/foo"},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/gjallar.json":
            if card_delay_s:
                time.sleep(card_delay_s)
            return httpx.Response(card_status, json=card_body)
        if request.url.path == "/a2a":
            body = json.loads(request.content)
            method = body.get("method")
            if method == "agenthub/self_evaluate":
                if self_eval_delay_s:
                    time.sleep(self_eval_delay_s)
                return httpx.Response(self_eval_status, json=self_eval_body)
            if method == "message/send":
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
    assert "[PASS] message/send" in out
    # As of 0.8.0, agenthub/self_evaluate is no longer a separate method
    # — verify no longer probes it.
    assert "agenthub/self_evaluate" not in out
    assert "[PASS] unknown-method returns -32601" in out


def test_verify_does_not_probe_removed_self_evaluate_method(capsys):
    """Regression: 0.8.0 removed agenthub/self_evaluate as a JSON-RPC method.
    Verify must NOT probe it — agents that don't implement it (none, since
    we removed it) shouldn't get spurious warnings or pass/fail noise."""
    rc, out = _run_verify("https://verify.example.com", _make_handler(), capsys)
    assert rc == 0
    assert "self_evaluate" not in out
    assert "self-eval" not in out


def test_verify_fails_when_card_missing_endpoints_invoke(capsys):
    bad_card = _good_card_body()
    bad_card["endpoints"] = {"signal": "https://verify.example.com/gjallar/signal"}
    rc, out = _run_verify(
        "https://verify.example.com",
        _make_handler(card_body=bad_card),
        capsys,
    )
    assert rc == 1
    assert "[FAIL] card" in out
    assert "endpoints.invoke" in out


def test_verify_fails_when_unknown_method_does_not_return_minus_32601(capsys):
    handler = _make_handler(
        unknown_method_body={"jsonrpc": "2.0", "id": "_", "result": {}},
    )
    rc, out = _run_verify("https://verify.example.com", handler, capsys)
    assert rc == 1
    assert "[FAIL] unknown-method" in out


def test_verify_skips_https_check_on_localhost(capsys):
    localhost_card = _good_card_body()
    localhost_card["endpoints"]["invoke"] = "http://localhost:8080/a2a"
    rc, out = _run_verify("http://localhost:8080", _make_handler(card_body=localhost_card), capsys)
    assert rc == 0
    assert "skipped (localhost)" in out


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
    assert "origin" in out.lower()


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
    assert "[FAIL] card fetch" in out
    assert "[FAIL] message/send" in out
    assert "[FAIL] unknown-method returns -32601" in out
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
        return httpx.Response(500, content=b"", headers={"content-type": "application/octet-stream"})

    rc, out = _run_verify("http://localhost:8080", connect_refused_handler, capsys)
    assert rc == 1
    # Both probes fail.
    assert "[FAIL] card fetch" in out
    assert "[FAIL] message/send" in out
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
    assert "[FAIL] message/send" in out
    assert "non-JSON" in out
    # Summary still prints — proves the CLI didn't crash.
    assert "verify:" in out


# ---------------------------------------------------------------------------
# wrap — generates an adapter file
# ---------------------------------------------------------------------------


def _forbid_input(monkeypatch, *, reason: str) -> None:
    """Replace ``builtins.input`` with a guard that fails the test if
    called. Used by every test that asserts the wrap command must NOT
    fall through to manual Name/Description/Capabilities prompts after
    auto-generate was the user's stated intent.

    Centralised so future tests share the idiom (and so the trick of
    making input() raise mid-call lives in one named place rather than
    being inlined as ``(_ for _ in ()).throw(...)`` in each test).
    """
    def _boom(*_a, **_kw):
        raise AssertionError(f"manual input prompt fired: {reason}")
    monkeypatch.setattr("builtins.input", _boom)


def _wrap_args(**kw) -> object:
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
    # ``http`` removed in 0.9.0 — see test_wrap_framework_http_removed_helpful_error
    ["google-adk", "langgraph", "crewai", "openai-assistants", "bedrock", "custom"],
)
def test_cmd_wrap_all_frameworks_render(tmp_path, monkeypatch, framework):
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_wrap(_wrap_args(framework=framework)) == 0
    out = tmp_path / "gjallar_deploy.py"
    assert out.exists(), f"{framework} did not write the adapter file"
    text = out.read_text()
    assert "from gjallar import define_agent" in text
    assert "name='Existing Agent'" in text
    assert "['widgets']" in text
    assert "industry='general'" in text
    # As of 0.7.0a2 the rendered file does NOT contain a system= kwarg or a
    # system_prompt variable — serve() at simple.py:212 doesn't accept it.
    # The analyzer's system_prompt suggestion is preview/metadata only.
    assert "system=" not in text, (
        "Generated file should not pass system= to serve(); see 0.7.0a2 "
        "release notes and tests/test_adapters.py::"
        "test_template_omits_system_placeholder."
    )


def test_cmd_wrap_refuses_to_overwrite(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "gjallar_deploy.py"
    target.write_text("# original content — do not overwrite\n")
    assert cli.cmd_wrap(_wrap_args()) == 1
    assert target.read_text() == "# original content — do not overwrite\n"
    assert "already exists" in capsys.readouterr().out


def test_cmd_wrap_tty_prompt_overwrite_yes(tmp_path, monkeypatch):
    """Interactive flow: in a TTY, the operator gets a [y/N] confirm
    prompt instead of a hard error. Answering ``y`` proceeds with the
    wrap pipeline as if ``--force`` had been passed — file is
    overwritten.

    Anti-regression: do NOT remove the TTY branch from the file-exists
    check without a replacement interactive UX. Operators kept hitting
    the hard error and re-running with --force; the prompt is the
    higher-leverage flow.
    """
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "gjallar_deploy.py"
    target.write_text("# stale\n")

    # Pretend we're in a real terminal AND the user types "y".
    # Capture the prompt string so we can assert the explicit [y/N]
    # rendering — operators reading [N] alone couldn't tell what was
    # being asked.
    seen_prompts: list[str] = []
    def _capture_input(prompt: str) -> str:
        seen_prompts.append(prompt)
        return "y"
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", _capture_input)

    rc = cli.cmd_wrap(_wrap_args())
    assert rc == 0
    # File was overwritten with the rendered template.
    assert "from gjallar import define_agent" in target.read_text()
    # The prompt MUST show both options explicitly. ``[N]`` alone is
    # ambiguous — the operator can't tell what to type.
    assert any("[Y/N]" in p for p in seen_prompts), (
        f"overwrite prompt must render as ``[Y/N]``; saw: {seen_prompts}"
    )
    # AND the default-on-Enter behavior must be surfaced explicitly
    # (the [Y/N] symmetric rendering doesn't carry the default in case
    # the way [y/N] does, so the suffix needs to say it out loud).
    assert any("(default: N)" in p for p in seen_prompts), (
        f"overwrite prompt must show ``(default: N)``; saw: {seen_prompts}"
    )


def test_cmd_wrap_tty_prompt_overwrite_no(tmp_path, monkeypatch, capsys):
    """Interactive flow: answering ``N`` (or anything other than y/yes,
    including empty input) leaves the existing file untouched and exits
    1 with a tip about ``--out <other-path>``.
    """
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "gjallar_deploy.py"
    target.write_text("# original content — keep me\n")

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    # Empty input → default False → cancel.
    monkeypatch.setattr("builtins.input", lambda _: "")

    rc = cli.cmd_wrap(_wrap_args())
    assert rc == 1
    out = capsys.readouterr().out
    assert "left untouched" in out
    # Tip surfaces the --out escape hatch so the operator knows their
    # options without re-reading the docs.
    assert "--out" in out
    # File is bit-identical — wrap didn't touch it.
    assert target.read_text() == "# original content — keep me\n"


def test_confirm_renders_symmetric_Y_N_with_default_no(monkeypatch, capsys):
    """``_confirm(default=False)`` renders ``[Y/N] (default: N)`` —
    symmetric uppercase brackets, default surfaced as explicit text
    rather than via case. Anti-regression for the original ambiguous
    ``[N]:`` rendering AND the intermediate ``[y/N]`` POSIX-style
    rendering (replaced 2026-05-26 with the symmetric variant).
    """
    from gjallar.cli import _confirm

    seen: list[str] = []
    def _capture(prompt: str) -> str:
        seen.append(prompt)
        return ""
    monkeypatch.setattr("builtins.input", _capture)

    result = _confirm("Overwrite?", default=False)
    assert result is False  # empty input → default
    assert "[Y/N]" in seen[0]
    assert "(default: N)" in seen[0]


def test_confirm_renders_symmetric_Y_N_with_default_yes(monkeypatch):
    """``_confirm(default=True)`` renders ``[Y/N] (default: Y)`` —
    same symmetric brackets, default-letter flipped to ``Y``."""
    from gjallar.cli import _confirm

    seen: list[str] = []
    def _capture(prompt: str) -> str:
        seen.append(prompt)
        return ""
    monkeypatch.setattr("builtins.input", _capture)

    result = _confirm("Proceed?", default=True)
    assert result is True
    assert "[Y/N]" in seen[0]
    assert "(default: Y)" in seen[0]


def test_confirm_accepts_yes_yes_y_case_insensitive(monkeypatch):
    """``_confirm`` parses y / yes / Y / YES (case-insensitive) as True;
    anything else is False. Empty input returns the default."""
    from gjallar.cli import _confirm

    for affirmative in ("y", "Y", "yes", "YES", "Yes"):
        monkeypatch.setattr("builtins.input", lambda _: affirmative)
        assert _confirm("?", default=False) is True

    for negative in ("n", "N", "no", "NO", "anything else", "1"):
        monkeypatch.setattr("builtins.input", lambda _: negative)
        assert _confirm("?", default=False) is False


def test_cmd_wrap_non_tty_keeps_hard_error(tmp_path, monkeypatch, capsys):
    """Non-interactive flow (CI, pipes, redirected stdin): keep the
    original hard-error behavior. We refuse to overwrite based on an
    implicit default — automation MUST be explicit via ``--force``.

    Anti-regression: don't auto-prompt in non-TTY contexts. Silently
    answering ``N`` on a default would deadlock CI runs; silently
    answering ``Y`` would corrupt deployment scripts.
    """
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "gjallar_deploy.py"
    target.write_text("# protect-me\n")

    # Explicitly non-TTY (matches pytest's default + real CI).
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    # If we accidentally fall into the interactive branch, input() will
    # be called and the test will hang. Make that a hard failure.
    def _fail_input(_):
        raise AssertionError(
            "input() was called in a non-TTY context — TTY guard regressed"
        )
    monkeypatch.setattr("builtins.input", _fail_input)

    rc = cli.cmd_wrap(_wrap_args())
    out = capsys.readouterr().out
    assert rc == 1
    assert "already exists" in out
    assert "--force" in out
    # File untouched.
    assert target.read_text() == "# protect-me\n"


def test_cmd_wrap_force_overwrites(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "gjallar_deploy.py"
    target.write_text("# stale\n")
    assert cli.cmd_wrap(_wrap_args(force=True)) == 0
    assert "from gjallar import define_agent" in target.read_text()


def test_cmd_wrap_respects_custom_out_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_wrap(_wrap_args(out="foo.py")) == 0
    assert (tmp_path / "foo.py").exists()
    assert cli.cmd_wrap(_wrap_args(out="deploy/gjallar.py")) == 0
    assert (tmp_path / "deploy" / "gjallar.py").exists()


def test_cmd_wrap_rejects_unknown_framework(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_wrap(_wrap_args(framework="bogus")) == 1
    assert "unknown framework" in capsys.readouterr().out


def test_cmd_wrap_appends_gjallar_to_existing_requirements(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    req = tmp_path / "requirements.txt"
    req.write_text("fastapi==0.110.0\nhttpx>=0.25\n")
    assert cli.cmd_wrap(_wrap_args(framework="google-adk")) == 0
    text = req.read_text()
    assert "fastapi==0.110.0" in text
    assert "httpx>=0.25" in text
    assert "gjallar" in text
    assert "google-adk" in text


def test_cmd_wrap_does_not_duplicate_existing_pin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    req = tmp_path / "requirements.txt"
    req.write_text("gjallar==0.1.0\n")
    assert cli.cmd_wrap(_wrap_args(framework="custom")) == 0
    lines = [ln for ln in req.read_text().splitlines() if "gjallar" in ln]
    assert len(lines) == 1, f"duplicated pin: {lines}"


def test_cmd_wrap_skips_requirements_if_absent(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_wrap(_wrap_args()) == 0
    assert not (tmp_path / "requirements.txt").exists()


# ---------------------------------------------------------------------------
# dev
# ---------------------------------------------------------------------------


def test_cmd_dev_errors_when_entry_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    class _A:
        entry = "missing.py"

    assert cli.cmd_dev(_A()) == 1
    assert "not found" in capsys.readouterr().out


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
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'x'\ndependencies = ['requests']\n"
    )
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
    (tmp_path / "pyproject.toml").write_text(
        "[build-system]\nrequires = ['hatchling']\n"
    )
    assert cli._detect_existing_project(tmp_path) is None


def test_detect_existing_project_ignores_empty_requirements(tmp_path):
    (tmp_path / "requirements.txt").write_text("")
    assert cli._detect_existing_project(tmp_path) is None


def test_cmd_init_redirects_to_wrap_when_existing_project(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "existing.py").write_text("# my agent\n")
    args = _args(
        name="My Agent",
        description="test",
        capabilities="x",
        provider="custom",
        dir=None,
        force_new=False,
    )
    assert cli.cmd_init(args) == 1
    out = capsys.readouterr().out
    assert "existing Python project" in out
    assert "gjallar wrap" in out
    assert not (tmp_path / "main.py").exists()
    assert not (tmp_path / "my-agent").exists()
    assert (tmp_path / "existing.py").read_text() == "# my agent\n"


def test_cmd_init_force_new_overrides_detection(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "existing.py").write_text("# my agent\n")
    args = _args(
        name="My Agent",
        description="test",
        capabilities="x",
        provider="custom",
        dir=None,
        force_new=True,
    )
    assert cli.cmd_init(args) == 0
    assert (tmp_path / "my-agent" / "main.py").exists()
    assert (tmp_path / "existing.py").read_text() == "# my agent\n"


# ─────────────────────────────────────────────────────────────────
# Telemetry wiring tests for cmd_wrap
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


def test_cmd_wrap_emits_wrap_started_event(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    posted = _capture_posts(monkeypatch)

    # ``--no-llm`` explicitly skips the auth guard + analyzer so we land
    # in the manual prompt path without needing a saved login token.
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)

    answers = iter(["TestAgent", "test desc", "test, agent"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))

    args = _make_wrap_namespace(no_llm=True)
    rc = cmd_wrap(args)
    assert rc == 0

    started_events = [e for e in posted if e.get("event_type") == "wrap_started"]
    assert len(started_events) == 1
    assert started_events[0]["framework"] == "custom"
    assert started_events[0]["sdk_version"]  # non-empty


def test_cmd_wrap_emits_wrap_file_written_event(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    posted = _capture_posts(monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)

    answers = iter(["TestAgent", "test desc", "test, agent"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))

    args = _make_wrap_namespace(no_llm=True)
    cmd_wrap(args)

    written = [e for e in posted if e.get("event_type") == "wrap_file_written"]
    assert len(written) == 1
    assert written[0]["framework"] == "custom"


def test_cmd_wrap_emits_wrap_aborted_on_ctrl_c(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    posted = _capture_posts(monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)

    def raise_kbint(*args, **kwargs):
        raise KeyboardInterrupt()
    monkeypatch.setattr("builtins.input", raise_kbint)

    # ``--no-llm`` puts us in the manual prompt loop where Ctrl-C is the
    # signal we want to test (login flow has its own cancellation path).
    args = _make_wrap_namespace(no_llm=True)
    with pytest.raises(SystemExit) as excinfo:
        cmd_wrap(args)
    assert excinfo.value.code == 130

    aborted = [e for e in posted if e.get("event_type") == "wrap_aborted"]
    assert len(aborted) == 1
    assert aborted[0]["payload"]["reason"] == "ctrl_c"


def test_cmd_wrap_skips_telemetry_when_disabled(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("GJALLAR_TELEMETRY", "off")
    posted = _capture_posts(monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)

    answers = iter(["TestAgent", "test desc", "test, agent"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))

    args = _make_wrap_namespace(no_llm=True)
    cmd_wrap(args)
    assert posted == []


def test_cmd_wrap_emits_prompt_shown_and_answered_for_each_prompt(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    posted = _capture_posts(monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)

    answers = iter(["TestAgent", "test desc", "test, agent"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))

    args = _make_wrap_namespace(no_llm=True)
    cmd_wrap(args)

    shown = [e for e in posted if e.get("event_type") == "wrap_prompt_shown"]
    answered = [e for e in posted if e.get("event_type") == "wrap_prompt_answered"]
    assert len(shown) == 3
    assert len(answered) == 3
    shown_names = [e["payload"]["prompt_name"] for e in shown]
    assert shown_names == ["name", "description", "capabilities"]


def test_cmd_init_does_not_emit_telemetry(tmp_path, monkeypatch):
    from gjallar.cli import cmd_init
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    posted = _capture_posts(monkeypatch)

    args = argparse.Namespace(
        name="TestAgent", description="d", capabilities="a,b",
        provider="custom", dir=None, force_new=False,
    )
    cmd_init(args)
    assert posted == []


# ─────────────────────────────────────────────────────────────────
# Hosted analyzer wiring in cmd_wrap
# ─────────────────────────────────────────────────────────────────


def _make_wrap_namespace(**overrides) -> argparse.Namespace:
    """Build an argparse.Namespace matching cmd_wrap's expected shape."""
    defaults = dict(
        framework="custom", name=None, description=None,
        capabilities=None, out=None, force=False,
        industry=None, system=None, no_llm=False,
        review=False, dry_run=False,
    )
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _fake_token() -> "object":
    """Build a fake AuthToken that's far from expiry."""
    from gjallar import auth
    return auth.AuthToken(
        access_token="ah_access_fake",
        refresh_token="ahr_refresh_fake",
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
        account_id="00000000-0000-0000-0000-000000000001",
        email="user@example.com",
    )


def _valid_proposal_body() -> dict:
    return {
        "name": "AutoWrote",
        "description": "Some description.",
        "industry": "general",
        "capabilities": ["a"],
        "system_prompt": "Be helpful.",
        "confidence": 0.85,
    }


def _patch_hosted_analyzer_post(monkeypatch, body, status=200):
    """Route only /api/v1/sdk/analyze through a fake response.

    Other POSTs (telemetry, etc.) get a 204 stub so they don't blow up.
    """

    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = json.dumps(payload) if isinstance(payload, dict) else str(payload)

        def json(self):
            return self._payload

    def fake_post(url, *, json, **kw):
        if "/sdk/analyze" in url:
            return FakeResp(status, body)
        return FakeResp(204, {})

    monkeypatch.setattr("httpx.post", fake_post)


def test_cmd_wrap_hosted_when_token_present(tmp_path, monkeypatch):
    """Token in ~/.config/gjallar/credentials.json → wrap calls hosted endpoint."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    _patch_hosted_analyzer_post(monkeypatch, _valid_proposal_body())

    (tmp_path / "README.md").write_text("# Test agent\nDoes things.")
    (tmp_path / "main.py").write_text("import gjallar\n")

    rc = cmd_wrap(_make_wrap_namespace())
    assert rc == 0
    written = (tmp_path / "gjallar_deploy.py").read_text()
    assert "AutoWrote" in written


@pytest.mark.auth_gate
def test_cmd_wrap_no_token_triggers_inline_login(tmp_path, monkeypatch, capsys):
    """No token + auto-generate intent → device_login fires inline,
    then the wrap continues with the freshly-issued token.

    Regression for the report where ``gjallar wrap`` silently degraded
    to manual prompts ("Name [My Agent]:", "What do you solve?",
    "Capabilities") whenever the user hadn't logged in. The user's
    expectation is: force the browser login, then proceed — never ask
    for manual input that would just produce garbage entries.
    """
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)

    # 1st call to load_token (in the auth guard) returns None; 2nd call
    # (inside _try_hosted_analyzer) returns the freshly issued token.
    token_iter = iter([None, _fake_token()])
    monkeypatch.setattr("gjallar.auth.load_token", lambda: next(token_iter))

    login_calls: list[dict] = []

    def fake_device_login(**kw):
        login_calls.append(kw)
        return _fake_token()

    monkeypatch.setattr("gjallar.auth.device_login", fake_device_login)
    _patch_hosted_analyzer_post(monkeypatch, _valid_proposal_body())

    _forbid_input(monkeypatch, reason="forced login should bypass manual prompts")

    (tmp_path / "README.md").write_text("# test")
    rc = cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    assert rc == 0
    assert len(login_calls) == 1, "device_login should have been called exactly once"
    assert login_calls[0]["command_hint"] == "gjallar wrap"
    # Banner shown — confirms the auth guard's explanatory print fired.
    # The gate now covers the whole command, not just auto-generate.
    assert "`gjallar wrap` needs you to log in" in out
    # And the wrap actually wrote the file via the analyzer path.
    written = (tmp_path / "gjallar_deploy.py").read_text()
    assert "AutoWrote" in written


@pytest.mark.auth_gate
def test_cmd_wrap_no_token_login_failure_returns_1(tmp_path, monkeypatch, capsys):
    """If device_login raises AuthError, ``cmd_wrap`` exits 1 cleanly
    rather than falling back to manual prompts. The user explicitly
    wanted auto-generate; a manual flow would just produce noise."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)

    from gjallar import auth as auth_mod

    def fake_device_login(**kw):
        raise auth_mod.AuthError("timeout", "user did not authorize")

    monkeypatch.setattr("gjallar.auth.device_login", fake_device_login)

    _forbid_input(monkeypatch, reason="login failure should not trigger manual flow")

    rc = cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    assert rc == 1
    assert "login failed" in out
    # No file written — clean abort.
    assert not (tmp_path / "gjallar_deploy.py").exists()


def test_cmd_wrap_no_token_with_no_llm_skips_login(tmp_path, monkeypatch):
    """``--no-llm`` is an explicit opt-out — must NOT trigger device_login,
    even when no token exists. Critical for CI/headless use."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)

    def fake_device_login(**kw):
        raise AssertionError("device_login fired despite --no-llm")
    monkeypatch.setattr("gjallar.auth.device_login", fake_device_login)

    answers = iter(["ManualAgent", "manual desc", "cap1"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))

    rc = cmd_wrap(_make_wrap_namespace(no_llm=True))
    assert rc == 0
    assert "ManualAgent" in (tmp_path / "gjallar_deploy.py").read_text()


def test_cmd_wrap_no_token_with_explicit_name_skips_login(tmp_path, monkeypatch):
    """Explicit ``--name`` (or any metadata flag) implies user knows what
    they want — must NOT force a login they didn't ask for."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)

    def fake_device_login(**kw):
        raise AssertionError("device_login fired despite explicit --name")
    monkeypatch.setattr("gjallar.auth.device_login", fake_device_login)

    answers = iter(["desc-from-prompt", "caps-from-prompt"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))

    rc = cmd_wrap(_make_wrap_namespace(name="ExplicitName"))
    assert rc == 0
    assert "ExplicitName" in (tmp_path / "gjallar_deploy.py").read_text()


@pytest.mark.auth_gate
def test_cmd_wrap_network_error_on_default_url_hints_dev_override(
    tmp_path, monkeypatch, capsys,
):
    """When device_login fails with network-error AND the SDK is hitting
    the production default URL AND no GJALLAR_API_BASE override is set,
    surface the local-dev escape hatch in the error output.

    Regression: the bare ``ConnectError: [Errno 8] nodename nor servname
    provided`` message gave devs no actionable signal — they couldn't
    tell whether the SDK was hitting prod, staging, or local. This test
    locks in the contract that we print the tried URL and the
    ``GJALLAR_API_BASE`` hint together.
    """
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)
    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)

    from gjallar import auth as auth_mod

    def fake_device_login(**kw):
        raise auth_mod.AuthError("network-error", "could not reach Gjallar")
    monkeypatch.setattr("gjallar.auth.device_login", fake_device_login)

    rc = cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    assert rc == 1
    # New diagnostic info: which URL did we actually try?
    # Localhost-first (0.9.1+): default is http://localhost:8000.
    assert "tried: http://localhost:8000" in out
    # And the "start your local backend" hint:
    assert "uvicorn app.main:app --reload" in out


@pytest.mark.auth_gate
def test_cmd_wrap_network_error_suppresses_dev_hint_when_override_set(
    tmp_path, monkeypatch, capsys,
):
    """If the user explicitly set GJALLAR_API_BASE (i.e. they ARE a
    dev), don't lecture them about setting it again — just say which URL
    failed so they can investigate their local stack."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)
    monkeypatch.setenv("GJALLAR_API_BASE", "http://localhost:8000")

    from gjallar import auth as auth_mod

    def fake_device_login(**kw):
        raise auth_mod.AuthError("network-error", "connection refused")
    monkeypatch.setattr("gjallar.auth.device_login", fake_device_login)

    rc = cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    assert rc == 1
    assert "tried: http://localhost:8000" in out
    # No prod-URL hint — they're already on local dev:
    assert "GJALLAR_API_BASE=http://localhost:8000" not in out.split("tried:")[1]


def test_cmd_wrap_file_exists_short_circuits_before_login(
    tmp_path, monkeypatch, capsys,
):
    """If ``gjallar_deploy.py`` already exists, fail fast — do NOT
    trigger device_login or run the analyzer. Saves the user from a
    multi-second login round-trip just to be told the file conflicts."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: None)

    def fake_device_login(**kw):
        raise AssertionError("device_login fired before file-exists check")
    monkeypatch.setattr("gjallar.auth.device_login", fake_device_login)

    # Pre-create the conflicting file.
    (tmp_path / "gjallar_deploy.py").write_text("# pre-existing — keep me\n")

    rc = cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    assert rc == 1
    assert "already exists" in out
    # File contents untouched.
    assert (tmp_path / "gjallar_deploy.py").read_text() == "# pre-existing — keep me\n"


@pytest.mark.auth_gate
def test_cmd_wrap_revoked_token_retries_login(tmp_path, monkeypatch, capsys):
    """A saved token whose refresh comes back ``unauthorized`` triggers
    re-login automatically — the user shouldn't have to manually delete
    credentials.json before re-running."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)

    from gjallar import auth as auth_mod

    stale_token = _fake_token()
    fresh_token = _fake_token()

    # First load_token returns stale (auth-guard path), subsequent calls
    # return the freshly minted token (saved to disk by device_login).
    token_iter = iter([stale_token, fresh_token, fresh_token])
    monkeypatch.setattr("gjallar.auth.load_token", lambda: next(token_iter))

    # Only the stale token triggers ``unauthorized``; the post-login fresh
    # token is far from expiry and refresh_if_needed should pass it through.
    def fake_refresh(token):
        if token is stale_token:
            raise auth_mod.AuthError("unauthorized", "revoked")
        return token
    monkeypatch.setattr("gjallar.auth.refresh_if_needed", fake_refresh)

    deleted = []
    monkeypatch.setattr(
        "gjallar.auth.delete_token", lambda: deleted.append(True),
    )

    login_calls: list[dict] = []

    def fake_device_login(**kw):
        login_calls.append(kw)
        return fresh_token
    monkeypatch.setattr("gjallar.auth.device_login", fake_device_login)

    _patch_hosted_analyzer_post(monkeypatch, _valid_proposal_body())

    (tmp_path / "README.md").write_text("# test")
    rc = cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    assert rc == 0
    assert deleted == [True], "stale local credentials should be cleared"
    assert len(login_calls) == 1
    assert "no longer valid" in out
    # And the analyzer ran successfully with the fresh token.
    assert "AutoWrote" in (tmp_path / "gjallar_deploy.py").read_text()


def test_cmd_wrap_analyzer_malformed_exits_without_manual(tmp_path, monkeypatch, capsys):
    """Analyzer returns schema-invalid response → wrap exits 1, does NOT
    fall through to manual Name/Description/Capabilities prompts.

    Regression: the previous behaviour was silent degradation — after a
    user explicitly invoked auto-generate (logged in, waited 10s for the
    LLM), they'd suddenly be staring at three interactive prompts.
    That's exactly the experience the wrap command is designed to avoid.
    """
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    # 200 OK but missing required fields → schema-validation-failed.
    _patch_hosted_analyzer_post(monkeypatch, {"name": "incomplete"})

    _forbid_input(monkeypatch, reason="analyzer failure should not trigger manual flow")

    (tmp_path / "README.md").write_text("x")
    rc = cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    assert rc == 1
    assert "auto-generate failed" in out
    assert not (tmp_path / "gjallar_deploy.py").exists()


def test_cmd_wrap_analyzer_401_exits_without_manual(tmp_path, monkeypatch, capsys):
    """A 401 from the hosted endpoint (token rejected mid-flight) →
    exit 1 with the existing ``gjallar login`` hint; no manual prompts.
    """
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    _patch_hosted_analyzer_post(monkeypatch, {"detail": "Unauthorized"}, status=401)

    _forbid_input(monkeypatch, reason="401 from analyzer should not trigger manual flow")

    (tmp_path / "README.md").write_text("x")
    rc = cmd_wrap(_make_wrap_namespace())
    captured = capsys.readouterr().out

    assert rc == 1
    # The analyzer helper still emits its own 401-specific hint.
    assert "gjallar login" in captured
    # And the wrap-level "auto-generate failed" line.
    assert "auto-generate failed" in captured


def test_cmd_wrap_analyzer_429_exits_without_manual(tmp_path, monkeypatch, capsys):
    """Daily quota exhausted → exit 1, surface the reset hint, no
    manual fallback. Auto-generate failed for a deterministic reason —
    asking the user to type the metadata manually wouldn't unblock
    auto-generate."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    _patch_hosted_analyzer_post(
        monkeypatch, {"detail": "daily_quota_exceeded"}, status=429,
    )

    _forbid_input(monkeypatch, reason="quota exhaustion should not trigger manual flow")

    (tmp_path / "README.md").write_text("x")
    rc = cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    assert rc == 1
    assert "daily limit" in out
    assert "auto-generate failed" in out


def test_cmd_wrap_analyzer_unconfigured_500_exits_without_manual(
    tmp_path, monkeypatch, capsys,
):
    """Server-misconfigured 500 (e.g. analyzer_unconfigured because the
    server is missing ANTHROPIC_API_KEY) → exit 1, no manual prompts.

    This is the exact failure mode hit in local dev when the API .env
    has the key but uvicorn was launched without exporting it — the
    analyzer service raises AnalyzerError("server-misconfigured"), the
    router returns 500 with detail='analyzer_unconfigured', and pre-fix
    the SDK silently asked the user to type Name/Description/Capabilities.
    """
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    _patch_hosted_analyzer_post(
        monkeypatch, {"detail": "analyzer_unconfigured"}, status=500,
    )

    _forbid_input(monkeypatch, reason="server misconfig should not trigger manual flow")

    (tmp_path / "README.md").write_text("x")
    rc = cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    assert rc == 1
    assert "auto-generate failed" in out
    assert not (tmp_path / "gjallar_deploy.py").exists()


def test_analyzing_log_shows_actual_api_base_url(tmp_path, monkeypatch, capsys):
    """The "analyzing..." log must surface the ACTUAL API base URL —
    not a hardcoded literal — so operators can spot misconfiguration.

    Anti-regression: the previous behavior hardcoded ``api.gjallar.io``
    in the log even when ``GJALLAR_API_BASE`` was overriding the URL
    to point somewhere else (local dev stack, staging, or a stale
    pointer at a website). Operators couldn't tell their override was
    active. Real bug: a user hit a Next.js 404 page and the log
    insisted "we hit api.gjallar.io" while actually hitting
    `gjallar.io` (the marketing site).
    """
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    monkeypatch.setenv("GJALLAR_API_BASE", "http://localhost:8000")
    # Return a valid proposal so we never get to error paths.
    _patch_hosted_analyzer_post(monkeypatch, _valid_proposal_body())
    (tmp_path / "README.md").write_text("x")

    cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    # Override URL appears verbatim in the analyzing-line:
    assert "localhost:8000" in out, (
        "analyzing-line must show the actual API URL, not the hardcoded "
        f"api.gjallar.io literal. Got: {out!r}"
    )
    # Override status surfaced so the operator knows GJALLAR_API_BASE
    # is active:
    assert "GJALLAR_API_BASE" in out


def test_cmd_wrap_analyzer_html_404_gives_diagnostic_hint(
    tmp_path, monkeypatch, capsys,
):
    """When the analyzer 404s with an HTML body (real-world: operator's
    GJALLAR_API_BASE points at a Next.js marketing site, OR the
    production deployment is missing at the configured URL), the CLI
    must surface a SPECIFIC hint telling them WHAT happened and HOW
    to fix it — not just print the generic "server-error" line.

    Anti-regression: don't lose the HTML-detection branch in
    ``_try_hosted_analyzer``. Operators wasted hours guessing what
    was wrong when the hint should have been one line: "your URL is
    pointing at a website, not the API."
    """
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    # GJALLAR_API_BASE override + HTML 404 response (real Next.js page).
    monkeypatch.setenv("GJALLAR_API_BASE", "https://wrong-site.example")
    _patch_hosted_analyzer_post(
        monkeypatch,
        "<!DOCTYPE html><html><body>Unhandled Thrown Response!</body></html>",
        status=404,
    )
    _forbid_input(monkeypatch, reason="non-TTY hard exit; no fallback")
    (tmp_path / "README.md").write_text("x")

    cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    # The specific "you hit a website, not the API" diagnostic must fire.
    assert "HTML, not JSON" in out
    # The URL we hit must be named explicitly so the operator can act on it.
    assert "wrong-site.example" in out
    # The override-specific recovery hint must surface (unset GJALLAR_API_BASE).
    assert "unset GJALLAR_API_BASE" in out


def test_looks_like_html_response_recognizes_common_patterns():
    """Unit test for the HTML detection heuristic. Must match every
    HTML page shape we've seen in real failure modes:
      * Next.js error pages
      * Apache / nginx default 404s
      * Cloudflare proxy error pages
      * Plain ``<html>`` without DOCTYPE
      * The analyzer's wrapped form ``unexpected HTTP 404: <!DOCTYPE...``
    AND must NOT match JSON, plain text, or empty bodies.
    """
    from gjallar.cli import _looks_like_html_response

    # HTML — should match
    assert _looks_like_html_response("<!DOCTYPE html><html><body>404</body></html>")
    assert _looks_like_html_response("<!doctype html PUBLIC ...><html>")
    assert _looks_like_html_response("<html lang='en'><head></head><body></body></html>")
    assert _looks_like_html_response("  \n  <!DOCTYPE html>")  # leading whitespace
    assert _looks_like_html_response("<HTML><BODY>upper</BODY></HTML>")  # caps
    # Critical: the analyzer wraps HTML responses with a prefix —
    # detection must still fire on this form. This is the exact case
    # the wrap CLI surfaces to the user.
    assert _looks_like_html_response(
        "unexpected HTTP 404: <!DOCTYPE html><html><body>Unhandled "
        "Thrown Response!</body></html>"
    )

    # Not HTML — should NOT match
    assert not _looks_like_html_response('{"error": "not found"}')
    assert not _looks_like_html_response("plain text 404")
    assert not _looks_like_html_response("")
    assert not _looks_like_html_response("404 Not Found")


def test_cmd_wrap_analyzer_500_falls_back_to_manual_in_tty(tmp_path, monkeypatch):
    """Transient analyzer failure (5xx, 404 with HTML body, etc.) IN A TTY
    falls back to interactive manual prompts. The original behavior
    (hard exit + "re-run with --no-llm --name X --description Y") was
    operator-hostile when the backend is broken — the operator's intent
    is still valid, they just need to type the metadata.

    Anti-regression: do NOT remove the TTY-fallback branch from
    ``_try_auto_generate``. Operators get stuck when api.gjallar.io is
    misconfigured (e.g. routed to a Next.js error page) and the wrap
    CLI is their only escape.
    """
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    _patch_hosted_analyzer_post(
        monkeypatch, {"detail": "analyzer_unconfigured"}, status=500,
    )

    # Pretend we're in a real terminal AND prime the manual prompts.
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    # Simulate the operator typing answers for the 3 manual prompts.
    prompt_answers = iter(["Voyager", "Travel concierge", "flight_search"])
    monkeypatch.setattr("builtins.input", lambda _: next(prompt_answers))

    (tmp_path / "README.md").write_text("x")
    rc = cmd_wrap(_make_wrap_namespace())

    assert rc == 0, "wrap should succeed via manual fallback in TTY"
    # The file got written — the analyzer was down but the operator's
    # manually-typed metadata was enough to complete the wrap.
    written = (tmp_path / "gjallar_deploy.py").read_text()
    assert "from gjallar import define_agent" in written
    assert "Voyager" in written


def test_cmd_wrap_analyzer_401_still_hard_exits_in_tty(tmp_path, monkeypatch, capsys):
    """Deterministic analyzer failures (401 / 429 / payload-too-large /
    secret-detected) hard-exit even in a TTY. Falling back to manual
    prompts wouldn't fix the underlying issue — operator needs to
    re-login (401), wait for quota reset (429), shrink the project
    (413), or remove a secret. Asking them to type their metadata
    would just waste their time.

    Anti-regression: the deterministic-failure classification in
    ``_DETERMINISTIC_ANALYZER_FAILURES`` must keep these reasons
    explicitly listed.
    """
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    _patch_hosted_analyzer_post(monkeypatch, {"detail": "Unauthorized"}, status=401)

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    # If we accidentally fall through to manual prompts, fail loudly
    # rather than wait for input forever.
    def _fail_input(_):
        raise AssertionError("401 must not trigger manual fallback in any TTY mode")
    monkeypatch.setattr("builtins.input", _fail_input)

    (tmp_path / "README.md").write_text("x")
    rc = cmd_wrap(_make_wrap_namespace())
    out = capsys.readouterr().out

    assert rc == 1
    # The specific 401 hint must still surface (re-login instruction).
    assert "gjallar login" in out
    # AND the wrap-level "no file written" footer (since we hard-exit).
    assert "auto-generate failed" in out


def test_cmd_wrap_review_flag_triggers_prompt(tmp_path, monkeypatch):
    """--review brings back the interactive prompt loop."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    _patch_hosted_analyzer_post(monkeypatch, _valid_proposal_body())

    (tmp_path / "README.md").write_text("x")
    monkeypatch.setattr("builtins.input", lambda *_: "y")

    rc = cmd_wrap(_make_wrap_namespace(review=True))
    assert rc == 0
    assert (tmp_path / "gjallar_deploy.py").exists()


def test_cmd_wrap_review_flag_n_declines(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    _patch_hosted_analyzer_post(monkeypatch, _valid_proposal_body())

    (tmp_path / "README.md").write_text("x")
    monkeypatch.setattr("builtins.input", lambda *_: "n")

    rc = cmd_wrap(_make_wrap_namespace(review=True))
    assert rc == 0
    assert not (tmp_path / "gjallar_deploy.py").exists()


def test_cmd_wrap_dry_run_does_not_write(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())
    _patch_hosted_analyzer_post(monkeypatch, _valid_proposal_body())

    (tmp_path / "README.md").write_text("x")
    rc = cmd_wrap(_make_wrap_namespace(dry_run=True))
    assert rc == 0
    assert not (tmp_path / "gjallar_deploy.py").exists()


def test_cmd_wrap_no_llm_flag_skips_hosted(tmp_path, monkeypatch):
    """--no-llm forces manual flow even when logged in."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    # Patch httpx.post to make sure the analyzer is NOT called
    posted_urls = []

    def fake_post(url, *, json, **kw):
        posted_urls.append(url)

        class R:
            status_code = 204

            def json(self):
                return {}
        return R()

    monkeypatch.setattr("httpx.post", fake_post)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())

    answers = iter(["X", "x", "a"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))

    rc = cmd_wrap(_make_wrap_namespace(no_llm=True))
    assert rc == 0
    assert all("/sdk/analyze" not in url for url in posted_urls)


def test_cmd_wrap_explicit_name_flag_skips_hosted(tmp_path, monkeypatch):
    """Passing --name implies the user wants manual; skip the analyzer."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)
    posted_urls = []

    def fake_post(url, *, json, **kw):
        posted_urls.append(url)

        class R:
            status_code = 204

            def json(self):
                return {}
        return R()

    monkeypatch.setattr("httpx.post", fake_post)
    monkeypatch.setattr("gjallar.auth.load_token", lambda: _fake_token())

    answers = iter(["d", "a, b"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))

    rc = cmd_wrap(_make_wrap_namespace(name="ExplicitName"))
    assert rc == 0
    assert all("/sdk/analyze" not in url for url in posted_urls)
    written = (tmp_path / "gjallar_deploy.py").read_text()
    assert "ExplicitName" in written


def test_cmd_wrap_refreshes_token_when_near_expiry(tmp_path, monkeypatch):
    """A token near expiry triggers refresh_if_needed before the analyze call."""
    monkeypatch.chdir(tmp_path)
    _telemetry_on_in_tmpdir(tmp_path, monkeypatch)

    from gjallar import auth
    near_token = auth.AuthToken(
        access_token="ah_old",
        refresh_token="ahr_old",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),  # within lead
        account_id="uuid",
        email=None,
    )
    new_token = auth.AuthToken(
        access_token="ah_new",
        refresh_token="ahr_new",
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
        account_id="uuid",
        email=None,
    )

    refresh_called = [False]

    def fake_refresh(token):
        refresh_called[0] = True
        return new_token

    monkeypatch.setattr("gjallar.auth.load_token", lambda: near_token)
    monkeypatch.setattr("gjallar.auth.refresh_if_needed", fake_refresh)
    _patch_hosted_analyzer_post(monkeypatch, _valid_proposal_body())

    (tmp_path / "README.md").write_text("x")
    rc = cmd_wrap(_make_wrap_namespace())
    assert rc == 0
    assert refresh_called[0] is True


# ─────────────────────────────────────────────────────────────────
# cmd_login / cmd_logout
# ─────────────────────────────────────────────────────────────────


def test_cmd_login_runs_device_flow(tmp_path, monkeypatch, capsys):
    """cmd_login calls auth.device_login and prints the email."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from gjallar import auth as auth_mod
    fake_token = auth_mod.AuthToken(
        access_token="ah_fake",
        refresh_token="ahr_fake",
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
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
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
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


# ─────────────────────────────────────────────────────────────────
# Hosted-availability gate
# ─────────────────────────────────────────────────────────────────
#
# The standalone "hint" helper (``_print_hosted_unavailable_hint``) was
# removed when the wrap command started forcing an inline login instead
# of silently degrading to manual prompts. The auth-gate decision is now
# tested end-to-end via ``test_cmd_wrap_no_token_triggers_inline_login``
# and friends above.


def test_should_use_hosted_analyzer_true_by_default():
    args = argparse.Namespace(
        no_llm=False, name=None, description=None,
        capabilities=None, industry=None, system=None,
    )
    assert cli._should_use_hosted_analyzer(args) is True


def test_should_use_hosted_analyzer_false_when_no_llm():
    args = argparse.Namespace(
        no_llm=True, name=None, description=None,
        capabilities=None, industry=None, system=None,
    )
    assert cli._should_use_hosted_analyzer(args) is False


def test_should_use_hosted_analyzer_false_when_explicit_flag():
    args = argparse.Namespace(
        no_llm=False, name="ExplicitName", description=None,
        capabilities=None, industry=None, system=None,
    )
    assert cli._should_use_hosted_analyzer(args) is False


# ─────────────────────────────────────────────────────────────────
# atomic write + confidence banner
# ─────────────────────────────────────────────────────────────────


def test_atomic_write_no_partial_file_on_interrupt(tmp_path, monkeypatch):
    from gjallar.cli import _atomic_write
    target = tmp_path / "test.py"
    target.write_text("ORIGINAL")

    def boom(*a, **kw):
        raise InterruptedError("simulated kill")
    monkeypatch.setattr("os.replace", boom)

    with pytest.raises(InterruptedError):
        _atomic_write(target, "NEW CONTENT")

    assert target.read_text() == "ORIGINAL"


def test_confidence_banner_bands():
    from gjallar.cli import _confidence_banner
    assert "high confidence" in _confidence_banner(0.95)
    assert "high confidence" in _confidence_banner(0.7)
    assert "medium confidence" in _confidence_banner(0.6)
    assert "medium confidence" in _confidence_banner(0.5)
    assert "low confidence" in _confidence_banner(0.49)
    assert "0.32" in _confidence_banner(0.32)


# ─────────────────────────────────────────────────────────────────
# TOML editor flow
# ─────────────────────────────────────────────────────────────────


def _sample_proposal(**overrides):
    base = dict(
        name="Sakura Sushi",
        description="Japanese omakase restaurant.",
        industry="restaurant",
        capabilities=["takes reservations", "lists menu"],
        system_prompt="You are Sakura Sushi. Be warm and precise.",
        confidence=0.84,
        reasoning="From README.",
    )
    base.update(overrides)
    return AnalysisProposal(**base)


def test_editor_command_prefers_EDITOR(monkeypatch, tmp_path):
    monkeypatch.setenv("EDITOR", "nano")
    monkeypatch.delenv("VISUAL", raising=False)
    cmd = _resolve_editor_command(tmp_path / "x.toml")
    assert cmd[0] == "nano"
    assert cmd[-1] == str(tmp_path / "x.toml")


def test_editor_command_falls_back_to_VISUAL(monkeypatch, tmp_path):
    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.setenv("VISUAL", "emacs")
    cmd = _resolve_editor_command(tmp_path / "x.toml")
    assert cmd[0] == "emacs"


def test_editor_command_falls_back_to_vi_on_posix(monkeypatch, tmp_path):
    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setattr("sys.platform", "darwin")
    cmd = _resolve_editor_command(tmp_path / "x.toml")
    assert cmd[0] == "vi"


def test_editor_command_adds_wait_flag_for_vscode(monkeypatch, tmp_path):
    monkeypatch.setenv("EDITOR", "code")
    cmd = _resolve_editor_command(tmp_path / "x.toml")
    assert "--wait" in cmd


def test_editor_command_adds_wait_flag_for_sublime(monkeypatch, tmp_path):
    monkeypatch.setenv("EDITOR", "subl")
    cmd = _resolve_editor_command(tmp_path / "x.toml")
    assert "-w" in cmd


def test_editor_command_does_not_double_add_wait_flag(monkeypatch, tmp_path):
    monkeypatch.setenv("EDITOR", "code --wait --new-window")
    cmd = _resolve_editor_command(tmp_path / "x.toml")
    assert cmd.count("--wait") == 1


def test_editor_command_handles_path_with_args(monkeypatch, tmp_path):
    monkeypatch.setenv("EDITOR", "/usr/local/bin/nvim --noplugin")
    cmd = _resolve_editor_command(tmp_path / "x.toml")
    assert cmd[0] == "/usr/local/bin/nvim"
    assert "--noplugin" in cmd


def test_proposal_round_trip_preserves_all_5_fields():
    original = _sample_proposal()
    text = _proposal_to_toml(original)
    parsed = _proposal_from_toml(text, fallback=original)
    assert parsed.name == original.name
    assert parsed.description == original.description
    assert parsed.industry == original.industry
    assert list(parsed.capabilities) == list(original.capabilities)
    assert parsed.system_prompt == original.system_prompt


def test_proposal_round_trip_preserves_diagnostic_fields_from_fallback():
    original = _sample_proposal(confidence=0.42, reasoning="my reason")
    text = _proposal_to_toml(original)
    parsed = _proposal_from_toml(text, fallback=original)
    assert parsed.confidence == 0.42
    assert parsed.reasoning == "my reason"


def test_proposal_to_toml_handles_special_chars():
    p = _sample_proposal(
        name='Has "quotes" and \\backslashes',
        description="Multi\nline\nstring",
        capabilities=["with 'apostrophes'", 'with "doubles"'],
    )
    text = _proposal_to_toml(p)
    parsed = _proposal_from_toml(text, fallback=p)
    assert parsed.name == p.name
    assert parsed.description == p.description
    assert list(parsed.capabilities) == list(p.capabilities)


def test_proposal_from_toml_raises_on_malformed():
    p = _sample_proposal()
    with pytest.raises(tomllib.TOMLDecodeError):
        _proposal_from_toml("this is = not = valid TOML", fallback=p)


def test_proposal_from_toml_raises_on_validation_violation():
    p = _sample_proposal()
    bad = 'name = "x"\ndescription = "x"\nindustry = "g"\ncapabilities = []\nsystem_prompt = "x"\n'
    import pydantic
    with pytest.raises(pydantic.ValidationError):
        _proposal_from_toml(bad, fallback=p)


def test_edit_in_editor_happy_path(monkeypatch):
    original = _sample_proposal()

    def fake_run(cmd, check):
        tmppath = Path(cmd[-1])
        new_toml = (
            'name = "Edited Name"\n'
            'description = "Edited description."\n'
            'industry = "edited industry"\n'
            'capabilities = ["new cap"]\n'
            'system_prompt = "Edited system prompt."\n'
        )
        tmppath.write_text(new_toml)
        return None

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setenv("EDITOR", "fake-editor")

    result = _edit_proposal_in_editor(original)
    assert result is not None
    assert result.name == "Edited Name"
    assert list(result.capabilities) == ["new cap"]
    assert result.confidence == original.confidence
    assert result.reasoning == original.reasoning


def test_edit_in_editor_empty_save_returns_none(monkeypatch):
    original = _sample_proposal()

    def fake_run(cmd, check):
        Path(cmd[-1]).write_text("")
    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setenv("EDITOR", "fake-editor")

    result = _edit_proposal_in_editor(original)
    assert result is None


def test_edit_in_editor_malformed_toml_prompts_reedit_then_aborts(monkeypatch):
    original = _sample_proposal()

    def fake_run(cmd, check):
        Path(cmd[-1]).write_text("nope nope nope")
    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setenv("EDITOR", "fake-editor")
    monkeypatch.setattr("builtins.input", lambda *_: "n")

    result = _edit_proposal_in_editor(original)
    assert result is None


def test_edit_in_editor_recovers_from_validation_error(monkeypatch):
    original = _sample_proposal()
    call_count = [0]

    def fake_run(cmd, check):
        call_count[0] += 1
        if call_count[0] == 1:
            Path(cmd[-1]).write_text(
                'name = "x"\ndescription = "x"\nindustry = "g"\n'
                'capabilities = []\nsystem_prompt = "x"\n'
            )
        else:
            Path(cmd[-1]).write_text(
                'name = "x"\ndescription = "x"\nindustry = "g"\n'
                'capabilities = ["a"]\nsystem_prompt = "x"\n'
            )

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setenv("EDITOR", "fake-editor")
    monkeypatch.setattr("builtins.input", lambda *_: "y")

    result = _edit_proposal_in_editor(original)
    assert result is not None
    assert list(result.capabilities) == ["a"]
    assert call_count[0] == 2


def test_edit_in_editor_missing_editor_returns_none(monkeypatch):
    original = _sample_proposal()

    def fake_run(cmd, check):
        raise FileNotFoundError(f"no such editor: {cmd[0]}")
    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setenv("EDITOR", "definitely-not-an-editor-xyz")

    result = _edit_proposal_in_editor(original)
    assert result is None


# ─────────────────────────────────────────────────────────────────
# agent_import_block rendering
# ─────────────────────────────────────────────────────────────────


def test_render_agent_import_uses_llm_line_when_provided():
    line = _render_agent_import_block("google-adk", "from agent import root_agent as my_agent")
    assert "from agent import root_agent as my_agent" in line
    assert "noqa" in line
    assert "TODO" not in line


def test_render_agent_import_falls_back_when_none():
    block = _render_agent_import_block("google-adk", None)
    assert "TODO (1 of 1)" in block
    assert "YOUR_MODULE" in block


def test_render_agent_import_falls_back_when_empty_string():
    assert "TODO (1 of 1)" in _render_agent_import_block("google-adk", "")
    assert "TODO (1 of 1)" in _render_agent_import_block("google-adk", "   ")


def test_render_agent_import_unknown_framework_uses_custom_fallback():
    block = _render_agent_import_block("some-future-framework", None)
    assert "TODO (1 of 1)" in block


@pytest.mark.parametrize("framework", sorted(_AGENT_IMPORT_FALLBACK_BLOCKS.keys()))
def test_every_framework_has_a_fallback_block(framework):
    block = _AGENT_IMPORT_FALLBACK_BLOCKS[framework]
    assert "TODO (1 of 1)" in block


# ─────────────────────────────────────────────────────────────────
# Run-anywhere sys.path bootstrap regression test
# ─────────────────────────────────────────────────────────────────
#
# Voyager's first wrap output crashed at ``python gjallar_deploy.py``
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
    """Bootstrap MUST appear in front of every rendered import block.

    Covers both the LLM-provided-line path and the fallback-block path.
    """
    # LLM-provided concrete line
    out_with_line = _render_agent_import_block(
        "google-adk-handler", "from agent import handler as my_agent"
    )
    assert "_sys.path.insert" in out_with_line, (
        "bootstrap missing from LLM-line render; sibling imports will "
        "fail under python -m / runpy launch modes"
    )
    assert "_Path(__file__).resolve().parent" in out_with_line

    # Fallback (analyzer returned None)
    out_fallback = _render_agent_import_block("google-adk-handler", None)
    assert "_sys.path.insert" in out_fallback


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
    block = _render_agent_import_block(
        "google-adk-handler", "from agent import handler as my_agent"
    )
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


# --- verify --probes (iteration 1) ------------------------------------------


def test_agent_verify_capabilities_inproc():
    from starlette.testclient import TestClient

    from gjallar import CapabilitySpec, build_agent
    from gjallar.capabilities import Probe

    agent = build_agent(
        name="B",
        signature_mode="open",
        capabilities=[
            CapabilitySpec(
                id="menu",
                behavior="x",
                probe=Probe(example_input="hi", expect=Probe.contains("hello")),
            )
        ],
        handler=lambda m: "hello there",
    )
    client = TestClient(agent.create_app())
    report = agent.verify_capabilities(post=lambda body: client.post("/a2a", json=body).json())
    assert report.passed is True


def test_verify_probes_flag_parses_and_runs_auto():
    # --probes with no module + dead server: shape checks fail (1), probe
    # section finds no declared specs in cwd and is a no-op. Must not crash.
    rc = cli.main(["verify", "http://127.0.0.1:1", "--probes"])
    assert rc in (0, 1)


def test_verify_probes_before_url_does_not_swallow_url():
    # Regression: --probes is a boolean flag, so `--probes` BEFORE the url must
    # NOT consume the url as its value (the bug a greedy nargs='?' would cause).
    rc = cli.main(["verify", "--probes", "http://127.0.0.1:1"])
    assert rc in (0, 1)


def test_verify_probes_from_explicit_target():
    rc = cli.main(["verify", "--probes-from", "nope.module:agent", "http://127.0.0.1:1"])
    # explicit target import fails → handled, returns an int (not a crash)
    assert isinstance(rc, int)


def test_wrap_banner_points_at_verify_probes_and_publish(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from gjallar import cli
    cli._commit_wrap_output(
        out_path=tmp_path / "gjallar_deploy.py",
        rendered="# x\n", framework="custom", extra_deps=[],
    )
    out = capsys.readouterr().out
    assert "verify --probes" in out
    assert "publish" in out
