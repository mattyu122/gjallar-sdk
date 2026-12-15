"""An agent says what it needs; the SDK carries it, bounded, and brings the answer back."""

from __future__ import annotations

import json
import pathlib

import pytest
from fastapi.testclient import TestClient

from gjallar import GJALLAR_NOTICE, GjallarAgent, need_input, need_input_tool
from gjallar.a2a_wire import TASK_STATE_INPUT_REQUIRED
from gjallar.models import AgentContext, Answer
from gjallar.needs import MAX_NEEDS, NeedInput, parse_answers, take_recorded


class TestBuildingANeed:
    def test_one_need_with_its_options(self):
        need = need_input("city", "Which city?", kind="choice", options=["Tokyo", "Osaka"])

        assert need.question == "Which city?"
        assert need.as_wire() == [
            {
                "field": "city",
                "question": "Which city?",
                "kind": "choice",
                "options": ["Tokyo", "Osaka"],
                "required": True,
                "allow_free_text": True,
            }
        ]
        assert str(need) == "Which city?"

    def test_also_adds_without_mutating(self):
        one = need_input("city", "Which city?")
        two = one.also("check_in", "When?", required=False)

        assert [n.field for n in one.needs] == ["city"]
        assert [n.field for n in two.needs] == ["city", "check_in"]
        assert two.question == "Which city?", "the first required need is the question"

    @pytest.mark.parametrize(
        "bad",
        [
            dict(field_name="Bad Field", question="?"),
            dict(field_name="city", question="   "),
            dict(field_name="city", question="?", kind="guess"),
            dict(field_name="ok", question="Book?", kind="confirm", options=["Yes"]),
            dict(field_name="ok", question="?", options=[str(i) for i in range(7)]),
            # Seven as given, one of them blank: refused as given, never trimmed to six.
            dict(field_name="ok", question="?", options=[str(i) for i in range(6)] + [""]),
        ],
    )
    def test_a_malformed_need_fails_in_the_agents_tests_not_on_the_wire(self, bad):
        with pytest.raises(ValueError):
            need_input(**bad)

    def test_invalid_text_is_rejected_without_cleaning_or_truncating(self):
        for question in ("x" * 201, "Which\x00 city?", "Which\ncity?", "Which​ city?"):
            with pytest.raises(ValueError):
                need_input("city", question)
        for options in (["b" * 61], [""], ["A\x07"]):
            with pytest.raises(ValueError):
                need_input("city", "Where?", kind="choice", options=options)

    def test_the_cut_is_by_code_point_so_a_question_never_ends_inside_an_emoji(self):
        need = need_input("city", "x" * 199 + "😀")

        assert need.needs[0].question.endswith("😀") and len(need.needs[0].question) == 200

    def test_a_choice_may_let_the_customer_pick_several(self):
        need = need_input(
            "cuisines", "Which cuisines?", kind="choice", options=["Thai", "Sushi"], multiple=True
        )

        assert need.as_wire()[0]["multiple"] is True
        assert "multiple" not in need_input("city", "Which city?").as_wire()[0], (
            "a single pick is on the wire as before"
        )
        two = need_input("city", "Which city?").also(
            "days", "Which days?", kind="choice", options=["Mon", "Tue"], multiple=True
        )
        assert [n.multiple for n in two.needs] == [False, True]

    @pytest.mark.parametrize(
        "bad",
        [
            dict(kind="value", multiple=True),
            dict(kind="confirm", options=["Yes", "No"], multiple=True),
            dict(kind="choice", options=["A", "B"], multiple="yes"),
            dict(kind="choice", options=["A", "B"], multiple=1),
        ],
    )
    def test_several_picks_only_on_a_choice_and_only_as_a_boolean(self, bad):
        with pytest.raises(ValueError, match="multiple"):
            need_input("pick", "Which?", **bad)

    def test_at_most_five_and_each_field_once(self):
        needs = need_input("f0", "q")
        for i in range(1, MAX_NEEDS):
            needs = needs.also(f"f{i}", "q")
        with pytest.raises(ValueError):
            needs.also("f9", "q")
        with pytest.raises(ValueError):
            need_input("city", "q").also("city", "again?")


class TestAnswersComingBack:
    def test_parsed_bounded_and_read_from_the_context(self):
        meta = {
            "answers": {
                "city": {"value": "Tokyo", "source": "user_confirmed"},
                "timezone": {"value": "Asia/Hong_Kong", "source": "request"},
                "Bad Key": {"value": "x", "source": "request"},
                "guess": {"value": "x", "source": "model"},
                "empty": {"value": "", "source": "request"},
            }
        }
        answers = parse_answers(meta)

        assert answers == {
            "city": Answer("Tokyo", "user_confirmed"),
            "timezone": Answer("Asia/Hong_Kong", "request"),
        }
        ctx = AgentContext(context_id="c", task_id="t", answers=answers)
        assert ctx.answer("city") == "Tokyo" and ctx.answer("nope") is None
        assert parse_answers({}) == {} and parse_answers(None) == {}

    def test_several_picks_come_back_as_values_and_one_answer_as_one_pick(self):
        answers = parse_answers(
            {
                "answers": {
                    "cuisines": {
                        "value": "Thai, Sushi",
                        "values": ["Thai", "Sushi"],
                        "source": "user_confirmed",
                    },
                    "city": {"value": "Tokyo", "source": "user_confirmed"},
                }
            }
        )
        ctx = AgentContext(context_id="c", task_id="t", answers=answers)

        assert ctx.answer("cuisines") == "Thai, Sushi", "value is still the one string"
        assert ctx.answer_values("cuisines") == ("Thai", "Sushi")
        assert ctx.answer_values("city") == ("Tokyo",), "an older Gjallar's answer is one pick"
        assert ctx.answer_values("nope") is None

    def test_an_answer_built_by_hand_has_its_value_as_its_one_pick(self):
        assert Answer("Tokyo", "user_confirmed").values == ("Tokyo",)
        picked = Answer("Thai, Sushi", "user_confirmed", ["Thai", "Sushi"])
        assert picked.values == ("Thai", "Sushi") and isinstance(picked.values, tuple)
        assert Answer("Tokyo", "user_confirmed", ()).values == ("Tokyo",)
        assert Answer("", "request").values == ()


# -- through the server ------------------------------------------------------


def _agent(handler) -> GjallarAgent:
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x", "name": "X"}])
    agent.invoke(handler)
    return agent


def _send(
    client: TestClient, text: str, *, task_id: str | None = None, gjallar: dict | None = None
):
    message = {
        "messageId": "m1",
        "role": "ROLE_USER",
        "parts": [{"text": text, "mediaType": "text/plain"}],
    }
    if task_id:
        message["taskId"] = task_id
    params = {"message": message}
    if gjallar is not None:
        params["metadata"] = {"gjallar": gjallar}
    return client.post(
        "/a2a", json={"jsonrpc": "2.0", "id": "t1", "method": "message/send", "params": params}
    )


class TestOnTheWire:
    def test_a_need_is_an_input_required_task_with_the_question_in_both_places(self):
        def handler(message: str, ctx) -> str:
            return need_input("city", "Which city?", kind="choice", options=["Tokyo", "Osaka"])

        r = _send(TestClient(_agent(handler).create_app()), "hotel please", task_id="task-1")

        assert r.status_code == 200
        result = r.json()["result"]
        assert result["status"]["state"] == TASK_STATE_INPUT_REQUIRED
        assert result["status"]["message"]["parts"][0]["text"] == "Which city?"
        assert result["artifacts"][0]["parts"][0]["text"] == "Which city?"
        assert result["metadata"]["gjallar"]["needs"][0]["options"] == ["Tokyo", "Osaka"]
        assert result["taskId"] == "task-1"

    def test_the_answers_reach_the_handler_on_the_continuation(self):
        seen: dict = {}

        def handler(message: str, ctx) -> str:
            seen["city"] = ctx.answer("city")
            seen["answers"] = ctx.answers
            return f"Hotels in {ctx.answer('city')}"

        r = _send(
            TestClient(_agent(handler).create_app()),
            "[ANSWERS]\ncity: Tokyo\n[END]\n\nhotel",
            task_id="task-1",
            gjallar={"answers": {"city": {"value": "Tokyo", "source": "user_confirmed"}}},
        )

        assert r.json()["result"]["status"]["state"] == "TASK_STATE_COMPLETED"
        assert seen["city"] == "Tokyo" and seen["answers"]["city"].source == "user_confirmed"

    def test_a_multi_choice_need_and_its_picks_cross_the_wire(self):
        seen: dict = {}

        def handler(message: str, ctx) -> str:
            picks = ctx.answer_values("cuisines")
            if picks is None:
                return need_input(
                    "cuisines",
                    "Which cuisines?",
                    kind="choice",
                    options=["Thai", "Sushi", "Pizza"],
                    multiple=True,
                )
            seen["picks"] = picks
            return "ok"

        client = TestClient(_agent(handler).create_app())
        asked = _send(client, "dinner", task_id="task-1").json()["result"]
        answered = _send(
            client,
            "[ANSWERS]\ncuisines: Thai, Sushi\n[END]\n\ndinner",
            task_id="task-1",
            gjallar={
                "answers": {
                    "cuisines": {
                        "value": "Thai, Sushi",
                        "values": ["Thai", "Sushi"],
                        "source": "user_confirmed",
                    }
                }
            },
        ).json()["result"]

        assert asked["metadata"]["gjallar"]["needs"][0]["multiple"] is True
        assert answered["status"]["state"] == "TASK_STATE_COMPLETED"
        assert seen["picks"] == ("Thai", "Sushi")

    def test_the_tool_form_records_a_need_the_model_then_talks_past(self):
        ask = need_input_tool()

        def handler(message: str, ctx) -> str:
            assert "Recorded" in ask("city", "Which city?", ["Tokyo"])
            return "Sure, I will look that up for you."  # the model's own words are not the reply

        result = _send(TestClient(_agent(handler).create_app()), "hotel").json()["result"]

        assert result["status"]["state"] == TASK_STATE_INPUT_REQUIRED
        assert result["metadata"]["gjallar"]["needs"] == [
            {
                "field": "city",
                "question": "Which city?",
                "kind": "choice",
                "options": ["Tokyo"],
                "required": True,
                "allow_free_text": True,
            }
        ]

    def test_the_tool_form_keeps_the_first_question_for_a_field_asked_twice(self):
        ask = need_input_tool()

        def handler(message: str, ctx) -> str:
            assert ask("city", "Which city?").startswith("Recorded.")
            assert "first question for that detail stands" in ask("city", "City please?")
            return "ok"

        result = _send(TestClient(_agent(handler).create_app()), "hotel").json()["result"]

        assert result["status"]["state"] == TASK_STATE_INPUT_REQUIRED
        assert [n["question"] for n in result["metadata"]["gjallar"]["needs"]] == ["Which city?"]

    def test_the_tool_form_outside_an_invocation_and_a_bad_call_answer_in_words(self):
        ask = need_input_tool()

        assert "Not inside an invocation" in ask("city", "Which city?")
        assert take_recorded() is None

        def handler(message: str, ctx) -> str:
            assert "invalid_format" in ask("Bad Field", "?")
            return "plain reply"

        response = _send(TestClient(_agent(handler).create_app()), "hi").json()
        assert response["error"]["data"]["reason"] == "invalid_need_input"

    def test_the_direct_shape_says_the_state_and_the_needs(self):
        def handler(message: str, ctx) -> str:
            return need_input("city", "Which city?")

        r = TestClient(_agent(handler).create_app()).post(
            "/a2a", json={"message": "hotel", "task_id": "task-9"}
        )

        body = r.json()
        assert body["response"] == "Which city?" and body["state"] == TASK_STATE_INPUT_REQUIRED
        assert body["needs"][0]["field"] == "city" and body["taskId"] == "task-9"

    def test_an_explicit_null_metadata_is_no_metadata(self):
        def handler(message: str, ctx) -> str:
            return "ok"

        client = TestClient(_agent(handler).create_app())
        r = client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "t",
                "method": "message/send",
                "params": {
                    "message": {"parts": [{"text": "hi", "mediaType": "text/plain"}]},
                    "metadata": None,
                },
            },
        )

        assert (
            r.status_code == 200 and r.json()["result"]["artifacts"][0]["parts"][0]["text"] == "ok"
        )

    def test_a_plain_reply_is_untouched(self):
        def handler(message: str, ctx) -> str:
            return "echo"

        result = _send(TestClient(_agent(handler).create_app()), "hi").json()["result"]
        assert result["status"] == {"state": "TASK_STATE_COMPLETED"} and "metadata" not in result
        assert isinstance(NeedInput, type)


# -- zero config: the tool the SDK's own brains carry, and the text protocol --


class TestTheToolDefinedOnce:
    def test_a_tool_call_becomes_a_need(self):
        from gjallar.needs import need_input_from_tool_call

        need = need_input_from_tool_call(
            '{"field": "city", "question": "Which city?", "options": ["Tokyo"]}'
        )
        assert need.as_wire() == [
            {
                "field": "city",
                "question": "Which city?",
                "kind": "choice",
                "options": ["Tokyo"],
                "required": True,
                "allow_free_text": True,
            }
        ]
        assert (
            need_input_from_tool_call({"field": "when", "question": "When?"}).needs[0].kind
            == "value"
        )
        for bad in ("not json", "[]", {"field": "Bad", "question": "?"}, {"field": "city"}):
            with pytest.raises(ValueError):
                need_input_from_tool_call(bad)

    def test_invalid_arguments_fail_the_whole_batch(self):
        from gjallar.needs import need_input_from_tool_call, needs_from_tool_calls

        deep = "[" * 100 + "]" * 100
        with pytest.raises(ValueError, match="too_deep"):
            need_input_from_tool_call(deep)
        with pytest.raises(ValueError):
            needs_from_tool_calls([deep, {"field": "city", "question": "Which city?"}])

    def test_the_tool_spec_in_every_envelope(self):
        from gjallar.needs import NEED_INPUT_PARAMETERS_SCHEMA, NEED_INPUT_TOOL_NAME
        from gjallar.tool_formats import need_input_tool_spec, recall_tool

        assert need_input_tool_spec("anthropic") == {
            "name": NEED_INPUT_TOOL_NAME,
            "description": need_input_tool_spec("anthropic")["description"],
            "input_schema": NEED_INPUT_PARAMETERS_SCHEMA,
        }
        assert need_input_tool_spec("deepseek")["function"]["name"] == NEED_INPUT_TOOL_NAME
        assert (
            need_input_tool_spec("bedrock")["toolSpec"]["inputSchema"]["json"]
            is NEED_INPUT_PARAMETERS_SCHEMA
        )
        assert (
            need_input_tool_spec("gemini")["function_declarations"][0]["name"]
            == NEED_INPUT_TOOL_NAME
        )
        assert recall_tool("anthropic")["name"] == "recall_past_conversations", (
            "the recall tool is untouched"
        )


class TestTheTextProtocol:
    def test_a_marker_line_is_a_need_and_prose_around_it_is_not(self):
        from gjallar.needs import parse_marked

        reply = (
            "Happy to help.\n"
            'GJALLAR_NEED {"field": "city", "question": "Which city?", "options": ["Tokyo", "Osaka"]}\n'
            '  GJALLAR_NEED {"field": "check_in", "question": "When?"}\n'
            'GJALLAR_NEED {"field": "city", "question": "again?"}\n'
        )
        found = parse_marked(reply)
        assert [n.field for n in found.needs] == ["city", "check_in"]
        assert found.needs[0].options == ("Tokyo", "Osaka")
        with pytest.raises(ValueError):
            parse_marked(reply + "GJALLAR_NEED not json at all\n")
        assert parse_marked("Which city would you like?") is None
        assert parse_marked("") is None

    def test_a_marker_takes_multiple_as_the_tool_does(self):
        from gjallar.needs import parse_marked

        found = parse_marked(
            'GJALLAR_NEED {"field": "days", "question": "Which days?", '
            '"options": ["Mon", "Tue"], "multiple": true}'
        )
        assert found.needs[0].multiple is True
        with pytest.raises(ValueError, match="choice_required"):
            parse_marked('GJALLAR_NEED {"field": "days", "question": "Which?", "multiple": true}')

    def test_the_instruction_follows_the_customers_message(self):
        from gjallar.needs import INSTRUCTION_BLOCK, with_instruction

        text = with_instruction("hotel please")
        assert text.startswith("hotel please\n\n[GJALLAR]") and text.endswith(INSTRUCTION_BLOCK)
        assert "GJALLAR_NEED {" in INSTRUCTION_BLOCK

    def test_simple_api_default_asks_and_reads_the_marker(self):
        from gjallar import build_agent

        seen: dict = {}

        def handler(message: str) -> str:
            seen["message"] = message
            return 'Sure!\nGJALLAR_NEED {"field": "city", "question": "Which city?", "options": ["Tokyo"]}'

        agent = build_agent(name="T", handler=handler)
        result = _send(TestClient(agent.create_app()), "hotel please").json()["result"]

        # The simple API's defaults: who sent it on top, how to ask below.
        assert seen["message"].startswith(f"{GJALLAR_NOTICE}\n\nhotel please\n\n[GJALLAR]")
        assert result["status"]["state"] == TASK_STATE_INPUT_REQUIRED
        assert result["metadata"]["gjallar"]["needs"][0]["field"] == "city"

    def test_explicit_opt_out_nothing_is_added_or_read(self):
        from gjallar import build_agent

        seen: dict = {}

        def handler(message: str) -> str:
            seen["message"] = message
            return 'GJALLAR_NEED {"field": "city", "question": "Which city?"}'

        result = _send(
            TestClient(
                build_agent(
                    name="T", handler=handler, auto_needs=False, gjallar_notice=False
                ).create_app()
            ),
            "hotel",
        ).json()["result"]

        assert seen["message"] == "hotel"
        assert result["status"]["state"] == "TASK_STATE_COMPLETED"

    def test_an_eval_probe_is_never_asked_for_anything(self):
        from gjallar import build_agent

        seen: dict = {}

        def handler(message: str) -> str:
            seen["message"] = message
            return '{"confidence": 0.5}'

        agent = build_agent(name="T", handler=handler)
        r = _send(
            TestClient(agent.create_app()), "rate your fit", gjallar={"intent": "self_evaluate"}
        )

        assert "[GJALLAR]" not in seen["message"]
        assert r.json()["result"]["status"]["state"] == "TASK_STATE_COMPLETED"

    def test_serve_and_define_agent_take_the_switch(self):
        import inspect

        from gjallar import define_agent, serve

        assert "auto_needs" in inspect.signature(serve).parameters
        assert "auto_needs" in inspect.signature(define_agent).parameters


@pytest.mark.parametrize("entrypoint", ["build_agent", "define_agent"])
def test_a_supplied_harness_keeps_missing_input_on_unless_it_opts_out(entrypoint):
    """A harness passed to change another setting must not switch the
    missing-input protocol off: only an explicit false opts out, on the
    harness or as the flag, and the flag wins over the harness."""
    import gjallar
    from gjallar import HarnessConfig

    marker = 'GJALLAR_NEED {"field": "goal", "question": "What is your goal?"}'
    create = getattr(gjallar, entrypoint)
    key = "brain" if entrypoint == "define_agent" else "handler"
    base = {"name": "T", key: lambda message: marker}
    for extra, state in [
        ({}, TASK_STATE_INPUT_REQUIRED),
        ({"harness": HarnessConfig()}, TASK_STATE_INPUT_REQUIRED),
        ({"harness": HarnessConfig(rate_limit="120/min")}, TASK_STATE_INPUT_REQUIRED),
        ({"harness": HarnessConfig(auto_needs=False)}, "TASK_STATE_COMPLETED"),
        ({"auto_needs": False}, "TASK_STATE_COMPLETED"),
        ({"harness": HarnessConfig(), "auto_needs": False}, "TASK_STATE_COMPLETED"),
        (
            {"harness": HarnessConfig(auto_needs=False), "auto_needs": True},
            TASK_STATE_INPUT_REQUIRED,
        ),
    ]:
        agent = create(**base, **extra)
        result = _send(TestClient(agent.create_app()), "help").json()["result"]
        assert result["status"]["state"] == state, extra
    assert HarnessConfig().auto_needs is None, "unset: the entrypoint decides"


def test_the_class_used_directly_keeps_the_protocol_off_until_its_harness_turns_it_on():
    """``GjallarAgent`` built by hand is left as it was: the instruction would
    change the message an existing handler sees. Its harness decides."""
    from gjallar import HarnessConfig

    def state(harness):
        agent = GjallarAgent(name="T", capabilities=[{"id": "x", "name": "X"}])
        agent._harness_config = harness
        agent.invoke(
            lambda message, ctx: 'GJALLAR_NEED {"field": "goal", "question": "What is your goal?"}'
        )
        return _send(TestClient(agent.create_app()), "help").json()["result"]["status"]["state"]

    assert state(None) == "TASK_STATE_COMPLETED"
    assert state(HarnessConfig()) == "TASK_STATE_COMPLETED"
    assert state(HarnessConfig(auto_needs=True)) == TASK_STATE_INPUT_REQUIRED


def test_plain_serve_enables_missing_input_without_a_flag(monkeypatch):
    import logging

    from gjallar import serve

    logger = logging.getLogger("gjallar")
    monkeypatch.setattr(logger, "propagate", logger.propagate)
    monkeypatch.setattr(logger, "level", logger.level)
    monkeypatch.setattr(logger, "handlers", list(logger.handlers))

    def check_app(app, **kwargs):
        result = _send(TestClient(app), "help").json()["result"]
        assert result["status"]["state"] == TASK_STATE_INPUT_REQUIRED
        assert result["metadata"]["gjallar"]["needs"][0]["field"] == "goal"

    monkeypatch.setattr("uvicorn.run", check_app)
    serve(
        name="T",
        handler=lambda message: 'GJALLAR_NEED {"field": "goal", "question": "What is your goal?"}',
    )


@pytest.mark.parametrize(
    "arguments",
    [
        {"field": "city", "question": 7},
        {"field": "city\n", "question": "Where?"},
        {"field": "city", "question": "Where?", "options": None},
        {"field": "city", "question": "Where?", "options": [7]},
        {"field": "city", "question": "Where?", "options": ["A", "A"]},
        {"field": "city", "question": "x" * 201},
        {"field": "city", "question": "Where?", "kind": "confirm"},
        '{"field":"city","field":"town","question":"Where?"}',
    ],
)
def test_strict_native_arguments_reject_invalid_values(arguments):
    from gjallar.needs import need_input_from_tool_call

    with pytest.raises(ValueError):
        need_input_from_tool_call(arguments)


def _fixture_result(case: dict) -> dict:
    """One shared case, run the way typescript/tests/needs.test.ts runs it too.

    ``arguments`` is a tool call; ``need`` a need built directly from its wire
    keys; ``answers`` the ``metadata.gjallar`` an answer arrives in."""
    from gjallar.needs import Need, NeedInputValidationError, need_input_from_tool_call

    if "answers" in case:
        return {
            key: {"value": answer.value, "values": list(answer.values), "source": answer.source}
            for key, answer in parse_answers(case["answers"]).items()
        }
    try:
        if "need" in case:
            return {"needs": [Need(**case["need"]).as_dict()]}
        return {"needs": need_input_from_tool_call(case["arguments"]).as_wire()}
    except NeedInputValidationError as error:
        return error.as_dict()


def test_shared_strict_native_fixture_matrix():
    import json
    from pathlib import Path

    cases = json.loads((Path(__file__).parent / "fixtures" / "strict_needs.json").read_text())
    for case in cases:
        assert _fixture_result(case) == case["expected"], case["name"]


def test_recorded_errors_require_an_explicit_new_valid_reply_or_callable():
    from gjallar.needs import (
        NeedInputValidationError,
        _close_recording,
        _open_recording,
        clear_recorded_error,
        need_input_from_tool_call,
    )

    token = _open_recording()
    try:
        stale = need_input("city", "Where?")
        ask = need_input_tool()
        assert "invalid_format" in ask("Bad", "Where?")
        assert not clear_recorded_error(stale)
        with pytest.raises(NeedInputValidationError):
            take_recorded()
        scratch = need_input_from_tool_call({"field": "city", "question": "Where?"})
        with pytest.raises(NeedInputValidationError):
            take_recorded()
        assert clear_recorded_error(scratch)
        assert take_recorded() is None
        assert "Recorded" in ask("city", "Where?")
        assert "invalid_format" in ask("Bad", "Where?")
        with pytest.raises(NeedInputValidationError):
            take_recorded()
        assert "Recorded" in ask("city", "Where?")
        assert take_recorded().needs[0].field == "city"
    finally:
        _close_recording(token)


def test_direct_types_and_kind_invariants_are_strict():
    from gjallar.needs import Need, NeedInput

    for kwargs in (
        {"required": 1},
        {"allow_free_text": "yes"},
        {"options": None},
        {"kind": "value", "options": ["A"]},
        {"kind": "choice"},
        {"kind": "confirm", "options": ["Yes", "Yes"]},
    ):
        with pytest.raises(ValueError):
            need_input("city", "Where?", **kwargs)
    with pytest.raises(ValueError):
        NeedInput(needs=({"field": "city"},))
    assert isinstance(need_input("city", "Where?", kind="choice", options=("A",)).needs[0], Need)


def test_public_error_diagnostics_cannot_echo_supplied_values():
    from gjallar.needs import NeedInputValidationError

    error = NeedInputValidationError("secret@example.com", "private payload")
    assert error.parameter == "arguments" and error.issue == "invalid_value"
    assert "secret" not in str(error) and "private" not in str(error)


def test_callable_optional_none_means_omitted_other_wrong_option_types_fail():
    from gjallar.needs import NeedInputValidationError, _close_recording, _open_recording

    for value in (None, False, 0, "A"):
        token = _open_recording()
        try:
            result = need_input_tool()("city", "Where?", value)
            if value is None:
                assert "Recorded" in result
                assert take_recorded().needs[0].kind == "value"
            else:
                assert "invalid_need_input" in result
                with pytest.raises(NeedInputValidationError):
                    take_recorded()
        finally:
            _close_recording(token)


def test_callable_bad_signature_is_recorded_and_schema_signature_preserved():
    import inspect

    from gjallar.needs import NeedInputValidationError, _close_recording, _open_recording

    ask = need_input_tool()
    assert list(inspect.signature(ask).parameters) == ["field", "question", "options", "multiple"]
    for args, kwargs in (
        ((), {}),
        (("city",), {}),
        (("city", "Where?"), {"unknown": "secret"}),
        (("city", "Where?", [], "secret"), {}),
        (("city", "Where?", ["A"], False, "secret"), {}),
    ):
        token = _open_recording()
        try:
            result = ask(*args, **kwargs)
            assert "invalid_need_input" in result and "secret" not in result
            with pytest.raises(NeedInputValidationError):
                take_recorded()
        finally:
            _close_recording(token)


def test_callable_multiple_marks_a_choice_and_none_means_omitted():
    from gjallar.needs import NeedInputValidationError, _close_recording, _open_recording

    ask = need_input_tool()
    for options, multiple, recorded in (
        (["Thai", "Sushi"], True, True),
        (["Thai", "Sushi"], None, False),
        (["Thai", "Sushi"], False, False),
    ):
        token = _open_recording()
        try:
            assert "Recorded" in ask("cuisines", "Which cuisines?", options, multiple)
            assert take_recorded().needs[0].multiple is recorded
        finally:
            _close_recording(token)
    for options, multiple, issue in (
        (None, True, "choice_required"),
        (["A"], "yes", "boolean_required"),
    ):
        token = _open_recording()
        try:
            assert issue in ask("cuisines", "Which cuisines?", options, multiple)
            with pytest.raises(NeedInputValidationError):
                take_recorded()
        finally:
            _close_recording(token)


# --- Reading a marker: the lines both SDKs cut, from one shared vector --------

_MARKERS = json.loads(
    (pathlib.Path(__file__).parent / "vectors" / "need_marker.json").read_text("utf-8")
)


@pytest.mark.parametrize("case", _MARKERS["cases"], ids=[case["why"] for case in _MARKERS["cases"]])
def test_a_marker_is_read_from_the_lines_python_cuts(case):
    from gjallar.needs import NeedInputValidationError, parse_marked

    if case["needs"] == "invalid":
        with pytest.raises(NeedInputValidationError):
            parse_marked(case["reply"])
        return
    found = parse_marked(case["reply"])
    if case["needs"] is None:
        assert found is None
    else:
        assert [[n.field, n.question] for n in found.needs] == case["needs"]


# --- The SDK's own instruction block is not the agent's request ---------------


def _echo_agent(template: str):
    """A ``build_agent`` agent, which turns the text protocol on by itself."""
    from gjallar import build_agent
    from gjallar.needs import INSTRUCTION_BLOCK

    reply = template.replace("{INSTRUCTION_BLOCK}", INSTRUCTION_BLOCK)
    return build_agent(name="Echo", capabilities=["x"], handler=lambda message: reply)


@pytest.mark.parametrize(
    "case", _MARKERS["echoes"], ids=[case["why"] for case in _MARKERS["echoes"]]
)
def test_what_the_sdk_appended_is_not_read_as_the_agents_request(case):
    client = TestClient(_echo_agent(case["reply"]).create_app())
    body = _send(client, "hi").json()
    if case["needs"] == "invalid":
        assert body["error"]["code"] == -32000
        assert body["error"]["data"]["reason"] == "invalid_need_input"
    elif case["needs"] is None:
        result = body["result"]
        assert result["status"]["state"] == "TASK_STATE_COMPLETED"
        assert result["artifacts"][0]["parts"][0]["text"] == case["visible"]
    else:
        status = body["result"]["status"]
        assert status["state"] == TASK_STATE_INPUT_REQUIRED


def test_an_echoing_agent_answers_the_direct_form_too():
    from gjallar import build_agent
    from gjallar.needs import INSTRUCTION_BLOCK

    agent = build_agent(
        name="Echo", capabilities=["x"], handler=lambda message: f"You said: {message}"
    )
    r = TestClient(agent.create_app()).post("/a2a", json={"message": "hi"})
    assert r.status_code == 200
    assert r.json()["response"].endswith("hi")
    assert INSTRUCTION_BLOCK not in r.text
