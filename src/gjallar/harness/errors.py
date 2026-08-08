"""Harness rejection error carrying actionable What/Why/Fix (lecture-09/10).

A guard that merely blocks is a guard the operator can't debug. ``HarnessReject``
keeps a stable machine ``reason`` (assertable in tests) alongside a human
``what``/``why``/``fix`` surface and the correlating ``request_id``.
"""

from __future__ import annotations

from dataclasses import dataclass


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
