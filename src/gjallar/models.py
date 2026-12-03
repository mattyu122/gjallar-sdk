"""SDK-side protocol models.

The unified A2A contract (`POST /a2a` with method `message/send`) means
operators don't construct A2A envelopes by hand. The SDK does that for them.
What stays here is the small set of types operators actually touch:

  * ``AgentContext`` — passed to a session-aware invoke handler.
  * ``Capability`` / ``InvokeRequest`` / ``InvokeResponse`` — the class-based
    ``GjallarAgent`` + ``@agent.on_invoke`` shape. The ``serve()`` entry point
    accepts plain strings instead, so most new code never touches these.

See CHANGELOG 0.10.0 for the protocol envelope and health types removed
when the SDK consolidated on the unified A2A contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import BaseModel, Field

# =============================================================================
# AgentContext (passed to invoke handlers)
# =============================================================================


@dataclass
class AgentContext:
    """Invocation context passed to the @agent.invoke handler.

    The SDK dispatcher populates ``context_id``, ``task_id``, ``message_id``
    and, on a continuation, ``answers``.
    Gjallar puts this agent's earlier exchanges with it INTO the message text
    (see "What we said before", written by ``bundle_history_into`` in
    ``gjallar-api/app/services/pipeline/orchestrator_helpers.py``): what
    Gjallar asked and what the agent answered, never the customer's own
    conversation with Gjallar. Operator handlers don't need to manage
    per-conversation state.

    ``context_id`` is the A2A ``contextId`` — stable across all turns of a
    conversation. Safe to use as a key for any per-conversation
    caching you do inside your handler. (There is no ``.id`` attribute;
    this docstring named one until 0.23.0.)

    ``task_id`` is the A2A task id — unique to a single invocation, so
    it identifies one turn rather than the conversation it belongs to. On an
    A2A 1.0 first send the caller names none and the SDK mints it; a
    continuation carries the one this agent returned.

    ``message_id`` is the caller's ``messageId`` for this message, "" when it
    sent none. A 1.0 invocation proof binds it (a first send has no task id
    to bind).
    """

    context_id: str = ""
    task_id: str = ""
    # Answers Gjallar attached on a continuation of a task this agent left in
    # ``input-required`` (see ``gjallar.needs``), by field. Empty on a first
    # send. Also rendered into the message text as an ``[ANSWERS …]`` block,
    # which is the copy the invocation proof signs.
    answers: dict[str, Answer] = field(default_factory=dict)
    message_id: str = ""

    def answer(self, field_name: str) -> str | None:
        """The value Gjallar sent for ``field_name``, or None."""
        found = self.answers.get(field_name)
        return found.value if found else None

    def answer_values(self, field_name: str) -> tuple[str, ...] | None:
        """Every option the user picked for ``field_name``, or None.

        For a need asked with ``multiple=True``; a single answer is a one-item
        tuple, so this reads any need, and copes with a Gjallar that answered
        a multi-choice need with one pick."""
        found = self.answers.get(field_name)
        return found.values if found else None


@dataclass(frozen=True)
class Answer:
    """One answer to a need, with where Gjallar got it.

    ``source`` is ``user_confirmed`` (the user answered, by button or by
    typing), ``request`` (a field on the request: time zone, locale) or
    ``prior_answer`` (the user answered the same field earlier in the
    conversation). An agent about to act on the user's behalf — book, pay —
    may insist on ``user_confirmed``.

    ``values`` is every option picked for a need asked with ``multiple=True``,
    in the options' order; ``value`` is then those picks joined by ``", "``.
    For any other answer it is ``(value,)``, which is also its default.
    """

    value: str
    source: str
    values: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        picks = tuple(self.values) if self.values else ((self.value,) if self.value else ())
        object.__setattr__(self, "values", picks)


# =============================================================================
# Class-based GjallarAgent surface
# =============================================================================
#
# ``Capability``, ``InvokeRequest``, and ``InvokeResponse`` exist for the
# class-based ``GjallarAgent`` + ``@agent.on_invoke`` pattern. ``serve()`` accepts
# plain strings and string-returning callables and is the recommended path
# for new code, but both styles are supported.


class Capability(BaseModel):
    """A single capability an agent advertises on the network — the WIRE model.

    This is the shape that goes on the agent card, so its fields must stay a
    subset of the server's ``GjallarCapability`` (``gjallar-api`` enforces this
    as Seam-B contract #1, a structural ``model_fields`` diff — see
    ``scripts/check_sdk_schema.py``). Do NOT add builder-local fields here.

    :class:`gjallar.capabilities.CapabilitySpec` is the same declaration as a
    plain dataclass rather than a Pydantic model. Its ``description`` and
    ``tags`` are emitted onto the wire card exactly like this model's — the
    sentence a person reads when deciding whether to trust the claim — so the
    choice between them is ergonomic, not a difference in what ships.
    ``serve()`` accepts plain strings, dicts, ``Capability``, ``CapabilitySpec``
    and ``Action`` interchangeably.

    (Through 0.19.0 this docstring pointed at ``CapabilitySpec`` as the home
    for a ``probe``. Probes were removed in 0.20.0; nothing here is verified by
    the network, and nothing here is builder-local.)
    """

    id: str = Field(description="Capability identifier (e.g. 'reservations')")
    name: str = Field(default="", description="Human-readable name")
    description: str = Field(default="", description="What this capability does")
    tags: list[str] = Field(default_factory=list)


class InvokeRequest(BaseModel):
    """A2A message/send payload — the actual task-execution request.

    Convenience wrapper for the subset of A2A envelope fields most handlers
    care about. The library's ``/a2a`` route unwraps the full JSON-RPC
    envelope into this shape before handing off to ``@agent.on_invoke`` in
    the class-based API.
    """

    message: str
    context_id: str = ""


class InvokeResponse(BaseModel):
    """Agent's response to an invocation.

    Convenience wrapper. Returning a bare ``str`` from your handler is also
    supported — the library wraps either shape into the A2A envelope before
    replying to Gjallar.
    """

    response: str
    context_id: str = ""
