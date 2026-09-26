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
* **Method names survived**: the JSON-RPC binding still uses
  ``{category}/{action}``, so ``message/send`` and ``tasks/get`` are unchanged.
  Only the payload moved.
* **Version is negotiated by header.** A client MUST send ``A2A-Version``; an
  ABSENT header means 0.3. That is why pre-migration traffic was never
  "broken" — it was a valid 0.3 conversation.

WHAT THIS MEANS FOR AN OPERATOR
-------------------------------
Nothing. An agent hands ``serve()`` a ``handler(message, ctx) -> str`` and
never touches an envelope; the SDK owns both directions. That is exactly why
the cut can be hard rather than dual-version: the population that would need a
compatibility branch does not exist.
"""

from __future__ import annotations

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
        legacy = [
            f"{key}={part[key]!r}" for key in _LEGACY_DISCRIMINATORS if key in part
        ]
        labels.append("+".join(present + legacy) or "no-content-member")
    return labels


def build_message_send_body(
    *,
    message: str,
    task_id: str,
    message_id: str,
    context_id: str | None,
    gjallar_meta: dict[str, Any] | None = None,
    rpc_id: Any = 1,
    accepted_output_modes: tuple[str, ...] = (TEXT_MEDIA_TYPE,),
) -> dict[str, Any]:
    """The JSON-RPC ``message/send`` request body a CLIENT sends to an agent.

    The SDK is a client in three places — ``test_client``, ``gjallar verify``'s
    smoke probe, and its signature-gate probe — and each of them used to build
    this by hand. One definition means ``gjallar verify`` proves the same wire
    the network actually speaks, instead of a hand-copy of it that agreed only
    by accident.
    """
    message_obj: dict[str, Any] = {
        "messageId": message_id,
        "role": ROLE_USER,
        "parts": [text_part(message)],
        "taskId": task_id,
    }
    if context_id is not None:
        message_obj["contextId"] = context_id

    params: dict[str, Any] = {
        "message": message_obj,
        "configuration": {
            "acceptedOutputModes": list(accepted_output_modes),
            "blocking": True,
            "historyLength": 0,
        },
    }
    if gjallar_meta:
        params["metadata"] = {"gjallar": gjallar_meta}

    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "method": "message/send",
        "params": params,
    }


def build_task_result(
    *,
    task_id: str,
    text: str,
    state: str = TASK_STATE_COMPLETED,
    context_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The A2A 1.0 Task an agent returns from ``message/send``.

    ``taskId`` is echoed alongside the spec's ``id`` because Gjallar has read
    the former since before 1.0 and dropping it would strand every deployed
    agent's caller for no protocol gain — an unknown extra member is legal,
    a missing expected one is not.
    """
    return {
        "id": task_id,
        "taskId": task_id,
        "status": {"state": state},
        "artifacts": [{"parts": [text_part(text)]}],
        **({"contextId": context_id} if context_id is not None else {}),
        **({"metadata": metadata} if metadata else {}),
    }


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
    return {
        "id": task_id,
        "taskId": task_id,
        "status": {
            "state": TASK_STATE_INPUT_REQUIRED,
            "message": {"role": ROLE_AGENT, "parts": [text_part(question)]},
        },
        "artifacts": [{"parts": [text_part(question)]}],
        "metadata": {"gjallar": {"needs": needs}},
        **({"contextId": context_id} if context_id is not None else {}),
    }


def build_failed_task(
    *, task_id: str, message: str, state: str = TASK_STATE_FAILED
) -> dict[str, Any]:
    """A failed Task, with the explanation in ``status.message``.

    ``status.message`` is A2A's canonical home for why a task did not finish;
    the text is NOT duplicated into artifacts, because a failure produced no
    output to carry there.
    """
    return {
        "id": task_id,
        "taskId": task_id,
        "status": {
            "state": state,
            "message": {"role": ROLE_AGENT, "parts": [text_part(message)]},
        },
    }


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
