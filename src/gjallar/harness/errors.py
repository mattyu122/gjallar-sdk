"""Harness rejection error carrying actionable What/Why/Fix (lecture-09/10).

A guard that merely blocks is a guard the operator can't debug. ``HarnessReject``
keeps a stable machine ``reason`` (assertable in tests) alongside a human
``what``/``why``/``fix`` surface and the correlating ``request_id``.

Only the SDK's own guards (size, rate, signature) answer with
``HarnessReject``'s status and code. Whatever the agent's own code refuses or
fails to answer leaves as JSON-RPC ``-32000``: Gjallar treats every agent as an
untrusted third party, so nothing an agent raises may pass for a guard's
refusal and keep a failed turn from counting. Neither class below subclasses
``HarnessReject``, or it would leave through that branch with the author's
status.
"""

from __future__ import annotations

from dataclasses import dataclass

AGENT_REFUSAL_RPC_CODE = -32000
EMPTY_REPLY_CLASS = "EmptyReply"


@dataclass(frozen=True)
class HarnessReject(Exception):
    http_status: int
    rpc_code: int
    reason: str  # stable machine code, e.g. "untrusted_issuer_key"
    what: str
    why: str
    fix: str
    request_id: str = ""

    def __str__(self) -> str:
        return f"{self.reason}: {self.what} (why: {self.why}; fix: {self.fix})"


@dataclass(frozen=True)
class AgentRefusal(Exception):
    """A ``HarnessReject`` the agent's own code raised: an input validator,
    the handler, an output filter or the eval handler. It keeps the author's
    what/why/fix and drops the status and code."""

    reason: str
    what: str
    why: str
    fix: str
    request_id: str

    @classmethod
    def of(cls, reject: HarnessReject, request_id: str) -> AgentRefusal:
        """The refusal ``reject`` stands for, under this call's request id."""
        return cls(reject.reason, reject.what, reject.why, reject.fix, request_id)

    def __str__(self) -> str:
        return f"{self.reason}: {self.what} (why: {self.why}; fix: {self.fix})"


class EmptyReply(Exception):
    """The agent's reply was blank once the output filters and the cap ran."""
