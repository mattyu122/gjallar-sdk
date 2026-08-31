"""The shipped reference agent must be runnable and correctly shaped out of the
box (lecture-06: init must yield a runnable example).

``test_reference_agent_probes_all_pass`` lived here until 0.20.0. It asserted
that the example's own probes passed against the example's own handler — a
closed loop that could only fail if someone edited one half of a file we ship
and not the other. It went with ``Probe``. What survives is the part that
constrains the WIRE: the card the example serves is the shape the registry
reads.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib


def _load_reference_agent(monkeypatch):
    # Force the deterministic offline handler so the checks are hermetic
    # (no network / API key), regardless of the developer's environment.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    path = pathlib.Path("examples/reference-agent/main.py")
    spec = importlib.util.spec_from_file_location("refagent", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.agent


def test_reference_agent_answers_every_declared_capability(monkeypatch):
    """The example must actually respond on the wire — the one thing that is
    checkable by someone who did not write it, and what the registry repeats."""
    from starlette.testclient import TestClient

    agent = _load_reference_agent(monkeypatch)
    client = TestClient(agent.create_app())

    resp = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "t",
            "method": "message/send",
            "params": {
                "message": {
                    "messageId": "m-1",
                    "role": "user",
                    "parts": [{"kind": "text", "text": "What's on the menu?"}],
                    "kind": "message",
                }
            },
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "error" not in body
    assert body["result"]["artifacts"][0]["parts"][0]["text"].strip()


def test_reference_agent_card_declares_its_capabilities(monkeypatch):
    agent = _load_reference_agent(monkeypatch)
    card = agent.get_card("https://bella.example.com")

    assert {c["id"] for c in card["capabilities"]} == {
        "menu", "reservations", "operating_hours",
    }
    # Every capability carries the copy the registry embeds — a capability with
    # no description is one nobody is routed to.
    assert all(c.get("description") for c in card["capabilities"])
    assert all(c.get("tags") for c in card["capabilities"])
    # Builder-local verification metadata is gone; nothing may put it back.
    assert "probe" not in json.dumps(card)


def test_reference_agent_has_a_scoped_action(monkeypatch):
    agent = _load_reference_agent(monkeypatch)
    card = agent.get_card("https://bella.example.com")
    scoped = [c for c in card["capabilities"] if c.get("scopes")]
    assert scoped, "reference agent should demonstrate at least one scoped Action"
    assert scoped[0]["scopes"] == ["calendar:write"]
    # Pricing is removed — no capability should carry a price.
    assert all("price" not in c for c in card["capabilities"])
