"""Shared test fixtures for the gjall test suite."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_telemetry_config(tmp_path_factory, monkeypatch):
    """Hermetic telemetry config for every test in this package.

    Without this, tests that exercise ``cmd_wrap`` either (a) read the
    user's real ``~/.config/gjall/config.json`` or (b) trigger the
    first-run interactive prompt, which deadlocks under pytest's stdin
    capture. Pinning ``XDG_CONFIG_HOME`` to a fresh tmpdir + defaulting
    ``GJALL_TELEMETRY=off`` keeps tests silent unless they explicitly
    opt in (see ``tests.test_cli._telemetry_on_in_tmpdir`` for the
    opt-in helper used by telemetry-wiring tests).
    """
    cfg_root = tmp_path_factory.mktemp("xdg_config")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg_root))
    monkeypatch.setenv("GJALL_TELEMETRY", "off")
