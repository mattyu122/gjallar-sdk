"""Tests for the SDK telemetry module (Phase 0a)."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import pytest

from gjallar import telemetry


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """Redirect XDG_CONFIG_HOME to a tmpdir so tests don't touch real config."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    # Clear env override if any
    monkeypatch.delenv("GJALLAR_TELEMETRY", raising=False)
    return tmp_path


def test_load_config_returns_none_when_missing(fake_home):
    assert telemetry.load_config() is None


def test_save_config_creates_file_with_0600_mode(fake_home):
    cfg = telemetry.Config(telemetry="on", installation_id=UUID(int=42))
    telemetry.save_config(cfg)
    config_path = fake_home / ".config" / "gjallar" / "config.json"
    assert config_path.exists()
    # Mode check: just the user-owner permission bits
    assert oct(config_path.stat().st_mode & 0o777) == "0o600"
    loaded = json.loads(config_path.read_text())
    assert loaded["telemetry"] == "on"
    assert loaded["installation_id"] == "00000000-0000-0000-0000-00000000002a"


def test_load_config_returns_saved_config(fake_home):
    cfg = telemetry.Config(telemetry="off", installation_id=UUID(int=1))
    telemetry.save_config(cfg)
    loaded = telemetry.load_config()
    assert loaded == cfg


def test_first_run_prompt_yes(monkeypatch, fake_home):
    monkeypatch.setattr("builtins.input", lambda _: "y")
    cfg = telemetry.first_run_prompt()
    assert cfg.telemetry == "on"
    assert isinstance(cfg.installation_id, UUID)
    assert telemetry.load_config() == cfg


def test_first_run_prompt_no(monkeypatch, fake_home):
    monkeypatch.setattr("builtins.input", lambda _: "n")
    cfg = telemetry.first_run_prompt()
    assert cfg.telemetry == "off"


def test_first_run_prompt_default_is_yes(monkeypatch, fake_home):
    """Default (just Enter) -> on (opt-in default for usage telemetry)."""
    monkeypatch.setattr("builtins.input", lambda _: "")
    cfg = telemetry.first_run_prompt()
    assert cfg.telemetry == "on"


def test_env_override_disables_telemetry(fake_home, monkeypatch):
    """GJALLAR_TELEMETRY=off env var overrides config file."""
    cfg = telemetry.Config(telemetry="on", installation_id=UUID(int=1))
    telemetry.save_config(cfg)
    monkeypatch.setenv("GJALLAR_TELEMETRY", "off")
    assert telemetry.is_enabled() is False


def test_is_enabled_returns_true_when_on(fake_home):
    cfg = telemetry.Config(telemetry="on", installation_id=UUID(int=1))
    telemetry.save_config(cfg)
    assert telemetry.is_enabled() is True


def test_post_event_is_silent_when_disabled(fake_home, monkeypatch):
    """If telemetry is off, no HTTP call happens."""
    posts = []
    monkeypatch.setattr("httpx.post", lambda *a, **kw: posts.append((a, kw)))
    # No config saved -> disabled by default
    telemetry.post_event("wrap_started", sdk_version="0.5.0")
    assert posts == []


def test_post_event_swallows_network_errors(fake_home, monkeypatch):
    """Network failure must NEVER raise to the caller."""
    cfg = telemetry.Config(telemetry="on", installation_id=UUID(int=1))
    telemetry.save_config(cfg)
    def raise_connection(*a, **kw):
        import httpx
        raise httpx.ConnectError("simulated network failure")
    monkeypatch.setattr("httpx.post", raise_connection)
    # Should not raise
    telemetry.post_event("wrap_started", sdk_version="0.5.0")


def test_post_event_sends_correct_payload(fake_home, monkeypatch):
    cfg = telemetry.Config(telemetry="on", installation_id=UUID(int=99))
    telemetry.save_config(cfg)
    captured = {}
    class FakeResp:
        status_code = 204
    def fake_post(url, *, json, timeout):
        captured["url"] = url
        captured["json"] = json
        captured["timeout"] = timeout
        return FakeResp()
    monkeypatch.setattr("httpx.post", fake_post)
    telemetry.post_event(
        "wrap_file_written",
        sdk_version="0.5.0",
        framework="google-adk",
        payload={"out_path_basename": "gjallar_deploy.py"},
    )
    assert "telemetry" in captured["url"]
    body = captured["json"]
    assert body["installation_id"] == "00000000-0000-0000-0000-000000000063"
    assert body["event_type"] == "wrap_file_written"
    assert body["sdk_version"] == "0.5.0"
    assert body["framework"] == "google-adk"
    assert body["payload"] == {"out_path_basename": "gjallar_deploy.py"}


# ─────────────────────────────────────────────────────────────────
# Endpoint resolution — telemetry follows the CLI's backend
# ─────────────────────────────────────────────────────────────────
#
# Telemetry defers to ``_api_base()`` instead of resolving its own URL.
# It used to hand-copy the resolution order and, in copying it, omit
# ``GJALLAR_API_BASE`` — so a developer pointing the CLI at a private,
# staging or self-hosted backend kept posting CLI usage events to the
# public production endpoint, invisibly (``post_event`` swallows every
# failure). These tests are the anti-regression for that.


@pytest.fixture
def clean_endpoint_env(monkeypatch):
    """No inherited endpoint env vars — a developer's shell must not decide."""
    for var in ("GJALLAR_TELEMETRY_ENDPOINT", "GJALLAR_API_BASE", "GJALLAR_ENV"):
        monkeypatch.delenv(var, raising=False)


def test_endpoint_defaults_to_production(clean_endpoint_env):
    assert telemetry._resolve_telemetry_endpoint() == (
        "https://api.gjallarai.com/api/v1/sdk/telemetry"
    )
    assert telemetry.TELEMETRY_ENDPOINT_DEFAULT == telemetry._PRODUCTION_TELEMETRY_ENDPOINT


def test_endpoint_follows_gjallar_api_base(clean_endpoint_env, monkeypatch):
    """The regression: ``GJALLAR_API_BASE`` is the override most people set.

    Telemetry must land on the same backend as every other API call, not on
    production.
    """
    monkeypatch.setenv("GJALLAR_API_BASE", "https://staging.internal.example")
    assert telemetry._resolve_telemetry_endpoint() == (
        "https://staging.internal.example/api/v1/sdk/telemetry"
    )


def test_endpoint_strips_trailing_slash_from_api_base(clean_endpoint_env, monkeypatch):
    """No double slash — ``_api_base()`` normalises, telemetry inherits that."""
    monkeypatch.setenv("GJALLAR_API_BASE", "http://localhost:9000/")
    assert telemetry._resolve_telemetry_endpoint() == (
        "http://localhost:9000/api/v1/sdk/telemetry"
    )


def test_endpoint_honours_gjallar_env_development(clean_endpoint_env, monkeypatch):
    monkeypatch.setenv("GJALLAR_ENV", "development")
    assert telemetry._resolve_telemetry_endpoint() == (
        telemetry._DEVELOPMENT_TELEMETRY_ENDPOINT
    )
    assert telemetry._DEVELOPMENT_TELEMETRY_ENDPOINT == (
        "http://localhost:8000/api/v1/sdk/telemetry"
    )


def test_api_base_wins_over_env_mode(clean_endpoint_env, monkeypatch):
    """Same precedence as ``_api_base()``: the explicit URL beats the shortcut."""
    monkeypatch.setenv("GJALLAR_API_BASE", "https://my-staging.example")
    monkeypatch.setenv("GJALLAR_ENV", "development")
    assert telemetry._resolve_telemetry_endpoint() == (
        "https://my-staging.example/api/v1/sdk/telemetry"
    )


def test_explicit_telemetry_endpoint_beats_api_base(clean_endpoint_env, monkeypatch):
    """``GJALLAR_TELEMETRY_ENDPOINT`` stays the highest-priority override.

    It is the only way to send telemetry somewhere other than the backend
    the CLI is using — used verbatim, no path appended.
    """
    monkeypatch.setenv("GJALLAR_TELEMETRY_ENDPOINT", "https://collector.example/ingest")
    monkeypatch.setenv("GJALLAR_API_BASE", "https://staging.internal.example")
    monkeypatch.setenv("GJALLAR_ENV", "development")
    assert telemetry._resolve_telemetry_endpoint() == "https://collector.example/ingest"


def test_post_event_posts_to_the_configured_backend(
    fake_home, clean_endpoint_env, monkeypatch
):
    """End to end: a self-hosted backend must not leak events to production."""
    cfg = telemetry.Config(telemetry="on", installation_id=UUID(int=7))
    telemetry.save_config(cfg)
    monkeypatch.setenv("GJALLAR_API_BASE", "https://backend.internal.example")
    captured = {}

    def fake_post(url, *, json, timeout):
        captured["url"] = url
        return type("FakeResp", (), {"status_code": 204})()

    monkeypatch.setattr("httpx.post", fake_post)
    telemetry.post_event("wrap_started", sdk_version="0.23.0")
    assert captured["url"] == "https://backend.internal.example/api/v1/sdk/telemetry"
    assert "gjallarai.com" not in captured["url"]
