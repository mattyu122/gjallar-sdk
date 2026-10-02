"""Which of an agent's two cards ``gjallar publish`` submits (0.32.0).

An SDK agent from 0.31.0 serves two cards for one identity: the standard A2A
1.0 card at ``/.well-known/agent-card.json`` and the Gjallar-only
``/.well-known/gjallar.json``. The registry reads either and makes one record
of both (gjallar-api since 2026-10-02), so publish submits the standard card
whenever the agent serves a complete one.

It falls back to gjallar.json because the CLI and the deployed agent are
upgraded separately. A new CLI pointed at an agent still running 0.30 would
otherwise submit a card that agent does not serve, and registration would
fail on a 404 the operator never caused. An A2A card that is served but
incomplete also falls back, when gjallar.json is there: submitting a card
``gjallar verify`` warns about, while a working one sits beside it, would
trade a registration for a principle.

When neither card can be read, the standard path is submitted anyway and the
registry's own fetch reports what is wrong with it.

``gjallar verify`` names the same URL in its "ready to publish" footer through
:func:`card_url`, so the two commands never point at different cards. The npm
SDK makes the same choice in ``typescript/src/commands/card-choice.ts``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from gjallar.a2a_card import A2A_CARD_PATH, a2a_card_problems

GJALLAR_CARD_PATH = "/.well-known/gjallar.json"
_CARD_TIMEOUT_S = 10


@dataclass(frozen=True)
class ChosenCard:
    """The card publish submits, and what it declares.

    ``capabilities`` is ``None`` when the card could not be read, or its list
    is not a list; ``reason`` then says why. A readable card that declares
    nothing has ``capabilities == []``.
    """

    url: str
    card: dict | None
    capabilities: list | None
    reason: str


def card_url(base: str, *, a2a_card_complete: bool) -> str:
    """The card URL to register ``base`` with: the standard card when the
    agent serves it complete, gjallar.json otherwise."""
    path = A2A_CARD_PATH if a2a_card_complete else GJALLAR_CARD_PATH
    return f"{base.rstrip('/')}{path}"


def card_urls(base: str) -> tuple[str, str]:
    """Both card URLs of one agent. A registration made with either is a
    registration of this agent."""
    return (
        card_url(base, a2a_card_complete=True),
        card_url(base, a2a_card_complete=False),
    )


def choose_card(base: str, *, http_get: Callable[..., object] | None = None) -> ChosenCard:
    """Read the agent's cards and pick the one to submit.

    ``http_get(url, timeout=...)`` is injectable for tests; the default is
    ``httpx.get``, looked up at call time so a patched ``httpx.get`` is used.
    """
    import httpx

    get = http_get or httpx.get
    a2a_url, legacy_url = card_urls(base)
    a2a, a2a_reason = _fetch_object(get, a2a_url)
    if a2a is not None and not a2a_card_problems(a2a):
        return _chosen(a2a_url, a2a, "skills")
    legacy, legacy_reason = _fetch_object(get, legacy_url)
    if legacy is not None:
        return _chosen(legacy_url, legacy, "capabilities")
    if a2a is not None:
        # Served but incomplete, with nothing to fall back to: the registry
        # names what is missing better than a guess made here.
        return _chosen(a2a_url, a2a, "skills")
    reason = f"{A2A_CARD_PATH}: {a2a_reason}; {GJALLAR_CARD_PATH}: {legacy_reason}"
    return ChosenCard(url=a2a_url, card=None, capabilities=None, reason=reason)


def _fetch_object(get: Callable[..., object], url: str) -> tuple[dict | None, str]:
    """``(card, "")`` for a 200 carrying a JSON object, else ``(None, reason)``."""
    import httpx

    try:
        resp = get(url, timeout=_CARD_TIMEOUT_S)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    if resp.status_code != 200:
        return None, f"HTTP {resp.status_code}"
    try:
        card = resp.json()
    except (ValueError, RecursionError) as exc:
        return None, f"invalid JSON: {exc}"
    if not isinstance(card, dict):
        return None, "card is not a JSON object"
    return card, ""


def _chosen(url: str, card: dict, member: str) -> ChosenCard:
    """A readable card and the list it declares its capabilities in.

    The A2A card lists them as ``skills``; gjallar.json as ``capabilities``,
    which in an A2A card is an object of protocol flags, not a list.
    """
    declared = card.get(member)
    if declared is None:
        return ChosenCard(url=url, card=card, capabilities=[], reason="")
    if not isinstance(declared, list):
        return ChosenCard(
            url=url, card=card, capabilities=None, reason=f"card '{member}' is not a list"
        )
    return ChosenCard(url=url, card=card, capabilities=declared, reason="")
