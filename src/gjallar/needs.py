"""What an agent needs before it can go on, said to Gjallar.

A handler that cannot proceed without a detail — a city, a date, a yes or no
before it books — returns :func:`need_input` instead of a sentence. The SDK
ends the invocation as an A2A task in ``input-required`` carrying the need,
structured, under ``metadata.gjallar.needs``. Gjallar then decides who
answers: it fills the need from a fact it holds for certain (the user's time
zone, an answer they gave to the same field earlier) and asks the agent
again on the same task, or it asks the user on the agent's behalf and
routes the answer back. The handler reads what came back from
``ctx.answers``.

The need is addressed to the caller, never to the user: whether Gjallar
gets the answer from a person or from what it already knows is Gjallar's
business. So there is one primitive, and no way to talk to the user
directly.

For a handler driven by a model with tools, :func:`need_input_tool` is the
same primitive as a plain function the model can call; the SDK acts on it
after the handler returns, whatever the model wrote.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from gjallar.models import Answer

MAX_NEEDS = 5
MAX_QUESTION_CHARS = 200
MAX_OPTIONS = 6
MAX_OPTION_CHARS = 60
KINDS = ("value", "choice", "confirm")
SOURCES = ("user_confirmed", "request", "prior_answer")

_FIELD_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‏‪-‮⁠-⁤⁦-⁩﻿]")


@dataclass(frozen=True)
class Need:
    """One detail the agent cannot go on without.

    ``field`` is the agent's own name for it and the key the answer comes
    back under. ``kind`` is ``value`` (any short text), ``choice`` (one of
    ``options``; free text still allowed unless ``allow_free_text`` is False)
    or ``confirm`` (a yes or no, with exactly two ``options`` in the order
    ``[affirmative, negative]``; the user's "yes" maps to the first and "no"
    to the second, and Gjallar never answers a confirm on the user's behalf).
    """

    field: str
    question: str
    kind: str = "value"
    options: tuple[str, ...] = ()
    required: bool = True
    allow_free_text: bool = True

    def __post_init__(self) -> None:
        if not _FIELD_RE.match(self.field):
            raise ValueError(
                f"need_input: field {self.field!r} must match ^[a-z][a-z0-9_]{{0,31}}$"
            )
        question = _clean(self.question, MAX_QUESTION_CHARS)
        if not question:
            raise ValueError(f"need_input: {self.field!r} needs a question")
        if self.kind not in KINDS:
            raise ValueError(f"need_input: kind {self.kind!r} is not one of {KINDS}")
        # Counted as given: an oversized list is refused before any of it is cleaned.
        if len(self.options) > MAX_OPTIONS:
            raise ValueError(f"need_input: at most {MAX_OPTIONS} options")
        cleaned = (_clean(x, MAX_OPTION_CHARS) for x in self.options)
        options = tuple(o for o in cleaned if o)
        if self.kind == "confirm" and len(options) != 2:
            raise ValueError(
                "need_input: a confirm needs exactly two options, [affirmative, negative]"
            )
        object.__setattr__(self, "question", question)
        object.__setattr__(self, "options", options)

    def as_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "question": self.question,
            "kind": self.kind,
            "options": list(self.options),
            "required": self.required,
            "allow_free_text": self.allow_free_text,
        }


@dataclass(frozen=True)
class NeedInput:
    """What a handler returns to end its invocation asking for input.

    Immutable: ``also(...)`` returns a new one with a further need, so a
    handler that is missing two details says so once::

        return need_input("city", "Which city?").also("check_in", "Check-in date?")
    """

    needs: tuple[Need, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.needs:
            raise ValueError("need_input: at least one need")
        if len(self.needs) > MAX_NEEDS:
            raise ValueError(f"need_input: at most {MAX_NEEDS} needs")
        fields = [n.field for n in self.needs]
        if len(set(fields)) != len(fields):
            raise ValueError("need_input: each field once")

    def also(
        self,
        field_name: str,
        question: str,
        *,
        kind: str = "value",
        options: tuple[str, ...] | list[str] = (),
        required: bool = True,
        allow_free_text: bool = True,
    ) -> NeedInput:
        more = Need(field_name, question, kind, tuple(options), required, allow_free_text)
        return NeedInput(needs=(*self.needs, more))

    @property
    def question(self) -> str:
        """The first required need's question — what a plain client shows."""
        required = [n for n in self.needs if n.required]
        return (required[0] if required else self.needs[0]).question

    def as_wire(self) -> list[dict[str, Any]]:
        return [n.as_dict() for n in self.needs]

    def __str__(self) -> str:  # a str() of it is still its question
        return self.question


def need_input(
    field_name: str,
    question: str,
    *,
    kind: str = "value",
    options: tuple[str, ...] | list[str] = (),
    required: bool = True,
    allow_free_text: bool = True,
) -> NeedInput:
    """Return this from a handler to say what you need before you can go on.

    Validated here, so a malformed need fails in your tests rather than on
    the wire: ``field`` is a slug, ``question`` one line of at most 200
    characters, at most 6 options of 60, a ``confirm`` exactly two.
    """
    return NeedInput(
        needs=(Need(field_name, question, kind, tuple(options), required, allow_free_text),)
    )


# -- what Gjallar sends back ------------------------------------------------


def parse_answers(gjallar_meta: Any) -> dict[str, Answer]:
    """``metadata.gjallar.answers`` as ``field -> Answer``, bounded; unknown or
    malformed entries are dropped. Unsigned on the wire: the same answers are
    rendered into the message text, which the invocation proof covers."""
    raw = gjallar_meta.get("answers") if isinstance(gjallar_meta, dict) else None
    if not isinstance(raw, dict):
        return {}
    answers: dict[str, Answer] = {}
    for key, entry in list(raw.items())[:MAX_NEEDS]:
        if not isinstance(key, str) or not _FIELD_RE.match(key) or not isinstance(entry, dict):
            continue
        value = _clean(entry.get("value"), MAX_QUESTION_CHARS)
        source = entry.get("source")
        if value and source in SOURCES:
            answers[key] = Answer(value=value, source=source)
    return answers


# -- the tool form ------------------------------------------------------------
# A model with tools calls a function; the handler's own return value is
# whatever the model then wrote. So the need is RECORDED when the tool is
# called and ACTED ON by the SDK after the handler returns — the same
# record-then-act pattern as the SDK's recall tool. The record is an object
# the server places in a ContextVar BEFORE dispatch and the tool mutates in
# place: a value set inside the handler is invisible afterwards, because the
# handler runs in a copied context.


@dataclass
class _Recorded:
    needs: list[Need] = field(default_factory=list)


_recorded: ContextVar[_Recorded | None] = ContextVar("gjallar_needs", default=None)


def _open_recording():
    """Internal: the server opens a recording around a handler call."""
    return _recorded.set(_Recorded())


def _close_recording(token) -> None:
    _recorded.reset(token)


def take_recorded() -> NeedInput | None:
    """Internal: what the tool form recorded during this invocation, if anything."""
    current = _recorded.get()
    if current is None or not current.needs:
        return None
    return NeedInput(needs=tuple(current.needs))


def need_input_tool():
    """The need as a plain function a model can call — schema from its
    signature and docstring, as LangChain (``StructuredTool.from_function``),
    CrewAI, Google ADK (``FunctionTool``) and Anthropic's tool runner take it.

    Calling it records the need; the SDK ends the invocation asking for it
    once the handler returns, whatever the model wrote after. Never raises
    inside a handler: a malformed call returns the reason as text the model
    can act on."""

    def ask_for_detail(field: str, question: str, options: list[str] | None = None) -> str:
        current = _recorded.get()
        if current is None:
            return "Not inside an invocation; ask in your reply instead."
        try:
            need = need_input_from_tool_call(
                {"field": field, "question": question, "options": options or []}
            ).needs[0]
        except ValueError as exc:
            return str(exc)
        # The first question for a field stands: a second call for the same
        # field would fail the "each field once" check when the needs are
        # assembled, after the model has already ended its turn.
        if any(n.field == need.field for n in current.needs):
            return "Recorded already; the first question for that detail stands."
        if len(current.needs) >= MAX_NEEDS:
            return f"Recorded already; at most {MAX_NEEDS} details per turn."
        current.needs = [*current.needs, need]
        return "Recorded. End your turn now; Gjallar will get the answer."

    ask_for_detail.__doc__ = NEED_INPUT_TOOL_DESCRIPTION
    return ask_for_detail


def _clean(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(_CONTROL_RE.sub("", value).split())[:limit]


# -- the tool, defined once ---------------------------------------------------
# Name, description and schema are pinned byte-for-byte against the
# TypeScript twin (typescript/src/needs.ts) by tests/test_tool_formats.py.

NEED_INPUT_TOOL_NAME = "ask_for_detail"
NEED_INPUT_TOOL_DESCRIPTION = (
    "Ask the customer, through Gjallar, for ONE detail you cannot go on "
    "without — a city, a date, a yes or no before you act. Do NOT guess it and "
    "do NOT ask in your reply text: call this, then end your turn. The answer "
    "arrives with the next message. Do NOT call it for anything the customer "
    "already said, or for details you can reasonably do without."
)
NEED_INPUT_PARAMETERS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "field": {
            "type": "string",
            "description": "A short snake_case name for the detail, e.g. city, check_in, party_size.",
        },
        "question": {
            "type": "string",
            "description": "What to ask the customer, in their language, one line.",
        },
        "options": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Up to six likely answers, shown as buttons. Omit when there are none.",
        },
    },
    "required": ["field", "question"],
}


def need_input_from_tool_call(arguments: Any) -> NeedInput:
    """The need a model asked for through the tool. Raises ``ValueError`` for
    a malformed call, with the reason in words the model can act on."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        # RecursionError: nested past the decoder's limit, which depends on the
        # CPython version; it is as malformed as undecodable text.
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"{NEED_INPUT_TOOL_NAME}: arguments are not JSON ({exc})") from None
    if not isinstance(arguments, dict):
        raise ValueError(f"{NEED_INPUT_TOOL_NAME}: arguments must be an object")
    given = arguments.get("options")
    options = tuple(str(o) for o in given) if isinstance(given, list | tuple) else ()
    return need_input(
        str(arguments.get("field") or ""),
        str(arguments.get("question") or ""),
        kind="choice" if options else "value",
        options=options,
    )


def needs_from_tool_calls(calls: Iterable[Any]) -> NeedInput | None:
    """The needs a model asked for across several tool calls, or None. A
    malformed call is skipped: the model's text then stands as the reply. A
    field asked for twice keeps its first question. Past the fifth distinct
    field the rest are dropped, as the tool form drops them: a model that
    asks for six details must not turn the request into a 500."""
    needs: list[Need] = []
    for arguments in calls:
        try:
            need = need_input_from_tool_call(arguments).needs[0]
        except ValueError:
            continue
        if len(needs) < MAX_NEEDS and all(n.field != need.field for n in needs):
            needs.append(need)
    return NeedInput(needs=tuple(needs)) if needs else None


# -- the text protocol: any model, any framework, no tool wiring -------------
# A model that has no tool wired can still say what it needs: one line in its
# reply, a marker followed by the same JSON the tool takes. The harness
# (``HarnessConfig(auto_needs=True)``) appends the instruction to the customer's
# message and reads the marker out of the reply. Less exact than a real tool
# call — it depends on the model following the instruction — so it is off
# unless the operator turns it on, and scaffolded projects turn it on.

NEED_MARKER = "GJALLAR_NEED "

INSTRUCTION_BLOCK = (
    "[GJALLAR] If you cannot go on without a detail the customer has not "
    "given, do not guess and do not ask in prose. Put this on a line of its "
    "own, and nothing else on that line:\n"
    'GJALLAR_NEED {"field": "<snake_case_name>", "question": "<what to ask, one line>", '
    '"options": ["<up to six likely answers, or omit>"]}\n'
    "The customer will be asked, and their answer arrives with the next message. "
    "Do not use this for anything the customer already said."
)


def with_instruction(message: str) -> str:
    """The customer's message with the instruction after it."""
    return f"{message}\n\n{INSTRUCTION_BLOCK}"


def parse_marked(reply: str) -> NeedInput | None:
    """The need a reply carries as marker lines, or None. Malformed marker
    lines are ignored; a reply with no well-formed marker is plain text."""
    lines = (line.strip() for line in (reply or "").splitlines())
    return needs_from_tool_calls(
        line[len(NEED_MARKER) :] for line in lines if line.startswith(NEED_MARKER)
    )
