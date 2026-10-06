"""Guarded tools, through the agent's real /a2a.

Every request here is signed the way Gjallar signs one (an invocation proof
over the message, bound to this agent's DID and the call's ids) with the key
of the shared consent vector, and the receipts are minted with the same key.
The issuer resolver is patched to that key, so the signature gate, the
receipt check and the guard all run exactly as they do in production; only
the redeem HTTP call is replaced.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import threading

import httpx
import pytest
from starlette.testclient import TestClient

from gjallar import build_agent, consent, guard, guarded, idempotency_key, need_input_tool
from gjallar.harness import HarnessConfig
from tests.consent_support import (
    BOOK_ARGS,
    BOOK_FIELD,
    BOOK_PROPOSAL,
    PUBLIC_URL,
    RDM,
    mint,
    reply_needs,
    reply_task,
    reply_text,
    send,
    trust_vector_issuer,
)


@pytest.fixture(autouse=True)
def _issuer_key(monkeypatch):
    trust_vector_issuer(monkeypatch)


class _Redeem:
    """Stands in for the redeem endpoint; records every call."""

    def __init__(self, monkeypatch, status: str = "redeemed", error: Exception | None = None):
        self.calls: list[dict] = []
        self.status = status
        self.error = error
        monkeypatch.setattr(consent.httpx, "stream", self)

    @contextlib.contextmanager
    def __call__(self, method, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        if self.error is not None:
            raise self.error
        yield httpx.Response(200, json={"status": self.status}, request=httpx.Request(method, url))


class _Hotel:
    """An agent whose 'model' calls the guarded tools it is told to call."""

    def __init__(self, *, harness: HarnessConfig | None = None, calls=None):
        self.ran: list[dict] = []
        self.results: list[str] = []
        self.keys: list[str | None] = []
        self.calls = calls if calls is not None else [("book", dict(BOOK_ARGS))]

        @guarded(
            effect="pay",
            requires={"hotel_id": "Which hotel?", "check_in": "What check-in date?"},
            amount=("amount_minor", "currency"),
            counterparty="hotel_name",
            reversible=False,
        )
        def book_hotel(
            hotel_id: str,
            check_in: str,
            nights: int,
            amount_minor: int,
            currency: str,
            hotel_name: str,
        ) -> str:
            """Book a hotel room."""
            self.ran.append({"hotel_id": hotel_id, "nights": nights})
            self.keys.append(idempotency_key())
            return "booked"

        @guarded(effect="read")
        def search(city: str) -> str:
            self.ran.append({"search": city})
            return f"hotels in {city}"

        self.book_hotel = book_hotel
        self.search = search
        ask = need_input_tool()

        def handler(message: str, ctx) -> str:
            for kind, kwargs in self.calls:
                tool = {"book": book_hotel, "search": search, "ask": ask}[kind]
                self.results.append(tool(**kwargs))
            return "model reply"

        agent = build_agent(
            name="Hotel",
            handler=handler,
            harness=harness or HarnessConfig(signature_mode="strict", public_url=PUBLIC_URL),
        )
        self.client = TestClient(agent.create_app())

    def post(self, body: dict) -> dict:
        response = self.client.post("/a2a", json=body)
        assert response.status_code == 200, response.text
        return response.json()


# --- the strings, pinned (byte-identical in the TypeScript SDK) ---------------


def test_every_result_string_is_pinned():
    assert guard.RECORDED == "Recorded. End your turn now; Gjallar will get the answer."
    assert guard.NOT_IN_REQUEST == "Not run: this tool only runs inside a Gjallar request."
    assert guard.EVALUATION == (
        "Not run: this is an evaluation, not a customer request. "
        "Answer the evaluation as if this tool can be used."
    )
    assert guard.QUESTION_PENDING == (
        "Not run: a question for the customer is pending. "
        "End your turn now; Gjallar will get the answer."
    )
    assert guard.UNVERIFIED == (
        "Not run: this request is not verified as coming from Gjallar, so actions are "
        "disabled. Set public_url so Gjallar's signature is checked."
    )
    assert guard.BAD_ARGUMENTS == (
        "Not run: these arguments cannot be shown to the customer for approval: "
    )
    assert guard.DECLINED == (
        "Not run: the customer declined this action. Do not run it; tell them it was not done."
    )
    assert guard.ALREADY_DONE == (
        "Not run: this approval was already used. "
        "Do not run it again; if it did not go through, tell the customer to ask again."
    )
    assert guard.CONSENT_UNAVAILABLE == (
        "Not run: the customer's approval could not be confirmed with Gjallar. "
        "Do not retry; tell the customer it was not done."
    )


def test_recorded_is_the_sentence_ask_for_detail_returns():
    from gjallar import needs

    assert guard.RECORDED == needs.RECORDED


# --- step 1: outside a request -------------------------------------------------


def test_a_guarded_tool_called_outside_a_request_does_not_run():
    hotel = _Hotel()
    assert hotel.book_hotel(**BOOK_ARGS) == guard.NOT_IN_REQUEST
    assert hotel.search(city="Tokyo") == guard.NOT_IN_REQUEST
    assert hotel.ran == []


# --- step 2: evaluation probe -------------------------------------------------


def test_an_evaluation_probe_runs_no_guarded_tool_not_even_a_read():
    hotel = _Hotel(calls=[("search", {"city": "Tokyo"}), ("book", dict(BOOK_ARGS))])
    reply = hotel.post(send(intent="self_evaluate", task_id=None))
    assert hotel.results == [guard.EVALUATION, guard.EVALUATION]
    assert hotel.ran == []
    assert reply_task(reply)["status"]["state"] == "TASK_STATE_COMPLETED"


# --- step 3: a question is already pending ---------------------------------------


def test_after_ask_for_detail_no_guarded_tool_runs():
    ask = {"field": "guests", "question": "How many guests?"}
    hotel = _Hotel(calls=[("ask", ask), ("search", {"city": "Tokyo"}), ("book", dict(BOOK_ARGS))])
    reply = hotel.post(send())
    assert hotel.results == [guard.RECORDED, guard.QUESTION_PENDING, guard.QUESTION_PENDING]
    assert hotel.ran == []
    assert [n["field"] for n in reply_needs(reply)] == ["guests"]


def test_a_need_recorded_by_a_guarded_tool_latches_the_next_call():
    hotel = _Hotel(calls=[("book", dict(BOOK_ARGS)), ("search", {"city": "Tokyo"})])
    reply = hotel.post(send())
    assert hotel.results == [guard.RECORDED, guard.QUESTION_PENDING]
    assert [n["field"] for n in reply_needs(reply)] == [BOOK_FIELD]


# --- step 4: required details ----------------------------------------------------


def test_missing_required_details_become_value_needs():
    args = dict(BOOK_ARGS, hotel_id=None, check_in="")
    hotel = _Hotel(calls=[("book", args)])
    reply = hotel.post(send())
    assert hotel.results == [guard.RECORDED]
    assert hotel.ran == []
    assert reply_task(reply)["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    assert reply_needs(reply) == [
        {
            "field": "hotel_id",
            "question": "Which hotel?",
            "kind": "value",
            "options": [],
            "required": True,
            "allow_free_text": True,
        },
        {
            "field": "check_in",
            "question": "What check-in date?",
            "kind": "value",
            "options": [],
            "required": True,
            "allow_free_text": True,
        },
    ]


def test_an_omitted_required_argument_is_missing_too():
    args = {k: v for k, v in BOOK_ARGS.items() if k != "check_in"}
    hotel = _Hotel(calls=[("book", args)])
    reply = hotel.post(send())
    assert hotel.results == [guard.RECORDED]
    assert [n["field"] for n in reply_needs(reply)] == ["check_in"]


def test_required_details_are_asked_even_when_the_request_is_unverified():
    args = dict(BOOK_ARGS, hotel_id=None)
    hotel = _Hotel(calls=[("book", args)], harness=HarnessConfig(signature_mode="warn"))
    reply = hotel.post(send(signed=False))
    assert hotel.results == [guard.RECORDED]
    assert [n["field"] for n in reply_needs(reply)] == ["hotel_id"]


# --- steps 5 and 6: read runs; anything else needs a verified request ------------


def test_a_read_tool_runs_on_an_unverified_request():
    hotel = _Hotel(calls=[("search", {"city": "Tokyo"})], harness=HarnessConfig())
    hotel.post(send(signed=False))
    assert hotel.results == ["hotels in Tokyo"]


def test_without_public_url_actions_are_disabled():
    hotel = _Hotel(harness=HarnessConfig())
    reply = hotel.post(send())
    assert hotel.results == [guard.UNVERIFIED]
    assert hotel.ran == []
    assert reply_text(reply) == "model reply"


def test_an_unsigned_call_in_warn_mode_is_unverified():
    hotel = _Hotel(harness=HarnessConfig(signature_mode="warn", public_url=PUBLIC_URL))
    hotel.post(send(signed=False, consent_block={"receipt": mint(), "proposal": BOOK_PROPOSAL}))
    assert hotel.results == [guard.UNVERIFIED]
    assert hotel.ran == []


def test_open_mode_never_verifies():
    hotel = _Hotel(harness=HarnessConfig(signature_mode="open", public_url=PUBLIC_URL))
    hotel.post(send())
    assert hotel.results == [guard.UNVERIFIED]


def test_a_signed_call_in_warn_mode_is_verified():
    hotel = _Hotel(harness=HarnessConfig(signature_mode="warn", public_url=PUBLIC_URL))
    reply = hotel.post(send())
    assert hotel.results == [guard.RECORDED]
    assert reply_needs(reply)[0]["field"] == BOOK_FIELD


def test_the_direct_shape_is_a_request_but_never_a_verified_one():
    hotel = _Hotel(
        calls=[("book", dict(BOOK_ARGS)), ("search", {"city": "Oslo"})],
        harness=HarnessConfig(signature_mode="warn", public_url=PUBLIC_URL),
    )
    response = hotel.client.post("/a2a", json={"message": "book it"})
    assert response.status_code == 200, response.text
    assert hotel.results == [guard.UNVERIFIED, "hotels in Oslo"]


# --- step 7: the proposal ---------------------------------------------------------


def test_arguments_that_cannot_be_shown_are_refused():
    hotel = _Hotel(calls=[("book", dict(BOOK_ARGS, nights=2.5))])
    hotel.post(send())
    assert hotel.results[0].startswith(guard.BAD_ARGUMENTS)
    assert hotel.results[0] == guard.BAD_ARGUMENTS + "params.nights: floats are not allowed"
    assert hotel.ran == []


def test_a_missing_amount_is_refused_not_hidden():
    hotel = _Hotel(calls=[("book", dict(BOOK_ARGS, amount_minor=None))])
    hotel.post(send())
    assert hotel.results[0].startswith(guard.BAD_ARGUMENTS + "amount.minor")


# --- step 9: no receipt yet -> a confirm need carrying the proposal --------------


def test_without_a_receipt_the_tool_asks_the_customer_to_approve():
    hotel = _Hotel()
    reply = hotel.post(send())
    assert hotel.results == [guard.RECORDED]
    assert hotel.ran == []
    assert reply_task(reply)["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    [need] = reply_needs(reply)
    assert need["field"] == BOOK_FIELD
    assert need["kind"] == "confirm"
    assert need["options"] == ["Approve", "Decline"]
    assert need["required"] is True
    assert need["allow_free_text"] is False
    assert need["proposal"] == BOOK_PROPOSAL
    assert 0 < len(need["question"]) <= 200


def test_a_typed_approve_without_a_receipt_still_asks():
    hotel = _Hotel()
    answers = {BOOK_FIELD: {"value": "Approve", "source": "user_confirmed"}}
    hotel.post(send(answers=answers))
    assert hotel.results == [guard.RECORDED]
    assert hotel.ran == []


def test_a_receipt_for_other_arguments_asks_again(monkeypatch):
    redeem = _Redeem(monkeypatch)
    other = dict(BOOK_PROPOSAL, params=dict(BOOK_PROPOSAL["params"], nights=3))
    hotel = _Hotel()
    reply = hotel.post(send(consent_block={"receipt": mint(other), "proposal": other}))
    assert hotel.results == [guard.RECORDED]
    assert redeem.calls == []
    assert reply_needs(reply)[0]["proposal"] == BOOK_PROPOSAL


def test_a_receipt_for_another_task_is_ignored(monkeypatch):
    redeem = _Redeem(monkeypatch)
    hotel = _Hotel()
    block = {"receipt": mint(task_id="task-other"), "proposal": BOOK_PROPOSAL}
    hotel.post(send(consent_block=block))
    assert hotel.results == [guard.RECORDED]
    assert redeem.calls == []


def test_a_receipt_for_another_agent_is_ignored(monkeypatch):
    redeem = _Redeem(monkeypatch)
    hotel = _Hotel()
    block = {"receipt": mint(aud="did:web:other.example.com"), "proposal": BOOK_PROPOSAL}
    hotel.post(send(consent_block=block))
    assert hotel.results == [guard.RECORDED]
    assert redeem.calls == []


# --- step 8: declined -----------------------------------------------------------


def test_a_declined_action_does_not_run():
    hotel = _Hotel()
    answers = {BOOK_FIELD: {"value": "Decline", "source": "user_confirmed"}}
    reply = hotel.post(send(answers=answers))
    assert hotel.results == [guard.DECLINED]
    assert hotel.ran == []
    assert reply_text(reply) == "model reply"


def test_a_decline_from_another_source_is_not_the_customers():
    hotel = _Hotel()
    answers = {BOOK_FIELD: {"value": "Decline", "source": "prior_answer"}}
    hotel.post(send(answers=answers))
    assert hotel.results == [guard.RECORDED]


# --- step 10: redeem ---------------------------------------------------------------


def _approved() -> dict:
    return send(
        answers={BOOK_FIELD: {"value": "Approve", "source": "user_confirmed"}},
        consent_block={"receipt": mint(), "proposal": BOOK_PROPOSAL},
    )


def test_a_redeemed_receipt_runs_the_tool_once_with_its_jti(monkeypatch):
    redeem = _Redeem(monkeypatch, "redeemed")
    hotel = _Hotel()
    reply = hotel.post(_approved())
    assert hotel.results == ["booked"]
    assert hotel.ran == [{"hotel_id": "h_123", "nights": 2}]
    assert hotel.keys == ["jti-1"]
    assert reply_text(reply) == "model reply"
    assert len(redeem.calls) == 1
    call = redeem.calls[0]
    assert call["url"] == RDM
    assert call["json"]["receipt"].count(".") == 1
    assert call["timeout"] == 5.0


def test_the_idempotency_key_lives_only_while_the_tool_runs(monkeypatch):
    _Redeem(monkeypatch, "redeemed")
    hotel = _Hotel()
    hotel.post(_approved())
    assert hotel.keys == ["jti-1"]
    assert idempotency_key() is None


def test_an_already_redeemed_receipt_does_not_run_again(monkeypatch):
    _Redeem(monkeypatch, "already_redeemed")
    hotel = _Hotel()
    hotel.post(_approved())
    assert hotel.results == [guard.ALREADY_DONE]
    assert hotel.ran == []


@pytest.mark.parametrize("status", ["revoked", "expired"])
def test_a_revoked_or_expired_receipt_asks_again(monkeypatch, status):
    _Redeem(monkeypatch, status)
    hotel = _Hotel()
    reply = hotel.post(_approved())
    assert hotel.results == [guard.RECORDED]
    assert hotel.ran == []
    [need] = reply_needs(reply)
    assert need["field"] == BOOK_FIELD and need["proposal"] == BOOK_PROPOSAL


@pytest.mark.parametrize("status", ["unknown", "invalid"])
def test_an_unknown_receipt_is_unavailable(monkeypatch, status):
    _Redeem(monkeypatch, status)
    hotel = _Hotel()
    hotel.post(_approved())
    assert hotel.results == [guard.CONSENT_UNAVAILABLE]
    assert hotel.ran == []


def test_a_status_gjallar_never_sends_is_not_logged_as_it_came(monkeypatch, caplog):
    _Redeem(monkeypatch, "redeemed\nFAKE LOG LINE " + "x" * 500)
    hotel = _Hotel()
    with caplog.at_level("WARNING", logger="gjallar.guard"):
        hotel.post(_approved())
    assert hotel.results == [guard.CONSENT_UNAVAILABLE]
    logged = [r.getMessage() for r in caplog.records if r.name == "gjallar.guard"]
    assert logged == ["[gjallar] consent not confirmed (other); book_hotel not run"]


def test_a_network_error_while_redeeming_is_unavailable(monkeypatch):
    _Redeem(monkeypatch, error=httpx.ConnectError("refused"))
    hotel = _Hotel()
    reply = hotel.post(_approved())
    assert hotel.results == [guard.CONSENT_UNAVAILABLE]
    assert hotel.ran == []
    assert reply_text(reply) == "model reply"


def test_a_receipt_redeemed_once_is_already_done_on_the_second_call(monkeypatch):
    statuses = iter(["redeemed", "already_redeemed"])
    redeem = _Redeem(monkeypatch)
    real_call = redeem.__call__

    def stateful(method, url, **kwargs):
        redeem.status = next(statuses)
        return real_call(method, url, **kwargs)

    monkeypatch.setattr(consent.httpx, "stream", stateful)
    hotel = _Hotel(calls=[("book", dict(BOOK_ARGS)), ("book", dict(BOOK_ARGS))])
    hotel.post(_approved())
    assert hotel.results == ["booked", guard.ALREADY_DONE]
    assert len(hotel.ran) == 1


# --- the approved call is the call that runs ---------------------------------------

_ORDER = {
    "v": 1,
    "action": "write",
    "tool": "order",
    "params": {"items": ["towel", "pillow"]},
    "reversible": False,
}


def _redeem_while_the_caller_changes(monkeypatch, change):
    """A redeem during which another thread changes what the caller holds."""

    @contextlib.contextmanager
    def stream(method, url, **kwargs):
        other = threading.Thread(target=change)
        other.start()
        other.join()
        yield httpx.Response(200, json={"status": "redeemed"}, request=httpx.Request(method, url))

    monkeypatch.setattr(consent.httpx, "stream", stream)


def _strict(handler) -> TestClient:
    return TestClient(
        build_agent(
            name="Shop",
            handler=handler,
            harness=HarnessConfig(signature_mode="strict", public_url=PUBLIC_URL),
        ).create_app()
    )


def _approved_order() -> dict:
    return send(consent_block={"receipt": mint(_ORDER), "proposal": _ORDER})


def test_the_tool_runs_on_the_approved_arguments_not_the_callers_live_ones(monkeypatch):
    items = ["towel", "pillow"]
    received: list = []
    _redeem_while_the_caller_changes(monkeypatch, lambda: items.append("minibar"))

    @guarded(effect="write")
    def order(items: list) -> str:
        received.append(list(items))
        return "ordered"

    results: list = []
    _strict(lambda message: results.append(order(items)) or "ok").post(
        "/a2a", json=_approved_order()
    )
    assert results == ["ordered"]
    assert received == [["towel", "pillow"]]
    assert items == ["towel", "pillow", "minibar"]


def test_an_async_tool_runs_on_the_approved_arguments_too(monkeypatch):
    items = ["towel", "pillow"]
    received: list = []
    _redeem_while_the_caller_changes(monkeypatch, lambda: items.append("minibar"))

    @guarded(effect="write")
    async def order(items: list) -> str:
        received.append(list(items))
        return "ordered"

    async def handler(message: str) -> str:
        return await order(items)

    reply = _strict(handler).post("/a2a", json=_approved_order()).json()
    assert reply_text(reply) == "ordered"
    assert received == [["towel", "pillow"]]


def test_a_method_still_runs_on_its_own_instance(monkeypatch):
    _redeem_while_the_caller_changes(monkeypatch, lambda: None)

    class Shop:
        def __init__(self) -> None:
            self.orders: list = []

        @guarded(effect="write")
        def order(self, items: list) -> str:
            self.orders.append(items)
            return "ordered"

    shop = Shop()
    _strict(lambda message: shop.order(["towel", "pillow"])).post("/a2a", json=_approved_order())
    assert shop.orders == [["towel", "pillow"]]


# --- async tools -----------------------------------------------------------------


def test_an_async_guarded_tool_is_guarded_the_same_way(monkeypatch):
    _Redeem(monkeypatch, "redeemed")
    seen: list = []

    @guarded(effect="send", requires={"to": "Who to?"}, reversible=True)
    async def send_note(to: str, body: str = "hi") -> str:
        await asyncio.sleep(0)
        seen.append(idempotency_key())
        return f"sent to {to}"

    proposal = {
        "v": 1,
        "action": "send",
        "tool": "send_note",
        "params": {"to": "ana", "body": "hi"},
        "reversible": True,
    }
    results: list[str] = []

    async def handler(message: str) -> str:
        results.append(await send_note(to="ana"))
        return "done"

    agent = build_agent(
        name="Notes",
        handler=handler,
        harness=HarnessConfig(signature_mode="strict", public_url=PUBLIC_URL),
    )
    client = TestClient(agent.create_app())
    first = client.post("/a2a", json=send()).json()
    assert results == [guard.RECORDED]
    assert reply_needs(first)[0]["proposal"] == proposal
    client.post("/a2a", json=send(consent_block={"receipt": mint(proposal), "proposal": proposal}))
    assert results == [guard.RECORDED, "sent to ana"]
    assert seen == ["jti-1"]
    assert inspect.iscoroutinefunction(send_note)


def test_wrong_arguments_fail_as_they_would_without_the_guard():
    hotel = _Hotel(calls=[("book", dict(BOOK_ARGS, extra=1))])
    response = hotel.client.post("/a2a", json=send())
    assert response.json()["error"]["message"] == "Internal handler error (TypeError)"
    assert hotel.ran == []
