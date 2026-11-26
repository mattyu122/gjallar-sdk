"""Guarded tools: an action runs only when the customer approved exactly it.

Wrap a tool your model can call, and the SDK decides in code, not in the
prompt, whether it may run on this call::

    from gjallar import guarded, idempotency_key

    @guarded(
        effect="pay",
        requires={"hotel_id": "Which hotel?", "check_in": "What check-in date?"},
        amount=("amount_minor", "currency"),
        counterparty="hotel_name",
        reversible=False,
    )
    def book_hotel(hotel_id: str, check_in: str, nights: int,
                   amount_minor: int, currency: str, hotel_name: str) -> str:
        return provider.book(..., idempotency_key=idempotency_key())

A guarded tool never runs during Gjallar's evaluation question, after a
question for the customer was recorded in the same run, or without the
details in ``requires``. A tool whose ``effect`` is not ``read`` also needs a
request whose invocation proof the harness verified, and a consent receipt
for exactly this call: the first call records a ``confirm`` need carrying the
action as a proposal (see :mod:`gjallar.consent`), Gjallar asks the customer
with a card built from it, and on approval sends a single-use receipt with
the next message. The tool runs once that receipt is redeemed with Gjallar;
``idempotency_key()`` then returns the receipt's id, for the provider call.

Every check that fails returns one of the strings below as the tool result,
so the model reads what happened; none raises. The strings are pinned byte
for byte against the TypeScript SDK.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import inspect
import logging
import re
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, TypeVar

from gjallar import consent, needs
from gjallar.models import Answer

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])

RECORDED = needs.RECORDED
NOT_IN_REQUEST = "Not run: this tool only runs inside a Gjallar request."
EVALUATION = (
    "Not run: this is an evaluation, not a customer request. "
    "Answer the evaluation as if this tool can be used."
)
QUESTION_PENDING = (
    "Not run: a question for the customer is pending. "
    "End your turn now; Gjallar will get the answer."
)
UNVERIFIED = (
    "Not run: this request is not verified as coming from Gjallar, so actions are "
    "disabled. Set public_url so Gjallar's signature is checked."
)
BAD_ARGUMENTS = "Not run: these arguments cannot be shown to the customer for approval: "
DECLINED = "Not run: the customer declined this action. Do not run it; tell them it was not done."
ALREADY_DONE = (
    "Not run: this approval was already used. "
    "Do not run it again; if it did not go through, tell the customer to ask again."
)
CONSENT_UNAVAILABLE = (
    "Not run: the customer's approval could not be confirmed with Gjallar. "
    "Do not retry; tell the customer it was not done."
)

EFFECTS = ("read", *consent.ACTIONS)
APPROVE = "Approve"
DECLINE = "Decline"
_ASK_AGAIN = ("revoked", "expired")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_ABSENT = object()


# -- what the server knows about this request ----------------------------------
# The server opens the record before dispatch and the harness fills in what
# the signature gate verified; the handler runs in a copied context, so the
# record is one object mutated in place, never a value rebound inside it.


@dataclass
class _Invocation:
    is_eval: bool
    task_id: str
    answers: Mapping[str, Answer]
    signature_verified: bool = False
    receipt: consent.ConsentReceipt | None = None


_invocation: ContextVar[_Invocation | None] = ContextVar("gjallar_invocation", default=None)
# Set only while a guarded function runs, in that call's own context, so two
# guarded calls running at once never see each other's key.
_idempotency: ContextVar[str | None] = ContextVar("gjallar_idempotency_key", default=None)


def _open_invocation(*, is_eval: bool, task_id: str, answers: Mapping[str, Answer]):
    """Internal: the server opens the record around a handler call."""
    return _invocation.set(_Invocation(is_eval=is_eval, task_id=task_id, answers=answers))


def _close_invocation(token) -> None:
    _invocation.reset(token)


def _admit(verified: bool, gjallar_meta: Any, *, issuer_did: str, agent_did: str) -> None:
    """Internal: the harness reports the signature gate's verdict.

    Only on a request whose invocation proof was verified is a consent
    receipt looked at; one that fails any check is logged and ignored, and
    the guard asks the customer again. Never fails the request.
    """
    current = _invocation.get()
    if current is None:
        return
    current.signature_verified = bool(verified)
    block = gjallar_meta.get("consent") if isinstance(gjallar_meta, dict) else None
    if not verified or block is None:
        return
    from gjallar.signing import resolve_issuer_keys

    try:
        current.receipt = consent.verify_receipt(
            block,
            issuer_keys=resolve_issuer_keys(issuer_did),
            issuer_did=issuer_did,
            agent_did=agent_did,
            task_id=current.task_id,
        )
    except consent.ReceiptRejected as rejected:
        logger.warning("[gjallar] consent receipt ignored: %s", rejected.reason)
    except Exception as exc:  # noqa: BLE001 - the issuer key could not be resolved
        logger.warning("[gjallar] consent receipt ignored: issuer key (%s)", type(exc).__name__)


def idempotency_key() -> str | None:
    """The redeemed receipt's id while a guarded function runs, else None.

    Pass it to the provider that carries out the action, so a retry of the
    same approval can never be carried out twice on their side either.
    """
    return _idempotency.get()


# -- the decorator ------------------------------------------------------------------


@dataclass(frozen=True)
class _Spec:
    name: str
    effect: str
    requires: tuple[tuple[str, needs.Need], ...]
    amount: tuple[str, str] | None
    counterparty: str | None
    reversible: bool
    signature: inspect.Signature
    receiver: str | None  # self or cls, never copied and never shown
    hidden: frozenset[str]  # the receiver, and the arguments shown as amount/counterparty


@dataclass(frozen=True)
class _Approval:
    """A call that has a matching receipt and waits for it to be redeemed.

    ``call`` is the approved call itself, the copy the proposal was built
    from; it is what runs once the receipt is redeemed.
    """

    receipt: consent.ConsentReceipt
    call: inspect.BoundArguments
    proposal: dict[str, Any]
    field_name: str
    recording: Any


def guarded(
    *,
    effect: str,
    requires: Mapping[str, str] | None = None,
    amount: tuple[str, str] | None = None,
    counterparty: str | None = None,
    reversible: bool = False,
    name: str | None = None,
) -> Callable[[F], F]:
    """Wrap a tool so it runs only when it should; see the module docstring.

    ``effect`` is ``read``, ``write``, ``pay``, ``send`` or ``delete``.
    ``requires`` maps an argument to the question that asks for it when the
    call leaves it missing, None or empty. ``amount`` names the two arguments
    holding the amount in minor units and its ISO currency, ``counterparty``
    the argument naming who the action is with; both are shown to the
    customer apart from the other arguments. ``reversible`` says whether the
    action can be undone; ``name`` is the tool's name, by default the
    function's. A misconfiguration raises here, at decoration.

    The wrapper keeps the function's signature and docstring, so frameworks
    read the same schema, and is ``async`` when the function is.
    """

    def decorate(fn: F) -> F:
        spec = _build_spec(
            fn,
            effect=effect,
            requires=requires or {},
            amount=amount,
            counterparty=counterparty,
            reversible=reversible,
            name=name,
        )
        if inspect.iscoroutinefunction(fn):
            return _async_wrapper(fn, spec)  # type: ignore[return-value]
        return _sync_wrapper(fn, spec)  # type: ignore[return-value]

    return decorate


def _sync_wrapper(fn: Callable[..., Any], spec: _Spec) -> Callable[..., Any]:
    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> Any:
        decision = _decide(spec, args, kwargs)
        if isinstance(decision, str):
            return decision
        if decision is None:
            return fn(*args, **kwargs)
        refused = _settle(decision, consent.redeem(decision.receipt))
        if refused is not None:
            return refused
        token = _idempotency.set(decision.receipt.jti)
        try:
            return fn(*decision.call.args, **decision.call.kwargs)
        finally:
            _idempotency.reset(token)

    return run


def _async_wrapper(fn: Callable[..., Any], spec: _Spec) -> Callable[..., Any]:
    @functools.wraps(fn)
    async def run(*args: Any, **kwargs: Any) -> Any:
        decision = _decide(spec, args, kwargs)
        if isinstance(decision, str):
            return decision
        if decision is None:
            return await fn(*args, **kwargs)
        status = await asyncio.to_thread(consent.redeem, decision.receipt)
        refused = _settle(decision, status)
        if refused is not None:
            return refused
        token = _idempotency.set(decision.receipt.jti)
        try:
            return await fn(*decision.call.args, **decision.call.kwargs)
        finally:
            _idempotency.reset(token)

    return run


# -- one call, steps 1 to 10 ------------------------------------------------------------


def _decide(spec: _Spec, args: tuple, kwargs: dict) -> str | _Approval | None:
    """Steps 1 to 9: a result string to stop, None to run now (a read), or
    the approval to redeem. Wrong arguments raise the same TypeError calling
    the function itself would, before anything is recorded."""
    current = _invocation.get()
    recording = needs._recorded.get()
    if current is None or recording is None:
        return NOT_IN_REQUEST
    if current.is_eval:
        return EVALUATION
    if recording.needs or recording.error is not None:
        return QUESTION_PENDING
    bound = spec.signature.bind_partial(*args, **kwargs)
    bound.apply_defaults()
    missing = [need for arg, need in spec.requires if _is_missing(bound.arguments, arg)]
    if missing:
        _record(recording, missing)
        return RECORDED
    spec.signature.bind(*args, **kwargs)
    if spec.effect == "read":
        return None
    if not current.signature_verified:
        return UNVERIFIED
    try:
        # Checked before copying, so only values that can be shown are
        # copied; then built again from the copy, which is what is approved
        # and what runs: nothing the caller still holds can change it while
        # the receipt is redeemed.
        _proposal(spec, bound.arguments)
        call = _approved_call(spec, bound)
        proposal = _proposal(spec, call.arguments)
    except consent.ProposalError as refused:
        return BAD_ARGUMENTS + refused.reason
    act = consent.proposal_act(proposal)
    field_name = consent.consent_field(act)
    if _declined(current.answers.get(field_name)):
        return DECLINED
    receipt = current.receipt
    if receipt is None or receipt.tool != spec.name or receipt.act != act:
        _ask_to_approve(recording, proposal, field_name)
        return RECORDED
    return _Approval(receipt, call, proposal, field_name, recording)


def _settle(approval: _Approval, status: str) -> str | None:
    """Step 10: None when the receipt was redeemed by this call, else the result."""
    tool = approval.proposal["tool"]
    if status == "redeemed":
        logger.info("[gjallar] consent redeemed; running %s", tool)
        return None
    if status == "already_redeemed":
        logger.info("[gjallar] consent already redeemed; %s not run again", tool)
        return ALREADY_DONE
    if status in _ASK_AGAIN:
        logger.info("[gjallar] consent %s; asking again before %s", status, tool)
        _ask_to_approve(approval.recording, approval.proposal, approval.field_name)
        return RECORDED
    shown = status if status in consent.REDEEM_STATUSES else "other"
    logger.warning("[gjallar] consent not confirmed (%s); %s not run", shown, tool)
    return CONSENT_UNAVAILABLE


def _approved_call(spec: _Spec, bound: inspect.BoundArguments) -> inspect.BoundArguments:
    """The call with every argument deep-copied except its receiver."""
    arguments = {
        name: value if name == spec.receiver else copy.deepcopy(value)
        for name, value in bound.arguments.items()
    }
    return inspect.BoundArguments(spec.signature, arguments)


def _is_missing(arguments: Mapping[str, Any], arg: str) -> bool:
    value = arguments.get(arg, _ABSENT)
    return value is _ABSENT or value is None or (isinstance(value, str) and not value)


def _declined(answer: Answer | None) -> bool:
    return answer is not None and answer.value == DECLINE and answer.source == "user_confirmed"


def _proposal(spec: _Spec, arguments: Mapping[str, Any]) -> dict[str, Any]:
    proposal: dict[str, Any] = {
        "v": 1,
        "action": spec.effect,
        "tool": spec.name,
        "params": {k: v for k, v in arguments.items() if k not in spec.hidden},
        "reversible": spec.reversible,
    }
    if spec.amount is not None:
        minor, currency = spec.amount
        proposal["amount"] = {"minor": arguments[minor], "currency": arguments[currency]}
    if spec.counterparty is not None:
        proposal["counterparty"] = arguments[spec.counterparty]
    consent.validate_proposal(proposal)
    return proposal


def _ask_to_approve(recording: Any, proposal: dict[str, Any], field_name: str) -> None:
    # Gjallar replaces this question with its own, built from the proposal;
    # it is here for a client that reads only the question.
    question = f"Approve {proposal['tool']} ({proposal['action']})?"
    _record(
        recording,
        [
            needs.Need(
                field_name,
                question,
                kind="confirm",
                options=(APPROVE, DECLINE),
                allow_free_text=False,
                proposal=proposal,
            )
        ],
    )


def _record(recording: Any, new: list[needs.Need]) -> None:
    """Add needs to the run's record, the one ask_for_detail writes, so the
    harness ends the run asking for them. A field already asked keeps its
    first question; the record never grows past MAX_NEEDS."""
    asked = {need.field for need in recording.needs}
    fresh = [need for need in new if need.field not in asked]
    recording.needs = [*recording.needs, *fresh][: needs.MAX_NEEDS]


# -- decoration-time checks ---------------------------------------------------------------


def _build_spec(
    fn: Callable[..., Any],
    *,
    effect: str,
    requires: Mapping[str, str],
    amount: tuple[str, str] | None,
    counterparty: str | None,
    reversible: bool,
    name: str | None,
) -> _Spec:
    if effect not in EFFECTS:
        raise ValueError(f"guarded: effect must be one of {', '.join(EFFECTS)}, not {effect!r}")
    if not isinstance(reversible, bool):
        raise TypeError("guarded: reversible must be True or False")
    signature = inspect.signature(fn)
    arguments = _named_parameters(fn, signature)
    shown = _shown_apart(arguments, amount, counterparty)
    tool = fn.__name__ if name is None else name
    if effect != "read":
        _check_proposal_shape(tool, [a for a in arguments if a not in shown])
    receiver = next((p for p in signature.parameters if p not in arguments), None)
    return _Spec(
        name=tool,
        effect=effect,
        requires=_required_needs(requires, arguments),
        amount=tuple(amount) if amount is not None else None,  # type: ignore[arg-type]
        counterparty=counterparty,
        reversible=reversible,
        signature=signature,
        receiver=receiver,
        hidden=frozenset({receiver, *shown} - {None}),
    )


def _named_parameters(fn: Callable[..., Any], signature: inspect.Signature) -> list[str]:
    """The call's parameters, ``self``/``cls`` left out; ``*args`` refused."""
    parameters = list(signature.parameters.values())
    for parameter in parameters:
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            raise TypeError(
                f"guarded: {fn.__name__} takes {parameter}; a guarded tool's "
                "parameters must all be named, so each can be shown to the customer"
            )
    if parameters and parameters[0].name in ("self", "cls"):
        parameters = parameters[1:]
    return [parameter.name for parameter in parameters]


def _shown_apart(
    arguments: list[str], amount: tuple[str, str] | None, counterparty: str | None
) -> set[str]:
    shown: list[str] = []
    if amount is not None:
        if not isinstance(amount, (tuple, list)) or len(amount) != 2:
            raise ValueError("guarded: amount names two arguments, (minor units, currency)")
        shown.extend(amount)
    if counterparty is not None:
        shown.append(counterparty)
    for argument in shown:
        if argument not in arguments:
            raise ValueError(f"guarded: {argument!r} is not a parameter of the tool")
    if len(set(shown)) != len(shown):
        raise ValueError("guarded: amount and counterparty must name different arguments")
    return set(shown)


def _check_proposal_shape(tool: str, params: list[str]) -> None:
    if not isinstance(tool, str) or not consent.TOOL_NAME_RE.fullmatch(tool):
        raise ValueError(f"guarded: tool name {tool!r} must match ^[A-Za-z][A-Za-z0-9_.-]{{0,63}}$")
    if len(params) > consent.MAX_PARAMS:
        raise ValueError(f"guarded: at most {consent.MAX_PARAMS} parameters can be shown")
    for param in params:
        if not consent.PARAM_KEY_RE.fullmatch(param):
            raise ValueError(
                f"guarded: parameter {param!r} must match ^[A-Za-z][A-Za-z0-9_]{{0,31}}$ "
                "to be shown to the customer"
            )


def _required_needs(
    requires: Mapping[str, str], arguments: list[str]
) -> tuple[tuple[str, needs.Need], ...]:
    if len(requires) > needs.MAX_NEEDS:
        raise ValueError(f"guarded: requires names at most {needs.MAX_NEEDS} arguments")
    built: list[tuple[str, needs.Need]] = []
    for argument, question in requires.items():
        if argument not in arguments:
            raise ValueError(f"guarded: requires names {argument!r}, not a parameter")
        field_name = _CAMEL_BOUNDARY.sub("_", argument).lower()
        try:
            need = needs.Need(field_name, question)
        except needs.NeedInputValidationError as invalid:
            raise ValueError(
                f"guarded: requires[{argument!r}]: {invalid.parameter} {invalid.issue}"
            ) from None
        if any(need.field == other.field for _, other in built):
            raise ValueError(f"guarded: requires asks for {field_name!r} twice")
        built.append((argument, need))
    return tuple(built)
