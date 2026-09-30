"""The A2A 1.0 wire contract, pinned on the SDK side.

This file is the mirror of ``tests/agents/test_a2a_wire.py`` in gjallar-api.
Both sides of a protocol asserting the same rules separately is the only thing
that keeps them from drifting apart between releases — which is exactly what
happened before the 1.0 cut, when the network and the SDK each kept their own
idea of what a Part looked like and agreed only by accident.

Each test names the 0.3 shape it refuses, because the failure mode being
defended against is not a typo. It is silently sliding back to the previous
protocol version while the docs still claim the new one.
"""

from __future__ import annotations

import pytest

from gjallar import a2a_wire as w


class TestPartIsMemberBased:
    """1.0 removed the ``kind`` discriminator — the member present IS the type."""

    def test_a_text_part_has_no_kind(self) -> None:
        part = w.text_part("hello")
        assert part == {"text": "hello", "mediaType": "text/plain"}
        assert "kind" not in part, "0.3 shape — 1.0 deleted the discriminator"
        assert "type" not in part, "pre-0.3 shape"
        assert "mimeType" not in part, "0.3 spelling — 1.0 renamed it mediaType"

    def test_a_1_0_text_part_is_read(self) -> None:
        assert w.part_text({"text": "hi", "mediaType": "text/plain"}) == "hi"

    def test_a_bare_text_member_is_read(self) -> None:
        """mediaType is optional in 1.0, so its absence must not hide the text."""
        assert w.part_text({"text": "hi"}) == "hi"

    def test_a_0_3_text_part_is_still_read(self) -> None:
        """Inbound tolerance, deliberately kept.

        We stopped EMITTING ``kind``; refusing to read it would break every
        caller that has not migrated yet, for no safety gain — the member says
        the same thing the discriminator does, and here they agree.
        """
        assert w.part_text({"kind": "text", "text": "hi"}) == "hi"

    @pytest.mark.parametrize(
        "part",
        [
            {"url": "https://x/doc.pdf", "filename": "doc.pdf"},
            {"raw": "YmFzZTY0", "mediaType": "application/pdf"},
            {"data": {"total": 42}},
        ],
    )
    def test_non_text_parts_are_not_text(self, part: dict) -> None:
        assert w.part_text(part) is None

    @pytest.mark.parametrize(
        "part",
        [
            {"kind": "file", "text": "receipt.pdf"},
            {"type": "file", "text": "receipt.pdf"},
            {"kind": "data", "text": '{"total": 42}'},
        ],
    )
    def test_a_file_part_wearing_a_text_member_is_refused(self, part: dict) -> None:
        """A filename must never become the customer's request.

        This was a real bug in this SDK: the reader asked only whether a dict
        had a ``text`` key, so an attachment's filename was answered as if the
        customer had typed it. Member-based 1.0 reading ALONE would reopen it,
        because the part does carry a ``text`` member. Refusing a discriminator
        that CONTRADICTS the member keeps it shut without reintroducing the
        field we stopped emitting.
        """
        assert w.part_text(part) is None

    def test_a_part_with_two_content_members_is_refused(self) -> None:
        """A Part MUST carry exactly one of text/raw/url/data (spec 4.1.6)."""
        assert w.part_text({"text": "caption", "url": "https://x/doc.pdf"}) is None

    @pytest.mark.parametrize("part", ["bare string", 42, None, {}, {"mediaType": "x"}])
    def test_non_parts_are_refused(self, part: object) -> None:
        assert w.part_text(part) is None


class TestEnumsAreProtoJsonNames:
    """ADR-001: enums serialise as their protobuf names, in JSON too."""

    def test_roles(self) -> None:
        assert w.ROLE_USER == "ROLE_USER"
        assert w.ROLE_AGENT == "ROLE_AGENT"

    @pytest.mark.parametrize(
        "value, expected",
        [
            (w.TASK_STATE_COMPLETED, "TASK_STATE_COMPLETED"),
            (w.TASK_STATE_FAILED, "TASK_STATE_FAILED"),
            (w.TASK_STATE_INPUT_REQUIRED, "TASK_STATE_INPUT_REQUIRED"),
            (w.TASK_STATE_CANCELED, "TASK_STATE_CANCELED"),
            (w.TASK_STATE_REJECTED, "TASK_STATE_REJECTED"),
            (w.TASK_STATE_WORKING, "TASK_STATE_WORKING"),
            (w.TASK_STATE_SUBMITTED, "TASK_STATE_SUBMITTED"),
        ],
    )
    def test_task_states(self, value: str, expected: str) -> None:
        assert value == expected

    def test_no_lowercase_0_3_names_survive(self) -> None:
        names = [
            w.ROLE_USER,
            w.ROLE_AGENT,
            w.TASK_STATE_COMPLETED,
            w.TASK_STATE_FAILED,
            w.TASK_STATE_INPUT_REQUIRED,
        ]
        assert all(n.isupper() for n in names), "0.3 used lowercase; 1.0 does not"


class TestVersionNegotiation:
    def test_every_message_declares_1_0(self) -> None:
        assert w.version_headers() == {"A2A-Version": "1.0"}

    def test_the_header_is_what_makes_us_a_1_0_speaker(self) -> None:
        """An ABSENT A2A-Version means 0.3 under the spec's own rule.

        So the header is not decoration: without it a conformant peer reads
        our 1.0 payloads as 0.3 and rejects them.
        """
        assert w.A2A_VERSION_HEADER == "A2A-Version"
        assert w.A2A_VERSION == "1.0"


class TestMethodNames:
    """A2A 1.0 renamed the JSON-RPC methods (spec 5.3, 9.1); the legacy names
    are still answered, in the dialect the caller spoke."""

    def test_the_1_0_names_are_pascal_case(self) -> None:
        assert w.METHOD_SEND_MESSAGE == "SendMessage"
        assert w.METHOD_GET_TASK == "GetTask"
        assert w.METHOD_CANCEL_TASK == "CancelTask"

    def test_the_legacy_names_are_the_0_3_strings(self) -> None:
        assert w.LEGACY_METHOD_SEND_MESSAGE == "message/send"
        assert w.LEGACY_METHOD_GET_TASK == "tasks/get"
        assert w.LEGACY_METHOD_CANCEL_TASK == "tasks/cancel"

    def test_every_legacy_name_maps_to_its_1_0_name(self) -> None:
        assert dict(w.LEGACY_METHOD_NAMES) == {
            "message/send": "SendMessage",
            "tasks/get": "GetTask",
            "tasks/cancel": "CancelTask",
        }

    def test_the_mapping_cannot_be_changed_at_runtime(self) -> None:
        with pytest.raises(TypeError):
            w.LEGACY_METHOD_NAMES["message/send"] = "Other"  # type: ignore[index]

    @pytest.mark.parametrize(
        "name, expected",
        [
            ("SendMessage", ("SendMessage", False)),
            ("GetTask", ("GetTask", False)),
            ("CancelTask", ("CancelTask", False)),
            ("message/send", ("SendMessage", True)),
            ("tasks/get", ("GetTask", True)),
            ("tasks/cancel", ("CancelTask", True)),
        ],
    )
    def test_a_known_name_resolves_to_its_1_0_name_and_dialect(self, name, expected) -> None:
        assert w.resolve_method(name) == expected

    @pytest.mark.parametrize(
        "name", ["sendMessage", "message/stream", "nonexistent/foo", "", None, 7, ["SendMessage"]]
    )
    def test_anything_else_is_not_a_method(self, name) -> None:
        """Including a name that is not a string: a list here must not crash a
        dict lookup on its way to a -32601."""
        assert w.resolve_method(name) is None

    def test_the_error_codes(self) -> None:
        assert w.ERROR_TASK_NOT_FOUND == -32001
        assert w.ERROR_METHOD_NOT_FOUND == -32601
        assert w.ERROR_INVALID_PARAMS == -32602


class TestSendMessageBody:
    """The 1.0 request a client sends first (design rule R4)."""

    def _body(self, **kw):
        base = dict(
            message="訂枱",
            message_id="msg-1",
            context_id="ctx-1",
            gjallar_meta={"locale": "zh-TW"},
        )
        return w.build_send_message_body(**{**base, **kw})

    def test_the_method_is_send_message(self) -> None:
        body = self._body()
        assert body["method"] == "SendMessage"
        assert body["jsonrpc"] == "2.0"
        assert body["id"] == 1

    def test_a_first_send_carries_no_task_id(self) -> None:
        """1.0 servers mint task ids; an unknown one is answered -32001."""
        assert "taskId" not in self._body()["params"]["message"]

    def test_a_continuation_carries_the_task_id_the_agent_issued(self) -> None:
        assert self._body(task_id="agent-task-9")["params"]["message"]["taskId"] == "agent-task-9"

    def test_the_message_object(self) -> None:
        assert self._body()["params"]["message"] == {
            "messageId": "msg-1",
            "role": "ROLE_USER",
            "parts": [{"text": "訂枱", "mediaType": "text/plain"}],
            "contextId": "ctx-1",
        }

    def test_blocking_is_gone(self) -> None:
        """``blocking`` is 0.3; 1.0 spells it ``returnImmediately`` and its
        default (false) is the blocking call we want."""
        assert self._body()["params"]["configuration"] == {
            "acceptedOutputModes": ["text/plain"],
            "historyLength": 0,
        }

    def test_context_id_is_omitted_rather_than_null(self) -> None:
        assert "contextId" not in self._body(context_id=None)["params"]["message"]

    def test_metadata_stays_vendor_namespaced_and_optional(self) -> None:
        assert self._body()["params"]["metadata"] == {"gjallar": {"locale": "zh-TW"}}
        assert "metadata" not in self._body(gjallar_meta=None)["params"]

    def test_the_rpc_id_and_output_modes_are_the_callers(self) -> None:
        body = self._body(rpc_id="probe", accepted_output_modes=("text/plain", "application/json"))
        assert body["id"] == "probe"
        assert body["params"]["configuration"]["acceptedOutputModes"] == [
            "text/plain",
            "application/json",
        ]


class TestOutboundEnvelope:
    """The LEGACY request (``message/send``), frozen: a client sends it only
    when an agent answered ``SendMessage`` with -32601, and it must be exactly
    what such an agent was answering before 1.0 names existed."""

    def _body(self, **kw):
        base = dict(
            message="訂枱",
            task_id="task-1",
            message_id="msg-1",
            context_id="ctx-1",
            gjallar_meta={"locale": "zh-TW"},
        )
        return w.build_legacy_message_send_body(**{**base, **kw})

    def test_the_legacy_body_keeps_the_0_3_method_name(self) -> None:
        """A2A 1.0 renamed this method to ``SendMessage``; the legacy dialect
        is the one place the old name is still sent, because a pre-1.0-name
        agent answers nothing else."""
        assert self._body()["method"] == "message/send"

    def test_the_legacy_body_is_frozen(self) -> None:
        assert self._body() == {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "message/send",
            "params": {
                "message": {
                    "messageId": "msg-1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "訂枱", "mediaType": "text/plain"}],
                    "taskId": "task-1",
                    "contextId": "ctx-1",
                },
                "configuration": {
                    "acceptedOutputModes": ["text/plain"],
                    "blocking": True,
                    "historyLength": 0,
                },
                "metadata": {"gjallar": {"locale": "zh-TW"}},
            },
        }

    def test_the_old_builder_name_is_gone(self) -> None:
        """Renamed rather than aliased: a caller that still reached for it
        would silently keep sending the legacy method first."""
        assert not hasattr(w, "build_message_send_body")

    def test_the_message_object_is_1_0_shaped(self) -> None:
        msg = self._body()["params"]["message"]
        assert msg["role"] == "ROLE_USER"
        assert msg["parts"] == [{"text": "訂枱", "mediaType": "text/plain"}]
        assert "kind" not in msg, "1.0 Message (4.1.4) has no kind member"

    def test_identity_lives_on_the_message_not_the_params_root(self) -> None:
        params = self._body()["params"]
        assert set(params) == {"message", "configuration", "metadata"}
        assert params["message"]["messageId"] == "msg-1"
        assert params["message"]["taskId"] == "task-1"
        assert params["message"]["contextId"] == "ctx-1"

    def test_context_id_is_omitted_rather_than_null(self) -> None:
        assert "contextId" not in self._body(context_id=None)["params"]["message"]

    def test_metadata_is_omitted_when_there_is_nothing_to_say(self) -> None:
        assert "metadata" not in self._body(gjallar_meta={})["params"]
        assert "metadata" not in self._body(gjallar_meta=None)["params"]

    def test_gjallar_extensions_stay_vendor_namespaced(self) -> None:
        """So a non-Gjallar A2A network ignores them instead of choking."""
        assert self._body()["params"]["metadata"] == {"gjallar": {"locale": "zh-TW"}}


_PROTO_TASK_MEMBERS = {"id", "contextId", "status", "artifacts", "history", "metadata"}


def _is_uuid(value: object) -> bool:
    import uuid

    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


class TestTaskResults:
    """What an agent ANSWERS — the half the network reads.

    The builders make the 1.0 Task; ``send_message_result`` renders it in the
    dialect the caller spoke (see TestResultDialects).
    """

    def test_a_completed_task(self) -> None:
        r = w.build_task_result(task_id="t-1", text="done")
        assert r["status"]["state"] == "TASK_STATE_COMPLETED"
        assert r["artifacts"][0]["parts"] == [{"text": "done", "mediaType": "text/plain"}]

    def test_a_task_carries_only_proto_members(self) -> None:
        """The official client parses strictly: one unknown member (the old
        ``taskId`` echo was one) is a ParseError and the whole reply is lost."""
        tasks = [
            w.build_task_result(task_id="t-1", text="done", context_id="c-1", metadata={"a": 1}),
            w.build_input_required_task(
                task_id="t-1", question="Which city?", needs=[], context_id="c-1"
            ),
            w.build_failed_task(task_id="t-1", message="handler raised", context_id="c-1"),
        ]
        for task in tasks:
            assert set(task) <= _PROTO_TASK_MEMBERS, set(task) - _PROTO_TASK_MEMBERS
            assert task["id"] == "t-1"
            assert task["contextId"] == "c-1"

    def test_every_artifact_carries_a_fresh_artifact_id(self) -> None:
        first = w.build_task_result(task_id="t-1", text="done")["artifacts"][0]["artifactId"]
        second = w.build_task_result(task_id="t-1", text="done")["artifacts"][0]["artifactId"]
        asked = w.build_input_required_task(task_id="t-1", question="?", needs=[])
        assert _is_uuid(first) and _is_uuid(second) and first != second
        assert _is_uuid(asked["artifacts"][0]["artifactId"])

    def test_every_status_message_carries_a_fresh_message_id(self) -> None:
        asked = w.build_input_required_task(task_id="t-1", question="?", needs=[])
        failed = w.build_failed_task(task_id="t-1", message="handler raised")
        assert _is_uuid(asked["status"]["message"]["messageId"])
        assert _is_uuid(failed["status"]["message"]["messageId"])
        assert asked["status"]["message"]["messageId"] != failed["status"]["message"]["messageId"]

    def test_no_0_3_discriminator_survives_anywhere_in_a_result(self) -> None:
        import json

        blob = json.dumps(w.build_task_result(task_id="t-1", text="done"))
        assert '"kind"' not in blob
        assert '"mimeType"' not in blob
        assert '"completed"' not in blob, "0.3 spelled the state lowercase"

    def test_a_failed_task_explains_itself_in_status_message(self) -> None:
        r = w.build_failed_task(task_id="t-1", message="handler raised")
        assert r["status"]["state"] == "TASK_STATE_FAILED"
        assert r["status"]["message"]["role"] == "ROLE_AGENT"
        assert w.first_text(r["status"]["message"]["parts"]) == "handler raised"
        assert "artifacts" not in r, "a failure produced no output to carry"

    def test_waiting_is_expressible(self) -> None:
        """The state a Message result cannot carry at all."""
        r = w.build_failed_task(
            task_id="t-1", message="Friday or Saturday?", state=w.TASK_STATE_INPUT_REQUIRED
        )
        assert r["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"


class TestResultDialects:
    """R3: the method name the caller used decides the shape of the answer."""

    def test_the_1_0_result_is_wrapped(self) -> None:
        """``SendMessage`` returns a SendMessageResponse: a oneof of ``task``
        and ``message``. A bare Task is a ParseError to the official client."""
        task = w.build_task_result(task_id="t-1", text="done", context_id="c-1")
        assert w.send_message_result(task, legacy=False) == {"task": task}
        assert w.wrap_send_result(task) == {"task": task}

    def test_the_legacy_result_is_todays_bare_task_with_the_task_id_echo(self) -> None:
        """``id`` is what 1.0 calls it; ``taskId`` is what deployed callers read.

        Dropping ``taskId`` from the legacy answer would strand every caller
        written against it, and that caller spoke the legacy name, so it gets
        exactly the reply it was written against.
        """
        task = w.build_task_result(task_id="t-1", text="done", context_id="c-1")
        r = w.send_message_result(task, legacy=True)
        assert r["id"] == "t-1"
        assert r["taskId"] == "t-1"
        assert list(r) == ["id", "taskId", "status", "artifacts"]

    def test_the_legacy_result_never_carried_a_context_id(self) -> None:
        """Frozen at what the SDK answered before 1.0 names existed."""
        task = w.build_task_result(task_id="t-1", text="done", context_id="c-1")
        assert "contextId" not in w.send_message_result(task, legacy=True)

    def test_the_legacy_input_required_task_keeps_its_shape(self) -> None:
        task = w.build_input_required_task(
            task_id="t-1", question="Which city?", needs=[{"field": "city"}], context_id="c-1"
        )
        r = w.send_message_result(task, legacy=True)
        assert list(r) == ["id", "taskId", "status", "artifacts", "metadata"]
        assert r["metadata"] == {"gjallar": {"needs": [{"field": "city"}]}}

    def test_rendering_does_not_change_the_task(self) -> None:
        task = w.build_task_result(task_id="t-1", text="done", context_id="c-1")
        before = dict(task)
        w.send_message_result(task, legacy=True)
        assert task == before


class TestUnwrappingResults:
    """R6: a reader unwraps first, then reads either dialect unchanged."""

    def test_a_wrapped_task_is_unwrapped(self) -> None:
        task = {"id": "t", "status": {"state": "TASK_STATE_COMPLETED"}}
        assert w.unwrap_send_result({"task": task}) is task

    def test_a_wrapped_message_is_unwrapped(self) -> None:
        message = {"messageId": "m", "role": "ROLE_AGENT", "parts": [{"text": "hi"}]}
        assert w.unwrap_send_result({"message": message}) is message

    @pytest.mark.parametrize(
        "result",
        [
            {"id": "t", "status": {}, "artifacts": []},
            {"parts": [{"text": "hi"}]},
            # A Task whose metadata happens to hold a ``task`` key is still a Task.
            {"id": "t", "task": {"id": "other"}},
            {"status": {}, "message": {"parts": []}},
            {"messageId": "m", "message": {"parts": []}},
            {"role": "ROLE_AGENT", "task": {}},
            {"artifacts": [], "task": {}},
        ],
    )
    def test_a_task_or_message_of_its_own_is_returned_unchanged(self, result) -> None:
        assert w.unwrap_send_result(result) is result

    @pytest.mark.parametrize(
        "result", [None, "text", 42, [], {}, {"task": "not a dict"}, {"message": "hello"}]
    )
    def test_anything_that_is_not_a_wrapper_is_returned_unchanged(self, result) -> None:
        assert w.unwrap_send_result(result) is result

    def test_the_existing_readers_work_on_both_dialects(self) -> None:
        task = w.build_task_result(task_id="t-1", text="done", context_id="c-1")
        for result in (
            w.send_message_result(task, legacy=False),
            w.send_message_result(task, legacy=True),
        ):
            unwrapped = w.unwrap_send_result(result)
            assert w.result_text(unwrapped) == "done"
            assert w.result_state(unwrapped) == "TASK_STATE_COMPLETED"


class TestMethodNotFound:
    @pytest.mark.parametrize(
        "response",
        [
            {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "nope"}},
            {"error": {"code": -32601}},
        ],
    )
    def test_minus_32601_is_method_not_found(self, response) -> None:
        assert w.is_method_not_found(response) is True

    @pytest.mark.parametrize(
        "response",
        [
            None,
            "error",
            [],
            {},
            {"result": {"task": {}}},
            {"error": {"code": -32600}},
            {"error": {"code": -32001}},
            {"error": {"code": "-32601"}},
            {"error": -32601},
            {"error": {"message": "Method not found"}},
        ],
    )
    def test_nothing_else_is(self, response) -> None:
        assert w.is_method_not_found(response) is False


class _Resp:
    def __init__(self, body=None, *, raises: bool = False):
        self._body = body
        self._raises = raises

    def json(self):
        if self._raises:
            raise ValueError("not JSON")
        return self._body


class TestLegacyFallback:
    """R2: the 1.0 name first; the legacy name once, only on -32601."""

    @staticmethod
    def _run(*answers):
        sent: list[tuple[str, dict, dict]] = []
        queue = list(answers)

        def post(url, *, json, **kwargs):
            sent.append((url, json, kwargs))
            return queue.pop(0)

        built: list[int] = []

        def legacy():
            built.append(1)
            return {"method": "message/send"}

        response = w.post_send_message(
            post,
            "https://a.example.com/a2a",
            body={"method": "SendMessage"},
            legacy_body=legacy,
            timeout=30,
            headers={"A2A-Version": "1.0"},
        )
        return response, sent, built

    def test_an_answered_send_message_is_not_retried(self) -> None:
        answer = _Resp({"result": {"task": {}}})
        response, sent, built = self._run(answer)
        assert response is answer
        assert [s[1]["method"] for s in sent] == ["SendMessage"]
        assert built == [], "the legacy body is built only when it is sent"

    def test_minus_32601_is_retried_once_with_the_legacy_body(self) -> None:
        legacy_answer = _Resp({"result": {"id": "t"}})
        response, sent, _ = self._run(_Resp({"error": {"code": -32601}}), legacy_answer)
        assert response is legacy_answer
        assert [s[1]["method"] for s in sent] == ["SendMessage", "message/send"]
        assert all(s[0] == "https://a.example.com/a2a" for s in sent)
        assert all(s[2] == {"timeout": 30, "headers": {"A2A-Version": "1.0"}} for s in sent)

    def test_the_retry_is_not_retried_again(self) -> None:
        second = _Resp({"error": {"code": -32601}})
        response, sent, _ = self._run(_Resp({"error": {"code": -32601}}), second)
        assert response is second
        assert len(sent) == 2

    @pytest.mark.parametrize(
        "answer",
        [
            _Resp({"error": {"code": -32600}}),
            _Resp({"error": {"code": -32001, "data": {"reason": "missing_proof"}}}),
            _Resp(raises=True),
            _Resp(None),
        ],
    )
    def test_no_other_answer_triggers_the_retry(self, answer) -> None:
        """A -32601 means the method was never dispatched, so resending cannot
        run the work twice. Nothing else carries that guarantee."""
        response, sent, built = self._run(answer)
        assert response is answer
        assert len(sent) == 1 and built == []

    def test_a_transport_error_is_not_retried(self) -> None:
        calls: list[str] = []

        def post(url, *, json, **kwargs):
            calls.append(json["method"])
            raise ConnectionError("refused")

        with pytest.raises(ConnectionError):
            w.post_send_message(
                post, "u", body={"method": "SendMessage"}, legacy_body=lambda: {"method": "x"}
            )
        assert calls == ["SendMessage"]


class TestInboundResultReading:
    """All three legal answer shapes, because refusing one breaks a
    spec-correct peer — a bug this project has already shipped once."""

    def test_artifacts(self) -> None:
        assert w.result_text({"artifacts": [{"parts": [{"text": "a"}]}]}) == "a"

    def test_bare_message_result(self) -> None:
        assert w.result_text({"parts": [{"text": "b"}]}) == "b"

    def test_task_status_message(self) -> None:
        assert w.result_text({"status": {"message": {"parts": [{"text": "c"}]}}}) == "c"

    def test_every_text_part_across_every_artifact_is_kept(self) -> None:
        """An agent may split one answer; returning only the first truncates it."""
        assert (
            w.result_text(
                {
                    "artifacts": [
                        {"parts": [{"text": "Line 1"}]},
                        {"parts": [{"text": "Line 2"}, {"text": "Line 3"}]},
                    ]
                }
            )
            == "Line 1\nLine 2\nLine 3"
        )

    def test_a_file_only_reply_has_no_text(self) -> None:
        assert w.result_text({"artifacts": [{"parts": [{"url": "s3://x"}]}]}) is None

    @pytest.mark.parametrize("result", [None, "str", 42, {}, {"artifacts": []}])
    def test_unreadable_results_return_none(self, result: object) -> None:
        assert w.result_text(result) is None

    def test_the_declared_state_is_readable(self) -> None:
        assert w.result_state({"status": {"state": "TASK_STATE_FAILED"}}) == ("TASK_STATE_FAILED")


class TestPartDescriptions:
    """The log line an operator sees when a call is rejected as textless.

    Under 1.0 there is no discriminator to print, so naming the MEMBER each
    part carried is the only way the message says anything useful about why
    the request was unreadable.
    """

    def test_members_are_named(self) -> None:
        assert w.describe_parts(
            [
                {"url": "s3://x"},
                {"data": {}},
                {"text": "hi"},
            ]
        ) == ["url", "data", "text"]

    def test_a_contradicting_legacy_discriminator_is_shown(self) -> None:
        assert w.describe_parts([{"kind": "file", "text": "receipt.pdf"}]) == ["text+kind='file'"]

    def test_a_part_with_no_content_member_says_so(self) -> None:
        assert w.describe_parts([{"mediaType": "text/plain"}]) == ["no-content-member"]

    def test_a_bare_string_is_named_as_such(self) -> None:
        """This SDK accepts one; the network's own /a2a does not.

        A caller who works against an SDK agent and then posts the same
        ``parts: ["hello"]`` to Gjallar's endpoint gets an empty-message error,
        so the diagnostic has to name the shape rather than print ``str``.
        """
        assert w.describe_parts(["hello"]) == ["bare-string (not a Part)"]

    def test_other_non_parts_are_named_too(self) -> None:
        assert w.describe_parts([42, None]) == [
            "int (not a Part)",
            "NoneType (not a Part)",
        ]
