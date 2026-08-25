"""Verifiable-capability primitive — the SDK-local "feature list as harness
primitive" (lecture-08).

A capability carries two things: a verification probe (how to prove it) and a
gated state. The probe is the *builder's* harness — internal verification
metadata — so it is **never serialized into the agent card** (see
``normalize_capabilities``). Only the harness (the probe runner), never the
declarer, may move a capability to ``PASSING``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


class CapabilityState(StrEnum):
    """Lifecycle of a verifiable capability. ``PASSING`` is reachable only via a
    probe that ran and asserted true (the lecture's gated, harness-owned
    transition)."""

    NOT_STARTED = "not_started"
    ACTIVE = "active"
    PASSING = "passing"
    FAILING = "failing"
    UNVERIFIABLE = "unverifiable"


@dataclass(frozen=True)
class Assertion:
    """How a probe decides pass/fail over the agent's reply string.

    Construct via the static factories (``contains``/``regex``/``predicate``/
    ``json_schema``). ``check`` returns ``(ok, detail)`` where ``detail`` is a
    human-readable reason used in the What/Why/Fix probe output.
    """

    kind: str
    _fn: Callable[[str], tuple[bool, str]]

    def check(self, reply: str) -> tuple[bool, str]:
        return self._fn(reply)

    @staticmethod
    def contains(substr: str, *, case_insensitive: bool = True) -> Assertion:
        needle = substr.lower() if case_insensitive else substr

        def _f(reply: str) -> tuple[bool, str]:
            hay = reply.lower() if case_insensitive else reply
            ok = needle in hay
            return ok, ("matched" if ok else f"expected to contain {substr!r}")

        return Assertion("contains", _f)

    @staticmethod
    def regex(pattern: str) -> Assertion:
        rx = re.compile(pattern)

        def _f(reply: str) -> tuple[bool, str]:
            ok = rx.search(reply) is not None
            return ok, ("matched" if ok else f"expected to match /{pattern}/")

        return Assertion("regex", _f)

    @staticmethod
    def predicate(fn: Callable[[str], bool]) -> Assertion:
        def _f(reply: str) -> tuple[bool, str]:
            ok = bool(fn(reply))
            return ok, ("matched" if ok else "predicate returned False")

        return Assertion("predicate", _f)

    @staticmethod
    def json_schema(schema: dict) -> Assertion:
        def _f(reply: str) -> tuple[bool, str]:
            try:
                data = json.loads(reply)
            except (ValueError, TypeError) as exc:
                return False, f"reply is not JSON: {exc}"
            for key in schema.get("required", []):
                if not isinstance(data, dict) or key not in data:
                    return False, f"missing required key {key!r}"
            return True, "matched"

        return Assertion("json_schema", _f)


@dataclass(frozen=True)
class Probe:
    """A verification probe: send ``example_input`` to the live agent and assert
    on the reply. ``Probe.contains(...)`` etc. are inline shortcuts for the
    matching :class:`Assertion` factory.

    Assertions are deterministic on purpose. ``Rubric``/``RubricDimension`` and a
    ``judge`` field used to live here, promising LLM-scored fuzzy grading with
    worker/checker separation; nothing ever read them, so ``gjallar publish``
    would print "probes: N/N capabilities passing" for a capability whose entire
    fuzzy grading had silently not happened. Removed in 0.17.0 rather than
    wired: an operator-authored rubric graded by an operator-supplied judge is a
    self-graded exam, worth nothing to anyone else, and the trustworthy version
    of that idea — questions the network writes and scores itself — now lives
    server-side. Keep local probes deterministic and offline.
    """

    example_input: str
    expect: Assertion

    contains = staticmethod(Assertion.contains)
    regex = staticmethod(Assertion.regex)
    predicate = staticmethod(Assertion.predicate)
    json_schema = staticmethod(Assertion.json_schema)


@dataclass(frozen=True)
class CapabilitySpec:
    """A capability's verification metadata: the probe, plus the card copy.

    Dropped in 0.19.0: a ``behavior`` string that restated in English what the
    probe already asserts. It reached nothing — not the card, not the wire,
    not the probe output — and nothing checked it against the probe it
    described, so it could drift silently. The probe is the statement of what
    is proven; it is executable and cannot drift from itself.
    """

    id: str
    probe: Probe | None = None
    # Human-readable card copy, emitted onto the wire card. It feeds the
    # registry's capability embedding, so declaring a probe must never cost
    # an agent its description.
    description: str = ""
    # Also embedded. The registry builds each capability's vector from
    # "name. description. tags", so these are search terms, not labels —
    # the words a customer would use that the description might not contain.
    tags: tuple[str, ...] = ()

    @property
    def state(self) -> CapabilityState:
        # Static (pre-run) state: no probe → can never be proven.
        return (
            CapabilityState.UNVERIFIABLE
            if self.probe is None
            else CapabilityState.NOT_STARTED
        )


@dataclass(frozen=True)
class Action:
    """A capability grown into an app 'intent': the ``CapabilitySpec``
    verification surface (the probe) plus packaging metadata (``scopes``).

    ``description``, ``tags`` and ``scopes`` ARE emitted onto the card. The
    registry embeds each capability as "name. description. tags", so those two
    are the entire semantic signal this capability carries on the network;
    scopes surface the permissions an action needs. ``probe`` stays
    registry-only.
    Pricing is intentionally NOT modeled yet — agents prove usage first; a
    settlement/pricing layer (AP2/x402) is a later, separate increment.
    """

    id: str
    probe: Probe | None = None
    scopes: tuple[str, ...] = ()
    # Card copy — what the network shows and embeds. Without this, attaching
    # a probe silently downgraded a capability from {id, name, description}
    # to {id, name} and hurt discoverability.
    description: str = ""
    # Embedded alongside description — see the class docstring.
    tags: tuple[str, ...] = ()

    @property
    def state(self) -> CapabilityState:
        return (
            CapabilityState.UNVERIFIABLE if self.probe is None else CapabilityState.NOT_STARTED
        )


def _title(cap_id: str) -> str:
    return cap_id.replace("_", " ").title()


def normalize_capabilities(items) -> tuple[list[dict], dict[str, CapabilitySpec]]:
    """Split declared capabilities into ``(card_dicts, spec_registry)``.

    Accepts ``str | dict | CapabilitySpec | Capability`` (pydantic). The card
    list keeps the ``{id, name, description?, tags?}`` shape; ``probe`` goes
    ONLY into the registry so the wire card stays a subset of the
    server's ``GjallarCapability`` (Seam B). The registry is keyed by
    capability id.

    EVERY branch below must carry ``description`` and ``tags`` through when
    they are present. The registry embeds each capability as
    ``"name. description. tags"``, so a field dropped here is not a cosmetic
    loss — it is semantic signal the capability never gets, and the agent goes
    unfound for requests it could have served. ``tags`` was silently dropped in
    all five branches until 0.19.0 even though both the wire model and the
    server's schema declared it, which is exactly the kind of gap a structural
    ``model_fields`` diff cannot catch.
    """
    card: list[dict] = []
    registry: dict = {}
    for c in items or []:
        if isinstance(c, str):
            # A bare string embeds as its title-cased id and nothing else.
            card.append({"id": c, "name": _title(c)})
            continue
        if isinstance(c, Action):
            # Action = CapabilitySpec + scopes. description/tags/scopes ARE
            # emitted onto the card; probe stays registry-only.
            entry: dict = {"id": c.id, "name": _title(c.id)}
            if c.description:
                entry["description"] = c.description
            if c.tags:
                entry["tags"] = list(c.tags)
            if c.scopes:
                entry["scopes"] = list(c.scopes)
            card.append(entry)
            if c.probe is not None:
                registry[c.id] = c  # Action is probe-compatible (.probe)
            continue
        if isinstance(c, CapabilitySpec):
            entry = {"id": c.id, "name": _title(c.id)}
            if c.description:
                entry["description"] = c.description
            if c.tags:
                entry["tags"] = list(c.tags)
            card.append(entry)
            if c.probe is not None:
                registry[c.id] = c
            continue
        # pydantic Capability (the WIRE model) — duck-typed via model_fields to
        # avoid an import cycle with models.py. It carries no builder-local
        # probe, so it only ever becomes a card entry, never a registry
        # spec. (Rich/verifiable declarations use CapabilitySpec, handled above.)
        if hasattr(c, "model_fields") and hasattr(c, "id"):
            entry = {"id": c.id, "name": getattr(c, "name", "") or _title(c.id)}
            if getattr(c, "description", ""):
                entry["description"] = c.description
            if getattr(c, "tags", None):
                entry["tags"] = list(c.tags)
            card.append(entry)
            continue
        if isinstance(c, dict):
            if "id" not in c:
                raise ValueError(f"capability dict missing 'id': {c!r}")
            entry = {"id": c["id"], "name": c.get("name", _title(c["id"]))}
            if c.get("description"):
                entry["description"] = c["description"]
            if c.get("tags"):
                entry["tags"] = list(c["tags"])
            card.append(entry)
            continue
        raise TypeError(
            f"capability must be str/dict/CapabilitySpec/Capability, "
            f"got {type(c).__name__}"
        )
    return card, registry
