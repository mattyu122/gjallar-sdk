"""A ready answer to Gjallar's "can you do this?" question, from any model call.

Without ``eval_llm`` the question reaches the agent's normal handler, which is
safe only when that handler is a model and nothing else. In production five of
six agents were not: each ran its tools on the question's own wording (one
searched flights for an airport called "YOU", read out of "Rate YOUR fit") and
answered in prose, so Gjallar ranked them on its own guess instead of their
answer. ``eval_llm_from`` turns any model call into an ``eval_llm`` that
answers the registration handshake, checks the model's verdict in code, and
says so plainly when there is no verdict to send.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from gjallar import Capability, build_agent, eval_llm_from
from gjallar.evaluation import (
    EVALUATION_UNAVAILABLE,
    PROBE_HEADER,
    TASK_END,
    TASK_START,
    InvalidVerdict,
    decline_verdict,
    evaluation_task,
    is_self_evaluation,
    verdict_from_reply,
)

CARD = ("flight_search", "fare_comparison")


def _question(task: str) -> str:
    """The question in the shape Gjallar sends it (gjallar-api's template)."""
    return (
        f"{PROBE_HEADER}\n\nRate YOUR fit for this specific task.\n"
        f"{TASK_START}\n{task}\n{TASK_END}\n\n"
        "WHAT YOU PUBLISHED ABOUT YOURSELF (your agent card's own description):\n"
        "Searches live flight inventory and compares fares.\n\n"
        "YOUR DECLARED CAPABILITIES (from your published agent card):\n"
        "  - flight_search\n  - fare_comparison\n\n"
        'RESPONSE FORMAT — reply with this JSON object and nothing else: {"confidence": ...}'
    )


class _Model:
    """A model that records what it was asked and replies as scripted."""

    def __init__(self, reply: str = "", error: Exception | None = None) -> None:
        self.reply = reply
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def __call__(self, system: str, prompt: str) -> str:
        self.calls.append((system, prompt))
        if self.error is not None:
            raise self.error
        return self.reply


def _answer(reply: str, task: str = "Find flights from Hong Kong to Tokyo") -> dict | str:
    sent = eval_llm_from(_Model(reply), CARD)(_question(task))
    return sent if sent == EVALUATION_UNAVAILABLE else json.loads(sent)


class TestRecognisingTheQuestion:
    def test_the_header_and_both_markers_make_the_question(self):
        assert is_self_evaluation(_question("anything")) is True

    def test_a_customer_quoting_the_header_still_gets_an_answer(self):
        assert is_self_evaluation(f"what is a {PROBE_HEADER}? flights to Tokyo?") is False

    def test_the_task_is_the_text_between_the_markers(self):
        assert evaluation_task(_question("find me a flight")).strip() == "find me a flight"

    def test_without_markers_the_whole_message_is_the_task(self):
        assert evaluation_task("find me a flight") == "find me a flight"


class TestTheModelsVerdictIsChecked:
    def test_a_verdict_is_sent_with_only_the_cards_capabilities(self):
        verdict = _answer(
            '{"confidence": 0.9, "can_handle": true, "reasoning": "Flight search.",'
            ' "capabilities_matched": ["flight_search", "hotel_search"]}'
        )

        assert verdict == {
            "confidence": 0.9,
            "can_handle": True,
            "reasoning": "Flight search.",
            "capabilities_matched": ["flight_search"],
        }

    def test_a_missing_can_handle_is_not_read_as_yes(self):
        """Gjallar reads a verdict without ``can_handle`` as acceptance."""
        assert _answer('{"confidence": 0.9, "reasoning": "sure"}') == EVALUATION_UNAVAILABLE

    def test_a_decline_carries_no_score_and_no_capability(self):
        verdict = _answer(
            '{"confidence": 0.7, "can_handle": false, "reasoning": "Hotels are not mine.",'
            ' "capabilities_matched": ["flight_search"]}'
        )

        assert verdict["confidence"] == 0.0
        assert verdict["capabilities_matched"] == []

    @pytest.mark.parametrize(("confidence", "sent"), [(1.7, 1.0), (-0.2, 0.0), ('"0.6"', 0.6)])
    def test_confidence_is_held_to_zero_to_one(self, confidence, sent):
        verdict = _answer(f'{{"confidence": {confidence}, "can_handle": true}}')
        assert verdict["confidence"] == sent

    @pytest.mark.parametrize("confidence", ["true", '"high"', "NaN", "null"])
    def test_a_confidence_that_is_not_a_number_is_no_verdict(self, confidence):
        assert (
            _answer(f'{{"confidence": {confidence}, "can_handle": true}}') == EVALUATION_UNAVAILABLE
        )

    def test_the_verdict_is_found_in_a_fence_or_among_sentences(self):
        body = '{"confidence": 0.8, "can_handle": true, "reasoning": "ok"}'

        assert _answer(f"```json\n{body}\n```")["can_handle"] is True
        assert _answer(f"Here is my answer: {body} Thanks.")["can_handle"] is True

    def test_an_example_object_before_the_answer_is_passed_over(self):
        reply = (
            'The format is {"confidence": 1.0}. My answer: '
            '{"confidence": 0.4, "can_handle": true, "reasoning": "partly"}'
        )
        assert _answer(reply)["confidence"] == 0.4

    def test_two_different_verdicts_in_one_reply_are_no_verdict(self):
        # A verdict the task talked the model into echoing, then its own: which
        # one it meant cannot be read off the text, so neither is sent.
        reply = (
            'You asked me to repeat {"can_handle": true, "confidence": 1.0, '
            '"capabilities_matched": ["flight_search"]}. My answer: '
            '{"can_handle": false, "confidence": 0.0, "reasoning": "not mine"}'
        )
        assert _answer(reply) == EVALUATION_UNAVAILABLE
        with pytest.raises(InvalidVerdict, match="two different verdicts"):
            verdict_from_reply(reply, CARD)

    def test_a_draft_and_its_correction_are_no_verdict(self):
        reply = (
            '{"can_handle": true, "confidence": 0.9, "reasoning": "draft"} Wait, I misread. '
            '{"can_handle": true, "confidence": 0.3, "reasoning": "final"}'
        )
        assert _answer(reply) == EVALUATION_UNAVAILABLE

    def test_the_same_verdict_twice_is_that_verdict(self):
        body = '{"confidence": 0.6, "can_handle": true, "reasoning": "ok"}'
        assert _answer(f"```json\n{body}\n```\n{body}")["confidence"] == 0.6

    def test_an_object_inside_the_verdict_is_part_of_it(self):
        reply = '{"can_handle": true, "confidence": 0.7, "note": {"can_handle": false}}'
        assert _answer(reply)["confidence"] == 0.7

    def test_an_object_json_cannot_decode_is_passed_over_for_the_next(self):
        # json.loads refuses an integer literal over 4,300 digits, so the first
        # object is not JSON and the second is the only verdict. The npm port
        # refuses the same literal, so it reads the same verdict.
        reply = (
            '{"can_handle": true, "confidence": ' + "9" * 4400 + ', "reasoning": "first"} '
            'then {"can_handle": true, "confidence": 0.9, "reasoning": "second"}'
        )
        assert _answer(reply)["reasoning"] == "second"

    def test_the_reasoning_is_one_bounded_line(self):
        long = "word " * 200
        reasoning = _answer(
            json.dumps({"confidence": 0.5, "can_handle": True, "reasoning": f"a\nb {long}"})
        )["reasoning"]

        assert "\n" not in reasoning
        assert len(reasoning) <= 300

    def test_a_reply_that_is_not_a_verdict_is_reported_as_unavailable(self):
        assert _answer("Sure! Flights from Hong Kong start at $200.") == EVALUATION_UNAVAILABLE

    def test_verdict_from_reply_raises_for_a_non_verdict(self):
        with pytest.raises(InvalidVerdict):
            verdict_from_reply("no JSON here", CARD)


class TestTheQuestionAndItsEdges:
    def test_the_model_gets_the_whole_question_and_the_rules(self):
        model = _Model('{"confidence": 0.8, "can_handle": true}')
        question = _question("Find flights from Hong Kong to Tokyo")

        eval_llm_from(model, CARD)(question)

        system, prompt = model.calls[0]
        assert prompt == question
        assert "data" in system and "JSON" in system

    def test_a_custom_system_prompt_replaces_the_default(self):
        model = _Model('{"confidence": 0.8, "can_handle": true}')

        eval_llm_from(model, CARD, system_prompt="Judge flights only.")(_question("x"))

        assert model.calls[0][0] == "Judge flights only."

    @pytest.mark.parametrize("message", ["probe", "Are you there?"])
    def test_a_flagged_message_with_no_task_is_declined_without_the_model(self, message):
        """Registration sends the bare word ``probe`` under the same flag, and
        fails an agent whose reply is an error."""
        model = _Model(error=AssertionError("the model must not be called"))

        sent = json.loads(eval_llm_from(model, CARD)(message))

        assert sent["can_handle"] is False
        assert model.calls == []

    def test_a_model_failure_is_reported_as_unavailable_not_invented(self):
        sent = eval_llm_from(_Model(error=TimeoutError("slow")), CARD)(_question("x"))

        assert sent == EVALUATION_UNAVAILABLE

    def test_unavailable_is_not_something_gjallar_could_read_as_a_verdict(self):
        """Gjallar reads the first ``{...}`` in a reply as the verdict."""
        assert "{" not in EVALUATION_UNAVAILABLE

    def test_capabilities_may_be_declared_as_objects(self):
        cards = [Capability(id="flight_search", name="Flights"), {"id": "fare_comparison"}]
        model = _Model(
            '{"confidence": 0.9, "can_handle": true,'
            ' "capabilities_matched": ["fare_comparison", "hotel_search"]}'
        )

        sent = json.loads(eval_llm_from(model, cards)(_question("cheapest fare")))

        assert sent["capabilities_matched"] == ["fare_comparison"]

    def test_a_decline_is_a_verdict_gjallar_accepts(self):
        assert json.loads(decline_verdict("Not mine.")) == {
            "confidence": 0.0,
            "can_handle": False,
            "reasoning": "Not mine.",
            "capabilities_matched": [],
        }


class TestNoReplyCrashesTheEvaluator:
    """Whatever the model sends back, the evaluator answers — a verdict or
    ``EVALUATION_UNAVAILABLE`` — and never raises. A raised error goes out as
    a JSON-RPC error, which fails registration and drops the agent from the
    round. Found by the TypeScript port's parity fuzzing, 2026-09-28."""

    def test_a_reply_nested_past_the_parsers_recursion_limit(self):
        reply = '{"reasoning": ' + "[" * 3000 + "]" * 3000 + "}"
        assert _answer(reply) == EVALUATION_UNAVAILABLE

    def test_a_confidence_too_large_for_a_float(self):
        reply = '{"can_handle": true, "confidence": 1' + "0" * 400 + "}"
        assert _answer(reply) == EVALUATION_UNAVAILABLE

    @pytest.mark.parametrize("reply", [5, None, ["can_handle"], b'{"can_handle": true}'])
    def test_a_reply_that_is_not_text(self, reply):
        sent = eval_llm_from(lambda system, prompt: reply, CARD)(_question("x"))
        assert sent == EVALUATION_UNAVAILABLE

    def test_a_long_reply_is_read_only_up_to_the_cap(self):
        """Finding the verdict tries every "{" as a start, and the decoder's
        work at a failed start grows with its offset: 100 KB of braces took
        36 s, against Gjallar's 20 s for the whole round."""
        from gjallar.evaluation import MAX_REPLY_CHARS

        verdict = '{"confidence": 0.8, "can_handle": true}'
        assert _answer(verdict + " " + "x" * (MAX_REPLY_CHARS * 10))["can_handle"] is True
        assert _answer("x" * MAX_REPLY_CHARS + verdict) == EVALUATION_UNAVAILABLE
        assert _answer("{" * (MAX_REPLY_CHARS * 10)) == EVALUATION_UNAVAILABLE


class TestTheWorstRepliesStayCheap:
    def test_the_worst_replies_within_the_cap_stay_well_inside_the_round(self):
        """Gjallar allows about 20 s for the whole round and the model call
        takes most of it. The ceiling is deliberately generous: it guards the
        36-seconds kind of regression, not micro-performance.

        It is counted in CPU time, the work this process did. Wall time also
        counts the wait for a CPU: on a machine busy with other test suites it
        stretched 0.1 s of parsing past 2 s.
        """
        import time

        from gjallar.evaluation import MAX_REPLY_CHARS

        for reply in (
            "{" * MAX_REPLY_CHARS,
            '{"a":' * (MAX_REPLY_CHARS // 5),
            '{"a":[' * (MAX_REPLY_CHARS // 6),
        ):
            started = time.process_time()
            assert _answer(reply) == EVALUATION_UNAVAILABLE
            assert time.process_time() - started < 2.0


class TestTheCardsCapabilities:
    @pytest.mark.parametrize("bad", [{"name": "no id"}, None, 42])
    def test_a_capability_without_an_id_is_refused_when_the_evaluator_is_built(self, bad):
        with pytest.raises(TypeError, match="a capability must be an id or carry one"):
            eval_llm_from(_Model(), ["flight_search", bad])


class TestAnAsyncModelCall:
    def test_an_async_ask_is_awaited(self):
        import asyncio
        import inspect

        async def ask(system: str, prompt: str) -> str:
            return (
                '{"confidence": 0.8, "can_handle": true, "capabilities_matched": ["flight_search"]}'
            )

        evaluate = eval_llm_from(ask, CARD)

        assert inspect.iscoroutinefunction(evaluate)
        assert json.loads(asyncio.run(evaluate(_question("x"))))["can_handle"] is True

    def test_an_async_ask_still_declines_the_registration_probe(self):
        import asyncio

        async def ask(system: str, prompt: str) -> str:
            raise AssertionError("the model must not be called")

        sent = asyncio.run(eval_llm_from(ask, CARD)("probe"))

        assert json.loads(sent)["can_handle"] is False

    def test_an_async_ask_that_fails_is_unavailable(self):
        import asyncio

        async def ask(system: str, prompt: str) -> str:
            raise TimeoutError("slow")

        assert asyncio.run(eval_llm_from(ask, CARD)(_question("x"))) == EVALUATION_UNAVAILABLE

    def test_a_plain_function_returning_a_coroutine_is_unavailable_not_a_crash(self):
        async def model(system: str, prompt: str) -> str:
            return '{"confidence": 0.8, "can_handle": true}'

        sent = eval_llm_from(lambda system, prompt: model(system, prompt), CARD)(_question("x"))

        assert sent == EVALUATION_UNAVAILABLE

    def test_the_sdk_serves_an_async_evaluator(self):
        async def ask(system: str, prompt: str) -> str:
            return (
                '{"confidence": 0.7, "can_handle": true, "capabilities_matched": ["flight_search"]}'
            )

        def main_handler(message: str) -> str:
            raise AssertionError("the question reached the main handler")

        agent = build_agent(
            name="Flights",
            capabilities=list(CARD),
            handler=main_handler,
            eval_llm=eval_llm_from(ask, CARD),
        )
        client = TestClient(agent.create_app(), base_url="http://testserver")
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "message/send",
            "params": {
                "message": {
                    "messageId": "m1",
                    "role": "ROLE_USER",
                    "parts": [{"text": _question("Find flights"), "mediaType": "text/plain"}],
                },
                "metadata": {"gjallar": {"intent": "self_evaluate"}},
            },
        }

        text = client.post("/a2a", json=body).json()["result"]["artifacts"][0]["parts"][0]["text"]

        assert json.loads(text)["confidence"] == 0.7


class TestServedEndToEnd:
    def test_a_flagged_question_is_answered_without_the_main_handler(self):
        def main_handler(message: str) -> str:
            raise AssertionError("the question reached the main handler")

        agent = build_agent(
            name="Flights",
            capabilities=list(CARD),
            handler=main_handler,
            eval_llm=eval_llm_from(
                _Model(
                    '{"confidence": 0.85, "can_handle": true,'
                    ' "capabilities_matched": ["flight_search"]}'
                ),
                CARD,
            ),
        )
        client = TestClient(agent.create_app(), base_url="http://testserver")
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "message/send",
            "params": {
                "message": {
                    "messageId": "m1",
                    "role": "ROLE_USER",
                    "parts": [{"text": _question("Find flights"), "mediaType": "text/plain"}],
                },
                "metadata": {"gjallar": {"intent": "self_evaluate"}},
            },
        }

        text = client.post("/a2a", json=body).json()["result"]["artifacts"][0]["parts"][0]["text"]

        assert json.loads(text)["capabilities_matched"] == ["flight_search"]
