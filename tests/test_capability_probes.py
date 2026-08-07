"""Verifiable-capability primitive + probe runner tests."""

from __future__ import annotations

import json

import pytest

from gjallar.capabilities import (
    Assertion,
    CapabilitySpec,
    CapabilityState,
    Probe,
    Rubric,
    RubricDimension,
    normalize_capabilities,
)

# --- Task 1: state + assertions ---------------------------------------------


def test_capability_state_values():
    assert CapabilityState.NOT_STARTED.value == "not_started"
    assert CapabilityState.PASSING.value == "passing"
    assert CapabilityState.UNVERIFIABLE.value == "unverifiable"


def test_assertion_contains_case_insensitive():
    a = Assertion.contains("Confirm")
    ok, _ = a.check("Your table is CONFIRMED")
    assert ok is True
    ok2, detail2 = a.check("sorry, fully booked")
    assert ok2 is False
    assert "confirm" in detail2.lower()


def test_assertion_regex_and_predicate_and_schema():
    assert Assertion.regex(r"\d{4}").check("ref 2026")[0] is True
    assert Assertion.predicate(lambda r: r.startswith("OK")).check("OK done")[0] is True
    assert Assertion.json_schema({"type": "object", "required": ["id"]}).check('{"id": 1}')[0] is True
    assert Assertion.json_schema({"type": "object", "required": ["id"]}).check('{"x": 1}')[0] is False


# --- Task 2: Probe + Rubric --------------------------------------------------


def test_probe_inline_assertion_constructors():
    p = Probe(example_input="Book a table for 2 at 7pm", expect=Probe.contains("confirm"))
    assert p.expect.check("Confirmed!")[0] is True
    assert p.example_input.startswith("Book")


def test_rubric_fails_if_any_dimension_below_threshold():
    r = Rubric(dimensions=[
        RubricDimension(name="relevance", criterion="answers booking", threshold=0.8),
        RubricDimension(name="politeness", criterion="is polite", threshold=0.5),
    ])
    assert r.passes({"relevance": 0.9, "politeness": 0.9}) is True
    assert r.passes({"relevance": 0.7, "politeness": 0.9}) is False


# --- Task 3: normalization ---------------------------------------------------


def test_normalize_mixes_str_dict_and_spec():
    card, registry = normalize_capabilities([
        "menu",
        {"id": "hours", "name": "Hours"},
        CapabilitySpec(
            id="reservations",
            behavior="book a table",
            probe=Probe(example_input="book for 2", expect=Probe.contains("confirm")),
        ),
    ])
    assert card == [
        {"id": "menu", "name": "Menu"},
        {"id": "hours", "name": "Hours"},
        {"id": "reservations", "name": "Reservations"},
    ]
    assert set(registry) == {"reservations"}
    assert registry["reservations"].probe.expect.check("confirmed")[0] is True


def test_normalize_rejects_bad_capability():
    with pytest.raises(ValueError):
        normalize_capabilities([{"name": "no id"}])


def test_spec_static_state():
    assert CapabilitySpec(id="x").state == CapabilityState.UNVERIFIABLE
    assert CapabilitySpec(
        id="x", probe=Probe(example_input="hi", expect=Probe.contains("hi"))
    ).state == CapabilityState.NOT_STARTED


# --- Task 5: live probe runner ----------------------------------------------


def _agent_and_client(reply: str):
    from starlette.testclient import TestClient

    from gjallar import build_agent

    agent = build_agent(
        name="Bella",
        capabilities=[
            CapabilitySpec(
                id="reservations",
                behavior="book",
                probe=Probe(example_input="book for 2", expect=Probe.contains("confirm")),
            )
        ],
        handler=lambda m: reply,
        signature_mode="open",
    )
    return agent, TestClient(agent.create_app())


def test_run_probes_passing_and_failing():
    from gjallar._probe_runner import run_probes

    agent, client = _agent_and_client("Confirmed!")
    report = run_probes(
        agent._capability_specs, post=lambda body: client.post("/a2a", json=body).json()
    )
    assert report.results[0].state == CapabilityState.PASSING
    assert report.passed is True

    agent2, client2 = _agent_and_client("Sorry, fully booked")
    report2 = run_probes(
        agent2._capability_specs, post=lambda body: client2.post("/a2a", json=body).json()
    )
    assert report2.results[0].state == CapabilityState.FAILING
    assert report2.passed is False
    assert report2.results[0].why  # What/Why/Fix populated


def test_run_probes_unverifiable_when_no_probe():
    from gjallar import build_agent
    from gjallar._probe_runner import run_probes

    agent = build_agent(name="B", capabilities=["menu"], handler=lambda m: "x",
                        signature_mode="open")
    # plain-string capability → no probe → not in registry; declare one without a probe
    agent._capability_specs["menu"] = CapabilitySpec(id="menu", behavior="answer")
    report = run_probes(agent._capability_specs, post=lambda body: {})
    assert report.results[0].state == CapabilityState.UNVERIFIABLE


# --- Task 6: durable report --------------------------------------------------


def test_write_report_emits_json(tmp_path):
    from gjallar._probe_runner import ProbeReport, ProbeResult, write_report

    report = ProbeReport(
        results=[ProbeResult("menu", CapabilityState.PASSING, "hi", "contains", "matched")],
        request_id="req-123",
    )
    path = write_report(report, root=tmp_path, generated_at="2026-06-22T00:00:00Z")
    data = json.loads(path.read_text())
    assert data["request_id"] == "req-123"
    assert data["generated_at"] == "2026-06-22T00:00:00Z"
    assert data["passed"] is True
    assert data["results"][0] == {
        "id": "menu",
        "state": "passing",
        "probe_input": "hi",
        "assertion": "contains",
        "detail": "matched",
        "what": "",
        "why": "",
        "fix": "",
    }


def test_probe_against_strict_agent_reports_guard_rejection():
    """Probes are unsigned, so a strict-mode agent 401s them before the handler
    runs. The report must say the GUARD rejected the probe — not present the
    -32001 error envelope as the agent's reply and diff it against the
    expectation ('expected to contain confirmed'), which misdirects the
    operator into debugging a handler that never ran."""
    from fastapi.testclient import TestClient

    from gjallar import build_agent
    from gjallar.harness import HarnessConfig

    agent = build_agent(
        name="Strict",
        handler=lambda m: "confirmed",
        capabilities=[
            CapabilitySpec(
                id="res",
                probe=Probe(example_input="book", expect=Assertion.contains("confirmed")),
            )
        ],
        harness=HarnessConfig(public_url="https://strict.example.com"),
    )
    client = TestClient(agent.create_app())
    report = agent.verify_capabilities(
        post=lambda body: client.post("/a2a", json=body).json()
    )

    (r,) = report.results
    assert r.state == CapabilityState.FAILING
    assert "missing_proof" in r.what
    assert "handler never ran" in r.what
    assert "strict" in r.fix
    # Sanity: the same agent WITHOUT strict mode passes its probe.
    open_agent = build_agent(
        name="Open",
        handler=lambda m: "confirmed",
        capabilities=[
            CapabilitySpec(
                id="res",
                probe=Probe(example_input="book", expect=Assertion.contains("confirmed")),
            )
        ],
    )
    open_client = TestClient(open_agent.create_app())
    open_report = open_agent.verify_capabilities(
        post=lambda body: open_client.post("/a2a", json=body).json()
    )
    assert open_report.results[0].state == CapabilityState.PASSING
