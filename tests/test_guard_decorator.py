"""The guarded-tool decorator itself, and the signature gate's verdict.

What ``guarded`` checks when it wraps a function, what the wrapper keeps of
it, and the one bit of the harness the guard depends on: whether the gate
actually verified an invocation proof on this request.
"""

from __future__ import annotations

import inspect
import uuid

import pytest
from starlette.testclient import TestClient

from gjallar import build_agent, guard, guarded, idempotency_key
from gjallar.harness import HarnessConfig
from tests.consent_support import PUBLIC_URL, TASK, proof, reply_needs, send, trust_vector_issuer


@pytest.fixture(autouse=True)
def _issuer_key(monkeypatch):
    trust_vector_issuer(monkeypatch)


# --- the decorator itself ---------------------------------------------------------


def test_the_wrapper_keeps_the_signature_name_and_docstring():
    def book(hotel_id: str, nights: int = 1) -> str:
        """Book it."""
        return "ok"

    wrapped = guarded(effect="write")(book)
    assert inspect.signature(wrapped) == inspect.signature(book)
    assert wrapped.__name__ == "book"
    assert wrapped.__doc__ == "Book it."


def test_methods_leave_self_out_of_the_proposal():
    class Desk:
        @guarded(effect="write")
        def rename(self, new_name: str) -> str:
            return new_name

    desk = Desk()
    results: list = []
    agent = build_agent(
        name="Desk",
        handler=lambda message: results.append(desk.rename("Ana")) or "ok",
        harness=HarnessConfig(signature_mode="strict", public_url=PUBLIC_URL),
    )
    reply = TestClient(agent.create_app()).post("/a2a", json=send()).json()
    assert results == [guard.RECORDED]
    assert reply_needs(reply)[0]["proposal"]["params"] == {"new_name": "Ana"}


def test_the_tool_name_comes_from_name_when_given():
    results: list = []

    @guarded(effect="delete", name="calendar.remove")
    def remove(event_id: str) -> str:
        return "removed"

    agent = build_agent(
        name="Cal",
        handler=lambda message: results.append(remove("e1")) or "ok",
        harness=HarnessConfig(signature_mode="strict", public_url=PUBLIC_URL),
    )
    reply = TestClient(agent.create_app()).post("/a2a", json=send()).json()
    assert reply_needs(reply)[0]["proposal"]["tool"] == "calendar.remove"


def test_camel_case_arguments_become_snake_case_fields():
    results: list = []

    @guarded(effect="write", requires={"checkIn": "Check-in date?"})
    def book(checkIn: str = "") -> str:
        return "ok"

    agent = build_agent(
        name="Cal",
        handler=lambda message: results.append(book()) or "ok",
        harness=HarnessConfig(signature_mode="strict", public_url=PUBLIC_URL),
    )
    reply = TestClient(agent.create_app()).post("/a2a", json=send()).json()
    assert [n["field"] for n in reply_needs(reply)] == ["check_in"]


@pytest.mark.parametrize(
    "kwargs, error",
    [
        ({"effect": "refund"}, ValueError),
        ({"effect": "pay", "reversible": "no"}, TypeError),
        ({"effect": "pay", "requires": {"missing": "Q?"}}, ValueError),
        ({"effect": "pay", "requires": {"city": "two\nlines"}}, ValueError),
        ({"effect": "pay", "amount": ("city",)}, ValueError),
        ({"effect": "pay", "amount": ("city", "nope")}, ValueError),
        ({"effect": "pay", "counterparty": "nope"}, ValueError),
        ({"effect": "pay", "name": "bad name"}, ValueError),
    ],
)
def test_a_misconfigured_guard_fails_at_decoration(kwargs, error):
    def tool(city: str) -> str:
        return city

    with pytest.raises(error):
        guarded(**kwargs)(tool)


@pytest.mark.parametrize(
    "tool",
    [
        lambda *args: "x",
        lambda **kwargs: "x",
    ],
    ids=["varargs", "varkw"],
)
def test_variadic_tools_are_refused_at_decoration(tool):
    with pytest.raises(TypeError):
        guarded(effect="read")(tool)


def test_a_parameter_that_cannot_be_a_proposal_key_fails_at_decoration():
    def tool(_private: str) -> str:
        return _private

    with pytest.raises(ValueError):
        guarded(effect="write")(tool)
    assert guarded(effect="read")(tool) is not None


def test_more_than_twelve_parameters_fail_at_decoration():
    names = ", ".join(f"p{i}" for i in range(13))
    namespace: dict = {}
    exec(f"def tool({names}): return 'x'", namespace)
    with pytest.raises(ValueError):
        guarded(effect="write")(namespace["tool"])


def test_idempotency_key_is_none_outside_a_guarded_call():
    assert idempotency_key() is None


# --- the signature gate's verdict -------------------------------------------------


def _gate(**config):
    from gjallar.harness import GuardContext
    from gjallar.harness.signature import SignatureGate
    from gjallar.models import AgentContext

    gate = SignatureGate(HarnessConfig(**config), agent=None)

    def check(text: str = "hi", *, signed: bool = True) -> bool:
        message_id = str(uuid.uuid4())
        meta = {"invocationProof": proof(text, message_id=message_id, task_id=TASK)}
        return gate.check(
            GuardContext(
                message=text,
                agent_context=AgentContext(task_id=TASK, message_id=message_id),
                client_ip="127.0.0.1",
                gjallar_meta=meta if signed else {},
                request_id="r",
            )
        )

    return check


def test_the_gate_reports_a_verified_proof():
    assert _gate(signature_mode="strict", public_url=PUBLIC_URL)() is True
    assert _gate(signature_mode="warn", public_url=PUBLIC_URL)() is True


def test_the_gate_reports_nothing_verified_when_it_lets_a_call_through_unchecked():
    assert _gate(signature_mode="open", public_url=PUBLIC_URL)() is False
    assert _gate(signature_mode="warn", public_url=PUBLIC_URL)(signed=False) is False
    assert _gate(signature_mode="warn")() is False
