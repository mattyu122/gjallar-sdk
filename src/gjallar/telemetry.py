"""Opt-in CLI telemetry (Phase 0a).

Stores config at ``$XDG_CONFIG_HOME/gjallar/config.json`` (defaults to
``~/.config/gjallar/config.json``). Mode 0600 so other users on a shared
machine can't read the installation_id.

Privacy contract enforced in code: only event_type, sdk_version, framework,
and a payload dict (no paths, no file content) are sent. The installation_id
is a random UUID generated once on first opt-in; it is NEVER tied to an
Gjallar account.

The user can disable telemetry anytime via env var ``GJALLAR_TELEMETRY=off``
or by deleting/editing ``~/.config/gjallar/config.json``.

The five event names all begin ``wrap_`` because they were minted for the
scaffolding command that 0.23.0 removed. They are wire values, pinned by a
``Literal`` on the server (``app/models/sdk_telemetry.py`` in gjallar-api),
so renaming them here alone turns every posted event into a 422. Nothing in
this SDK emits any of them today; if they are ever wired up again, rename
both sides in one change.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import httpx

from gjallar._api_base import (
    DEVELOPMENT_API_BASE,
    PRODUCTION_API_BASE,
    _api_base,
)

# Telemetry does not resolve its own base URL. It CALLS ``_api_base()`` — the
# same function ``auth.py``, ``_publish_cmd.py`` and ``cli.py`` use — and
# appends the telemetry path, so telemetry always lands on whatever backend
# the rest of the CLI is talking to:
#   1. ``GJALLAR_TELEMETRY_ENDPOINT`` — explicit URL override, wins all
#   2. everything ``_api_base()`` honours: ``GJALLAR_API_BASE``, then
#      ``GJALLAR_ENV=development``, then the production default
#
# This module used to hand-copy steps 2-3 and, in copying them, drop
# ``GJALLAR_API_BASE`` — the override most people reach for. Anyone pointing
# the CLI at a private, staging or self-hosted backend that way kept posting
# their command usage to the public production endpoint, silently, because
# ``post_event`` swallows every failure. Do not reintroduce a local copy of
# this order; add to ``_api_base()`` and both subsystems move together.
_TELEMETRY_PATH = "/api/v1/sdk/telemetry"
_DEVELOPMENT_TELEMETRY_ENDPOINT = DEVELOPMENT_API_BASE + _TELEMETRY_PATH
_PRODUCTION_TELEMETRY_ENDPOINT = PRODUCTION_API_BASE + _TELEMETRY_PATH

# Backward-compat alias for callers that imported the old name. Names *the
# default*, so it tracks the default: production as of 0.20.0.
TELEMETRY_ENDPOINT_DEFAULT = _PRODUCTION_TELEMETRY_ENDPOINT
HTTP_TIMEOUT_S = 2.0


def _resolve_telemetry_endpoint() -> str:
    """Resolve the telemetry endpoint.

    ``GJALLAR_TELEMETRY_ENDPOINT`` wins if set — it is the only way to send
    telemetry somewhere other than the backend the CLI is using. Otherwise
    the endpoint is ``_api_base()`` plus the telemetry path, so telemetry
    follows ``GJALLAR_API_BASE`` and ``GJALLAR_ENV`` exactly like every
    other API call. See the note above the constants.
    """
    explicit = os.environ.get("GJALLAR_TELEMETRY_ENDPOINT")
    if explicit:
        return explicit
    return _api_base() + _TELEMETRY_PATH


@dataclass(frozen=True)
class Config:
    telemetry: Literal["on", "off"]
    installation_id: UUID


def _config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "gjallar"


def _config_path() -> Path:
    return _config_dir() / "config.json"


def load_config() -> Config | None:
    """Return the persisted config, or None if not yet created."""
    path = _config_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return Config(
            telemetry=data["telemetry"],
            installation_id=UUID(data["installation_id"]),
        )
    except (OSError, json.JSONDecodeError, KeyError, ValueError):
        return None


def save_config(cfg: Config) -> None:
    """Persist config with mode 0600 (owner-only readable)."""
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "telemetry": cfg.telemetry,
        "installation_id": str(cfg.installation_id),
    }
    path.write_text(json.dumps(payload, indent=2))
    os.chmod(path, 0o600)


def first_run_prompt() -> Config:
    """Ask the user once. Default Y (opt-in recommended).

    Was called from the login-gated second scaffolder that 0.23.0 removed.
    Nothing calls it now: scaffolding is open and silent, so there is no
    gated command left that prompts. See the note on ``cli._prompt``.
    """
    print()
    print("  Help improve gjallar by sharing anonymous usage data? [Y/n]")
    print("  (No code, no file paths, no project content.")
    print("   Change anytime: GJALLAR_TELEMETRY=off, or edit")
    print(f"   {_config_path()}.)")
    try:
        ans = input("  > ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        ans = "n"
    telemetry_val: Literal["on", "off"] = "off" if ans in ("n", "no") else "on"
    cfg = Config(telemetry=telemetry_val, installation_id=uuid4())
    save_config(cfg)
    return cfg


def is_enabled() -> bool:
    """Effective telemetry state. Env var overrides config."""
    env = os.environ.get("GJALLAR_TELEMETRY", "").strip().lower()
    if env == "off":
        return False
    if env == "on":
        return True
    cfg = load_config()
    return cfg is not None and cfg.telemetry == "on"


def post_event(
    event_type: str,
    *,
    sdk_version: str,
    framework: str | None = None,
    payload: dict | None = None,
    endpoint: str | None = None,
) -> None:
    """Fire-and-forget POST. Silent on all failures.

    Network errors are written to a debug log in the config dir but never
    surface to the user. Telemetry must NEVER block or slow the CLI.

    Endpoint resolution (when not passed explicitly):
    ``GJALLAR_TELEMETRY_ENDPOINT`` > whatever ``_api_base()`` resolves
    (``GJALLAR_API_BASE`` > ``GJALLAR_ENV=development`` > production).
    See ``_resolve_telemetry_endpoint`` for details.
    """
    if not is_enabled():
        return
    cfg = load_config()
    if cfg is None:
        return
    if endpoint is None:
        endpoint = _resolve_telemetry_endpoint()
    try:
        httpx.post(
            endpoint,
            json={
                "installation_id": str(cfg.installation_id),
                "event_type": event_type,
                "sdk_version": sdk_version,
                "framework": framework,
                "payload": payload or {},
            },
            timeout=HTTP_TIMEOUT_S,
        )
    except Exception as exc:  # noqa: BLE001 - silent by design
        _log_error(exc)


def _log_error(exc: Exception) -> None:
    """Append errors to telemetry_errors.log for debugging."""
    try:
        log_path = _config_dir() / "telemetry_errors.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a") as f:
            f.write(f"{exc.__class__.__name__}: {exc}\n")
    except Exception:  # noqa: BLE001
        pass  # Even logging failures must be silent.
