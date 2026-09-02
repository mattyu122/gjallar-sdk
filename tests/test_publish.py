"""gjallar publish — register the agent with the capabilities it declares.

``test_publish_gates_on_failing_probe`` lived here until 0.20.0 and asserted
the opposite of what this file now asserts: that a failing probe blocked
registration. It went with ``Probe``. The replacement below
(``test_publish_proceeds_when_no_capabilities_are_declared``) pins the new
contract — publish informs, it does not veto.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from gjallar._publish_cmd import publish


class _Resp:
    def __init__(self, code=200, body=None):
        self.status_code = code
        self._body = body or {"id": "reg-1", "status": "pending"}

    def json(self):
        return self._body


def _signed_in(monkeypatch, access_token: str) -> None:
    """Pretend `gjallar login` has been run and the token is fresh."""
    from gjallar import auth as _auth

    tok = SimpleNamespace(access_token=access_token, email="a@b.com")
    monkeypatch.setattr(_auth, "load_token", lambda: tok)
    monkeypatch.setattr(_auth, "refresh_if_needed", lambda t: t)


def _signed_out(monkeypatch) -> None:
    from gjallar import auth as _auth

    monkeypatch.setattr(_auth, "load_token", lambda: None)


_CAPS = [{"id": "book", "name": "Book"}]


def test_publish_registers_the_declared_capabilities(monkeypatch):
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    posted = []
    rc = publish(
        base="https://bella.example.com/", contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: posted.append((url, json, headers)) or _Resp(),
    )
    assert rc == 0
    url, body, headers = posted[0]
    assert url == "https://api.gjallar.test/api/v1/registry/apply"
    assert headers == {"Authorization": "Bearer tok-123"}
    assert body == {
        "agent_card_url": "https://bella.example.com/.well-known/gjallar.json",
        "contact_email": "a@b.com",
        "business_name": "Bella",
    }


def test_publish_proceeds_when_no_capabilities_are_declared(monkeypatch, capsys):
    """Zero capabilities is a WARNING, not a refusal.

    This is the whole 0.20.0 behaviour change. The agent is undiscoverable and
    we say so plainly, but whether to publish anyway is the operator's call —
    the SDK has no standing to veto it.
    """
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    posted = []
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=[],
        http_post=lambda url, json, headers: posted.append(url) or _Resp(),
    )
    assert rc == 0, "an agent with no capabilities must still be publishable"
    assert len(posted) == 1, "publish must reach the registry despite the warning"
    out = capsys.readouterr().out
    assert "warning" in out.lower()
    assert "no capabilities" in out.lower()


def test_publish_output_never_claims_anything_is_verified(monkeypatch, capsys):
    """The network lists claims; it does not verify them. The CLI must not say
    otherwise — this is the sentence an operator quotes back at us later."""
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    publish(
        base="https://bella.example.com", contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: _Resp(),
    )
    out = capsys.readouterr().out.lower()
    assert "published" in out
    assert "verified" not in out
    assert "does not verify" in out


def test_publish_without_a_token_never_reaches_the_network(monkeypatch):
    """/registry/apply requires auth; sending an unauthenticated request would
    just burn a round-trip to be told so. Fail early with the fix."""
    _signed_out(monkeypatch)
    posted = []
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: posted.append(url) or _Resp(),
    )
    assert rc == 1
    assert posted == []


def test_publish_reports_a_rejected_token_distinctly(monkeypatch):
    """An expired token must not read as "your agent is broken"."""
    _signed_in(monkeypatch, "stale")
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: _Resp(code=401),
    )
    assert rc == 1


def test_publish_returns_1_on_http_error(monkeypatch):
    # Needs credentials, or publish returns 1 at the auth gate and this never
    # reaches the HTTP branch it is named for.
    _signed_in(monkeypatch, "tok-123")
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: _Resp(code=500),
    )
    assert rc == 1


# ---------------------------------------------------------------------------
# API base resolution — the bug that made publish unusable for anyone but the
# author. `publish` carried its own `_api_base` reading only GJALLAR_API_BASE,
# so an operator logged into production published into localhost:8000 and got
# a bare traceback naming a URL they never chose.
# ---------------------------------------------------------------------------


def test_publish_uses_the_shared_resolver_not_a_private_copy(monkeypatch):
    """``GJALLAR_ENV`` must steer publish exactly as it steers login."""
    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    monkeypatch.setenv("GJALLAR_ENV", "development")
    _signed_in(monkeypatch, "tok-123")
    posted = []
    publish(
        base="https://bella.example.com", contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: posted.append(url) or _Resp(),
    )
    assert posted[0].startswith("http://localhost:8000/")


def test_publish_defaults_to_production(monkeypatch):
    monkeypatch.delenv("GJALLAR_API_BASE", raising=False)
    monkeypatch.delenv("GJALLAR_ENV", raising=False)
    _signed_in(monkeypatch, "tok-123")
    posted = []
    publish(
        base="https://bella.example.com", contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=lambda url, json, headers: posted.append(url) or _Resp(),
    )
    assert posted[0] == "https://api.gjallarai.com/api/v1/registry/apply"


def test_unreachable_registry_names_the_resolved_url_not_a_traceback(
    monkeypatch, capsys,
):
    monkeypatch.setenv("GJALLAR_API_BASE", "http://localhost:8000")
    _signed_in(monkeypatch, "tok-123")

    def _boom(url, json, headers):
        raise httpx.ConnectError("Connection refused")

    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        http_post=_boom,
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "http://localhost:8000" in out, "must name the URL it actually dialled"
    assert "GJALLAR_API_BASE" in out, "must name the knob that chose it"
    assert "Traceback" not in out


def test_a_non_transport_error_is_not_swallowed(monkeypatch):
    """Only "we could not reach the server" gets the friendly message. A bug in
    our own code must still raise, not masquerade as a network outage."""
    _signed_in(monkeypatch, "tok-123")

    def _boom(url, json, headers):
        raise ValueError("programming error")

    with pytest.raises(ValueError):
        publish(
            base="https://bella.example.com", contact_email="a@b.com",
            business_name="Bella",
            declared_capabilities=_CAPS,
            http_post=_boom,
        )


# ---------------------------------------------------------------------------
# The fix-it hint must call define_agent the way define_agent is actually
# spelled. It said ``capabilities=`` for a function whose kwarg is ``actions``;
# copy-pasting it raised TypeError. Parse the snippet and check every keyword
# against the live signature so no future edit can drift again.
# ---------------------------------------------------------------------------


def _hint_call_snippet(hint: str) -> str:
    lines = [ln.strip() for ln in hint.splitlines() if "define_agent(" in ln]
    assert len(lines) == 1, f"expected one define_agent(...) line in the hint, got {lines}"
    # The leading ``...,`` stands for "your other arguments"; it is not code.
    return lines[0].replace("..., ", "").replace("...,", "")


def test_no_capabilities_hint_uses_real_define_agent_kwargs():
    import ast
    import inspect

    import gjallar
    from gjallar._publish_cmd import _NO_CAPABILITIES_WARNING

    call = ast.parse(_hint_call_snippet(_NO_CAPABILITIES_WARNING), mode="eval").body
    assert isinstance(call, ast.Call)
    assert isinstance(call.func, ast.Name) and call.func.id == "define_agent"
    assert call.keywords, "the hint must show at least one keyword argument"

    # Named parameters only: ``**kwargs`` would let any misspelling through,
    # and define_agent forwards its kwargs to build_agent, where
    # ``capabilities=`` collides with the value it already passes.
    params = inspect.signature(gjallar.define_agent).parameters
    named = {n for n, p in params.items() if p.kind is not inspect.Parameter.VAR_KEYWORD}
    for kw in call.keywords:
        assert kw.arg in named, f"hint uses define_agent({kw.arg}=...), not a real parameter"


# ---------------------------------------------------------------------------
# Signature-gate warning — an agent that answers an unsigned call will answer
# anyone. Publish says so and proceeds, same policy as the capabilities check.
# ---------------------------------------------------------------------------


def test_publish_warns_when_unsigned_call_is_accepted(monkeypatch, capsys):
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    posted = []
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        unsigned_probe_status=200,
        http_post=lambda url, json, headers: posted.append(url) or _Resp(),
    )
    assert rc == 0, "a warning, not a refusal"
    assert len(posted) == 1
    out = capsys.readouterr().out
    assert "warning" in out.lower()
    assert "unsigned" in out.lower()
    assert "GJALLAR_PUBLIC_URL" in out


@pytest.mark.parametrize("status", [401, 403, 500, None])
def test_publish_is_silent_about_the_gate_unless_unsigned_is_accepted(
    monkeypatch, capsys, status,
):
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    publish(
        base="https://bella.example.com", contact_email="a@b.com",
        business_name="Bella",
        declared_capabilities=_CAPS,
        unsigned_probe_status=status,
        http_post=lambda url, json, headers: _Resp(),
    )
    assert "unsigned" not in capsys.readouterr().out.lower()


def test_unsigned_probe_is_skipped_for_localhost(monkeypatch):
    from gjallar import _publish_cmd

    def _must_not_run(base):
        raise AssertionError(f"probe ran against localhost: {base}")

    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", _must_not_run)
    assert _publish_cmd._unsigned_probe_status("http://localhost:8080") is None
    assert _publish_cmd._unsigned_probe_status("http://127.0.0.1:8080") is None


def test_unsigned_probe_runs_for_remote_urls(monkeypatch):
    from gjallar import _publish_cmd

    seen = []
    monkeypatch.setattr(
        _publish_cmd, "probe_unsigned_send", lambda base: seen.append(base) or 200,
    )
    assert _publish_cmd._unsigned_probe_status("https://bella.example.com") == 200
    assert seen == ["https://bella.example.com"]


def test_cmd_publish_threads_the_probe_status_into_publish(monkeypatch):
    from gjallar import _publish_cmd

    monkeypatch.setattr(
        _publish_cmd, "_read_declared_capabilities", lambda base: (_CAPS, ""),
    )
    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", lambda base: 200)
    captured = {}

    def _fake_publish(**kw):
        captured.update(kw)
        return 0

    monkeypatch.setattr(_publish_cmd, "publish", _fake_publish)
    args = SimpleNamespace(url="https://bella.example.com/", email="a@b.com", business=None)
    assert _publish_cmd.cmd_publish(args) == 0
    assert captured["unsigned_probe_status"] == 200
    assert captured["declared_capabilities"] == _CAPS
