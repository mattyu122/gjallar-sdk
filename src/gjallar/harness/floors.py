"""The network floors: limits an agent must admit so Gjallar's calls get through.

Gjallar holds an agent to account for every call it refuses, and exempts a
429 or 413 only when its own records show the call was past one of these
floors. A limit set below a floor therefore refuses calls that count against
the agent. The app factory warns about each one; it never refuses to start,
because the limit is the operator's to choose.

The lines are pinned by tests/vectors/network_floors.json and are
byte-identical in the npm SDK, so they name no language's parameter syntax.
"""

from __future__ import annotations

from gjallar.harness import HarnessConfig, _parse_rate

NETWORK_FLOOR_RATE_PER_MIN = 60
NETWORK_FLOOR_MESSAGE_BYTES = 262_144
NETWORK_FLOOR_BODY_BYTES = 1_048_576


def _rate_floor(window_s: int) -> int:
    """The fewest calls a window must admit. Gjallar may send its whole
    per-minute floor at once, so a window shorter than a minute still has to
    admit all of it."""
    return NETWORK_FLOOR_RATE_PER_MIN * max(60, window_s) // 60


def _rate_problem(spec: str) -> str | None:
    count, window_s = _parse_rate(spec)
    needed = _rate_floor(int(window_s))
    if count >= needed:
        return None
    unit = spec.partition("/")[2].strip()
    return (
        f"the rate limit '{spec}' is below the Gjallar network floor of "
        f"{NETWORK_FLOOR_RATE_PER_MIN} calls in any 60 seconds: calls from Gjallar past it "
        f"are refused with 429. Use at least '{needed}/{unit}', or turn the limit off."
    )


def network_floor_problems(cfg: HarnessConfig) -> list[str]:
    """One line per limit in *cfg* below its network floor, body then message
    then rate; empty when every limit admits what Gjallar may send. A limit
    that is off (``None``) never falls short."""
    problems = []
    if cfg.max_body_bytes is not None and cfg.max_body_bytes < NETWORK_FLOOR_BODY_BYTES:
        problems.append(
            f"the request body limit of {cfg.max_body_bytes} bytes is below the Gjallar "
            f"network floor of {NETWORK_FLOOR_BODY_BYTES} bytes: larger requests from Gjallar "
            f"are refused with 413. Use at least {NETWORK_FLOOR_BODY_BYTES}, or turn the "
            "limit off."
        )
    if cfg.max_message_bytes is not None and cfg.max_message_bytes < NETWORK_FLOOR_MESSAGE_BYTES:
        problems.append(
            f"the message size limit of {cfg.max_message_bytes} bytes is below the Gjallar "
            f"network floor of {NETWORK_FLOOR_MESSAGE_BYTES} bytes: longer messages from "
            f"Gjallar are refused with 413. Use at least {NETWORK_FLOOR_MESSAGE_BYTES}, or "
            "turn the limit off."
        )
    if cfg.rate_limit:
        rate = _rate_problem(cfg.rate_limit)
        if rate is not None:
            problems.append(rate)
    return problems
