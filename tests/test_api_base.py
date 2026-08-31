"""URL resolution for every command that talks to the Gjallar API.

These tests moved here verbatim from ``test_analyzer.py`` when the hosted
wrap analyzer was removed. They were never really analyzer tests: ``auth.py``
resolves the device-login endpoints through this helper and ``_publish_cmd.py``
resolves ``/registry/apply`` through it, so the anti-regressions below protect
login and publish, not analysis.

Flipped in 0.20.0 from localhost-first to production-first. The old default
made the *published* CLI unusable: someone who `pip install gjallar`s has no
backend on their own machine, so `gjallar login` dialled localhost:8000 and
handed them a connection-refused. Localhost is now opted INTO.
"""
from gjallar._api_base import (
    DEFAULT_API_BASE,
    DEVELOPMENT_API_BASE,
    PRODUCTION_API_BASE,
    _api_base,
)

# ─────────────────────────────────────────────────────────────────
# _api_base resolution
# ─────────────────────────────────────────────────────────────────


def test_api_base_defaults_to_production(monkeypatch):
    """A fresh install with no env vars set reaches production.

    Anti-regression: do NOT make localhost the default again. Everyone who
    installs this package from PyPI hits this path, and almost none of them
    are running a Gjallar backend locally.
    """
    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    monkeypatch.delenv("GJALLAR_ENV", raising=False)
    assert _api_base() == PRODUCTION_API_BASE
    assert DEFAULT_API_BASE == "https://api.gjallarai.com", (
        "DEFAULT_API_BASE names the default and must track it. See 0.20.0 "
        "CHANGELOG."
    )


def test_api_base_overrides_via_env(monkeypatch):
    monkeypatch.setenv("GJALLAR_API_BASE", "http://localhost:8000")
    assert _api_base() == "http://localhost:8000"


def test_api_base_strips_trailing_slash(monkeypatch):
    monkeypatch.setenv("GJALLAR_API_BASE", "http://localhost:8000/")
    assert _api_base() == "http://localhost:8000"


# ─────────────────────────────────────────────────────────────────
# GJALLAR_ENV — localhost opt-in (0.20.0+)
# ─────────────────────────────────────────────────────────────────


def test_gjallar_env_development_picks_localhost(monkeypatch):
    """``GJALLAR_ENV=development`` is the well-known shortcut to a local
    backend. Symmetric with the backend's own ``GJALLAR_ENV`` env-file
    selection — a Gjallar developer flips ONE env var to point both SDK
    and backend at the same environment.
    """
    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    for env_value in ("development", "DEVELOPMENT", "Development"):
        monkeypatch.setenv("GJALLAR_ENV", env_value)
        assert _api_base() == DEVELOPMENT_API_BASE, (
            f"GJALLAR_ENV={env_value!r} is the opt-in and is matched "
            "case-insensitively"
        )
    assert DEVELOPMENT_API_BASE == "http://localhost:8000"


def test_gjallar_env_production_and_typos_pick_production(monkeypatch):
    """``production``, unknown values, and typos all resolve to production.

    Anti-regression: only the word ``development`` may select localhost. A
    typo landing on production fails visibly (a real server answers) instead
    of invisibly (connection refused to a port nobody is listening on).
    """
    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    for env_value in ("production", "dev", "develop", "local", "staging", ""):
        monkeypatch.setenv("GJALLAR_ENV", env_value)
        assert _api_base() == PRODUCTION_API_BASE, (
            f"GJALLAR_ENV={env_value!r} must NOT pick the localhost URL"
        )


def test_gjallar_api_base_wins_over_env_mode(monkeypatch):
    """Explicit ``GJALLAR_API_BASE`` always wins, even when
    ``GJALLAR_ENV=development`` is also set. Operator's explicit URL
    is the highest-priority signal.
    """
    monkeypatch.setenv("GJALLAR_API_BASE", "https://my-staging.example")
    monkeypatch.setenv("GJALLAR_ENV", "development")
    assert _api_base() == "https://my-staging.example"
