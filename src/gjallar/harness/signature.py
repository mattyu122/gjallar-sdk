"""SignatureGate — verify the network's invocationProof before the handler runs.

Modes:
  open   — skip verification entirely (explicit opt-out).
  warn   — verify; on failure log a warning and allow (safe rollout / dev).
  strict — verify; on failure raise HarnessReject(401).
  auto   — decided from the AGENT'S OWN CONFIG, never the caller's socket IP:
             public_url set   → strict   (a declared real deployment; fail closed)
             public_url unset → warn      (local dev; can't bind-check anyway)

Why not infer "localhost" from request.client.host? Behind a same-host reverse
proxy (nginx/Caddy/ALB/sidecar → uvicorn over loopback — the standard production
topology) the socket peer is 127.0.0.1 for ALL traffic, including remote attacks,
so an IP-based downgrade fails OPEN. The agent's own ``public_url`` is the
trustworthy signal of intent and is already required for the agentDid binding.
"""

from __future__ import annotations

import logging
import threading
import time as _time
from collections import OrderedDict

from gjallar.harness.errors import HarnessReject

logger = logging.getLogger("gjallar")


class NonceCache:
    """Bounded, TTL-evicting replay cache. Prevents the unbounded-set memory DoS
    while keeping replay rejection within the freshness window.

    NOTE: replay is blocked only within ``ttl_s`` and only within one process —
    a captured proof can be replayed after the TTL lapses, after a restart, or
    against a sibling replica, because the proof carries no *signed* freshness
    field (the outer ``created`` is unsigned, hence untrusted). A signed
    iat/exp from the producer + shared storage is the durable fix (Pillar 3,
    coordinated). This matches the rate limiter's single-replica caveat.
    """

    def __init__(self, ttl_s: int = 300, max_size: int = 100_000, clock=_time.monotonic):
        self._d: OrderedDict[str, float] = OrderedDict()
        self._ttl = max(1, ttl_s)
        self._max = max(1, max_size)
        self._clock = clock
        # Requests run concurrently in the server threadpool (server.py
        # dispatches pipeline.run via run_in_threadpool), and one SignatureGate
        # — hence one NonceCache — is shared by every request. Unsynchronized,
        # _evict's iterate-and-pop races (StopIteration -> 500 on a legitimate
        # request) and, worse, the replay check becomes a TOCTOU: N copies of
        # one captured proof arriving simultaneously all pass `in` before any
        # executes `add`. All mutation happens under this lock, and replay
        # checks must use the atomic ``add_if_absent``.
        self._mutex = threading.Lock()

    def _evict_locked(self, now: float) -> None:
        # Caller holds self._mutex.
        while self._d:
            nonce, ts = next(iter(self._d.items()))
            if now - ts > self._ttl:
                self._d.popitem(last=False)
            else:
                break

    def __contains__(self, nonce: str) -> bool:
        now = self._clock()
        with self._mutex:
            self._evict_locked(now)
            return nonce in self._d

    def add(self, nonce: str) -> None:
        now = self._clock()
        with self._mutex:
            self._add_locked(nonce, now)

    def add_if_absent(self, nonce: str) -> bool:
        """Record ``nonce`` and return True, or False if already seen.

        The single atomic step replay protection needs — check-then-add as
        two separate calls lets simultaneous replays interleave past the
        check.
        """
        now = self._clock()
        with self._mutex:
            self._evict_locked(now)
            if nonce in self._d:
                return False
            self._add_locked(nonce, now, evicted=True)
            return True

    def _add_locked(self, nonce: str, now: float, *, evicted: bool = False) -> None:
        # Caller holds self._mutex.
        if not evicted:
            self._evict_locked(now)
        self._d[nonce] = now
        self._d.move_to_end(nonce)
        while len(self._d) > self._max:
            self._d.popitem(last=False)


class SignatureGate:
    def __init__(self, cfg, agent, *, clock=_time.monotonic) -> None:
        self.cfg = cfg
        self.agent = agent
        self._nonces = NonceCache(ttl_s=cfg.nonce_cache_ttl_s)
        self._warned_unenforced = False
        # Drives the issuer-key caches (their TTLs and the refresh interval).
        self._clock = clock

    def _mode(self) -> str:
        if self.cfg.signature_mode != "auto":
            return self.cfg.signature_mode
        # Decide from the agent's own config — never the caller's IP.
        if self.cfg.public_url:
            return "strict"
        if not self._warned_unenforced:
            logger.warning(
                "[gjallar] signature_mode=auto but public_url is unset → signatures "
                "are NOT enforced (warn mode). Set public_url=... (or "
                "signature_mode='strict') to reject unsigned/forged calls in production."
            )
            self._warned_unenforced = True
        return "warn"

    def agent_did(self) -> str:
        """This agent's own did:web, from ``public_url``; "" when it is unset."""
        from gjallar.signing import _did_web_from_url

        return _did_web_from_url(self.cfg.public_url or "")

    def check_shape(self, ctx) -> bool:
        """The part of ``check`` that needs no I/O, cheap enough for the event
        loop: True when the call carries a proof still to be verified.

        False when nothing is left to verify: open mode, or warn mode letting
        through a call whose proof is missing or could never verify for this
        agent. Strict mode refuses those, as ``check`` does. A proof could
        never verify when it or its claims are not objects, its proofValue is
        not a non-empty string, its claims name another agent's DID, or its
        verificationMethod names an issuer other than the configured one
        (a proof that names none is left to the signature). The server runs
        this before a call waits for anything, so junk is shed there.
        """
        mode = self._mode()
        if mode == "open":
            return False

        from gjallar.signing import _HAS_CRYPTO

        if mode == "strict" and not _HAS_CRYPTO:
            raise HarnessReject(
                http_status=500,
                rpc_code=-32001,
                reason="crypto_missing",
                what="signature_mode='strict' but the 'cryptography' package is unavailable",
                why="strict mode must fail closed — it cannot verify proofs without crypto",
                fix="reinstall gjallar (cryptography ships as a core dependency) or set signature_mode='warn'/'open'",
                request_id=ctx.request_id,
            )

        # Strict requires public_url so the agentDid binding is meaningful — a
        # missing one yields an empty did that can never match a real proof
        # (silent self-DoS). Fail loudly with a config diagnostic instead.
        if mode == "strict" and not self.cfg.public_url:
            raise HarnessReject(
                http_status=500,
                rpc_code=-32001,
                reason="public_url_required",
                what="signature_mode='strict' requires public_url to be set",
                why="the agentDid binding derives from public_url; without it no proof can match",
                fix="pass public_url='https://your-agent.example.com' (your card's public URL)",
                request_id=ctx.request_id,
            )

        proof = (ctx.gjallar_meta or {}).get("invocationProof")
        if not proof:
            return self._fail_or_warn(
                mode,
                "missing_proof",
                "request carried no invocationProof",
                "an unsigned call may be a spoofer harvesting your LLM budget",
                "ensure the call originates from the Gjallar network, or set signature_mode='warn'/'open'",
                ctx,
            )
        problem = self._shape_problem(proof)
        if problem:
            return self._reject_proof(mode, problem, ctx)
        return True

    def _shape_problem(self, proof) -> str | None:
        """Why ``proof`` could never verify for this agent, or None."""
        if not isinstance(proof, dict):
            return "malformed proof"
        claims, signature = proof.get("claims"), proof.get("proofValue")
        if not isinstance(claims, dict) or not isinstance(signature, str) or not signature:
            return "malformed proof"
        if claims.get("agentDid") != self.agent_did():
            return "agentDid mismatch"
        method = proof.get("verificationMethod")
        if method is not None and (
            not isinstance(method, str) or method.partition("#")[0] != self.cfg.issuer_did
        ):
            return "issuer mismatch"
        return None

    def check(self, ctx) -> bool:
        """True only when an invocation proof was verified on this request.

        False when the call was let through unchecked: open mode, or warn
        mode with a missing or failing proof. A strict-mode failure raises
        HarnessReject, as it always has; the verdict changes nothing about
        what is accepted. Guarded tools read it (see gjallar.guard): an
        unverified call can still ask, but never act.
        """
        if not self.check_shape(ctx):
            return False
        mode = self._mode()
        proof = ctx.gjallar_meta["invocationProof"]

        from gjallar.signing import (
            REFRESH_REASONS,
            refresh_issuer_keys,
            resolve_issuer_keys,
            verify_invocation_proof,
        )

        try:
            keys = resolve_issuer_keys(self.cfg.issuer_did, clock=self._clock)
        except Exception as exc:  # noqa: BLE001 — strict must fail closed
            return self._fail_or_warn(
                mode,
                "issuer_unresolved",
                f"could not resolve issuer key for {self.cfg.issuer_did}: {exc}",
                "without the canonical key the proof cannot be trusted",
                "check network access to the issuer DID, or set signature_mode='warn'",
                ctx,
            )

        # The call's ids, which the proof's binding claims must equal: taskId
        # (legacy proofs, and 1.0 continuations) and messageId (1.0 proofs).
        task_id = getattr(ctx.agent_context, "task_id", "") or ""
        message_id = getattr(ctx.agent_context, "message_id", "") or ""

        def verify(trusted):
            return verify_invocation_proof(
                proof,
                message=ctx.message,
                task_id=task_id,
                agent_did=self.agent_did(),
                resolved_keys=trusted,
                seen_nonces=self._nonces,
                message_id=message_id,
            )

        res = verify(keys)
        if not res.ok and res.reason in REFRESH_REASONS:
            # Gjallar may have rotated its key since did.json was cached. A
            # key failure is refused before the nonce is recorded, so the
            # same proof can be checked again against the refreshed keys.
            fresh = refresh_issuer_keys(self.cfg.issuer_did, clock=self._clock)
            if fresh and fresh != keys:
                res = verify(fresh)
        if not res.ok:
            return self._reject_proof(mode, res.reason or "invalid_signature", ctx)
        return True

    def _reject_proof(self, mode, reason, ctx) -> bool:
        """A proof that failed a check, by the mode: refused or let through."""
        return self._fail_or_warn(
            mode,
            reason,
            f"invocationProof rejected: {reason}",
            "an attacker could self-sign with their own key, or replay a captured proof",
            "ensure the call is a genuine Gjallar invocation, or set signature_mode='warn'",
            ctx,
        )

    def _fail_or_warn(self, mode, reason, what, why, fix, ctx) -> bool:
        if mode == "warn":
            logger.warning(
                "[gjallar] signature %s (allowed in warn mode) req=%s", reason, ctx.request_id
            )
            return False
        raise HarnessReject(
            http_status=401,
            rpc_code=-32001,
            reason=reason,
            what=what,
            why=why,
            fix=fix,
            request_id=ctx.request_id,
        )
