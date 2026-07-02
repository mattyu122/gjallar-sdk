"""Composable harness middleware: secure defaults + escape hatches.

The harness wraps the user's handler with an ordered guard pipeline
(``Size → Rate → Signature → Input → handler → Output``). Every layer is
individually overridable/disable-able via :class:`HarnessConfig`. Nothing here
changes the wire/card shape.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class HarnessConfig:
    """Tunable, secure-by-default policy for the harness pipeline.

    ``signature_mode`` ``"auto"`` resolves to ``strict`` for remote callers and
    ``warn`` on localhost, so ``gjallar dev`` stays frictionless while real
    deployments are protected. Pass ``"open"`` to disable verification entirely.
    """

    max_body_bytes: int | None = 1_048_576  # 1 MB hard cap on the raw HTTP body
    max_message_bytes: int | None = 262_144  # 256 KB on the extracted message; None disables
    rate_limit: str | None = "60/min"  # "<n>/<sec|min|hour>"; None disables
    signature_mode: str = "auto"  # auto | open | warn | strict
    issuer_did: str = "did:web:gjallar.io"
    input_validators: list[Callable[[str], str]] = field(default_factory=list)
    output_filters: list[Callable[[str], str]] = field(default_factory=list)
    max_output_bytes: int | None = 65_536
    nonce_cache_ttl_s: int = 300
    public_url: str | None = None  # the agent's public URL; required for signature_mode='strict'
    auto_recall: bool = True  # auto-inject consented cross-session memory (L3) into the message


@dataclass
class GuardContext:
    """Per-invocation context handed to each guard. ``message`` is mutated in
    place by ``InputGuard``; ``session`` may be ``None`` for guard unit tests."""

    message: str
    session: Any
    client_ip: str
    gjallar_meta: dict
    request_id: str


def compose(agent, cfg: HarnessConfig):
    """Build the ordered guard pipeline bound to an agent + config.

    Returns an object exposing ``run(message, session, client_ip, gjallar_meta,
    request_id, is_eval) -> str`` that raises
    :class:`gjallar.harness.errors.HarnessReject` on a guard failure and applies
    graceful fallback if the handler raises.
    """
    from gjallar.harness.guards import (
        InputGuard,
        OutputGuard,
        RateLimitGuard,
        SizeLimitGuard,
    )
    from gjallar.harness.signature import SignatureGate

    size = SizeLimitGuard(cfg)
    rate = RateLimitGuard(cfg)
    sig = SignatureGate(cfg, agent)
    inp = InputGuard(cfg)
    out = OutputGuard(cfg)

    class _Pipeline:
        def run(
            self, *, message, session, client_ip, gjallar_meta, request_id, is_eval,
        ):
            ctx = GuardContext(
                message=message,
                session=session,
                client_ip=client_ip,
                gjallar_meta=gjallar_meta,
                request_id=request_id,
            )
            # Cheap rejects first, then crypto, before any handler/LLM cost. A
            # guard raises HarnessReject, which the server maps to a what/why/fix
            # envelope. Handler exceptions are NOT swallowed here — they
            # propagate to the server's existing sanitized error handling
            # (class name only, no payload leakage), which correctly signals
            # failure to the orchestrator instead of masquerading a crash as a
            # completed task.
            size.check(ctx)
            rate.check(ctx)
            sig.check(ctx)
            ctx.message = inp.apply(ctx)
            # Automatic cross-session memory (L3): when the network granted
            # recall (the customer consented), retrieve the relevant past memory
            # and prepend it so the agent "just knows" — no history.recall() call
            # in the handler. Skipped for eval probes (routing-only, not a real
            # customer turn) and best-effort (a recall failure never breaks it).
            if cfg.auto_recall and not is_eval:
                from gjallar import history

                block = history.recall_context(ctx.message)
                if block:
                    ctx.message = f"{block}\n\n{ctx.message}"
            if is_eval and agent._eval_handler is not None:
                reply = agent.handle_eval_invoke(ctx.message, session)
            else:
                reply = agent.handle_invoke(ctx.message, session)
            return out.apply(reply)

    return _Pipeline()
