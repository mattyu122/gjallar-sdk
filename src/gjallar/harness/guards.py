"""The harness guards: ordered, individually-overridable layers around the
handler. Cheap rejects (size) run before expensive ones (signature/handler) so
forged or oversized floods are shed before they cost anything.
"""

from __future__ import annotations

import threading
import time as _time
from collections import OrderedDict, deque

from gjallar.harness import GuardContext, HarnessConfig, _parse_rate
from gjallar.harness.errors import HarnessReject

# Hard cap on distinct rate-limit buckets so a flood of distinct client IPs
# cannot grow the tracking dict without bound (LRU-evicted past this).
_MAX_RATE_KEYS = 10_000


class SizeLimitGuard:
    def __init__(self, cfg: HarnessConfig) -> None:
        self.cfg = cfg

    def check(self, ctx: GuardContext) -> None:
        cap = self.cfg.max_message_bytes
        if cap is None:
            return
        size = len(ctx.message.encode("utf-8"))
        if size > cap:
            raise HarnessReject(
                http_status=413,
                rpc_code=-32002,
                reason="message_too_large",
                what=f"message is {size} bytes, limit is {cap}",
                why="oversized payloads are a memory/cost DoS vector",
                fix=f"shorten the message or raise serve(max_message_bytes=...) above {size}",
                request_id=ctx.request_id,
            )


class RateLimitGuard:
    """In-process sliding-window limiter keyed on the **client IP** — never the
    contextId, which is unsigned and attacker-controlled: rotating it would mint
    a fresh bucket per request and bypass the limit entirely. The bucket dict is
    LRU-bounded so a flood of distinct source IPs can't grow memory without
    bound. Single replica only — distributed limiting is Pillar 3. (Behind a
    reverse proxy all callers collapse to the proxy IP; the legitimate network
    caller is a single source, so that is acceptable — raise rate_limit if your
    proxy fans many real clients into one agent.)"""

    def __init__(
        self,
        cfg: HarnessConfig,
        clock=_time.monotonic,
        max_keys: int = _MAX_RATE_KEYS,
    ) -> None:
        self.cfg = cfg
        self._clock = clock
        self._max_keys = max(1, max_keys)
        self._hits: OrderedDict[str, deque] = OrderedDict()
        # Requests run concurrently in the server threadpool (server.py
        # dispatches pipeline.run via run_in_threadpool), so the compound
        # get→mutate→evict sequence below needs a lock to count correctly.
        self._mutex = threading.Lock()
        if cfg.rate_limit:
            self._limit, self._window = _parse_rate(cfg.rate_limit)
        else:
            self._limit, self._window = 0, 0.0

    def _key(self, ctx: GuardContext) -> str:
        return f"ip:{ctx.client_ip or 'unknown'}"

    def check(self, ctx: GuardContext) -> None:
        if not self.cfg.rate_limit:
            return
        now = self._clock()
        key = self._key(ctx)
        with self._mutex:
            dq = self._hits.get(key)
            if dq is None:
                dq = deque()
            self._hits[key] = dq
            self._hits.move_to_end(key)  # mark recently used (LRU)
            while dq and now - dq[0] > self._window:
                dq.popleft()
            if len(dq) >= self._limit:
                raise HarnessReject(
                    http_status=429,
                    rpc_code=-32003,
                    reason="rate_limited",
                    what=f"more than {self._limit} calls per {int(self._window)}s from {key}",
                    why="protects the agent's LLM budget from request floods",
                    fix="slow down, or raise serve(rate_limit=...) / set rate_limit=None to disable",
                    request_id=ctx.request_id,
                )
            dq.append(now)
            # Bound the key space: evict the least-recently-used bucket past the cap.
            while len(self._hits) > self._max_keys:
                self._hits.popitem(last=False)


class InputGuard:
    def __init__(self, cfg: HarnessConfig) -> None:
        self.cfg = cfg

    def apply(self, ctx: GuardContext) -> str:
        msg = ctx.message
        for validator in self.cfg.input_validators:
            msg = validator(msg)
        return msg


class OutputGuard:
    def __init__(self, cfg: HarnessConfig) -> None:
        self.cfg = cfg

    def apply(self, reply: str) -> str:
        return self._filter(reply)

    def _filter(self, reply: str) -> str:
        for f in self.cfg.output_filters:
            reply = f(reply)
        cap = self.cfg.max_output_bytes
        if cap is not None:
            encoded = reply.encode("utf-8")
            if len(encoded) > cap:
                reply = encoded[:cap].decode("utf-8", errors="ignore")
        return reply
