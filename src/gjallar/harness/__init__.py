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

from gjallar import guard, needs
from gjallar.harness.task_health import TaskHealth
from gjallar.notice import check_notice, notice_text, with_notice

_RATE_UNIT_SECONDS = {
    "sec": 1,
    "second": 1,
    "min": 60,
    "minute": 60,
    "hour": 3600,
    "day": 86400,
}


def _parse_rate(spec: str) -> tuple[int, float]:
    """Parse a ``"<n>/<unit>"`` rate spec into ``(count, window_seconds)``.

    Raises ``ValueError`` naming the accepted grammar — an unknown unit must
    never fall back to a default window, because a silently mis-read spec is a
    silently weakened security guard ('10/day' quietly becoming 10/minute)."""
    n, sep, unit = spec.partition("/")
    unit = unit.strip()
    if not sep or unit not in _RATE_UNIT_SECONDS:
        raise ValueError(
            f"invalid rate_limit {spec!r}: expected '<n>/<unit>' with unit one of "
            f"{sorted(set(_RATE_UNIT_SECONDS))} (e.g. '60/min', '1000/day')"
        )
    try:
        count = int(n)
    except ValueError:
        raise ValueError(
            f"invalid rate_limit {spec!r}: {n.strip()!r} is not an integer count "
            "(expected e.g. '60/min')"
        ) from None
    if count <= 0:
        raise ValueError(f"invalid rate_limit {spec!r}: count must be positive")
    return count, float(_RATE_UNIT_SECONDS[unit])


@dataclass(frozen=True)
class HarnessConfig:
    """Tunable, secure-by-default policy for the harness pipeline.

    ``signature_mode`` ``"auto"`` resolves from THIS AGENT'S OWN CONFIG, not
    from the caller's address: ``public_url`` set → ``strict`` (a declared
    deployment, fail-closed); ``public_url`` unset → ``warn`` (local dev, with
    a one-time "signatures NOT enforced" log). An IP-based localhost rule was
    rejected because behind a same-host reverse proxy every peer address is
    127.0.0.1, so it would fail open in exactly the production topology it was
    meant to protect. See ``harness/signature.py``. Pass ``"open"`` to disable
    verification entirely.
    """

    max_body_bytes: int | None = 1_048_576  # 1 MB hard cap on the raw HTTP body
    max_message_bytes: int | None = 262_144  # 256 KB on the extracted message; None disables
    rate_limit: str | None = "60/min"  # "<n>/<sec|min|hour>"; None disables
    signature_mode: str = "auto"  # auto | open | warn | strict
    issuer_did: str = "did:web:gjallarai.com"
    input_validators: list[Callable[[str], str]] = field(default_factory=list)
    output_filters: list[Callable[[str], str]] = field(default_factory=list)
    max_output_bytes: int | None = 65_536
    nonce_cache_ttl_s: int = 300
    public_url: str | None = None  # the agent's public URL; required for signature_mode='strict'
    auto_recall: bool = True  # auto-inject consented cross-session memory (L3) into the message
    # Let ANY model say what it needs with no tool wired: the instruction is
    # appended to the customer's message and a GJALLAR_NEED line in the reply
    # ends the invocation asking for it (see gjallar.needs). None leaves the
    # choice to the entrypoint: serve()/build_agent()/define_agent() turn it on;
    # GjallarAgent used directly leaves it off, because it changes the message
    # an existing handler sees. True or False decides everywhere. (A False
    # default here once switched the simple API's protocol off whenever a
    # harness was passed for any other setting.)
    auto_needs: bool | None = None
    # Decline Gjallar's "can you do this?" while this agent's recent tasks keep
    # failing (see gjallar.harness.task_health). None switches it off.
    task_health: TaskHealth | None = field(default_factory=TaskHealth)
    # Say above each task's message that it comes from Gjallar and that the
    # rules the developer gave for Gjallar messages apply (see gjallar.notice).
    # True is the SDK's wording, a string the developer's own, False none.
    # None leaves it to the entrypoint, as auto_needs: serve()/build_agent()/
    # define_agent() turn it on; GjallarAgent used directly leaves it off.
    # Last, so a positional HarnessConfig(...) keeps its meaning.
    gjallar_notice: bool | str | None = None

    def __post_init__(self) -> None:
        check_notice(self.gjallar_notice)
        # Fail at construction, not first request: a typo'd rate spec would
        # otherwise surface as a per-request 500 that never mentions
        # rate_limit, and a scheme-less public_url would flip auto→strict
        # while deriving an EMPTY agentDid — strict mode then rejects every
        # legitimate proof with a misleading 'agentDid mismatch' (self-DoS).
        if self.rate_limit:
            _parse_rate(self.rate_limit)
        if self.public_url:
            from urllib.parse import urlparse

            p = urlparse(self.public_url)
            if p.scheme not in ("http", "https") or not p.hostname:
                raise ValueError(
                    f"invalid public_url {self.public_url!r}: must be an absolute "
                    "http(s) URL (e.g. 'https://your-agent.example.com') — the "
                    "signature agentDid binding derives from its hostname"
                )
        if self.task_health is not None and not isinstance(self.task_health, TaskHealth):
            raise TypeError("invalid task_health: expected a TaskHealth or None")


@dataclass
class GuardContext:
    """Per-invocation context handed to each guard. ``message`` is mutated in
    place by ``InputGuard``; ``ctx`` may be ``None`` for guard unit tests."""

    message: str
    agent_context: Any
    client_ip: str
    gjallar_meta: dict
    request_id: str


def routes_to_evaluator(agent, is_eval: bool) -> bool:
    """Whether Gjallar's question goes to the agent's eval handler.

    The one rule the pipeline routes by and the server picks the question's
    slots by (``server._dispatch_limiter``). If the two ever disagreed, a
    handler that is not thread-safe could answer a question from the
    evaluator's slots while it runs a task.
    """
    return is_eval and agent._eval_handler is not None


def compose(agent, cfg: HarnessConfig, *, clock: Callable[[], float] | None = None):
    """Build the ordered guard pipeline bound to an agent + config.

    Returns an object exposing ``run(message, ctx, client_ip, gjallar_meta,
    request_id, is_eval) -> str`` that raises
    :class:`gjallar.harness.errors.HarnessReject` on a guard failure and applies
    graceful fallback if the handler raises. ``clock`` replaces the monotonic
    clock task health reads, for tests.
    """
    from gjallar.harness.errors import HarnessReject
    from gjallar.harness.guards import (
        InputGuard,
        OutputGuard,
        RateLimitGuard,
        SizeLimitGuard,
    )
    from gjallar.harness.signature import SignatureGate
    from gjallar.harness.task_health import TaskHealthMonitor, answer_while_tripped

    size = SizeLimitGuard(cfg)
    rate = RateLimitGuard(cfg)
    sig = SignatureGate(cfg, agent)
    inp = InputGuard(cfg)
    out = OutputGuard(cfg)
    health = (
        TaskHealthMonitor(cfg.task_health, clock=clock) if cfg.task_health is not None else None
    )

    class _Pipeline:
        def check_cheap(
            self,
            *,
            message,
            ctx,
            client_ip,
            gjallar_meta,
            request_id,
        ) -> None:
            """Size + rate guards only — microsecond-cheap, lock-based, and
            safe to call on the event loop.

            The server runs this INLINE before parking the request in the
            handler threadpool's limiter queue. Run inside the thread instead,
            these rejects would queue (buffered body and all) behind saturated
            long-running handler slots — the flood the rate limiter exists to
            shed would instead accumulate unboundedly in the limiter's FIFO."""
            guard_ctx = GuardContext(
                message=message,
                agent_context=ctx,
                client_ip=client_ip,
                gjallar_meta=gjallar_meta,
                request_id=request_id,
            )
            size.check(guard_ctx)
            rate.check(guard_ctx)

        def run(
            self,
            *,
            message,
            ctx,
            client_ip,
            gjallar_meta,
            request_id,
            is_eval,
            skip_cheap_guards=False,
        ):
            guard_ctx = GuardContext(
                message=message,
                agent_context=ctx,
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
            # completed task. ``skip_cheap_guards=True`` is for callers that
            # already ran ``check_cheap`` inline (the server) — the rate guard
            # counts each check, so running it twice would double-bill the IP.
            if not skip_cheap_guards:
                size.check(guard_ctx)
                rate.check(guard_ctx)
            # Whether the proof was verified decides whether a guarded tool
            # may act, and whether a consent receipt is even looked at.
            guard._admit(
                sig.check(guard_ctx),
                gjallar_meta,
                issuer_did=cfg.issuer_did,
                agent_did=sig.agent_did(),
            )
            # Task health: while this agent's recent tasks keep failing, the
            # question is answered here — the decline, or RecentTasksFailed for
            # registration's probe — and reaches neither eval_llm nor the handler.
            # It is answered before input validators run, on the text as it came
            # off the wire: the answer uses none of the text but the probe word,
            # and a validator that raised, hid the probe or rewrote a question
            # into it would turn the decline into an error, which Gjallar reads
            # as "yes".
            if is_eval and health is not None and health.declining():
                return answer_while_tripped(message)
            guard_ctx.message = inp.apply(guard_ctx)
            # Automatic cross-session memory (L3): when the network granted
            # recall (the customer consented), retrieve the relevant past memory
            # and prepend it so the agent "just knows" — no history.recall() call
            # in the handler. Skipped for eval probes (routing-only, not a real
            # customer turn) and best-effort (a recall failure never breaks it).
            if cfg.auto_recall and not is_eval:
                from gjallar import history

                block = history.recall_context(guard_ctx.message)
                if block:
                    guard_ctx.message = f"{block}\n\n{guard_ctx.message}"
            # Who sent it, first of all: above the recalled memory too. Not on
            # an eval probe, which carries its own instructions.
            notice = notice_text(cfg.gjallar_notice)
            if notice and not is_eval:
                guard_ctx.message = with_notice(guard_ctx.message, notice)
            # The text protocol: any model, no tool wired. Not on an eval
            # probe, which is routing-only and must never ask for anything.
            text_protocol = bool(cfg.auto_needs) and not is_eval
            if text_protocol:
                guard_ctx.message = needs.with_instruction(guard_ctx.message)
            if is_eval:
                answer = (
                    agent.handle_eval_invoke
                    if routes_to_evaluator(agent, is_eval)
                    else agent.handle_invoke
                )
                return self._finish(answer(guard_ctx.message, ctx), text_protocol)
            return self._run_task(guard_ctx.message, ctx, text_protocol)

        def _run_task(self, message, ctx, text_protocol):
            """Run a task, telling task health how it went."""
            if health is None:
                return self._finish(agent.handle_invoke(message, ctx), text_protocol)
            started_at = health.now()
            try:
                result = self._finish(agent.handle_invoke(message, ctx), text_protocol)
            except HarnessReject:
                raise
            except Exception as exc:
                health.failed(
                    started_at=started_at,
                    conversation=str(getattr(ctx, "context_id", "") or ""),
                    error=type(exc).__name__,
                )
                raise
            health.succeeded(started_at=started_at)
            return result

        def _finish(self, reply, text_protocol):
            # A need is not a reply to filter or cap — it was bounded when it
            # was built — and one recorded through the tool form outranks
            # whatever the model wrote after calling it.
            candidate = reply if isinstance(reply, needs.NeedInput) else None
            if candidate is None and text_protocol:
                # Parse before reading the record: a malformed marker must not
                # hide behind a previously valid recorded tool call.
                candidate = needs.parse_marked(reply)
            if candidate is not None:
                # Only a newly constructed need actually returned by the handler
                # can repair a swallowed validation error; stale values cannot.
                needs.clear_recorded_error(candidate)
            recorded = needs.take_recorded()
            if recorded is not None:
                return recorded
            if candidate is not None:
                return candidate
            return out.apply(reply)

    return _Pipeline()
