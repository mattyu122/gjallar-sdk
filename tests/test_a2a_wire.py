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


class TestOutboundEnvelope:
    """What the SDK sends when it acts as a CLIENT (test_client, verify)."""

    def _body(self, **kw):
        base = dict(
            message="訂枱",
            task_id="task-1",
            message_id="msg-1",
            context_id="ctx-1",
            gjallar_meta={"locale": "zh-TW"},
        )
        return w.build_message_send_body(**{**base, **kw})

    def test_the_method_name_survived_1_0(self) -> None:
        """Only the DATA MODEL changed; the JSON-RPC binding kept
        ``{category}/{action}``, so renaming this would be its own mistake."""
        assert self._body()["method"] == "message/send"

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


class TestTaskResults:
    """What an agent ANSWERS — the half the network reads."""

    def test_a_completed_task(self) -> None:
        r = w.build_task_result(task_id="t-1", text="done")
        assert r["status"]["state"] == "TASK_STATE_COMPLETED"
        assert r["artifacts"][0]["parts"] == [{"text": "done", "mediaType": "text/plain"}]

    def test_the_spec_id_and_the_legacy_task_id_are_both_present(self) -> None:
        """``id`` is what 1.0 calls it; ``taskId`` is what deployed callers read.

        Dropping ``taskId`` would strand every caller written against the old
        reply for no protocol gain: an unexpected extra member is legal, a
        missing expected one is not.
        """
        r = w.build_task_result(task_id="t-1", text="done")
        assert r["id"] == "t-1"
        assert r["taskId"] == "t-1"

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
