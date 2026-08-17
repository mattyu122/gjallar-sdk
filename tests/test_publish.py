"""gjallar publish — probe-gate then register (agent-as-app increment 1)."""

from __future__ import annotations

from gjallar._publish_cmd import publish
from gjallar.capabilities import Action, Probe


from types import SimpleNamespace


class _Resp:
    def __init__(self, code=200, body=None):
        self.status_code = code
        self._body = body or {"registration_id": "reg-1", "status": "pending"}

    def json(self):
        return self._body


def _passing_post(body):
    return {"result": {"artifacts": [{"parts": [{"text": "ok!"}]}]}}


def _failing_post(body):
    return {"result": {"artifacts": [{"parts": [{"text": "sorry, no"}]}]}}



def _signed_in(monkeypatch, access_token: str) -> None:
    """Pretend `gjallar login` has been run and the token is fresh."""
    from gjallar import auth as _auth

    tok = SimpleNamespace(access_token=access_token, email="a@b.com")
    monkeypatch.setattr(_auth, "load_token", lambda: tok)
    monkeypatch.setattr(_auth, "refresh_if_needed", lambda t: t)


def _signed_out(monkeypatch) -> None:
    from gjallar import auth as _auth

    monkeypatch.setattr(_auth, "load_token", lambda: None)


def test_publish_gates_on_failing_probe():
    specs = {"book": Action(id="book", probe=Probe(example_input="x", expect=Probe.contains("ok")))}
    posted = []
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com", business_name="Bella",
        specs=specs,
        probe_post=_failing_post,
        http_post=lambda url, json, headers: posted.append((url, json)) or _Resp(),
    )
    assert rc == 1          # refused: probe failed
    assert posted == []     # never POSTed to the network


def test_publish_registers_when_probes_pass(monkeypatch):
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    _signed_in(monkeypatch, "tok-123")
    specs = {"book": Action(id="book", probe=Probe(example_input="x", expect=Probe.contains("ok")))}
    posted = []
    rc = publish(
        base="https://bella.example.com/", contact_email="a@b.com", business_name="Bella",
        specs=specs,
        probe_post=_passing_post,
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


def test_publish_without_a_token_never_reaches_the_network(monkeypatch):
    """/registry/apply requires auth; sending an unauthenticated request would
    just burn a round-trip to be told so. Fail early with the fix."""
    _signed_out(monkeypatch)
    specs = {"book": Action(id="book", probe=Probe(example_input="x", expect=Probe.contains("ok")))}
    posted = []
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com", business_name="Bella",
        specs=specs,
        probe_post=_passing_post,
        http_post=lambda url, json, headers: posted.append(url) or _Resp(),
    )
    assert rc == 1
    assert posted == []


def test_publish_reports_a_rejected_token_distinctly(monkeypatch):
    """An expired token must not read as "your agent is broken"."""
    _signed_in(monkeypatch, "stale")
    specs = {"book": Action(id="book", probe=Probe(example_input="x", expect=Probe.contains("ok")))}
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com", business_name="Bella",
        specs=specs,
        probe_post=_passing_post,
        http_post=lambda url, json, headers: _Resp(code=401),
    )
    assert rc == 1


def test_publish_returns_1_on_http_error(monkeypatch):
    # Needs credentials, or publish returns 1 at the auth gate and this never
    # reaches the HTTP branch it is named for.
    _signed_in(monkeypatch, "tok-123")
    specs = {"book": Action(id="book", probe=Probe(example_input="x", expect=Probe.contains("ok")))}
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com", business_name="Bella",
        specs=specs,
        probe_post=_passing_post,
        http_post=lambda url, json, headers: _Resp(code=500),
    )
    assert rc == 1
