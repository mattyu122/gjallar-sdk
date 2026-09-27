"""Where the Gjallar API lives, for every command that talks to it.

This used to sit in ``analyzer.py``, which made the device-login flow
depend on a module whose real job was uploading the operator's source to
a hosted LLM. When the hosted analyzer was removed, URL resolution had to
survive it: ``auth.py`` resolves ``/api/v1/sdk/auth/*`` through here,
``_publish_cmd.py`` resolves ``/api/v1/registry/apply``, and ``cli.py``
prints the resolved value in its network-error diagnostics.

Note for maintainers: ``telemetry.py`` calls ``_api_base()`` too, so a
change here moves CLI telemetry with it. It used to carry its own copy of
this order and had drifted — the copy never learned about
``GJALLAR_API_BASE``, so a private or self-hosted backend still got its
usage events posted to the public production endpoint. Keep the order in
this one function.
"""

from __future__ import annotations

import os

# Production-first as of 0.20.0. The overwhelming majority of people who
# run this CLI installed it from PyPI and have no Gjallar backend on their
# own machine; defaulting to localhost meant every one of them got a
# connection-refused traceback from `gjallar login` on their first command.
# Localhost is now what a Gjallar developer opts INTO, not what a stranger
# falls into.
#
# Resolution order (highest priority first; see ``_api_base()``):
#   1. ``GJALLAR_API_BASE`` env var — explicit URL override, wins all.
#   2. ``GJALLAR_ENV=development`` — well-known shortcut to
#      ``DEVELOPMENT_API_BASE`` (localhost), for people running the
#      backend themselves.
#   3. ``GJALLAR_ENV`` anything else (production, staging, blank, unset)
#      — ``PRODUCTION_API_BASE``, the shipped default.
DEVELOPMENT_API_BASE = "http://localhost:8000"
PRODUCTION_API_BASE = "https://api.gjallarai.com"

# Backward-compat alias for tests + downstream callers that imported
# the old name before 0.9.2. It names *the default*, so it tracks the
# default: production as of 0.20.0.
DEFAULT_API_BASE = PRODUCTION_API_BASE


def _api_base() -> str:
    """Resolve the Gjallar API base URL.

    Resolution order (highest priority first):
      1. ``GJALLAR_API_BASE`` — explicit URL override, wins everything.
         (Staging URLs, a VPN-routed prod, a non-canonical target, or a
         localhost backend on a non-default port.)
      2. ``GJALLAR_ENV=development`` — well-known shortcut to
         ``DEVELOPMENT_API_BASE`` (``http://localhost:8000``). Symmetric
         with the backend's ``GJALLAR_ENV`` env-file selection, so one
         env var points both SDK and backend at the same environment.
      3. Default — ``PRODUCTION_API_BASE`` (``https://api.gjallarai.com``).

    Only the exact lowercased string ``development`` selects localhost. A
    typo (``dev``, ``local``) therefore lands on production, which fails
    visibly and safely — an operator sees a real server answer rather than
    a connection-refused they have to guess the cause of.
    """
    explicit = os.environ.get("GJALLAR_API_BASE")
    if explicit:
        return explicit.rstrip("/")
    env_mode = os.environ.get("GJALLAR_ENV", "").lower()
    if env_mode == "development":
        return DEVELOPMENT_API_BASE.rstrip("/")
    return PRODUCTION_API_BASE.rstrip("/")
