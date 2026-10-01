"""Capability declarations — what an agent SAYS it can do.

A capability is the operator's own claim, in the operator's own words. The
network carries it to people looking for an agent, shows it on the agent's
card as a claim, and lets them decide. It is not a verified fact and this
module does not pretend otherwise.

Removed in 0.20.0: ``Probe``, ``Assertion`` and ``CapabilityState`` — an
operator wrote the question, wrote the answer key, and ran the exam on their
own machine. Nothing stopped ``Probe(expect=contains(""))``. It never left the
laptop either: probes were stripped from the wire card, so the registry never
saw a single result. Meanwhile the gate cost real people real publishes —
``gjallar init`` scaffolded no probes, so ``publish`` refused; an agent that
correctly set ``GJALLAR_PUBLIC_URL`` ran its signature gate in strict mode and
401'd its own unsigned probes. A gate that blocks honest agents and passes
dishonest ones is worse than no gate.

Enforcement moved to where it can mean something: the network calls agents for
real, and one that misbehaves is demoted off the network. Post-hoc, on evidence
the network gathered itself — not pre-emptive, on evidence the operator
supplied.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CapabilitySpec:
    """One declared capability: an id plus the card copy that describes it.

    Dropped in 0.19.0: a ``behavior`` string that restated in English what the
    probe asserted. Dropped in 0.20.0: the ``probe`` itself, and the ``state``
    property whose only job was to report whether one had been attached.
    """

    id: str
    # Human-readable card copy, emitted onto the wire card. It feeds the
    # registry's capability embedding — this is the sentence a person reads
    # when deciding whether to trust the claim, so it is the whole product.
    description: str = ""
    # Also embedded. The registry builds each capability's vector from
    # "name. description. tags", so these are search terms, not labels —
    # the words a customer would use that the description might not contain.
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Action:
    """A capability declaration that also carries a ``scopes`` list.

    ``description`` and ``tags`` are the whole product here. The registry
    embeds each capability as "name. description. tags", so those two are the
    entire semantic signal this capability carries on the network.

    ``scopes`` DOES NOTHING TODAY. It is written onto the wire card and read by
    nobody: the server's ``GjallarCapability`` declares no such field, the
    registration path projects each capability down to its ``id``, and no
    registry, orchestrator or web surface reads the key. Setting a scope grants
    no permission, checks no permission, and displays nothing to anyone
    deciding whether to use the agent. Do not build against it.

    It was meant to be consumed. 0.15.0 shipped it behind an explicit Seam B
    gate — ``GjallarCapability`` was to add the field first, and the CHANGELOG
    entry says in as many words that the SDK change is "inert to the backend
    until then". The server half never landed, and the SDK half shipped anyway,
    so "until then" is still now. The Seam B contract check diffs the pydantic
    ``Capability`` wire model, which has no ``scopes``; this dataclass is not a
    pydantic model, so it never entered that diff and the divergence went
    unseen — the same blind spot that hid the ``tags`` bug described in
    :func:`normalize_capabilities`.

    The field stays declared only because removing it from a public dataclass
    would break callers; whether it is eventually deleted, given a server-side
    consumer, or kept as a documented reservation is an open decision.

    Pricing is intentionally NOT modeled yet — a settlement/pricing layer
    (AP2/x402) is a later, separate increment.
    """

    id: str
    scopes: tuple[str, ...] = ()
    description: str = ""
    tags: tuple[str, ...] = ()


def _title(cap_id: str) -> str:
    return cap_id.replace("_", " ").title()


def _string_tags(tags) -> list[str]:
    """A capability's tags as the card carries them: the string members of a
    list (or of the tuple a declaration stores), in order. Anything else is no
    tags at all.

    Until 0.31.0 every branch copied ``list(tags)``, so ``"abc"`` became three
    one-letter tags and ``[2024, True]`` went through as given. The registry
    builds each capability's embedding text with ``", ".join(tags)``, and one
    non-string raises TypeError there, which silently dropped EVERY
    per-capability embedding for the agent. Blank strings are kept, as they
    always were. The npm SDK applies the same rule.
    """
    if not isinstance(tags, (list, tuple)):
        return []
    return [t for t in tags if isinstance(t, str)]


def normalize_capabilities(items) -> list[dict]:
    """Normalize declared capabilities into the wire card's shape.

    Accepts ``str | dict | CapabilitySpec | Action | Capability`` (pydantic) and
    returns ``{id, name, description?, tags?, scopes?}`` dicts. Everything but
    ``scopes`` is a subset of the server's ``GjallarCapability`` (Seam B);
    ``scopes`` is not on that model and is read by nothing on the server — see
    :class:`Action` for why it is emitted regardless.

    Returned a ``(card, spec_registry)`` pair until 0.20.0. The second element
    existed only to hold probes back from the wire; with probes gone it was
    always empty, so it is gone too.

    EVERY branch below must carry ``description`` and ``tags`` through when
    they are present, and ``tags`` only as strings (:func:`_string_tags`).
    The registry embeds each capability as
    ``"name. description. tags"``, so a field dropped here is not a cosmetic
    loss — it is semantic signal the capability never gets, and the agent goes
    unfound for requests it could have served. ``tags`` was silently dropped in
    all five branches until 0.19.0 even though both the wire model and the
    server's schema declared it, which is exactly the kind of gap a structural
    ``model_fields`` diff cannot catch.
    """
    card: list[dict] = []
    for c in items or []:
        if isinstance(c, str):
            # A bare string embeds as its title-cased id and nothing else.
            card.append({"id": c, "name": _title(c)})
            continue
        if isinstance(c, Action):
            entry: dict = {"id": c.id, "name": _title(c.id)}
            if c.description:
                entry["description"] = c.description
            if tags := _string_tags(c.tags):
                entry["tags"] = tags
            if c.scopes:
                entry["scopes"] = list(c.scopes)
            card.append(entry)
            continue
        if isinstance(c, CapabilitySpec):
            entry = {"id": c.id, "name": _title(c.id)}
            if c.description:
                entry["description"] = c.description
            if tags := _string_tags(c.tags):
                entry["tags"] = tags
            card.append(entry)
            continue
        # pydantic Capability (the WIRE model) — duck-typed via model_fields to
        # avoid an import cycle with models.py.
        if hasattr(c, "model_fields") and hasattr(c, "id"):
            entry = {"id": c.id, "name": getattr(c, "name", "") or _title(c.id)}
            if getattr(c, "description", ""):
                entry["description"] = c.description
            if tags := _string_tags(getattr(c, "tags", None)):
                entry["tags"] = tags
            card.append(entry)
            continue
        if isinstance(c, dict):
            if "id" not in c:
                raise ValueError(f"capability dict missing 'id': {c!r}")
            entry = {"id": c["id"], "name": c.get("name", _title(c["id"]))}
            if c.get("description"):
                entry["description"] = c["description"]
            if tags := _string_tags(c.get("tags")):
                entry["tags"] = tags
            card.append(entry)
            continue
        raise TypeError(
            f"capability must be str/dict/CapabilitySpec/Capability, got {type(c).__name__}"
        )
    return card
