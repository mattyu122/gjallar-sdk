"""The harness guards: ordered, individually-overridable layers around the
handler. Cheap rejects (size) run before expensive ones (signature/handler) so
forged or oversized floods are shed before they cost anything.
"""

from __future__ import annotations

import re
import threading
import time as _time
from collections import OrderedDict, deque
from dataclasses import dataclass

from gjallar.harness import GuardContext, HarnessConfig, _parse_rate
from gjallar.harness.errors import EmptyReply, HarnessReject

# Hard cap on distinct rate-limit buckets so a flood of distinct client IPs
# cannot grow the tracking dict without bound (LRU-evicted past this).
_MAX_RATE_KEYS = 10_000

_LONE_SURROGATE = re.compile("[\ud800-\udfff]")

# The buckets a call is charged to, each at ``rate_limit``: the caller's IP,
# or Gjallar's own two for a call whose invocation proof verified. A 429 names
# its bucket in ``data.bucket``.
IP_BUCKET = "ip"
GJALLAR_TASK_BUCKET = "gjallar:task"
GJALLAR_EVAL_BUCKET = "gjallar:eval"


@dataclass(frozen=True)
class RateLimited(HarnessReject):
    """The rate guard's 429, naming the bucket the call was charged to."""

    bucket: str = IP_BUCKET


class SizeLimitGuard:
    def __init__(self, cfg: HarnessConfig) -> None:
        self.cfg = cfg

    def check(self, ctx: GuardContext) -> None:
        cap = self.cfg.max_message_bytes
        if cap is None:
            return
        # surrogatepass: a lone surrogate costs the three bytes U+FFFD does, as
        # in the npm SDK, instead of failing the call.
        size = len(ctx.message.encode("utf-8", errors="surrogatepass"))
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
    a fresh bucket per request and bypass the limit entirely. A call whose
    invocation proof verified is Gjallar's, and is charged to Gjallar's own
    bucket for its kind instead, so a flood from an address Gjallar shares
    (a proxy, a NAT) cannot lock Gjallar out. The bucket dict is LRU-bounded
    so a flood of distinct source IPs can't grow memory without bound. Single
    replica only — distributed limiting is Pillar 3. (Behind a reverse proxy
    all unsigned callers collapse to the proxy IP — raise rate_limit if your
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

    def _key(self, ctx: GuardContext, bucket: str) -> str:
        if bucket == IP_BUCKET:
            return f"ip:{ctx.client_ip or 'unknown'}"
        return bucket

    def check(self, ctx: GuardContext, bucket: str = IP_BUCKET) -> None:
        """Charge the call to ``bucket``, or raise ``RateLimited`` naming it."""
        if not self.cfg.rate_limit:
            return
        now = self._clock()
        key = self._key(ctx, bucket)
        with self._mutex:
            dq = self._hits.get(key)
            if dq is None:
                dq = deque()
            self._hits[key] = dq
            self._hits.move_to_end(key)  # mark recently used (LRU)
            while dq and now - dq[0] > self._window:
                dq.popleft()
            if len(dq) >= self._limit:
                raise RateLimited(
                    http_status=429,
                    rpc_code=-32003,
                    reason="rate_limited",
                    what=f"more than {self._limit} calls per {int(self._window)}s from {key}",
                    why="protects the agent's LLM budget from request floods",
                    fix="slow down, or raise serve(rate_limit=...) / set rate_limit=None to disable",
                    request_id=ctx.request_id,
                    bucket=bucket,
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
        """The reply as filtered and capped; raises ``EmptyReply`` when nothing
        but whitespace is left, which is a failed answer, not a quiet one."""
        reply = self._filter(reply)
        if not reply or reply.isspace():
            raise EmptyReply("the reply was blank after the output filters and the cap")
        return reply

    def _filter(self, reply: str) -> str:
        for f in self.cfg.output_filters:
            reply = f(reply)
        # The wire carries UTF-8, which has no lone surrogate: what a JSON
        # escape or a surrogateescape decode left in the text becomes U+FFFD
        # before the cap counts bytes, as in the npm SDK.
        reply = _LONE_SURROGATE.sub("\ufffd", reply)
        cap = self.cfg.max_output_bytes
        if cap is not None:
            encoded = reply.encode("utf-8")
            if len(encoded) > cap:
                reply = encoded[:cap].decode("utf-8", errors="ignore")
        return reply
