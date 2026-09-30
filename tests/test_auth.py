"""Tests for the SDK device-code auth module."""

from __future__ import annotations

import _pyio
import io
import json
import logging
import os
import pathlib
import stat
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from gjallar import auth


@pytest.fixture(autouse=True)
def _no_real_browser(monkeypatch):
    """Prevent ``device_login`` tests from launching a real browser window.

    The default ``webbrowser.open`` would actually pop up the user's
    browser on the dev machine. We replace it with a no-op recorder so
    every test in this module stays headless. Tests that want to assert
    on the URL passed to ``webbrowser.open`` receive the captured list
    via the fixture yield (declare ``_no_real_browser`` as a parameter).
    """
    opened: list[str] = []
    monkeypatch.setattr(
        "webbrowser.open",
        lambda url, *a, **kw: opened.append(url) or True,
    )
    yield opened


@pytest.fixture(autouse=True)
def _no_env_token(monkeypatch):
    """This file tests the credentials FILE; ``GJALLAR_API_TOKEN`` would shadow it.

    ``load_token`` reads the env token first, so a developer who exports one
    would see every file test here fail. Tests that want it set it themselves.
    """
    monkeypatch.delenv(auth.TOKEN_ENV, raising=False)


def _make_token(*, expires_in_s: int = 30 * 24 * 3600) -> auth.AuthToken:
    return auth.AuthToken(
        access_token="ah_access_fake",
        refresh_token="ahr_refresh_fake",
        expires_at=datetime.now(UTC) + timedelta(seconds=expires_in_s),
        account_id="00000000-0000-0000-0000-000000000001",
        email="user@example.com",
    )


def _make_fake_response(status_code: int, body):
    class FakeResp:
        def __init__(self):
            self.status_code = status_code
            self._body = body
            self.text = json.dumps(body) if not isinstance(body, str) else body

        def json(self):
            if isinstance(self._body, str):
                raise ValueError("not json")
            return self._body

    return FakeResp()


# ─────────────────────────────────────────────────────────────────
# File round-trip
# ─────────────────────────────────────────────────────────────────


def test_save_load_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    token = _make_token()
    auth.save_token(token)

    loaded = auth.load_token()
    assert loaded is not None
    assert loaded.access_token == token.access_token
    assert loaded.refresh_token == token.refresh_token
    assert loaded.account_id == token.account_id
    assert loaded.email == token.email
    # Compare expires_at via timestamp to side-step microsecond serialization
    assert loaded.expires_at.timestamp() == pytest.approx(
        token.expires_at.timestamp(),
        abs=1.0,
    )


def test_save_token_mode_0600(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    auth.save_token(_make_token())
    mode = stat.S_IMODE(os.stat(auth._credentials_path()).st_mode)
    assert mode == 0o600


POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX file modes")


@pytest.fixture
def usual_umask():
    """Run under the umask most machines have, so a mode left to it shows."""
    previous = os.umask(0o022)
    yield
    os.umask(previous)


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def _tmp_path() -> pathlib.Path:
    return pathlib.Path(f"{auth._credentials_path()}.tmp")


def _leave_a_readable_tmp() -> None:
    """What a crash of an older pip left behind: a .tmp every user can read."""
    auth._credentials_dir().mkdir(parents=True, exist_ok=True)
    _tmp_path().write_text("stale")
    os.chmod(_tmp_path(), 0o644)


@POSIX_ONLY
def test_save_token_creates_every_missing_directory_owner_only(tmp_path, monkeypatch, usual_umask):
    # Node's recursive mkdir gives its mode to every directory it creates, so
    # the npm SDK makes even a missing $XDG_CONFIG_HOME 0700.
    config = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    auth.save_token(_make_token())
    assert _mode(config) == 0o700
    assert _mode(auth._credentials_dir()) == 0o700


@POSIX_ONLY
def test_save_token_tightens_an_existing_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    auth._credentials_dir().mkdir()
    os.chmod(auth._credentials_dir(), 0o755)
    auth.save_token(_make_token())
    assert _mode(auth._credentials_dir()) == 0o700


@POSIX_ONLY
@pytest.mark.parametrize("leftover", [False, True], ids=["fresh", "over-a-leftover-tmp"])
def test_save_token_never_leaves_the_token_readable_by_others(
    leftover, tmp_path, monkeypatch, usual_umask
):
    # A file written first and tightened after is 0644 for a moment, and a
    # reader who opens it then keeps the handle. So record the .tmp's mode
    # each time save_token touches it with the token inside: already 0600.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    if leftover:
        _leave_a_readable_tmp()
    token = _make_token()
    seen: list[int] = []

    def watching(real):
        def call(*args, **kwargs):
            if _tmp_path().exists() and token.access_token in _tmp_path().read_text():
                seen.append(_mode(_tmp_path()))
            return real(*args, **kwargs)

        return call

    monkeypatch.setattr(os, "chmod", watching(os.chmod))
    monkeypatch.setattr(os, "replace", watching(os.replace))
    auth.save_token(token)
    assert seen, "save_token no longer chmods or renames the .tmp"
    assert set(seen) == {0o600}


@POSIX_ONLY
def test_save_token_tightens_a_leftover_tmp_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    _leave_a_readable_tmp()
    auth.save_token(_make_token())
    assert _mode(auth._credentials_path()) == 0o600
    assert not _tmp_path().exists()


@POSIX_ONLY
def test_a_reader_holding_a_leftover_tmp_open_never_sees_the_token(tmp_path, monkeypatch):
    # Tightening a file does not close a handle opened while it was readable,
    # so the token must go into a new file, never into the leftover one.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    _leave_a_readable_tmp()
    token = _make_token()
    with open(_tmp_path(), encoding="utf-8") as held:
        auth.save_token(token)
        held.seek(0)
        assert token.access_token not in held.read()


@POSIX_ONLY
@pytest.mark.parametrize("leftover", [False, True], ids=["fresh", "over-a-leftover-tmp"])
def test_save_token_keeps_the_token_when_chmod_is_refused(
    leftover, tmp_path, monkeypatch, usual_umask, caplog
):
    # Some filesystems refuse chmod. The server has already issued the token
    # by now, so raising would lose it, and every retry the next one. The file
    # is still 0600: it was created so, not tightened afterwards.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    if leftover:
        _leave_a_readable_tmp()

    def refuse(*args, **kwargs):
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(os, "chmod", refuse)
    token = _make_token()
    with caplog.at_level(logging.DEBUG, logger="gjallar.auth"):
        auth.save_token(token)

    assert auth.load_token() == token
    assert _mode(auth._credentials_path()) == 0o600
    assert "could not chmod" in caplog.text


# The two SDKs write the same JSON but not the same bytes (typescript/DESIGN.md,
# Accepted deviations). typescript/tests/auth.test.ts replays the same cases.
CREDENTIALS = json.loads(
    (pathlib.Path(__file__).parent / "vectors" / "credentials.json").read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("linesep", ["\n", "\r\n"], ids=["lf", "windows"])
@pytest.mark.parametrize("case", CREDENTIALS, ids=lambda c: c["name"])
def test_save_token_writes_the_recorded_bytes(case, linesep, tmp_path, monkeypatch):
    # Text mode ends each line in os.linesep. The C io fixes the line ending
    # when CPython is built, so both are simulated with _pyio, which reads
    # os.linesep when a file is opened.
    monkeypatch.setattr(os, "linesep", linesep)
    monkeypatch.setattr(io, "open", _pyio.open)
    probe = tmp_path / "probe.txt"
    probe.write_text("a\n", encoding="utf-8")
    assert probe.read_bytes() == f"a{linesep}".encode(), "line endings are not simulated"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    auth.save_token(auth._token_from_response(case["server_sends"]))

    expected = case["pip_writes"].replace("\n", linesep).encode("ascii")
    assert auth._credentials_path().read_bytes() == expected


@pytest.mark.parametrize("case", CREDENTIALS, ids=lambda c: c["name"])
def test_load_token_reads_the_bytes_the_npm_sdk_writes(case, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    path = auth._credentials_path()
    path.parent.mkdir(parents=True)
    path.write_bytes(case["npm_writes"].encode("utf-8"))

    sent = case["server_sends"]
    assert auth.load_token() == auth.AuthToken(
        access_token=sent["access_token"],
        refresh_token=sent["refresh_token"],
        expires_at=datetime.fromisoformat(case["reads_back"]["expires_at"]),
        account_id=sent["account_id"],
        email=case["reads_back"]["email"],
    )


def test_load_token_returns_none_when_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert auth.load_token() is None


def test_load_token_returns_none_when_file_corrupt(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cred_path = auth._credentials_path()
    cred_path.parent.mkdir(parents=True, exist_ok=True)
    cred_path.write_text("{this is not valid json")
    assert auth.load_token() is None


def test_load_token_returns_none_when_missing_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cred_path = auth._credentials_path()
    cred_path.parent.mkdir(parents=True, exist_ok=True)
    cred_path.write_text(json.dumps({"access_token": "x"}))
    assert auth.load_token() is None


def test_delete_token_removes_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    auth.save_token(_make_token())
    assert auth._credentials_path().exists()
    auth.delete_token()
    assert not auth._credentials_path().exists()


def test_delete_token_noop_when_absent(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    # Must not raise
    auth.delete_token()


# ─────────────────────────────────────────────────────────────────
# device_login
# ─────────────────────────────────────────────────────────────────


def test_device_login_happy_path(tmp_path, monkeypatch):
    """Server returns code on first request, token on second poll."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("GJALLAR_API_BASE", "http://localhost:8000")

    calls = []

    expires_at = (datetime.now(UTC) + timedelta(days=30)).isoformat()

    def fake_post(url, *, json, timeout):
        calls.append((url, json))
        if url.endswith("/api/v1/sdk/auth/device"):
            return _make_fake_response(
                200,
                {
                    "device_code": "dc_fake",
                    "user_code": "AB12-CD34",
                    "verification_uri": "http://localhost:5173/cli-auth",
                    "expires_in_s": 600,
                },
            )
        if url.endswith("/api/v1/sdk/auth/token"):
            return _make_fake_response(
                200,
                {
                    "access_token": "ah_access_fake",
                    "refresh_token": "ahr_refresh_fake",
                    "expires_at": expires_at,
                    "account_id": "00000000-0000-0000-0000-000000000001",
                    "email": "user@example.com",
                },
            )
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("httpx.post", fake_post)

    token = auth.device_login(poll_interval_s=0.01)
    assert token.access_token == "ah_access_fake"
    assert token.email == "user@example.com"
    # Persisted to disk
    assert auth._credentials_path().exists()
    # Issued device request first, then poll
    assert calls[0][0].endswith("/sdk/auth/device")
    assert calls[1][0].endswith("/sdk/auth/token")


def test_device_login_opens_browser_with_code_prefilled(
    tmp_path,
    monkeypatch,
    _no_real_browser,
):
    """``device_login`` should auto-open the browser at the verification
    URI with ``?code=<user_code>`` appended, so the /cli-auth page
    pre-fills the form. The user clicks once in the browser and the
    polling loop in the terminal does the rest.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    expires_at = (datetime.now(UTC) + timedelta(days=30)).isoformat()

    def fake_post(url, *, json, timeout):
        if url.endswith("/auth/device"):
            return _make_fake_response(
                200,
                {
                    "device_code": "dc_fake",
                    "user_code": "WXYZ-1234",
                    "verification_uri": "https://gjallar.io/cli-auth",
                    "expires_in_s": 600,
                },
            )
        if url.endswith("/auth/token"):
            return _make_fake_response(
                200,
                {
                    "access_token": "a",
                    "refresh_token": "r",
                    "expires_at": expires_at,
                    "account_id": "uuid",
                },
            )
        raise AssertionError(url)

    monkeypatch.setattr("httpx.post", fake_post)
    auth.device_login(poll_interval_s=0.001)

    # The fixture captured every webbrowser.open() call.
    assert len(_no_real_browser) == 1, "browser should be opened exactly once"
    opened = _no_real_browser[0]
    assert opened.startswith("https://gjallar.io/cli-auth")
    assert "code=WXYZ-1234" in opened


def test_device_login_survives_browser_open_failure(tmp_path, monkeypatch):
    """If ``webbrowser.open`` can't actually launch a browser (headless
    CI, SSH without DISPLAY), ``device_login`` must still print the URL
    and proceed to polling — it should NOT crash with the OS error.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    def boom(*_a, **_kw):
        raise OSError("no DISPLAY")

    monkeypatch.setattr("webbrowser.open", boom)

    expires_at = (datetime.now(UTC) + timedelta(days=30)).isoformat()

    def fake_post(url, *, json, timeout):
        if url.endswith("/auth/device"):
            return _make_fake_response(
                200,
                {
                    "device_code": "dc",
                    "user_code": "AAAA-BBBB",
                    "verification_uri": "https://gjallar.io/cli-auth",
                    "expires_in_s": 600,
                },
            )
        return _make_fake_response(
            200,
            {
                "access_token": "a",
                "refresh_token": "r",
                "expires_at": expires_at,
                "account_id": "uuid",
            },
        )

    monkeypatch.setattr("httpx.post", fake_post)
    # Must NOT raise — the canonical URL/code is still printed for the
    # user to copy-paste, and polling proceeds normally.
    token = auth.device_login(poll_interval_s=0.001)
    assert token.access_token == "a"


def test_with_code_query_appends_param():
    """Plain URI gets ``?code=``; URI with existing query string gets ``&code=``."""
    assert (
        auth._with_code_query(
            "https://gjallar.io/cli-auth",
            "WXYZ-1234",
        )
        == "https://gjallar.io/cli-auth?code=WXYZ-1234"
    )
    assert (
        auth._with_code_query(
            "https://gjallar.io/cli-auth?tenant=acme",
            "WXYZ-1234",
        )
        == "https://gjallar.io/cli-auth?tenant=acme&code=WXYZ-1234"
    )


def test_device_login_polls_until_authorized(tmp_path, monkeypatch):
    """First poll returns 400 (pending), second returns 200."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    expires_at = (datetime.now(UTC) + timedelta(days=30)).isoformat()

    poll_count = [0]

    def fake_post(url, *, json, timeout):
        if url.endswith("/auth/device"):
            return _make_fake_response(
                200,
                {
                    "device_code": "dc",
                    "user_code": "X",
                    "verification_uri": "x",
                    "expires_in_s": 600,
                },
            )
        if url.endswith("/auth/token"):
            poll_count[0] += 1
            if poll_count[0] == 1:
                return _make_fake_response(400, {"detail": "authorization_pending"})
            return _make_fake_response(
                200,
                {
                    "access_token": "ah_a",
                    "refresh_token": "ah_r",
                    "expires_at": expires_at,
                    "account_id": "uuid",
                },
            )
        raise AssertionError(url)

    monkeypatch.setattr("httpx.post", fake_post)
    token = auth.device_login(poll_interval_s=0.001)
    assert token.access_token == "ah_a"
    assert poll_count[0] == 2


def test_device_login_handles_expired_code(tmp_path, monkeypatch):
    """A 410 from /token (device-code-expired) → AuthError."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    def fake_post(url, *, json, timeout):
        if url.endswith("/auth/device"):
            return _make_fake_response(
                200,
                {
                    "device_code": "dc",
                    "user_code": "X",
                    "verification_uri": "x",
                    "expires_in_s": 600,
                },
            )
        return _make_fake_response(410, {"detail": "device_code_expired"})

    monkeypatch.setattr("httpx.post", fake_post)
    with pytest.raises(auth.AuthError) as exc:
        auth.device_login(poll_interval_s=0.001)
    assert exc.value.reason == "device-code-expired"


def test_device_login_handles_network_error_on_device_call(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    def boom(*a, **kw):
        raise httpx.ConnectError("dns")

    monkeypatch.setattr("httpx.post", boom)
    with pytest.raises(auth.AuthError) as exc:
        auth.device_login(poll_interval_s=0.001)
    assert exc.value.reason == "network-error"


def test_device_login_timeout_when_user_never_authorizes(tmp_path, monkeypatch):
    """If polls keep returning 400 past the deadline, raise timeout."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    def fake_post(url, *, json, timeout):
        if url.endswith("/auth/device"):
            return _make_fake_response(
                200,
                {
                    "device_code": "dc",
                    "user_code": "X",
                    "verification_uri": "x",
                    "expires_in_s": 0,  # immediate timeout
                },
            )
        return _make_fake_response(400, {"detail": "authorization_pending"})

    monkeypatch.setattr("httpx.post", fake_post)
    with pytest.raises(auth.AuthError) as exc:
        auth.device_login(poll_interval_s=0.001)
    assert exc.value.reason == "timeout"


# ─────────────────────────────────────────────────────────────────
# refresh_if_needed
# ─────────────────────────────────────────────────────────────────


def test_refresh_if_needed_skips_when_far_from_expiry(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    token = _make_token(expires_in_s=60 * 24 * 3600)  # 60 days out

    called = [False]

    def fake_post(*a, **kw):
        called[0] = True
        raise AssertionError("should not call server")

    monkeypatch.setattr("httpx.post", fake_post)
    result = auth.refresh_if_needed(token)
    assert result is token
    assert called[0] is False


def test_refresh_if_needed_rotates_when_near_expiry(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    near_token = _make_token(expires_in_s=60 * 60)  # 1 hour — within lead

    new_expires = (datetime.now(UTC) + timedelta(days=30)).isoformat()

    def fake_post(url, *, json, timeout):
        assert url.endswith("/auth/refresh")
        assert json["refresh_token"] == near_token.refresh_token
        return _make_fake_response(
            200,
            {
                "access_token": "ah_new",
                "refresh_token": "ahr_new",
                "expires_at": new_expires,
                "account_id": near_token.account_id,
                "email": near_token.email,
            },
        )

    monkeypatch.setattr("httpx.post", fake_post)
    rotated = auth.refresh_if_needed(near_token)
    assert rotated.access_token == "ah_new"
    assert rotated.refresh_token == "ahr_new"
    # New token persisted
    loaded = auth.load_token()
    assert loaded is not None
    assert loaded.access_token == "ah_new"


def test_refresh_if_needed_raises_unauthorized_on_401(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    near_token = _make_token(expires_in_s=60 * 60)
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **kw: _make_fake_response(401, {"detail": "invalid"}),
    )
    with pytest.raises(auth.AuthError) as exc:
        auth.refresh_if_needed(near_token)
    assert exc.value.reason == "unauthorized"


def test_refresh_if_needed_handles_network_error(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    near_token = _make_token(expires_in_s=60 * 60)

    def boom(*a, **kw):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr("httpx.post", boom)
    with pytest.raises(auth.AuthError) as exc:
        auth.refresh_if_needed(near_token)
    assert exc.value.reason == "network-error"


# ─────────────────────────────────────────────────────────────────
# logout
# ─────────────────────────────────────────────────────────────────


def test_logout_calls_revoke_and_deletes_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    token = _make_token()
    auth.save_token(token)

    posted: dict = {}

    def fake_post(url, *, json, timeout):
        posted["url"] = url
        posted["json"] = json
        return _make_fake_response(204, {})

    monkeypatch.setattr("httpx.post", fake_post)
    auth.logout(token)

    assert posted["url"].endswith("/api/v1/sdk/auth/revoke")
    assert posted["json"]["access_token"] == token.access_token
    assert not auth._credentials_path().exists()


def test_logout_network_failure_still_clears_local(tmp_path, monkeypatch):
    """A revoke network failure must NOT prevent local cleanup."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    token = _make_token()
    auth.save_token(token)

    def boom(*a, **kw):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr("httpx.post", boom)
    auth.logout(token)
    assert not auth._credentials_path().exists()


def test_logout_with_none_token_just_deletes(tmp_path, monkeypatch):
    """Passing None means there's nothing to revoke, but still clear local file."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cred_path = auth._credentials_path()
    cred_path.parent.mkdir(parents=True, exist_ok=True)
    cred_path.write_text("garbage")

    called = [False]

    def fake_post(*a, **kw):
        called[0] = True
        return _make_fake_response(204, {})

    monkeypatch.setattr("httpx.post", fake_post)
    auth.logout(None)
    assert called[0] is False
    assert not cred_path.exists()


def test_logout_reports_a_revoke_the_server_refused(tmp_path, monkeypatch):
    """httpx does not raise on 4xx/5xx, so the status is the only evidence.

    A rate-limited revoke used to be indistinguishable from an accepted one,
    and the CLI announced "token revoked" either way.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    token = _make_token()
    auth.save_token(token)

    monkeypatch.setattr("httpx.post", lambda *a, **kw: _make_fake_response(429, {}))
    result = auth.logout(token)

    assert result.revoked is False
    assert "429" in result.detail
    # Still best-effort on the local half: the user asked to log out.
    assert result.local_cleared is True
    assert not auth._credentials_path().exists()


def test_logout_reports_a_network_failure_rather_than_success(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    token = _make_token()
    auth.save_token(token)

    def boom(*a, **kw):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr("httpx.post", boom)
    result = auth.logout(token)

    assert result.revoked is False
    assert "could not reach" in result.detail
    assert result.local_cleared is True


def test_logout_reports_success_when_the_server_accepted(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    token = _make_token()
    auth.save_token(token)

    monkeypatch.setattr("httpx.post", lambda *a, **kw: _make_fake_response(204, {}))
    result = auth.logout(token)

    assert result.revoked is True
    assert result.local_cleared is True
    assert result.from_env is False


def test_an_env_token_does_not_delete_the_file_credential(tmp_path, monkeypatch):
    """The env token and the saved file are DIFFERENT credentials.

    ``load_token`` returns the environment's token without reading the file,
    so logout revoked the env one and then deleted the file one — destroying a
    still-valid credential, along with the refresh token that was the only way
    left to revoke it.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv(auth.TOKEN_ENV, "ah_injected_by_ci")
    auth.save_token(_make_token())

    monkeypatch.setattr("httpx.post", lambda *a, **kw: _make_fake_response(204, {}))
    result = auth.logout(auth.load_token())

    assert result.from_env is True
    assert result.local_cleared is False
    assert auth._credentials_path().exists()


# ---------------------------------------------------------------------------
# Non-interactive credential (CI, containers, SSH without a browser)
# ---------------------------------------------------------------------------


def test_env_token_wins_over_the_credentials_file(tmp_path, monkeypatch):
    """verify and publish are account-gated, so both have to work where a
    device-code browser handshake cannot happen."""
    from gjallar import auth

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "gjallar").mkdir()
    (tmp_path / "gjallar" / "credentials.json").write_text(
        '{"access_token": "from-file", "refresh_token": "r",'
        ' "expires_at": "2099-01-01T00:00:00+00:00", "account_id": "a"}'
    )
    monkeypatch.setenv(auth.TOKEN_ENV, "from-env")

    token = auth.load_token()
    assert token is not None
    assert token.access_token == "from-env"


def test_env_token_is_never_refreshed(monkeypatch):
    """Whatever injected the credential owns its lifetime — silently rotating
    it would be wrong, and there is no refresh token to rotate with."""
    from gjallar import auth

    monkeypatch.setenv(auth.TOKEN_ENV, "from-env")
    token = auth.load_token()
    assert token is not None
    assert token.refresh_token == ""
    assert auth.refresh_if_needed(token) is token


def test_blank_env_token_falls_through_to_the_file(tmp_path, monkeypatch):
    """An exported-but-empty variable is a common CI accident; it must not
    read as 'signed in with an empty token'."""
    from gjallar import auth

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv(auth.TOKEN_ENV, "   ")
    assert auth.load_token() is None


@pytest.mark.auth_gate
def test_gate_refuses_without_a_terminal_instead_of_hanging(monkeypatch, capsys):
    """The gate must never open a browser handshake nobody can complete.

    Regression: without this check a pipeline blocks on device-code polling
    until it times out, and the operator sees a hang rather than the one line
    that fixes it.
    """
    from gjallar import auth, cli

    monkeypatch.delenv(auth.TOKEN_ENV, raising=False)
    monkeypatch.setattr(auth, "load_token", lambda: None)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)

    def _explode(**kw):
        raise AssertionError("device_login must not run without a terminal")

    monkeypatch.setattr(auth, "device_login", _explode)

    assert cli._ensure_login("gjallar verify") is False
    out = capsys.readouterr().out
    assert "not an interactive terminal" in out
    assert auth.TOKEN_ENV in out
