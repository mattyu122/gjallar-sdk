"""``gjallar verify``'s A2A discovery card check (0.31.0).

Fetches ``/.well-known/agent-card.json`` and runs it through
:func:`gjallar.a2a_card.a2a_card_problems`. A card that is there, is JSON and
carries every field A2A 1.0 requires is a PASS. Anything else is a WARN, never
a FAIL: ``gjallar publish`` submits this card when it passes and falls back to
gjallar.json when it does not, so its absence costs the agent standard A2A
clients, not its place on the network.

The name must never contain ``agent card loads``: ``cmd_verify`` finds a
failed gjallar.json fetch by that substring.
"""

from __future__ import annotations

from collections.abc import Callable

from gjallar.a2a_card import A2A_CARD_PATH, a2a_card_problems

N_A2A_CARD = "A2A discovery card"

MISSING_HINT = "not served (404): standard A2A clients cannot discover this agent"


def a2a_card_verdict(
    base: str,
    *,
    timeout: float,
    http_get: Callable[..., object] | None = None,
) -> tuple[str, str]:
    """Fetch the A2A card and map what came back to a ``(status, detail)``.

    ``timeout`` is the caller's card budget, so both cards get the same one.
    ``http_get(url, timeout=...)`` is injectable for tests; the default is
    ``httpx.get``, looked up at call time so a patched ``httpx.get`` is used.
    """
    import httpx

    get = http_get or httpx.get
    try:
        response = get(f"{base.rstrip('/')}{A2A_CARD_PATH}", timeout=timeout)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        return "WARN", f"{type(exc).__name__}: {exc}"
    status = response.status_code
    if status == 404:
        return "WARN", MISSING_HINT
    if status != 200:
        return "WARN", f"status {status}"
    try:
        card = response.json()
    except (ValueError, RecursionError) as exc:
        return "WARN", f"invalid JSON: {exc}"
    problems = a2a_card_problems(card)
    if not problems:
        return "PASS", ""
    more = len(problems) - 1
    return "WARN", problems[0] + (f" (and {more} more)" if more else "")
