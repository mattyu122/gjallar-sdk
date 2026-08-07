"""The shipped reference agent must be behaviorally self-verifying out of the
box — every declared capability has a probe that passes (lecture-06: init must
yield a runnable example with a passing check)."""

from __future__ import annotations

import importlib.util
import pathlib


def _load_reference_agent(monkeypatch):
    # Force the deterministic offline handler so the probe check is hermetic
    # (no network / API key), regardless of the developer's environment.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    path = pathlib.Path("examples/reference-agent/main.py")
    spec = importlib.util.spec_from_file_location("refagent", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.agent


def test_reference_agent_probes_all_pass(monkeypatch):
    from starlette.testclient import TestClient

    agent = _load_reference_agent(monkeypatch)
    client = TestClient(agent.create_app())
    report = agent.verify_capabilities(
        post=lambda body: client.post("/a2a", json=body).json()
    )
    assert report.passed is True
    assert {r.id for r in report.results} == {"menu", "reservations", "operating_hours"}


def test_reference_agent_card_unchanged_by_probes(monkeypatch):
    agent = _load_reference_agent(monkeypatch)
    card = agent.get_card("https://bella.example.com")
    # builder-local verification metadata must not leak onto the wire
    import json

    assert "behavior" not in json.dumps(card)
    assert "probe" not in json.dumps(card)
    assert {c["id"] for c in card["capabilities"]} == {"menu", "reservations", "operating_hours"}


def test_reference_agent_has_a_scoped_action(monkeypatch):
    agent = _load_reference_agent(monkeypatch)
    card = agent.get_card("https://bella.example.com")
    scoped = [c for c in card["capabilities"] if c.get("scopes")]
    assert scoped, "reference agent should demonstrate at least one scoped Action"
    assert scoped[0]["scopes"] == ["calendar:write"]
    # Pricing is removed — no capability should carry a price.
    assert all("price" not in c for c in card["capabilities"])
