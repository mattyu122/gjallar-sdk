"""The agent's standard A2A 1.0 card — Gjallar Card Profile v1.

An SDK agent serves two cards built from one config: the Gjallar-only
``/.well-known/gjallar.json`` (:meth:`GjallarAgent.get_card`) and this one, a
standard A2A 1.0 ``AgentCard`` at ``/.well-known/agent-card.json``. Standard
A2A clients discover the agent through this card, and the Gjallar registry
accepts either. The A2A card is derived FROM the gjallar card, so the two can
never disagree about the invoke URL.

The registry-only fields ride in the one slot A2A leaves to vendors: a single
extension under ``capabilities.extensions`` whose ``params`` carry the agent
id, industry, location and tags. It is ``required: false``. ``true`` would
oblige every A2A client to send an ``A2A-Extensions`` header or get -32008 on
every call, which would cut the agent off from the clients this card exists
for.

No param is ever ``None``, ``""``, ``[]`` or ``{}``, and neither is any
stand-in the SDK fills in: the official a2a-sdk strips empty values before
canonicalising a card for its signature, so a signed card holding one would
never verify. That holds for each param, not inside one: a nested empty
value in ``location``, such as ``{"geo": {"lat": None}}``, is carried as
given, and the official SDK's recursive stripping would break a signature
over it just the same. The one empty value on purpose is ``skills: []`` for
an agent with no capabilities; see :func:`_skills`.

Not carried, because nothing reads them: ``languages``, ``pricing_model``,
``sla``, capability ``scopes`` and the ``gjallar`` version key. They come back
when something reads them.

The npm SDK (``typescript/src/a2aCard.ts``) builds the same card from the same
config, byte for byte; both suites pin ``tests/fixtures/a2a_card_hotel.json``.
The one known exception predates this module and hits gjallar.json alike:
title-casing an id into a name, where "fish" spelled with the U+FB01
ligature is ``Fish`` here and ``FIsh`` in npm.
"""

from __future__ import annotations

from typing import Any

from gjallar.capabilities import Action, CapabilitySpec, normalize_capabilities

CARD_EXTENSION_URI = "https://gjallarai.com/a2a-ext/card/v1"
A2A_CARD_PATH = "/.well-known/agent-card.json"

# The binding and version Gjallar calls an agent with. A2A 1.0 names three
# bindings; Gjallar speaks only JSON-RPC.
_JSONRPC = "JSONRPC"
_PROTOCOL_VERSION = "1.0"
_TEXT_MODES = ("text/plain",)
_DEFAULT_VERSION = "1.0.0"


def _is_text(value: Any) -> bool:
    """A string with something in it besides whitespace."""
    return isinstance(value, str) and bool(value.strip())


def _is_empty(value: Any) -> bool:
    """What the official a2a-sdk strips before canonicalising a card."""
    return value is None or value == "" or value == [] or value == {}


def _as_list(value: Any) -> list | tuple:
    """``value`` when it is a list (or a tuple, which JSON cannot hold but a
    Python caller can pass), else nothing. The npm SDK reads arrays only."""
    return value if isinstance(value, (list, tuple)) else []


def _has_usable_id(entry: Any) -> bool:
    """Whether a declared capability names an id: a non-blank string, a dict
    whose ``id`` is one, or a declaration object (``CapabilitySpec``,
    ``Action``, the wire ``Capability``) whose ``id`` is one.

    The npm SDK has only the first two, because its declarations are plain
    objects; the objects here are the same thing in Python clothes, and
    FastAPI serves them on gjallar.json as the dicts they describe.
    """
    if isinstance(entry, str):
        return _is_text(entry)
    if isinstance(entry, dict):
        return _is_text(entry.get("id"))
    declared = isinstance(entry, (CapabilitySpec, Action)) or hasattr(entry, "model_fields")
    return declared and _is_text(getattr(entry, "id", None))


def _string_tags(tags: Any) -> list[str]:
    """The non-empty strings in ``tags``, in order; anything else is dropped."""
    return [t for t in _as_list(tags) if isinstance(t, str) and t]


def _extension_params(card: dict) -> dict:
    """The registry's fields, each only when it holds something."""
    params: dict[str, Any] = {}
    agent_id = card.get("agent_id")
    if isinstance(agent_id, str) and agent_id:
        params["agentId"] = agent_id
    industry = card.get("industry")
    if _is_text(industry):
        params["industry"] = industry.strip()
    location = card.get("location")
    if isinstance(location, dict):
        kept = {k: v for k, v in location.items() if not _is_empty(v)}
        if kept:
            params["location"] = kept
    tags = _string_tags(card.get("tags"))
    if tags:
        params["tags"] = tags
    return params


def _skills(card: dict) -> list[dict]:
    """One skill per capability, every field A2A requires filled in.

    The capabilities are normalized again because the low-level
    ``GjallarAgent(capabilities=...)`` stores what it is given; a bare string
    there is what made the SDK's earlier A2A projection answer HTTP 500. A
    field the operator left out gets a deterministic stand-in: description <-
    name, tags <- ``[id]``.

    An entry with no usable id is skipped BEFORE normalizing, because the
    normalizer raises on it (``{"id": 5}`` from an eager ``_title(5)``), and
    that turned this route into a 500 while gjallar.json still answered 200.
    The registry drops such entries too. The card never 500s over
    capabilities, whatever the value.

    No capabilities means no skills, never a skill invented for the agent
    itself. The registry reads either card and must make one record of them:
    gjallar.json with ``capabilities: []`` is sent back for fixes, so an A2A
    card that made one up would let the same agent in, through the other
    door, with a capability it never declared. ``skills: []`` is refused the
    same way (and ``gjallar verify`` warns about it).
    """
    skills = []
    declared = [c for c in _as_list(card.get("capabilities")) if _has_usable_id(c)]
    for cap in normalize_capabilities(declared):
        cap_id = cap["id"]
        name = cap.get("name") or cap_id
        skills.append(
            {
                "id": cap_id,
                "name": name,
                "description": cap.get("description") or name,
                "tags": _string_tags(cap.get("tags")) or [cap_id],
            }
        )
    return skills


def build_a2a_card(card: dict) -> dict:
    """The A2A 1.0 AgentCard for a gjallar card, as ``get_card`` returns it.

    Pure: ``card`` is not modified and every call returns new objects. The key
    order is part of the contract, because the npm SDK must produce the same
    bytes for the same config.
    """
    a2a: dict[str, Any] = {
        "name": card["name"],
        "description": card["description"],
        "supportedInterfaces": [
            {
                "url": card["endpoints"]["invoke"],
                "protocolBinding": _JSONRPC,
                "protocolVersion": _PROTOCOL_VERSION,
            }
        ],
    }
    # A2A requires both members of a provider, and the SDK has no source for
    # a url unless the operator gave one, so the default
    # ``{"organization": name}`` is not carried.
    provider = card.get("provider")
    if isinstance(provider, dict) and _is_text(provider.get("url")):
        a2a["provider"] = {
            "organization": provider.get("organization") or card["name"],
            "url": provider["url"],
        }
    a2a["version"] = card.get("version") or _DEFAULT_VERSION
    a2a["capabilities"] = {
        "streaming": False,
        "pushNotifications": False,
        "extensions": [
            {
                "uri": CARD_EXTENSION_URI,
                "description": "Gjallar registry metadata",
                "required": False,
                "params": _extension_params(card),
            }
        ],
    }
    a2a["defaultInputModes"] = list(_TEXT_MODES)
    a2a["defaultOutputModes"] = list(_TEXT_MODES)
    a2a["skills"] = _skills(card)
    return a2a


# --- the validator -------------------------------------------------------------


def _is_nonempty_list(value: Any) -> bool:
    return isinstance(value, list) and bool(value)


def _interface_problems(interfaces: Any) -> list[str]:
    if not _is_nonempty_list(interfaces):
        return ["supportedInterfaces is missing or empty"]
    problems = []
    for i, iface in enumerate(interfaces):
        if not isinstance(iface, dict):
            problems.append(f"supportedInterfaces[{i}] is not an object")
            continue
        for member in ("url", "protocolBinding", "protocolVersion"):
            if not _is_text(iface.get(member)):
                problems.append(f"supportedInterfaces[{i}] has no {member}")
    callable_by_gjallar = any(
        isinstance(iface, dict)
        and iface.get("protocolBinding") == _JSONRPC
        and isinstance(iface.get("protocolVersion"), str)
        and iface["protocolVersion"].startswith("1.")
        for iface in interfaces
    )
    if not callable_by_gjallar:
        problems.append(
            "supportedInterfaces has no JSONRPC 1.x entry, the only way Gjallar calls an agent"
        )
    return problems


def _skill_problems(skills: Any) -> list[str]:
    if not _is_nonempty_list(skills):
        return ["skills is missing or empty"]
    problems = []
    for i, skill in enumerate(skills):
        if not isinstance(skill, dict):
            problems.append(f"skills[{i}] is not an object")
            continue
        for member in ("id", "name", "description"):
            if not _is_text(skill.get(member)):
                problems.append(f"skills[{i}] has no {member}")
        if not isinstance(skill.get("tags"), list) or not any(_is_text(t) for t in skill["tags"]):
            problems.append(f"skills[{i}] has no tags")
    return problems


def a2a_card_problems(card: Any) -> list[str]:
    """Every A2A 1.0 REQUIRED field ``card`` is missing or has left empty.

    Human-readable, one problem per entry, always in the same order: ``gjallar
    verify`` prints the first. The official a2a-sdk parser does not enforce
    REQUIRED fields, so a card it parses can still be one no client can use;
    this is our own check. An empty list means none were found.
    """
    if not isinstance(card, dict):
        return ["the card is not a JSON object"]
    problems = [
        f"{field} is missing or empty"
        for field in ("name", "description", "version")
        if not _is_text(card.get(field))
    ]
    problems += _interface_problems(card.get("supportedInterfaces"))
    if not isinstance(card.get("capabilities"), dict):
        problems.append("capabilities is not an object")
    problems += [
        f"{field} is missing or empty"
        for field in ("defaultInputModes", "defaultOutputModes")
        if not _is_nonempty_list(card.get(field))
    ]
    problems += _skill_problems(card.get("skills"))
    provider = card.get("provider")
    if provider is not None and not (
        isinstance(provider, dict)
        and _is_text(provider.get("organization"))
        and _is_text(provider.get("url"))
    ):
        problems.append("provider needs both an organization and a url")
    return problems
