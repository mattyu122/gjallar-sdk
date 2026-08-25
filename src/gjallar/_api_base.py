"""Where the Gjallar API lives, for every command that talks to it.

This used to sit in ``analyzer.py``, which made the device-login flow
depend on a module whose real job was uploading the operator's source to
a hosted LLM. When the hosted analyzer was removed, URL resolution had to
survive it: ``auth.py`` resolves ``/api/v1/sdk/auth/*`` through here, and
``cli.py`` prints the resolved value in its network-error diagnostics.

Note for maintainers: ``telemetry.py`` carries its own copy of this
resolution order rather than importing it, so a change here needs a
matching change there.
"""
from __future__ import annotations

import os

# Localhost-first while Gjallar is pre-PMF and the production deployment
# at ``api.gjallar.io`` doesn't exist yet.
#
# Resolution order (highest priority first; see ``_api_base()``):
#   1. ``GJALLAR_API_BASE`` env var — explicit URL override, wins all.
#   2. ``GJALLAR_ENV=production`` — well-known shortcut to the
#      production URL ``PRODUCTION_API_BASE``. Useful once the
#      production backend is deployed: operators flip ONE env var
#      instead of remembering the URL.
#   3. ``GJALLAR_ENV`` anything else (development, staging, blank) —
#      falls through to ``DEVELOPMENT_API_BASE`` below.
#
# When production deploys: update ``PRODUCTION_API_BASE`` to the real
# URL. Operators who set ``GJALLAR_ENV=production`` then get the right
# URL automatically; operators who don't keep developing against
# localhost (which is the goal — see CHANGELOG 0.9.1 + 0.9.2).
DEVELOPMENT_API_BASE = "http://localhost:8000"
PRODUCTION_API_BASE = "https://api.gjallar.io"   # FUTURE — not yet deployed

# Backward-compat alias for tests + downstream callers that imported
# the old name before 0.9.2.
DEFAULT_API_BASE = DEVELOPMENT_API_BASE


def _api_base() -> str:
    """Resolve the Gjallar API base URL.

    Resolution order (highest priority first):
      1. ``GJALLAR_API_BASE`` — explicit URL override, wins everything.
         (Useful for staging URLs, dev VPN-routed prods, or any
         non-canonical target.)
      2. ``GJALLAR_ENV=production`` — well-known shortcut to the
         production URL (``PRODUCTION_API_BASE``). Symmetric with the
         backend's ``GJALLAR_ENV`` env-file selection — operators
         flip one env var to point both at the same environment.
      3. Default — ``DEVELOPMENT_API_BASE`` (``http://localhost:8000``)
         while Gjallar is pre-PMF. Localhost-first means dev experience
         works out of the box without env-var contortions.

    A typo in ``GJALLAR_ENV`` must never route to production, so only the
    exact lowercased string ``production`` is honoured.
    """
    explicit = os.environ.get("GJALLAR_API_BASE")
    if explicit:
        return explicit.rstrip("/")
    env_mode = os.environ.get("GJALLAR_ENV", "").lower()
    if env_mode == "production":
        return PRODUCTION_API_BASE.rstrip("/")
    return DEVELOPMENT_API_BASE.rstrip("/")
