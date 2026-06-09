"""Tests for analyzer.collect_project_context + hosted analyzer client."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from gjallar.analyzer import (
    DEFAULT_API_BASE,
    DEFAULT_MAX_CHARS,
    AnalysisProposal,
    AnalyzerError,
    ProjectContext,
    ProjectFile,
    SkippedFile,
    _api_base,
    collect_project_context,
    request_analysis,
)


def _write(root: Path, rel: str, content: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return p


class FakeResponse:
    """Fake httpx.Response-like object for unit tests."""

    def __init__(self, status_code: int, body):
        self.status_code = status_code
        self._body = body
        if isinstance(body, str):
            self.text = body
        else:
            self.text = json.dumps(body)

    def json(self):
        if isinstance(self._body, str):
            return json.loads(self._body)
        return self._body


def _make_fake_response(status_code: int, body):
    return FakeResponse(status_code, body)


# ─────────────────────────────────────────────────────────────────
# Path-based skip
# ─────────────────────────────────────────────────────────────────


def test_skips_env_files(tmp_path):
    _write(tmp_path, ".env", "API_KEY=secret")
    _write(tmp_path, ".env.local", "X=y")
    _write(tmp_path, ".env.production", "X=y")
    _write(tmp_path, "README.md", "hello")
    ctx = collect_project_context(tmp_path)
    included = {f.relpath for f in ctx.files}
    skipped = {s.relpath for s in ctx.skipped}
    assert ".env" in skipped
    assert ".env.local" in skipped
    assert ".env.production" in skipped
    assert "README.md" in included


def test_skips_pem_and_key_files(tmp_path):
    _write(tmp_path, "key.pem", "----BEGIN----")
    _write(tmp_path, "server.key", "----BEGIN----")
    _write(tmp_path, "code.py", "print('hi')")
    ctx = collect_project_context(tmp_path)
    skipped = {s.relpath for s in ctx.skipped}
    assert "key.pem" in skipped
    assert "server.key" in skipped


def test_skips_node_modules_and_venv(tmp_path):
    _write(tmp_path, "node_modules/foo/index.js", "x")
    _write(tmp_path, ".venv/lib/python.py", "x")
    _write(tmp_path, "__pycache__/cache.pyc", "x")
    _write(tmp_path, "dist/output.js", "x")
    _write(tmp_path, "src/main.py", "import gjallar")
    ctx = collect_project_context(tmp_path)
    included = {f.relpath for f in ctx.files}
    assert "src/main.py" in included
    for rel in included:
        assert "node_modules" not in rel
        assert ".venv" not in rel
        assert "__pycache__" not in rel
        assert rel != "dist/output.js"


def test_skips_prior_gjallar_deploy_file(tmp_path):
    """The hosted analyzer must not see its own previous output."""
    _write(tmp_path, "gjallar_deploy.py", "serve(name='Previous Run')")
    _write(tmp_path, "main.py", "print('hi')")
    ctx = collect_project_context(tmp_path)
    included = {f.relpath for f in ctx.files}
    skipped = {s.relpath for s in ctx.skipped}
    assert "gjallar_deploy.py" in skipped
    assert "main.py" in included


# ─────────────────────────────────────────────────────────────────
# Content-based secret scan
# ─────────────────────────────────────────────────────────────────


def test_skips_files_containing_openai_anthropic_key(tmp_path):
    _write(tmp_path, "config.py", 'CLIENT_KEY = "sk-abcdefghijklmnopqrstuvwxyz"')
    _write(tmp_path, "clean.py", "x = 1")
    ctx = collect_project_context(tmp_path)
    skipped = {s.relpath: s for s in ctx.skipped}
    assert "config.py" in skipped
    assert skipped["config.py"].reason == "contains-secret-pattern"
    assert skipped["config.py"].detail == "openai_or_anthropic_key"
    assert "clean.py" in {f.relpath for f in ctx.files}


def test_skips_files_containing_github_pat(tmp_path):
    _write(tmp_path, "ci.py", "TOKEN = 'ghp_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'")
    ctx = collect_project_context(tmp_path)
    skipped = {s.relpath: s for s in ctx.skipped}
    assert "ci.py" in skipped
    assert skipped["ci.py"].detail == "github_pat"


def test_skips_files_containing_aws_key(tmp_path):
    _write(tmp_path, "boto.py", 'aws_id = "AKIAIOSFODNN7EXAMPLE"')
    ctx = collect_project_context(tmp_path)
    assert "boto.py" in {s.relpath for s in ctx.skipped}


def test_skips_files_with_password_assignment(tmp_path):
    _write(tmp_path, "db.py", 'password = "supersecret123"')
    ctx = collect_project_context(tmp_path)
    assert "db.py" in {s.relpath for s in ctx.skipped}


def test_skips_files_with_api_key_assignment(tmp_path):
    _write(tmp_path, "x.py", 'api_key = "abcdefghijklmnopqrstuvwxyz"')
    _write(tmp_path, "y.py", 'API_KEY = "abcdefghijklmnopqrstuvwxyz"')
    ctx = collect_project_context(tmp_path)
    skipped = {s.relpath for s in ctx.skipped}
    assert "x.py" in skipped
    assert "y.py" in skipped


# ─────────────────────────────────────────────────────────────────
# Inclusion order
# ─────────────────────────────────────────────────────────────────


def test_readme_comes_first(tmp_path):
    _write(tmp_path, "random.py", "x = 1")
    _write(tmp_path, "README.md", "# Agent")
    _write(tmp_path, "pyproject.toml", "[project]")
    ctx = collect_project_context(tmp_path)
    order = [f.relpath for f in ctx.files]
    assert order[0] == "README.md"
    assert order.index("pyproject.toml") < order.index("random.py")


def test_framework_importing_file_beats_other(tmp_path):
    _write(tmp_path, "lib.py", "x = 1")
    _write(tmp_path, "my_agent.py", "from google.adk.runners import Runner")
    ctx = collect_project_context(tmp_path)
    order = [f.relpath for f in ctx.files]
    assert order.index("my_agent.py") < order.index("lib.py")


def test_entry_name_beats_other(tmp_path):
    _write(tmp_path, "random.py", "x = 1")
    _write(tmp_path, "main.py", "print('hi')")
    ctx = collect_project_context(tmp_path)
    order = [f.relpath for f in ctx.files]
    assert order.index("main.py") < order.index("random.py")


def test_other_files_sorted_by_mtime_desc(tmp_path):
    """Most-recently-edited first among `other` files."""
    import os
    import time
    older = _write(tmp_path, "older.py", "x = 1")
    time.sleep(0.05)
    _write(tmp_path, "newer.py", "x = 1")
    os.utime(older, (older.stat().st_atime, older.stat().st_mtime - 100))
    ctx = collect_project_context(tmp_path)
    order = [f.relpath for f in ctx.files]
    assert order.index("newer.py") < order.index("older.py")


# ─────────────────────────────────────────────────────────────────
# Budget + truncation
# ─────────────────────────────────────────────────────────────────


def test_budget_excludes_files_when_exhausted(tmp_path):
    _write(tmp_path, "README.md", "x" * 50)
    _write(tmp_path, "huge.py", "y" * 1000)
    _write(tmp_path, "small.py", "z" * 10)
    ctx = collect_project_context(tmp_path, max_chars=100)
    included = {f.relpath for f in ctx.files}
    assert "README.md" in included


def test_mid_file_truncation_marker(tmp_path):
    big = "a" * 10_000 + "b" * 10_000
    _write(tmp_path, "main.py", big)
    ctx = collect_project_context(tmp_path, max_chars=1000)
    target = next(f for f in ctx.files if f.relpath == "main.py")
    assert target.truncated is True
    assert "[TRUNCATED]" in target.content
    assert len(target.content) <= 1000 + 50


# ─────────────────────────────────────────────────────────────────
# Edge cases
# ─────────────────────────────────────────────────────────────────


def test_returns_empty_context_for_nonexistent_path(tmp_path):
    ctx = collect_project_context(tmp_path / "does-not-exist")
    assert ctx.files == ()
    assert ctx.skipped == ()


def test_binary_files_skipped(tmp_path):
    (tmp_path / "blob.bin").write_bytes(b"\x00\x01\x02\x03" * 100)
    _write(tmp_path, "code.py", "x = 1")
    ctx = collect_project_context(tmp_path)
    skipped = {s.relpath: s for s in ctx.skipped}
    assert "blob.bin" in skipped
    assert skipped["blob.bin"].reason == "binary"


def test_estimated_tokens_property(tmp_path):
    _write(tmp_path, "a.py", "x" * 400)   # 100 tokens
    _write(tmp_path, "b.py", "y" * 800)   # 200 tokens
    ctx = collect_project_context(tmp_path)
    assert ctx.estimated_tokens == 300


def test_framework_is_passed_through(tmp_path):
    _write(tmp_path, "x.py", "y")
    ctx = collect_project_context(tmp_path, framework="google-adk")
    assert ctx.framework == "google-adk"


# ─────────────────────────────────────────────────────────────────
# AnalysisProposal model
# ─────────────────────────────────────────────────────────────────


def test_analysis_proposal_validates_required_fields():
    p = AnalysisProposal(
        name="Sakura Sushi",
        description="Japanese omakase restaurant.",
        industry="restaurant",
        capabilities=["takes reservations", "shares menu"],
        system_prompt="You are Sakura Sushi. Be warm but precise.",
        confidence=0.85,
    )
    assert p.name == "Sakura Sushi"
    assert p.prompt_version == "v1"  # default
    assert p.reasoning == ""           # default


def test_analysis_proposal_rejects_empty_capabilities():
    import pydantic
    with pytest.raises(pydantic.ValidationError):
        AnalysisProposal(
            name="x", description="x", industry="general",
            capabilities=[],
            system_prompt="x", confidence=0.5,
        )


def test_analysis_proposal_rejects_too_many_capabilities():
    import pydantic
    with pytest.raises(pydantic.ValidationError):
        AnalysisProposal(
            name="x", description="x", industry="general",
            capabilities=["a"] * 13,
            system_prompt="x", confidence=0.5,
        )


def test_analysis_proposal_rejects_confidence_out_of_range():
    import pydantic
    with pytest.raises(pydantic.ValidationError):
        AnalysisProposal(
            name="x", description="x", industry="general",
            capabilities=["a"],
            system_prompt="x", confidence=1.5,
        )


def test_analysis_proposal_ignores_extra_fields():
    """Forward-compat: unknown fields from the server shouldn't crash validation."""
    p = AnalysisProposal(
        name="x", description="x", industry="general",
        capabilities=["a"],
        system_prompt="x", confidence=0.5,
        unknown_future_field="ok",  # type: ignore[call-arg]
    )
    assert p.name == "x"
    assert not hasattr(p, "unknown_future_field")


def test_analysis_proposal_accepts_agent_import_line():
    p = AnalysisProposal(
        name="X", description="X", industry="general",
        capabilities=["a"], system_prompt="X", confidence=0.5,
        agent_import_line="from agent import root_agent as my_agent",
    )
    assert p.agent_import_line == "from agent import root_agent as my_agent"


def test_analysis_proposal_agent_import_line_defaults_to_none():
    p = AnalysisProposal(
        name="X", description="X", industry="general",
        capabilities=["a"], system_prompt="X", confidence=0.5,
    )
    assert p.agent_import_line is None


# ─────────────────────────────────────────────────────────────────
# _api_base resolution
# ─────────────────────────────────────────────────────────────────


def test_api_base_defaults_to_localhost_pre_pmf(monkeypatch):
    """0.9.1+: ``DEFAULT_API_BASE`` is ``http://localhost:8000`` while
    Gjallar is pre-PMF and the production deployment at
    ``api.gjallar.io`` doesn't exist yet.

    Anti-regression: do NOT flip this back to ``https://api.gjallar.io``
    until the production backend is actually deployed and DNS-resolvable
    at that subdomain. Otherwise every ``gjallar wrap`` invocation
    silently fails with NXDOMAIN / connection refused.
    """
    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    assert _api_base() == DEFAULT_API_BASE
    assert DEFAULT_API_BASE == "http://localhost:8000", (
        "DEFAULT_API_BASE must stay localhost-first until production "
        "deploys. See 0.9.1 CHANGELOG."
    )


def test_api_base_overrides_via_env(monkeypatch):
    monkeypatch.setenv("GJALLAR_API_BASE", "http://localhost:8000")
    assert _api_base() == "http://localhost:8000"


def test_api_base_strips_trailing_slash(monkeypatch):
    monkeypatch.setenv("GJALLAR_API_BASE", "http://localhost:8000/")
    assert _api_base() == "http://localhost:8000"


# ─────────────────────────────────────────────────────────────────
# GJALLAR_ENV — production shortcut (0.9.2+)
# ─────────────────────────────────────────────────────────────────


def test_gjallar_env_production_picks_production_url(monkeypatch):
    """``GJALLAR_ENV=production`` is a well-known shortcut to the
    production URL. Symmetric with the backend's ``GJALLAR_ENV``
    env-file selection — operators flip ONE env var to point both
    SDK and backend at the same environment.
    """
    from gjallar.analyzer import PRODUCTION_API_BASE

    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    monkeypatch.setenv("GJALLAR_ENV", "production")
    assert _api_base() == PRODUCTION_API_BASE.rstrip("/")


def test_gjallar_env_development_picks_localhost(monkeypatch):
    """``GJALLAR_ENV=development`` (explicit) and unset both pick
    localhost. Anti-regression: unknown / typo values (e.g. ``prod``,
    ``staging``) must NOT silently route to production — they fall
    back to development for safety.
    """
    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    for env_value in ("development", "staging", "prod", "PROD", ""):
        monkeypatch.setenv("GJALLAR_ENV", env_value)
        assert _api_base() == "http://localhost:8000", (
            f"GJALLAR_ENV={env_value!r} must NOT pick production URL"
        )


def test_gjallar_api_base_wins_over_env_mode(monkeypatch):
    """Explicit ``GJALLAR_API_BASE`` always wins, even when
    ``GJALLAR_ENV=production`` is also set. Operator's explicit URL
    is the highest-priority signal.
    """
    monkeypatch.setenv("GJALLAR_API_BASE", "https://my-staging.example")
    monkeypatch.setenv("GJALLAR_ENV", "production")
    assert _api_base() == "https://my-staging.example"


# ─────────────────────────────────────────────────────────────────
# request_analysis — hosted endpoint client
# ─────────────────────────────────────────────────────────────────


def _valid_response_body() -> dict:
    return {
        "name": "Sakura Sushi",
        "description": "Japanese omakase reservation agent.",
        "industry": "restaurant",
        "capabilities": ["takes reservations", "lists menu items"],
        "system_prompt": "You are Sakura Sushi. Be warm and precise.",
        "agent_import_line": "from agent import root_agent as my_agent",
        "confidence": 0.85,
        "reasoning": "From the README.",
        "model_version": "claude-haiku-4-5-20251201",
    }


def test_request_analysis_calls_hosted_endpoint(tmp_path, monkeypatch):
    """The SDK POSTs to GJALLAR_API_BASE/api/v1/sdk/analyze with Bearer auth."""
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    captured: dict = {}

    def fake_post(url, *, json, headers, timeout):
        captured["url"] = url
        captured["json"] = json
        captured["headers"] = headers
        captured["timeout"] = timeout
        return _make_fake_response(200, _valid_response_body())

    monkeypatch.setattr("httpx.post", fake_post)
    monkeypatch.setenv("GJALLAR_API_BASE", "http://localhost:8000")
    result = request_analysis(ctx, access_token="ah_fake", sdk_version="0.7.0a1")

    assert captured["url"] == "http://localhost:8000/api/v1/sdk/analyze"
    assert captured["headers"]["Authorization"] == "Bearer ah_fake"
    assert captured["headers"]["Content-Type"] == "application/json"
    assert captured["json"]["sdk_version"] == "0.7.0a1"
    assert captured["json"]["files"][0]["path"] == "README.md"
    assert captured["json"]["files"][0]["content"] == "x"
    assert result.name == "Sakura Sushi"
    assert result.confidence == 0.85


def test_request_analysis_passes_framework(tmp_path, monkeypatch):
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path, framework="google-adk")
    captured: dict = {}

    def fake_post(url, *, json, headers, timeout):
        captured["json"] = json
        return _make_fake_response(200, _valid_response_body())

    monkeypatch.setattr("httpx.post", fake_post)
    request_analysis(ctx, access_token="ah_fake", sdk_version="0.7.0a1")
    assert captured["json"]["framework"] == "google-adk"


def test_request_analysis_raises_on_empty_context():
    empty = ProjectContext(framework=None, files=(), skipped=())
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(empty, access_token="ah_fake", sdk_version="0.7.0a1")
    assert exc.value.reason == "empty-context"


def test_request_analysis_handles_401_unauthorized(tmp_path, monkeypatch):
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **kw: _make_fake_response(401, {"detail": "Unauthorized"}),
    )
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="bad", sdk_version="x")
    assert exc.value.reason == "unauthorized"


def test_request_analysis_handles_429_rate_limited(tmp_path, monkeypatch):
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **kw: _make_fake_response(429, {"detail": "daily_quota_exceeded"}),
    )
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "rate-limited"


def test_request_analysis_handles_413_payload_too_large(tmp_path, monkeypatch):
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **kw: _make_fake_response(413, {"detail": "too big"}),
    )
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "payload-too-large"


def test_request_analysis_handles_422_secret_detected(tmp_path, monkeypatch):
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    body = {"detail": "file secret.py contains potential secret (api_key)"}
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **kw: _make_fake_response(422, body),
    )
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "secret-detected"


def test_request_analysis_handles_422_schema_validation(tmp_path, monkeypatch):
    """A 422 without a 'secret' substring is a generic schema-validation failure."""
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    body = {"detail": "path 'foo/../bar' invalid: path must not contain '..'"}
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **kw: _make_fake_response(422, body),
    )
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "schema-validation-failed"


def test_request_analysis_handles_503_service_unavailable(tmp_path, monkeypatch):
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **kw: _make_fake_response(503, {"detail": "killed"}),
    )
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "service-unavailable"


def test_request_analysis_handles_500_server_error(tmp_path, monkeypatch):
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **kw: _make_fake_response(500, {"detail": "boom"}),
    )
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "server-error"


def test_request_analysis_handles_502_server_error(tmp_path, monkeypatch):
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **kw: _make_fake_response(502, {"detail": "upstream"}),
    )
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "server-error"


def test_request_analysis_handles_unexpected_status(tmp_path, monkeypatch):
    """Anything that isn't a 200 / known error code is a server-error."""
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **kw: _make_fake_response(418, {"detail": "teapot"}),
    )
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "server-error"


def test_request_analysis_handles_timeout(tmp_path, monkeypatch):
    import httpx
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)

    def raise_timeout(*a, **kw):
        raise httpx.TimeoutException("read timeout")

    monkeypatch.setattr("httpx.post", raise_timeout)
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "network-error"
    assert "timeout" in exc.value.detail.lower()


def test_request_analysis_handles_network_error(tmp_path, monkeypatch):
    import httpx
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)

    def raise_conn(*a, **kw):
        raise httpx.ConnectError("dns failure")

    monkeypatch.setattr("httpx.post", raise_conn)
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "network-error"


def test_request_analysis_handles_malformed_response(tmp_path, monkeypatch):
    """200 OK but body isn't JSON."""
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)

    class BrokenResp:
        status_code = 200
        text = "not json"

        def json(self):
            raise ValueError("not valid json")

    monkeypatch.setattr("httpx.post", lambda *a, **kw: BrokenResp())
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "malformed-response"


def test_request_analysis_handles_schema_validation_failure(tmp_path, monkeypatch):
    """200 OK with JSON but missing required fields → schema-validation-failed."""
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    bad_body = {"name": "X"}  # missing description, capabilities, etc.
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **kw: _make_fake_response(200, bad_body),
    )
    with pytest.raises(AnalyzerError) as exc:
        request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert exc.value.reason == "schema-validation-failed"


def test_request_analysis_default_api_base(tmp_path, monkeypatch):
    """When GJALLAR_API_BASE is unset, request_analysis uses production."""
    _write(tmp_path, "README.md", "x")
    ctx = collect_project_context(tmp_path)
    captured: dict = {}

    def fake_post(url, *, json, headers, timeout):
        captured["url"] = url
        return _make_fake_response(200, _valid_response_body())

    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    monkeypatch.setattr("httpx.post", fake_post)
    request_analysis(ctx, access_token="ah_fake", sdk_version="x")
    assert captured["url"] == f"{DEFAULT_API_BASE}/api/v1/sdk/analyze"
