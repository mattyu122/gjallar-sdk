"""Verifiable-capability primitive — the SDK-local "feature list as harness
primitive" (lecture-08).

A capability carries three inseparable things: a behavior contract (what "done"
means), a verification probe (how to prove it), and a gated state. The probe and
behavior are the *builder's* harness — internal verification metadata — so they
are **never serialized into the agent card** (see ``normalize_capabilities``).
Only the harness (the probe runner), never the declarer, may move a capability
to ``PASSING``.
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
class RubricDimension:
    """One scored dimension of an LLM-judged probe. ``threshold`` is the minimum
    score (0..1) for this dimension to pass."""

    name: str
    criterion: str
    threshold: float = 1.0


@dataclass(frozen=True)
class Rubric:
    """A defined, reproducible scoring rubric for fuzzy capabilities (lecture-11).

    The judge returns ``{dimension_name: score}``; the harness applies the
    thresholds (worker/checker separation — the judge does not decide pass/fail).
    Passes iff EVERY dimension scores at or above its threshold.
    """

    dimensions: list[RubricDimension]
    judge: Callable[[str], dict] | None = None  # None → caller supplies agent handler

    def passes(self, scores: dict[str, float]) -> bool:
        return all(scores.get(d.name, 0.0) >= d.threshold for d in self.dimensions)


@dataclass(frozen=True)
class Probe:
    """A verification probe: send ``example_input`` to the live agent and assert
    on the reply. ``Probe.contains(...)`` etc. are inline shortcuts for the
    matching :class:`Assertion` factory.
    """

    example_input: str
    expect: Assertion
    judge: Rubric | None = None

    contains = staticmethod(Assertion.contains)
    regex = staticmethod(Assertion.regex)
    predicate = staticmethod(Assertion.predicate)
    json_schema = staticmethod(Assertion.json_schema)


@dataclass(frozen=True)
class CapabilitySpec:
    """A capability's builder-local verification metadata. Lives in the agent's
    spec registry, never in the card."""

    id: str
    behavior: str = ""
    probe: Probe | None = None
    # Human-readable card copy. Unlike ``behavior`` (builder-local, describes
    # what the probe verifies), this IS emitted onto the wire card — it feeds
    # the registry's capability embedding, so declaring a probe must never
    # cost an agent its description.
    description: str = ""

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
    """A capability grown into an app 'intent': the ``CapabilitySpec`` verification
    surface (behavior + probe) plus packaging metadata (``scopes``). The rich,
    builder-local primitive — these never go on the wire ``Capability`` model.

    ``description`` and ``scopes`` ARE emitted onto the card (the description
    feeds the registry's capability embedding; scopes surface the permissions
    an action needs); ``behavior``/``probe`` stay registry-only.
    Pricing is intentionally NOT modeled yet — agents prove usage first; a
    settlement/pricing layer (AP2/x402) is a later, separate increment.
    """

    id: str
    behavior: str = ""
    probe: Probe | None = None
    scopes: tuple[str, ...] = ()
    # Card copy. Distinct from ``behavior``: behavior describes what the probe
    # verifies (builder-local), description is what the network shows and
    # embeds. Without this, attaching a probe silently downgraded a capability
    # from {id, name, description} to {id, name} and hurt discoverability.
    description: str = ""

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
    list keeps the existing ``{id, name, description?}`` shape; ``behavior`` and
    ``probe`` go ONLY into the registry so the wire card is byte-unchanged
    (Seam B). The registry is keyed by capability id.
    """
    card: list[dict] = []
    registry: dict = {}
    for c in items or []:
        if isinstance(c, str):
            card.append({"id": c, "name": _title(c)})
            continue
        if isinstance(c, Action):
            # Action = CapabilitySpec + scopes. description/scopes ARE emitted
            # onto the card; behavior/probe stay registry-only.
            entry: dict = {"id": c.id, "name": _title(c.id)}
            if c.description:
                entry["description"] = c.description
            if c.scopes:
                entry["scopes"] = list(c.scopes)
            card.append(entry)
            if c.probe is not None or c.behavior:
                registry[c.id] = c  # Action is probe-compatible (.probe)
            continue
        if isinstance(c, CapabilitySpec):
            entry = {"id": c.id, "name": _title(c.id)}
            if c.description:
                entry["description"] = c.description
            card.append(entry)
            if c.probe is not None or c.behavior:
                registry[c.id] = c
            continue
        # pydantic Capability (the WIRE model) — duck-typed via model_fields to
        # avoid an import cycle with models.py. It carries no builder-local
        # behavior/probe, so it only ever becomes a card entry, never a registry
        # spec. (Rich/verifiable declarations use CapabilitySpec, handled above.)
        if hasattr(c, "model_fields") and hasattr(c, "id"):
            entry = {"id": c.id, "name": getattr(c, "name", "") or _title(c.id)}
            if getattr(c, "description", ""):
                entry["description"] = c.description
            card.append(entry)
            continue
        if isinstance(c, dict):
            if "id" not in c:
                raise ValueError(f"capability dict missing 'id': {c!r}")
            entry = {"id": c["id"], "name": c.get("name", _title(c["id"]))}
            if c.get("description"):
                entry["description"] = c["description"]
            card.append(entry)
            continue
        raise TypeError(
            f"capability must be str/dict/CapabilitySpec/Capability, "
            f"got {type(c).__name__}"
        )
    return card, registry
