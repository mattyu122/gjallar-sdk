"""SDK device-code authentication (RFC 8628).

Stores token at ``$XDG_CONFIG_HOME/gjallar/credentials.json`` (defaults
to ``~/.config/gjallar/credentials.json``). Directory mode 0700, file mode
0600 — only the owner can read it. It holds a bearer token; the modes are a
security requirement, not a nicety.

Public API:
  - device_login() -> AuthToken             — full interactive flow
  - load_token() -> AuthToken | None        — read from credentials file
  - refresh_if_needed(token) -> AuthToken   — refresh transparently if near expiry
  - logout(token) -> LogoutResult           — call server revoke + delete file
  - AuthToken dataclass                     — frozen, holds the 5 fields
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import platform
import socket
import time
import webbrowser
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from urllib.parse import urlencode

import httpx

from gjallar._api_base import _api_base as _resolve_api_base

DEFAULT_POLL_INTERVAL_S: Final = 2.0
DEFAULT_DEVICE_TTL_S: Final = 600  # server gives 10 min
REFRESH_LEAD_S: Final = 24 * 3600  # refresh if <1 day from expiry
HTTP_TIMEOUT_S: Final = 10.0

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuthToken:
    """Persisted access + refresh pair for one CLI session."""

    access_token: str
    refresh_token: str
    expires_at: datetime
    account_id: str
    email: str | None = None


@dataclass(frozen=True)
class LogoutResult:
    """What logout actually managed to do — both halves can fail alone.

    ``logout`` used to return None and the CLI announced "token revoked,
    local credentials cleared" unconditionally. Neither claim was checked:
    ``httpx.post`` does not raise on 4xx/5xx, so a rate-limited or
    gateway-failed revoke read exactly like a successful one.
    """

    revoked: bool
    local_cleared: bool
    from_env: bool
    detail: str = ""


class AuthError(Exception):
    """Login / refresh / revoke failure that the CLI should surface."""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


# ---------------------------------------------------------------------------
# Filesystem helpers
# ---------------------------------------------------------------------------


# Non-interactive credential. Set by CI, containers, and anywhere a browser
# cannot open; takes precedence over the credentials file written by
# ``gjallar login``.
TOKEN_ENV = "GJALLAR_API_TOKEN"


def _credentials_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "gjallar"


def _credentials_path() -> Path:
    return _credentials_dir() / "credentials.json"


def _make_private_dirs(directory: Path) -> None:
    """Create ``directory`` and any missing parent, each with mode 0700.

    ``mkdir(parents=True, mode=...)`` gives the mode to the last directory
    only; Node's recursive ``mkdirSync`` gives it to every directory it
    creates, so the npm SDK makes even a missing ``~/.config`` 0700.
    """
    missing = []
    for candidate in (directory, *directory.parents):
        if candidate.is_dir():
            break
        missing.append(candidate)
    for candidate in reversed(missing):
        candidate.mkdir(mode=0o700, exist_ok=True)


def _chmod_quietly(path: Path, mode: int) -> None:
    """``chmod`` that no-ops where the platform has no POSIX modes.

    Some filesystems refuse it. By then the server has issued the token, so
    raising would lose it; the refusal is logged instead.
    """
    if os.name == "nt":
        return
    try:
        os.chmod(path, mode)
    except OSError as exc:
        logger.debug("could not chmod %s: %s: %s", path, type(exc).__name__, exc)


def _api_base() -> str:
    """Resolve the Gjallar API base URL.

    Thin re-export so existing callers and tests that patch
    ``gjallar.auth._api_base`` keep working; the resolution order lives in
    ``gjallar._api_base``.
    """
    return _resolve_api_base()


def _with_code_query(verification_uri: str, user_code: str) -> str:
    """Append ``?code=<user_code>`` to the verification URI.

    The web /cli-auth page reads this query param and pre-fills the form.
    We preserve an existing query string if the server ever decides to add
    one to ``verification_uri`` (e.g. tenant prefix).
    """
    sep = "&" if "?" in verification_uri else "?"
    return f"{verification_uri}{sep}{urlencode({'code': user_code})}"


def _try_open_browser(url: str) -> bool:
    """Best-effort browser launch. Never raises.

    Returns True only when ``webbrowser`` confidently reported success. In
    headless environments (CI, SSH without DISPLAY, sandboxed containers)
    we silently return False so the caller can adapt its messaging — the
    URL is always printed elsewhere as the canonical fallback.
    """
    # Catch broadly: any failure here (webbrowser.Error, OSError from a
    # missing DISPLAY, KeyboardInterrupt while spawning the helper) should
    # degrade gracefully — the URL is printed elsewhere as the fallback.
    try:
        return webbrowser.open(url, new=2)
    except Exception:  # noqa: BLE001
        return False


def _host_hint() -> str:
    """Best-effort short identifier for the current machine.

    Falls back to a stub on platforms that fail to expose a hostname (rare,
    but exists in some sandboxed containers).
    """
    try:
        host = socket.gethostname() or platform.node() or "unknown-host"
    except Exception:
        host = "unknown-host"
    return host[:120]


def load_token() -> AuthToken | None:
    """Read the caller's credentials, or None if absent / malformed.

    ``GJALLAR_API_TOKEN`` wins over the credentials file. Every command that
    needs an account has to work somewhere no browser can open — CI, a
    container, an SSH session — and the device-code flow cannot run there. The
    env token is deliberately non-refreshable (empty ``refresh_token``, far
    expiry): whatever issued it owns its lifetime, and silently rotating a
    credential the environment injected would be wrong. ``refresh_if_needed``
    short-circuits on it.

    Does NOT verify expiry — that's the caller's responsibility
    (``refresh_if_needed`` handles it transparently). The server is the
    final arbiter of whether a token is still valid.
    """
    env_token = (os.environ.get(TOKEN_ENV) or "").strip()
    if env_token:
        return AuthToken(
            access_token=env_token,
            refresh_token="",
            expires_at=datetime.max.replace(tzinfo=UTC),
            account_id="env",
            email=None,
        )

    path = _credentials_path()
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return AuthToken(
            access_token=raw["access_token"],
            refresh_token=raw["refresh_token"],
            expires_at=datetime.fromisoformat(raw["expires_at"]),
            account_id=raw["account_id"],
            email=raw.get("email"),
        )
    except (OSError, KeyError, ValueError, TypeError):
        return None


def save_token(token: AuthToken) -> None:
    """Persist the token with directory mode 0700 and file mode 0600.

    Atomic: write a sibling ``.tmp``, then ``os.replace()`` it over the
    target. The ``.tmp`` is a new file, created 0600: a file written first and
    tightened after is readable by every local user for a moment, and one who
    opens it then keeps the handle — so does one who opened a leftover ``.tmp``.
    """
    directory = _credentials_dir()
    path = _credentials_path()
    _make_private_dirs(directory)
    # mkdir's mode is masked by the umask, and the directory may predate this
    # call — chmod is what actually guarantees 0700.
    _chmod_quietly(directory, 0o700)

    payload = {
        "access_token": token.access_token,
        "refresh_token": token.refresh_token,
        "expires_at": token.expires_at.isoformat(),
        "account_id": token.account_id,
        "email": token.email,
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    # A crashed run may have left a .tmp that others can read and may hold
    # open; the token goes into a new file (O_EXCL), never into that one.
    # O_EXCL also refuses a symlink planted at the .tmp's name.
    tmp.unlink(missing_ok=True)
    # O_BINARY (Windows only) leaves line endings to the text layer, as open()
    # does; without it the C runtime would turn each CRLF into CR CR LF.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(tmp, flags, 0o600), "w") as f:
        f.write(json.dumps(payload, indent=2))
    # os.open's mode is masked by the umask; chmod makes it exactly 0600.
    _chmod_quietly(tmp, 0o600)
    os.replace(tmp, path)
    _chmod_quietly(path, 0o600)


def delete_token() -> None:
    """Remove the local credentials file (used by logout). No-op if absent."""
    path = _credentials_path()
    if path.is_file():
        with contextlib.suppress(OSError):
            path.unlink()


# ---------------------------------------------------------------------------
# Device-code flow
# ---------------------------------------------------------------------------


def _parse_expires_at(raw: object) -> datetime:
    """Coerce a server-returned expires_at value (string or datetime) into UTC dt."""
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=UTC)
    if isinstance(raw, str):
        # Accept ISO-8601 with or without trailing Z
        normalized = raw.replace("Z", "+00:00") if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(normalized)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    raise AuthError(
        "malformed-response",
        f"expires_at has unexpected type {type(raw).__name__}",
    )


def _token_from_response(payload: dict) -> AuthToken:
    """Build an AuthToken from a TokenResponse JSON payload."""
    try:
        return AuthToken(
            access_token=payload["access_token"],
            refresh_token=payload["refresh_token"],
            expires_at=_parse_expires_at(payload["expires_at"]),
            account_id=str(payload["account_id"]),
            email=payload.get("email"),
        )
    except KeyError as exc:
        raise AuthError(
            "malformed-response",
            f"missing field {exc.args[0]!r} in token payload",
        ) from exc


def device_login(
    *,
    host_hint: str | None = None,
    command_hint: str | None = "gjallar login",
    framework_hint: str | None = None,
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    timeout_s: float = HTTP_TIMEOUT_S,
) -> AuthToken:
    """Run the full device-code flow:

    1. POST /api/v1/sdk/auth/device — get user_code + device_code
    2. Print the verification URL + user_code, wait for user to authorize
    3. Poll /api/v1/sdk/auth/token every ~2s until authorized / expired
    4. Save the token to ~/.config/gjallar/credentials.json
    5. Return the token

    Raises ``AuthError`` on network failure, timeout, or user cancellation.
    """
    base = _api_base()

    # --- Step 1: request device code -------------------------------------
    req_payload = {
        "host_hint": host_hint or _host_hint(),
        "command_hint": command_hint,
        "framework_hint": framework_hint,
    }
    try:
        resp = httpx.post(
            f"{base}/api/v1/sdk/auth/device",
            json=req_payload,
            timeout=timeout_s,
        )
    except httpx.HTTPError as exc:
        raise AuthError(
            "network-error",
            f"could not reach Gjallar: {type(exc).__name__}: {exc}",
        ) from exc

    if resp.status_code != 200:
        raise AuthError(
            "server-error",
            f"device-code request failed: HTTP {resp.status_code} {resp.text[:200]}",
        )

    try:
        device_payload = resp.json()
        device_code = device_payload["device_code"]
        user_code = device_payload["user_code"]
        verification_uri = device_payload["verification_uri"]
        expires_in_s = int(device_payload.get("expires_in_s", DEFAULT_DEVICE_TTL_S))
    except (KeyError, ValueError, TypeError) as exc:
        raise AuthError("malformed-response", f"bad device-code payload: {exc}") from exc

    # --- Step 2: surface instructions to the user ------------------------
    # The /cli-auth page accepts `?code=XXX` and pre-fills the form, so we
    # build a complete URL — one click in the browser, no typing.
    complete_uri = _with_code_query(verification_uri, user_code)
    print()
    print(f"  Visit: {verification_uri}")
    print(f"  Enter the code: {user_code}")
    print(f"  (this code expires in ~{expires_in_s // 60} minutes)")
    print()
    # Best-effort browser launch. webbrowser.open() returns False in headless
    # environments (CI, SSH without DISPLAY, Docker). The URL is always
    # printed above so the user can copy/paste manually in that case.
    if _try_open_browser(complete_uri):
        print("  Opened your browser at the login page.")
    print("  Waiting for authorization...")

    # --- Step 3: poll until authorized / expired -------------------------
    deadline = time.monotonic() + expires_in_s
    poll_url = f"{base}/api/v1/sdk/auth/token"
    while time.monotonic() < deadline:
        try:
            poll_resp = httpx.post(
                poll_url,
                json={"device_code": device_code},
                timeout=timeout_s,
            )
        except httpx.HTTPError:
            # Transient network blip — keep polling within the deadline.
            time.sleep(poll_interval_s)
            continue

        if poll_resp.status_code == 200:
            try:
                token = _token_from_response(poll_resp.json())
            except (ValueError, TypeError) as exc:
                raise AuthError(
                    "malformed-response",
                    f"bad token payload: {exc}",
                ) from exc
            save_token(token)
            return token

        if poll_resp.status_code == 400:
            # authorization_pending — still waiting on user
            time.sleep(poll_interval_s)
            continue

        if poll_resp.status_code == 410:
            raise AuthError(
                "device-code-expired",
                "device code expired or was revoked before authorization",
            )

        # Anything else is a hard failure
        raise AuthError(
            "server-error",
            f"poll failed: HTTP {poll_resp.status_code} {poll_resp.text[:200]}",
        )

    raise AuthError(
        "timeout",
        "user did not authorize within the device-code TTL",
    )


def refresh_if_needed(token: AuthToken) -> AuthToken:
    """Rotate (access, refresh) if the access token is within REFRESH_LEAD_S
    of expiry; otherwise return the input unchanged.

    On rotation the new pair is persisted automatically. Raises
    ``AuthError("unauthorized", ...)`` if the server says the refresh token
    is no longer valid (user revoked, server rotation policy, etc.).
    """
    if not token.refresh_token:
        # Env-injected credential — whatever issued it owns its lifetime.
        return token
    expires_ts = token.expires_at.timestamp()
    if expires_ts - time.time() > REFRESH_LEAD_S:
        return token

    base = _api_base()
    try:
        resp = httpx.post(
            f"{base}/api/v1/sdk/auth/refresh",
            json={"refresh_token": token.refresh_token},
            timeout=HTTP_TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        raise AuthError(
            "network-error",
            f"could not reach refresh endpoint: {type(exc).__name__}: {exc}",
        ) from exc

    if resp.status_code == 401:
        raise AuthError("unauthorized", "refresh token rejected by server")
    if resp.status_code != 200:
        raise AuthError(
            "server-error",
            f"refresh failed: HTTP {resp.status_code} {resp.text[:200]}",
        )

    try:
        new_token = _token_from_response(resp.json())
    except (ValueError, TypeError) as exc:
        raise AuthError(
            "malformed-response",
            f"bad refresh payload: {exc}",
        ) from exc
    save_token(new_token)
    return new_token


def logout(token: AuthToken | None) -> LogoutResult:
    """Revoke the server-side token + clear the local credentials file.

    Still best-effort — a failed revoke does NOT stop the local cleanup,
    because the user asked to log out and stale local credentials are worse
    than an un-notified server. What changed is that the caller is now TOLD
    which halves happened, instead of being assured of both.

    ``TOKEN_ENV`` is the other half of that. ``load_token`` returns the
    environment's token without ever reading the file, so this function was
    revoking the env credential and then deleting a DIFFERENT, still-valid
    file credential — one whose refresh token went with it, leaving nothing
    able to revoke it afterwards. An env-supplied token now leaves the file
    alone, and the CLI says so.
    """
    from_env = bool((os.environ.get(TOKEN_ENV) or "").strip())
    revoked = False
    detail = ""

    if token is not None:
        try:
            resp = httpx.post(
                f"{_api_base()}/api/v1/sdk/auth/revoke",
                json={"access_token": token.access_token},
                timeout=5.0,
            )
        except httpx.HTTPError as exc:
            detail = f"could not reach the server ({exc})"
        else:
            # httpx does not raise on 4xx/5xx, so the status code is the only
            # evidence that the revoke actually landed.
            revoked = resp.status_code < 400
            if not revoked:
                detail = f"the server answered HTTP {resp.status_code}"

    local_cleared = False
    if not from_env:
        delete_token()
        local_cleared = True

    return LogoutResult(
        revoked=revoked,
        local_cleared=local_cleared,
        from_env=from_env,
        detail=detail,
    )
