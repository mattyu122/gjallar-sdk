"""The A2A 1.0 wire format, in one place.

This module is the SDK half of a deliberate mirror. Gjallar's server keeps the
same file at ``app/services/agents/a2a_wire.py``, with the same constants and
the same reader semantics, because a protocol whose two ends each keep their
own copy of "what a Part looks like" is a protocol that drifts. If you change
a rule here, change it there, and update the contract check that drives one
against the other (``scripts/check_sdk_schema.py`` in gjallar-api).

WHAT CHANGED FROM 0.3
---------------------
A2A 1.0 (released 2026-04, Linux Foundation) is a different data model, not a
rename:

* **Part** (spec 4.1.6) MUST carry exactly ONE of ``text`` / ``raw`` / ``url``
  / ``data``. The ``kind`` discriminator 0.3 used is GONE — the member that is
  present IS the type, protobuf-``oneof`` style. ``mimeType`` became
  ``mediaType``.
* **Message** (4.1.4) has no ``kind`` member either.
* **Enums serialise as ProtoJSON names, in JSON too** (ADR-001): ``ROLE_USER``
  not ``"user"``, ``TASK_STATE_COMPLETED`` not ``"completed"``.
* **The JSON-RPC methods were renamed** (spec 5.3, 9.1): ``SendMessage``,
  ``GetTask``, ``CancelTask``. This module used to say the names "survived"
  1.0. They did not; that reading came from a stale 0.3 example left in spec
  9.3 (``"method": "category/action"``), while the 5.3 table and the proto
  are normative. A default official server answers ``message/send`` with
  -32601.
* **``SendMessage`` returns a oneof**: ``{"task": Task}`` or
  ``{"message": Message}``, never a bare Task. The official client parses it
  strictly, so one member outside the proto (the ``taskId`` echo this SDK
  used to add) loses the whole reply.
* **Servers mint task ids.** A first send carries no ``taskId``; a known one
  continues that task, an unknown one is answered -32001.
* **Version is negotiated by header.** A client MUST send ``A2A-Version``; an
  ABSENT header means 0.3. That is why pre-migration traffic was never
  "broken" — it was a valid 0.3 conversation.

TWO DIALECTS, CHOSEN BY THE METHOD NAME
---------------------------------------
Every build of Gjallar and of this SDK since the 1.0 migration sends
``A2A-Version: 1.0`` together with the legacy name ``message/send``, so the
header cannot tell a caller written before this change from one written after
it. The method name can. A server answers a 1.0 name in the 1.0 dialect, and
a legacy name in the legacy dialect, frozen at what it answered before
(plus ``artifactId`` / ``messageId``, which every legacy reader ignores). A
client sends the 1.0 name first and resends the legacy body once, only when
the agent answered -32601 — a method that was never dispatched cannot have
run the work, so the retry cannot run it twice. That is what lets agents,
Gjallar and this SDK upgrade in any order.

WHAT THIS MEANS FOR AN OPERATOR
-------------------------------
Nothing. An agent hands ``serve()`` a ``handler(message, ctx) -> str`` and
never touches an envelope; the SDK owns both directions.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any, Final

# The version this build speaks, sent on every outbound request and echoed on
# every answer so a caller can see which model it is talking to.
A2A_VERSION: Final[str] = "1.0"
A2A_VERSION_HEADER: Final[str] = "A2A-Version"

# ProtoJSON enum names. 0.3's lowercase strings are not accepted by a 1.0
# parser and vice versa — this is the field that makes the cut a cut.
ROLE_USER: Final[str] = "ROLE_USER"
ROLE_AGENT: Final[str] = "ROLE_AGENT"

TASK_STATE_SUBMITTED: Final[str] = "TASK_STATE_SUBMITTED"
TASK_STATE_WORKING: Final[str] = "TASK_STATE_WORKING"
TASK_STATE_COMPLETED: Final[str] = "TASK_STATE_COMPLETED"
TASK_STATE_FAILED: Final[str] = "TASK_STATE_FAILED"
TASK_STATE_CANCELED: Final[str] = "TASK_STATE_CANCELED"
TASK_STATE_INPUT_REQUIRED: Final[str] = "TASK_STATE_INPUT_REQUIRED"
TASK_STATE_REJECTED: Final[str] = "TASK_STATE_REJECTED"

TEXT_MEDIA_TYPE: Final[str] = "text/plain"

# JSON-RPC method names, 1.0 (spec 5.3) and legacy (0.3). The legacy names are
# answered in the legacy dialect and sent only as the -32601 retry.
METHOD_SEND_MESSAGE: Final[str] = "SendMessage"
METHOD_GET_TASK: Final[str] = "GetTask"
METHOD_CANCEL_TASK: Final[str] = "CancelTask"

LEGACY_METHOD_SEND_MESSAGE: Final[str] = "message/send"
LEGACY_METHOD_GET_TASK: Final[str] = "tasks/get"
LEGACY_METHOD_CANCEL_TASK: Final[str] = "tasks/cancel"

# The one place a legacy name is mapped. Read-only, so no caller can teach a
# server a new method by mutating it.
LEGACY_METHOD_NAMES: Final[Mapping[str, str]] = MappingProxyType(
    {
        LEGACY_METHOD_SEND_MESSAGE: METHOD_SEND_MESSAGE,
        LEGACY_METHOD_GET_TASK: METHOD_GET_TASK,
        LEGACY_METHOD_CANCEL_TASK: METHOD_CANCEL_TASK,
    }
)
_METHODS: Final[frozenset[str]] = frozenset(LEGACY_METHOD_NAMES.values())

# JSON-RPC error codes. -32001 is A2A's TaskNotFoundError (spec 5.4).
ERROR_TASK_NOT_FOUND: Final[int] = -32001
ERROR_METHOD_NOT_FOUND: Final[int] = -32601
ERROR_INVALID_PARAMS: Final[int] = -32602

# The members a Task or a Message carries at its own root. A result holding
# any of them is a Task or Message itself, never a SendMessageResponse wrapper.
_TASK_OR_MESSAGE_MEMBERS: Final[frozenset[str]] = frozenset(
    {"id", "status", "artifacts", "parts", "messageId", "role"}
)

# Every part member 1.0 defines. A dict carrying more than one of these is not
# a valid Part; a dict carrying none of them is not a Part at all.
_PART_CONTENT_MEMBERS: Final[frozenset[str]] = frozenset({"text", "raw", "url", "data"})

# Discriminator keys from the two pre-1.0 spellings. We never EMIT these. We
# read them only to refuse a part whose discriminator contradicts its member:
# ``{"kind": "file", "text": "receipt.pdf"}`` is a 0.3 file part, and reading
# it as text is how an attachment's filename becomes the customer's request.
# 1.0 alone would not catch that — the part has a ``text`` member — so the
# check survives the version cut as a malformedness test, not a version branch.
_LEGACY_DISCRIMINATORS: Final[tuple[str, ...]] = ("kind", "type")


def version_headers() -> dict[str, str]:
    """Headers every A2A request and response carries."""
    return {A2A_VERSION_HEADER: A2A_VERSION}


def resolve_method(name: Any) -> tuple[str, bool] | None:
    """``(1.0 name, legacy)`` for a method this protocol defines, else None.

    ``legacy`` is True when the caller used the 0.3 name, and it decides the
    dialect of the answer. Anything that is not a string is no method at all,
    rather than a crash on the way to -32601.
    """
    if not isinstance(name, str):
        return None
    if name in _METHODS:
        return name, False
    canonical = LEGACY_METHOD_NAMES.get(name)
    return (canonical, True) if canonical is not None else None


def text_part(text: str) -> dict[str, Any]:
    """One A2A 1.0 text Part.

    No ``kind``: the presence of ``text`` is what makes it a text part.
    """
    return {"text": text, "mediaType": TEXT_MEDIA_TYPE}


def part_text(part: Any) -> str | None:
    """The text of ``part``, or None when it is not a text part.

    A Part carries exactly one content member. Anything carrying ``raw``,
    ``url`` or ``data`` is a file or structured part and is NOT text, even if
    some other member happens to hold a string — a filename is not a message.

    A leftover pre-1.0 discriminator that DISAGREES with the member present is
    treated as malformed rather than resolved in either direction. Guessing
    would mean deciding whether ``{"kind": "file", "text": "receipt.pdf"}`` is
    a caption or a request, and the safe answer is neither.

    Returns None rather than "" so the caller can tell "no text part" from a
    part that legitimately carries the empty string.
    """
    if not isinstance(part, dict):
        return None
    present = _PART_CONTENT_MEMBERS.intersection(part)
    if present != {"text"}:
        return None
    for key in _LEGACY_DISCRIMINATORS:
        marker = part.get(key)
        if marker is not None and marker != "text":
            return None
    value = part.get("text")
    return value if isinstance(value, str) else None


def parts_text(parts: Any) -> list[str]:
    """Every text part's text, in order. Non-text parts are skipped."""
    if not isinstance(parts, list):
        return []
    found = [part_text(part) for part in parts]
    return [text for text in found if text is not None]


def first_text(parts: Any) -> str | None:
    """The first text part's text, or None when there is none."""
    texts = parts_text(parts)
    return texts[0] if texts else None


def describe_parts(parts: Any) -> list[str]:
    """One short label per part, for the log line when none of them is text.

    Under 1.0 a part has no discriminator to print, so the useful thing to
    show an operator debugging a rejected call is which MEMBER each part
    carried — that is what decides how it was read.
    """
    labels: list[str] = []
    for part in parts or []:
        if isinstance(part, str):
            # No A2A version permits a bare string here. The SDKs accept one
            # anyway because curl-driven callers send it constantly; this
            # endpoint does not, so say which it is rather than printing "str".
            labels.append("bare-string (not a Part)")
            continue
        if not isinstance(part, dict):
            labels.append(f"{type(part).__name__} (not a Part)")
            continue
        present = sorted(_PART_CONTENT_MEMBERS.intersection(part))
        legacy = [f"{key}={part[key]!r}" for key in _LEGACY_DISCRIMINATORS if key in part]
        labels.append("+".join(present + legacy) or "no-content-member")
    return labels


def _message_object(
    *, message: str, message_id: str, context_id: str | None, task_id: str | None
) -> dict[str, Any]:
    """A user Message: identity on the message itself, never on the params."""
    message_obj: dict[str, Any] = {
        "messageId": message_id,
        "role": ROLE_USER,
        "parts": [text_part(message)],
    }
    if context_id is not None:
        message_obj["contextId"] = context_id
    if task_id is not None:
        message_obj["taskId"] = task_id
    return message_obj


def _request(
    *,
    method: str,
    message_obj: dict[str, Any],
    configuration: dict[str, Any],
    gjallar_meta: dict[str, Any] | None,
    rpc_id: Any,
) -> dict[str, Any]:
    params: dict[str, Any] = {"message": message_obj, "configuration": configuration}
    if gjallar_meta:
        params["metadata"] = {"gjallar": gjallar_meta}
    return {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params}


def build_send_message_body(
    *,
    message: str,
    message_id: str,
    context_id: str | None,
    task_id: str | None = None,
    gjallar_meta: dict[str, Any] | None = None,
    rpc_id: Any = 1,
    accepted_output_modes: tuple[str, ...] = (TEXT_MEDIA_TYPE,),
) -> dict[str, Any]:
    """The 1.0 ``SendMessage`` request body a CLIENT sends to an agent first.

    No ``taskId`` on a first send: a 1.0 server mints task ids and answers an
    unknown one -32001. Pass ``task_id`` only to continue a task the AGENT
    issued (an answer to its ``input-required``). No ``blocking`` either: that
    is 0.3; 1.0 spells it ``returnImmediately`` and its default (false) is the
    blocking call every caller here wants.

    The SDK is a client in three places — ``test_client``, ``gjallar verify``'s
    smoke probe, and its signature-gate probe — and each of them used to build
    its body by hand. One definition means ``gjallar verify`` proves the same
    wire the network actually speaks.
    """
    return _request(
        method=METHOD_SEND_MESSAGE,
        message_obj=_message_object(
            message=message, message_id=message_id, context_id=context_id, task_id=task_id
        ),
        configuration={"acceptedOutputModes": list(accepted_output_modes), "historyLength": 0},
        gjallar_meta=gjallar_meta,
        rpc_id=rpc_id,
    )


def build_legacy_message_send_body(
    *,
    message: str,
    task_id: str,
    message_id: str,
    context_id: str | None,
    gjallar_meta: dict[str, Any] | None = None,
    rpc_id: Any = 1,
    accepted_output_modes: tuple[str, ...] = (TEXT_MEDIA_TYPE,),
) -> dict[str, Any]:
    """The legacy ``message/send`` body, frozen at what it was before 1.0 names.

    Sent only as the retry after an agent answered ``SendMessage`` with
    -32601 (see :func:`post_send_message`): such an agent predates the 1.0
    names and reads exactly this, client-chosen ``taskId`` and ``blocking``
    included.
    """
    # contextId is added after taskId, the order this body always had.
    message_obj = _message_object(
        message=message, message_id=message_id, context_id=None, task_id=task_id
    )
    if context_id is not None:
        message_obj["contextId"] = context_id
    return _request(
        method=LEGACY_METHOD_SEND_MESSAGE,
        message_obj=message_obj,
        configuration={
            "acceptedOutputModes": list(accepted_output_modes),
            "blocking": True,
            "historyLength": 0,
        },
        gjallar_meta=gjallar_meta,
        rpc_id=rpc_id,
    )


def _agent_message(text: str) -> dict[str, Any]:
    """An agent Message for ``status.message``, with the ``messageId`` 1.0
    requires of every Message. Fresh per reply; legacy readers ignore it."""
    return {"messageId": str(uuid.uuid4()), "role": ROLE_AGENT, "parts": [text_part(text)]}


def _text_artifact(text: str) -> dict[str, Any]:
    """One text Artifact, with the ``artifactId`` 1.0 requires of every
    Artifact. Fresh per reply; legacy readers ignore it."""
    return {"artifactId": str(uuid.uuid4()), "parts": [text_part(text)]}


def _task(
    *,
    task_id: str,
    context_id: str | None,
    status: dict[str, Any],
    artifacts: list[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A Task holding only proto members, in proto order.

    The official client rejects any member outside the proto, so nothing that
    is not ``id`` / ``contextId`` / ``status`` / ``artifacts`` / ``metadata``
    goes in here. What a legacy caller also reads is added by
    :func:`legacy_task_result`, never by a builder.
    """
    task: dict[str, Any] = {"id": task_id}
    if context_id is not None:
        task["contextId"] = context_id
    task["status"] = status
    if artifacts is not None:
        task["artifacts"] = artifacts
    if metadata:
        task["metadata"] = metadata
    return task


def build_task_result(
    *,
    task_id: str,
    text: str,
    state: str = TASK_STATE_COMPLETED,
    context_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The A2A 1.0 Task an agent returns from a send.

    Render it for the caller with :func:`send_message_result`. A 1.0 server
    that minted the ``contextId`` MUST return it, so the server passes one.
    """
    return _task(
        task_id=task_id,
        context_id=context_id,
        status={"state": state},
        artifacts=[_text_artifact(text)],
        metadata=metadata,
    )


def build_input_required_task(
    *,
    task_id: str,
    question: str,
    needs: list[dict[str, Any]],
    context_id: str | None = None,
) -> dict[str, Any]:
    """The Task an agent returns when it cannot proceed without a detail.

    ``status.message`` is A2A's home for why a task did not complete; the
    same question is repeated in ``artifacts`` because ``gjallar verify``
    and older clients read only ``artifacts[0]`` and would grade the reply
    "empty" otherwise. What the agent needs, structured, travels under
    ``metadata.gjallar.needs`` — Gjallar reads it, any other A2A client
    ignores it.
    """
    return _task(
        task_id=task_id,
        context_id=context_id,
        status={"state": TASK_STATE_INPUT_REQUIRED, "message": _agent_message(question)},
        artifacts=[_text_artifact(question)],
        metadata={"gjallar": {"needs": needs}},
    )


def build_failed_task(
    *,
    task_id: str,
    message: str,
    state: str = TASK_STATE_FAILED,
    context_id: str | None = None,
) -> dict[str, Any]:
    """A failed Task, with the explanation in ``status.message``.

    ``status.message`` is A2A's canonical home for why a task did not finish;
    the text is NOT duplicated into artifacts, because a failure produced no
    output to carry there.
    """
    return _task(
        task_id=task_id,
        context_id=context_id,
        status={"state": state, "message": _agent_message(message)},
    )


def wrap_send_result(task: dict[str, Any]) -> dict[str, Any]:
    """A 1.0 ``SendMessage`` result: the oneof ``{"task": Task}``."""
    return {"task": task}


def legacy_task_result(task: dict[str, Any]) -> dict[str, Any]:
    """``task`` as the legacy dialect answers it: a bare Task.

    Frozen at what this SDK answered ``message/send`` before 1.0 names
    existed: ``taskId`` echoed right after ``id`` (deployed callers read it),
    and no ``contextId``, which that answer never carried. Returns a new dict.
    """
    rest = {key: value for key, value in task.items() if key not in ("id", "contextId")}
    return {"id": task["id"], "taskId": task["id"], **rest}


def send_message_result(task: dict[str, Any], *, legacy: bool) -> dict[str, Any]:
    """The result for the dialect the caller spoke (the method name it used)."""
    return legacy_task_result(task) if legacy else wrap_send_result(task)


def unwrap_send_result(result: Any) -> Any:
    """The Task or Message inside a 1.0 ``SendMessage`` result.

    A dict is a wrapper only when it holds a ``task`` (or ``message``) dict
    and none of a Task's or Message's own members at its root; anything else,
    a legacy bare Task included, is returned unchanged. Readers call this
    first, then read either dialect the same way.
    """
    if not isinstance(result, dict) or _TASK_OR_MESSAGE_MEMBERS.intersection(result):
        return result
    for key in ("task", "message"):
        inner = result.get(key)
        if isinstance(inner, dict):
            return inner
    return result


def is_method_not_found(response: Any) -> bool:
    """Whether a JSON-RPC response dict is the error -32601."""
    if not isinstance(response, dict):
        return False
    error = response.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    return isinstance(code, int) and not isinstance(code, bool) and code == ERROR_METHOD_NOT_FOUND


def _json_or_none(response: Any) -> Any:
    try:
        return response.json()
    except Exception:  # noqa: BLE001 — a body that is not JSON is no -32601
        return None


def post_send_message(
    post: Callable[..., Any],
    url: str,
    *,
    body: dict[str, Any],
    legacy_body: Callable[[], dict[str, Any]],
    **request_kwargs: Any,
) -> Any:
    """POST the 1.0 ``body``; resend ``legacy_body()`` once, only on -32601.

    -32601 means the agent never dispatched the method, so the retry cannot
    run the work twice. No other error, status or transport failure is
    retried. ``legacy_body`` is called only when it is sent, so any ids it
    mints are fresh. ``post`` is ``httpx.post``-shaped
    (``post(url, json=..., **request_kwargs)``) and its response needs only a
    ``.json()``; the response returned is whichever attempt was last.
    """
    response = post(url, json=body, **request_kwargs)
    if not is_method_not_found(_json_or_none(response)):
        return response
    return post(url, json=legacy_body(), **request_kwargs)


def result_text(result: Any) -> str | None:
    """Pull the reply text out of an A2A result, wherever the agent put it.

    1.0 lets a conformant agent answer in three places and all three are legal:
    artifacts, a bare Message result (``parts`` at the root), or a Task whose
    final agent turn sits in ``status.message.parts``. Every text part across
    all artifacts is kept and newline-joined — an agent may legitimately split
    one answer, and returning only the first silently truncates it.
    """
    if not isinstance(result, dict):
        return None

    collected: list[str] = []
    for artifact in result.get("artifacts") or []:
        if isinstance(artifact, dict):
            collected.extend(parts_text(artifact.get("parts")))
    if collected:
        return "\n".join(collected)

    collected = parts_text(result.get("parts"))
    if collected:
        return "\n".join(collected)

    status_message = (result.get("status") or {}).get("message")
    if isinstance(status_message, dict):
        collected = parts_text(status_message.get("parts"))
        if collected:
            return "\n".join(collected)
    return None


def result_state(result: Any) -> str | None:
    """The Task state an agent declared, or None for a Message result."""
    if not isinstance(result, dict):
        return None
    state = (result.get("status") or {}).get("state")
    return state if isinstance(state, str) else None
