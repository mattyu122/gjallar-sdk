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

import copy
import json
import re
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import islice
from typing import Any

from gjallar import consent
from gjallar.models import Answer

MAX_NEEDS = 5
MAX_QUESTION_CHARS = 200
MAX_OPTIONS = 6
MAX_OPTION_CHARS = 60
KINDS = ("value", "choice", "confirm")
SOURCES = ("user_confirmed", "request", "prior_answer")
# What a tool that recorded a need tells the model (ask_for_detail, and a
# guarded tool that asked for something; see gjallar.guard).
RECORDED = "Recorded. End your turn now; Gjallar will get the answer."

_FIELD_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‏‪-‮⁠-⁤⁦-⁩﻿]")


MAX_ARGUMENT_BYTES = 16384
MAX_ARGUMENT_DEPTH = 16


_ERROR_PARAMETERS = frozenset(
    {
        "arguments",
        "field",
        "question",
        "options",
        "kind",
        "required",
        "allow_free_text",
        "needs",
        "proposal",
        "multiple",
    }
)
_ERROR_ISSUES = frozenset(
    {
        "string_required",
        "nonblank_required",
        "too_long",
        "single_line_required",
        "array_required",
        "too_many",
        "distinct_required",
        "invalid_format",
        "invalid_kind",
        "boolean_required",
        "value_requires_empty",
        "choice_requires_options",
        "confirm_requires_two",
        "nonempty_array_required",
        "need_required",
        "too_large",
        "invalid_json",
        "too_deep",
        "duplicate_key",
        "object_required",
        "unknown_parameter",
        "required",
        "invalid_value",
        "confirm_required",
        "field_mismatch",
        "choice_required",
    }
)


class NeedInputValidationError(ValueError):
    """Safe, deterministic validation failure; never includes argument values."""

    reason = "invalid_need_input"
    code = "invalid_need_input"

    def __init__(self, parameter: str, issue: str):
        self.parameter = (
            parameter
            if isinstance(parameter, str) and parameter in _ERROR_PARAMETERS
            else "arguments"
        )
        self.issue = issue if isinstance(issue, str) and issue in _ERROR_ISSUES else "invalid_value"
        super().__init__(
            f"ask_for_detail: {self.parameter}: {self.issue}. Correct the arguments and retry."
        )

    def as_dict(self) -> dict[str, str]:
        return {
            "reason": self.reason,
            "code": self.code,
            "parameter": self.parameter,
            "issue": self.issue,
        }


def _invalid(parameter: str, issue: str):
    error = NeedInputValidationError(parameter, issue)
    current = _recorded.get()
    if current is not None:
        current.sequence += 1
        current.error = error
    raise error from None


def _strict_text(value: Any, parameter: str, limit: int) -> str:
    if not isinstance(value, str):
        _invalid(parameter, "string_required")
    if len(value) > limit:
        _invalid(parameter, "too_long")
    if _CONTROL_RE.search(value) or any(
        ord(c) < 32 or c in "\u0085\u2028\u2029" or 0xD800 <= ord(c) <= 0xDFFF for c in value
    ):
        _invalid(parameter, "single_line_required")
    if not value.strip(
        " \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"
    ):
        _invalid(parameter, "nonblank_required")
    return value


def _strict_options(value: Any, *, native: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list if native else (list, tuple)):
        _invalid("options", "array_required")
    if len(value) > MAX_OPTIONS:
        _invalid("options", "too_many")
    options = tuple(_strict_text(item, "options", MAX_OPTION_CHARS) for item in value)
    if len(set(options)) != len(options):
        _invalid("options", "distinct_required")
    return options


@dataclass(frozen=True)
class Need:
    """One detail the agent cannot go on without.

    ``field`` is the agent's own name for it and the key the answer comes
    back under. ``kind`` is ``value`` (any short text), ``choice`` (one of
    ``options``; free text still allowed unless ``allow_free_text`` is False)
    or ``confirm`` (a yes or no, with exactly two ``options`` in the order
    ``[affirmative, negative]``; the user's "yes" maps to the first and "no"
    to the second, and Gjallar never answers a confirm on the user's behalf).

    ``proposal`` is the action a ``confirm`` asks approval for, in the shape
    :mod:`gjallar.consent` defines; ``field`` must then be the field derived
    from its hash. Gjallar shows the customer a card built from it and, on
    approval, sends a consent receipt for exactly that action. The guarded
    tools (:mod:`gjallar.guard`) build it; a hand-written one follows the
    same rules. The need keeps its own copy.

    ``multiple`` lets the customer pick several of a ``choice``'s options; the
    answer then carries every pick (``ctx.answer_values(field)``). Only on a
    ``choice``, so never on a confirm or with a proposal. A Gjallar that
    predates it asks a single choice, and the picks are then that one answer.
    """

    field: str
    question: str
    kind: str = "value"
    options: tuple[str, ...] = ()
    required: bool = True
    allow_free_text: bool = True
    proposal: dict[str, Any] | None = field(default=None, hash=False)
    multiple: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.field, str) or not _FIELD_RE.fullmatch(self.field):
            _invalid("field", "invalid_format")
        _strict_text(self.question, "question", MAX_QUESTION_CHARS)
        if not isinstance(self.kind, str) or self.kind not in KINDS:
            _invalid("kind", "invalid_kind")
        if type(self.required) is not bool:
            _invalid("required", "boolean_required")
        if type(self.allow_free_text) is not bool:
            _invalid("allow_free_text", "boolean_required")
        if type(self.multiple) is not bool:
            _invalid("multiple", "boolean_required")
        options = _strict_options(self.options)
        if self.kind == "value" and options:
            _invalid("options", "value_requires_empty")
        if self.kind == "choice" and not options:
            _invalid("options", "choice_requires_options")
        if self.kind == "confirm" and len(options) != 2:
            _invalid("options", "confirm_requires_two")
        if self.multiple and self.kind != "choice":
            _invalid("multiple", "choice_required")
        object.__setattr__(self, "options", options)
        if self.proposal is not None:
            object.__setattr__(self, "proposal", _checked_proposal(self))

    def as_dict(self) -> dict[str, Any]:
        data = {
            "field": self.field,
            "question": self.question,
            "kind": self.kind,
            "options": list(self.options),
            "required": self.required,
            "allow_free_text": self.allow_free_text,
        }
        # Present only when set, so a single pick is on the wire as before.
        if self.multiple:
            data["multiple"] = True
        if self.proposal is not None:
            data["proposal"] = copy.deepcopy(self.proposal)
        return data


def _checked_proposal(need: Need) -> dict[str, Any]:
    """The need's own copy of a valid proposal, on a confirm, under its field."""
    if need.kind != "confirm":
        _invalid("proposal", "confirm_required")
    try:
        consent.validate_proposal(need.proposal)
    except consent.ProposalError:
        _invalid("proposal", "invalid_value")
    if need.field != consent.consent_field(consent.proposal_act(need.proposal)):
        _invalid("proposal", "field_mismatch")
    return copy.deepcopy(need.proposal)


@dataclass(frozen=True)
class NeedInput:
    """What a handler returns to end its invocation asking for input.

    Immutable: ``also(...)`` returns a new one with a further need, so a
    handler that is missing two details says so once::

        return need_input("city", "Which city?").also("check_in", "Check-in date?")
    """

    needs: tuple[Need, ...] = field(default_factory=tuple)
    _validated_at: Any = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.needs, (list, tuple)) or not self.needs:
            _invalid("needs", "nonempty_array_required")
        if len(self.needs) > MAX_NEEDS:
            _invalid("needs", "too_many")
        if any(not isinstance(need, Need) for need in self.needs):
            _invalid("needs", "need_required")
        fields = [need.field for need in self.needs]
        if len(set(fields)) != len(fields):
            _invalid("needs", "distinct_required")
        object.__setattr__(self, "needs", tuple(self.needs))
        current = _recorded.get()
        if current is not None:
            object.__setattr__(self, "_validated_at", (current, current.sequence))

    def also(
        self,
        field_name: str,
        question: str,
        *,
        kind: str = "value",
        options: tuple[str, ...] | list[str] = (),
        required: bool = True,
        allow_free_text: bool = True,
        multiple: bool = False,
    ) -> NeedInput:
        more = Need(
            field_name, question, kind, options, required, allow_free_text, multiple=multiple
        )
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
    multiple: bool = False,
) -> NeedInput:
    """Return this from a handler to say what you need before you can go on.

    Validated here, so a malformed need fails in your tests rather than on
    the wire: ``field`` is a slug, ``question`` one line of at most 200
    characters, at most 6 options of 60, a ``confirm`` exactly two, and
    ``multiple`` (the customer may pick several) only on a ``choice``.
    """
    need = Need(field_name, question, kind, options, required, allow_free_text, multiple=multiple)
    return NeedInput(needs=(need,))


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
            answers[key] = Answer(
                value=value, source=source, values=_picks(entry.get("values"), value)
            )
    return answers


def _picks(raw: Any, value: str) -> tuple[str, ...]:
    """The options picked for a multi-choice need: ``values`` when it is a list
    of strings, each cleaned like ``value``, blanks dropped, at most one per
    option. Otherwise ``value`` is the one pick, which is also what an older
    Gjallar's answer to a multi-choice need is."""
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        cleaned = (_clean(item, MAX_OPTION_CHARS) for item in raw)
        picks = tuple(islice((pick for pick in cleaned if pick), MAX_OPTIONS))
        if picks:
            return picks
    return (value,)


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
    error: NeedInputValidationError | None = None
    sequence: int = 0


_recorded: ContextVar[_Recorded | None] = ContextVar("gjallar_needs", default=None)


def _open_recording():
    """Internal: the server opens a recording around a handler call."""
    return _recorded.set(_Recorded())


def _close_recording(token) -> None:
    _recorded.reset(token)


def take_recorded() -> NeedInput | None:
    """Internal: what the tool form recorded during this invocation, if anything."""
    current = _recorded.get()
    if current is not None and current.error is not None:
        raise current.error
    if current is None or not current.needs:
        return None
    return NeedInput(needs=tuple(current.needs))


def clear_recorded_error(reply: NeedInput) -> bool:
    """Internal: a newly validated returned need can repair this invocation."""
    current = _recorded.get()
    if current is None or current.error is None or not isinstance(reply, NeedInput):
        return False
    stamp = reply._validated_at
    if stamp is None or stamp[0] is not current or stamp[1] < current.sequence:
        return False
    current.error = None
    current.needs = []
    return True


def need_input_tool():
    """The need as a plain function a model can call — schema from its
    signature and docstring, as LangChain (``StructuredTool.from_function``),
    CrewAI, Google ADK (``FunctionTool``) and Anthropic's tool runner take it.

    Calling it records the need; the SDK ends the invocation asking for it
    once the handler returns, whatever the model wrote after. Never raises
    inside a handler: a malformed call returns the reason as text the model
    can act on."""

    def ask_for_detail(
        field: str,
        question: str,
        options: list[str] | None = None,
        multiple: bool | None = None,
    ) -> str:
        current = _recorded.get()
        if current is None:
            return "Not inside an invocation; ask in your reply instead."
        arguments: dict[str, Any] = {
            "field": field,
            "question": question,
            "options": [] if options is None else options,
        }
        if multiple is not None:
            arguments["multiple"] = multiple
        try:
            need = need_input_from_tool_call(arguments).needs[0]
        except NeedInputValidationError as exc:
            return json.dumps({"error": exc.as_dict(), "fix": "Correct the arguments and retry."})
        # The first question for a field stands: a second call for the same
        # field would fail the "each field once" check when the needs are
        # assembled, after the model has already ended its turn.
        if any(n.field == need.field for n in current.needs):
            current.error = None
            return "Recorded already; the first question for that detail stands."
        if len(current.needs) >= MAX_NEEDS:
            try:
                _invalid("needs", "too_many")
            except NeedInputValidationError as exc:
                return json.dumps(
                    {"error": exc.as_dict(), "fix": "Correct the arguments and retry."}
                )
        current.needs = [*current.needs, need]
        current.error = None
        return RECORDED

    # Bind before execution so caught framework argument errors cannot become
    # successful task replies. wraps preserves the schema-facing signature.
    import functools
    import inspect

    signature = inspect.signature(ask_for_detail)

    @functools.wraps(ask_for_detail)
    def checked_call(*args, **kwargs):
        try:
            bound = signature.bind(*args, **kwargs)
        except TypeError:
            if _recorded.get() is None:
                return "Not inside an invocation; ask in your reply instead."
            try:
                _invalid("arguments", "invalid_value")
            except NeedInputValidationError as exc:
                return json.dumps(
                    {"error": exc.as_dict(), "fix": "Correct the arguments and retry."}
                )
        return ask_for_detail(*bound.args, **bound.kwargs)

    checked_call.__doc__ = NEED_INPUT_TOOL_DESCRIPTION
    return checked_call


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
            "minLength": 1,
            "maxLength": 32,
            "pattern": "^[a-z][a-z0-9_]{0,31}$",
            "description": "A short snake_case name for the detail, e.g. city, check_in, party_size.",
        },
        "question": {
            "type": "string",
            "minLength": 1,
            "maxLength": 200,
            "description": "What to ask the customer, in their language, one line.",
        },
        "options": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 60},
            "maxItems": 6,
            "uniqueItems": True,
            "description": "Up to six likely answers, shown as buttons. Omit when there are none.",
        },
        "multiple": {
            "type": "boolean",
            "description": (
                "true when the customer may pick several of the options, "
                "e.g. which days suit them. Only with options. Omit for one pick."
            ),
        },
    },
    "required": ["field", "question"],
    "additionalProperties": False,
}


def _decode_arguments(arguments: str) -> Any:
    try:
        if len(arguments.encode("utf-8")) > MAX_ARGUMENT_BYTES:
            _invalid("arguments", "too_large")
    except UnicodeEncodeError:
        _invalid("arguments", "invalid_json")
    # Scan nesting before decoding; braces inside quoted strings do not count.
    depth, quoted, escaped = 0, False, False
    for char in arguments:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_ARGUMENT_DEPTH:
                _invalid("arguments", "too_deep")
        elif char in "]}":
            depth -= 1

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                _invalid("arguments", "duplicate_key")
            result[key] = value
        return result

    def nonfinite(value):
        _invalid("arguments", "invalid_json")

    def finite_number(value):
        import math

        parsed = float(value)
        if not math.isfinite(parsed):
            _invalid("arguments", "invalid_json")
        return parsed

    try:
        return json.loads(
            arguments,
            object_pairs_hook=pairs,
            parse_constant=nonfinite,
            parse_float=finite_number,
            parse_int=finite_number,
        )
    except NeedInputValidationError:
        raise
    except (ValueError, RecursionError):
        _invalid("arguments", "invalid_json")


def need_input_from_tool_call(arguments: Any) -> NeedInput:
    """Strict native arguments; errors remain pending until explicitly repaired."""
    if isinstance(arguments, str):
        arguments = _decode_arguments(arguments)
    if not isinstance(arguments, dict):
        _invalid("arguments", "object_required")
    if set(arguments) - {"field", "question", "options", "multiple"}:
        _invalid("arguments", "unknown_parameter")
    if "field" not in arguments:
        _invalid("field", "required")
    if "question" not in arguments:
        _invalid("question", "required")
    options = _strict_options(arguments["options"], native=True) if "options" in arguments else ()
    return need_input(
        arguments["field"],
        arguments["question"],
        kind="choice" if options else "value",
        options=options,
        multiple=arguments.get("multiple", False),
    )


def needs_from_tool_calls(calls: Iterable[Any]) -> NeedInput | None:
    """Validate the whole batch; duplicate fields keep their first valid need."""
    needs: list[Need] = []
    for arguments in calls:
        need = need_input_from_tool_call(arguments).needs[0]
        if all(n.field != need.field for n in needs):
            if len(needs) >= MAX_NEEDS:
                _invalid("needs", "too_many")
            needs.append(need)
    return NeedInput(needs=tuple(needs)) if needs else None


# -- the text protocol: any model, any framework, no tool wiring -------------
# A model that has no tool wired can still say what it needs: one line in its
# reply, a marker followed by the same JSON the tool takes. The harness
# (``HarnessConfig(auto_needs=True)``) appends the instruction to the customer's
# message and reads the marker out of the reply. Less exact than a real tool
# call — it depends on the model following the instruction. Simple entrypoints
# enable it by default, also with a harness that leaves it unset; an explicit
# false, as the flag or on the harness, is respected.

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


def without_instruction(reply: str) -> str:
    """``reply`` without the instruction block this SDK appended to the message.

    An agent that echoes its input would otherwise hand the block's example
    line back as its own request, and show the block to the customer. Only the
    exact block goes, so a marker the model wrote is still read strictly.
    """
    return reply.replace(f"\n\n{INSTRUCTION_BLOCK}", "").replace(INSTRUCTION_BLOCK, "")


def parse_marked(reply: str) -> NeedInput | None:
    """Parse explicit markers strictly; ordinary replies contain no needs."""
    lines = (line.strip() for line in (reply or "").splitlines())
    return needs_from_tool_calls(
        line[len("GJALLAR_NEED") :].lstrip()
        for line in lines
        if line == "GJALLAR_NEED" or line.startswith(NEED_MARKER)
    )
