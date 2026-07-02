"""Run capability probes against a live agent over the real ``/a2a`` wire and
drive the capability state machine.

The harness — not the declarer — owns the ``PASSING`` transition (lecture-08/09):
a probe must actually run end-to-end and assert true. Probe outcomes carry an
actionable What/Why/Fix surface (lecture-09/10), and the report is persisted as a
durable, diffable evidence artifact (lecture-03/08).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from gjallar.capabilities import CapabilitySpec, CapabilityState


@dataclass(frozen=True)
class ProbeResult:
    id: str
    state: CapabilityState
    probe_input: str
    assertion: str
    detail: str
    what: str = ""
    why: str = ""
    fix: str = ""


@dataclass(frozen=True)
class ProbeReport:
    results: list[ProbeResult] = field(default_factory=list)
    request_id: str = ""

    @property
    def passed(self) -> bool:
        return bool(self.results) and all(
            r.state == CapabilityState.PASSING for r in self.results
        )


def _a2a_body(text: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": "probe",
        "method": "message/send",
        "params": {
            "message": {
                "messageId": "probe-1",
                "role": "user",
                "parts": [{"kind": "text", "text": text}],
                "kind": "message",
            }
        },
    }


def _extract_reply(resp: dict) -> str:
    try:
        parts = resp["result"]["artifacts"][0]["parts"]
        return "".join(p.get("text", "") for p in parts)
    except (KeyError, IndexError, TypeError):
        # Direct-shape ``{"response": ...}`` or an error envelope.
        if isinstance(resp, dict) and "response" in resp:
            return str(resp["response"])
        return json.dumps(resp)


def run_probes(
    specs: dict[str, CapabilitySpec],
    *,
    post: Callable[[dict], dict],
    request_id: str = "",
) -> ProbeReport:
    """Run each capability's probe via ``post`` (a callable taking the JSON-RPC
    body and returning the parsed JSON response) and return a :class:`ProbeReport`."""
    results: list[ProbeResult] = []
    for cap_id, spec in specs.items():
        if spec.probe is None:
            results.append(
                ProbeResult(
                    id=cap_id,
                    state=CapabilityState.UNVERIFIABLE,
                    probe_input="",
                    assertion="(none)",
                    detail="no probe declared",
                    what=f"capability {cap_id!r} declares no probe",
                    why="it can never be proven and cannot reach 'passing'",
                    fix=f"add probe=Probe(example_input=..., expect=...) to capability {cap_id!r}",
                )
            )
            continue
        reply = _extract_reply(post(_a2a_body(spec.probe.example_input)))
        ok, detail = spec.probe.expect.check(reply)
        if ok:
            results.append(
                ProbeResult(
                    id=cap_id,
                    state=CapabilityState.PASSING,
                    probe_input=spec.probe.example_input,
                    assertion=spec.probe.expect.kind,
                    detail=detail,
                )
            )
        else:
            results.append(
                ProbeResult(
                    id=cap_id,
                    state=CapabilityState.FAILING,
                    probe_input=spec.probe.example_input,
                    assertion=spec.probe.expect.kind,
                    detail=detail,
                    what=f"probe for {cap_id!r} expected: {detail}",
                    why=f"the live reply was: {reply[:200]!r}",
                    fix=f"fix the handler so {cap_id!r} satisfies its probe, or correct the probe",
                )
            )
    return ProbeReport(results=results, request_id=request_id)


def write_report(report: ProbeReport, *, root: Path | str = ".", generated_at: str) -> Path:
    """Write a durable, diffable probe-evidence artifact to
    ``<root>/.gjallar/probe_report.json``. ``generated_at`` is caller-owned
    (timestamps are passed in, not minted here)."""
    out_dir = Path(root) / ".gjallar"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "probe_report.json"
    payload = {
        "generated_at": generated_at,
        "request_id": report.request_id,
        "passed": report.passed,
        "results": [
            {
                "id": r.id,
                "state": r.state.value,
                "probe_input": r.probe_input,
                "assertion": r.assertion,
                "detail": r.detail,
                "what": r.what,
                "why": r.why,
                "fix": r.fix,
            }
            for r in report.results
        ],
    }
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    os.replace(tmp, out)
    return out
