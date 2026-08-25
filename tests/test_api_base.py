"""URL resolution for every command that talks to the Gjallar API.

These six tests moved here verbatim from ``test_analyzer.py`` when the
hosted wrap analyzer was removed. They were never really analyzer tests:
``auth.py`` resolves the device-login endpoints through this helper, so
the anti-regressions below (localhost-first until production deploys, a
typo in ``GJALLAR_ENV`` never routing to production) protect login, not
analysis.
"""
from gjallar._api_base import (
    DEFAULT_API_BASE,
    PRODUCTION_API_BASE,
    _api_base,
)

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
