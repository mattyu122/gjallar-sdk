"""Shared test fixtures for the gjallar test suite."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_telemetry_config(tmp_path_factory, monkeypatch):
    """Hermetic telemetry config for every test in this package.

    Without this, tests that exercise ``the scaffolder`` either (a) read the
    user's real ``~/.config/gjallar/config.json`` or (b) trigger the
    first-run interactive prompt, which deadlocks under pytest's stdin
    capture. Pinning ``XDG_CONFIG_HOME`` to a fresh tmpdir + defaulting
    ``GJALLAR_TELEMETRY=off`` keeps tests silent unless they explicitly
    opt in (see ``tests.test_cli._telemetry_on_in_tmpdir`` for the
    opt-in helper used by telemetry-wiring tests).
    """
    cfg_root = tmp_path_factory.mktemp("xdg_config")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg_root))
    monkeypatch.setenv("GJALLAR_TELEMETRY", "off")


@pytest.fixture(autouse=True)
def _assume_signed_in(monkeypatch, request):
    """Treat every test as signed in unless it is about the account gate.

    ``verify`` and ``publish`` are account-gated, but almost every test here
    is about what those commands DO, not about who may run them. Without this
    the gate reaches ``device_login`` and — in the tests that deliberately
    simulate a TTY — blocks on device-code polling until the whole suite
    times out.

    Mark a test ``@pytest.mark.auth_gate`` to opt out and exercise the real gate.
    """
    if request.node.get_closest_marker("auth_gate"):
        # These tests exercise the INTERACTIVE login flow, which the gate
        # refuses to start without a terminal. pytest captures stdin, so
        # simulate one; the non-TTY refusal has its own test that undoes this.
        monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
        return
    from gjallar import cli

    monkeypatch.setattr(cli, "_ensure_login", lambda *a, **k: True)


@pytest.fixture(autouse=True)
def _isolate_public_url_env(monkeypatch):
    """Keep a developer's shell ``GJALLAR_PUBLIC_URL`` out of the suite.

    ``build_agent`` falls back to that variable when no explicit ``public_url``
    is given, and a set value flips the signature gate from warn to strict.
    Left leaking in, it would make every unsigned request in the server tests
    401 on one machine and pass on another. Tests that are ABOUT the fallback
    set the variable themselves.
    """
    monkeypatch.delenv("GJALLAR_PUBLIC_URL", raising=False)


@pytest.fixture
def every_call_verified(monkeypatch):
    """The signature gate vouches for every call, whatever it carries.

    For tests about what a handler may do on a verified call (read the history
    callback, recall) and not about how the gate decides; the gate itself, with
    real signed proofs, is exercised in test_history_callback.py and
    test_server_wire.py.
    """
    from gjallar.harness.signature import SignatureGate

    monkeypatch.setattr(SignatureGate, "check_shape", lambda self, ctx: True)
    monkeypatch.setattr(SignatureGate, "check", lambda self, ctx: True)
