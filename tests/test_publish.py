"""gjallar publish — probe-gate then register (agent-as-app increment 1)."""

from __future__ import annotations

from gjallar._publish_cmd import publish
from gjallar.capabilities import Action, Probe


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


def test_publish_gates_on_failing_probe():
    specs = {"book": Action(id="book", probe=Probe(example_input="x", expect=Probe.contains("ok")))}
    posted = []
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com", business_name="Bella",
        specs=specs,
        probe_post=_failing_post,
        http_post=lambda url, json: posted.append((url, json)) or _Resp(),
    )
    assert rc == 1          # refused: probe failed
    assert posted == []     # never POSTed to the network


def test_publish_registers_when_probes_pass(monkeypatch):
    monkeypatch.setenv("GJALLAR_API_BASE", "https://api.gjallar.test")
    specs = {"book": Action(id="book", probe=Probe(example_input="x", expect=Probe.contains("ok")))}
    posted = []
    rc = publish(
        base="https://bella.example.com/", contact_email="a@b.com", business_name="Bella",
        specs=specs,
        probe_post=_passing_post,
        http_post=lambda url, json: posted.append((url, json)) or _Resp(),
    )
    assert rc == 0
    url, body = posted[0]
    assert url == "https://api.gjallar.test/api/v1/registry/apply"
    assert body == {
        "agent_card_url": "https://bella.example.com/.well-known/gjallar.json",
        "contact_email": "a@b.com",
        "business_name": "Bella",
    }


def test_publish_returns_1_on_http_error():
    specs = {"book": Action(id="book", probe=Probe(example_input="x", expect=Probe.contains("ok")))}
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com", business_name="Bella",
        specs=specs,
        probe_post=_passing_post,
        http_post=lambda url, json: _Resp(code=500),
    )
    assert rc == 1
