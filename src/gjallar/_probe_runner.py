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


def _guard_rejection(resp: dict) -> dict | None:
    """Detect a harness-guard rejection envelope so the probe report can say
    "the guard rejected the probe" instead of diffing the error JSON against
    the expected reply (a baffling failure: 'expected to contain confirm' vs
    a -32001 envelope). Matters most for the signature gate: probes are
    UNSIGNED (only the Gjallar network holds the issuer key), so an agent in
    strict mode 401-rejects every probe before its handler runs."""
    if not isinstance(resp, dict):
        return None
    err = resp.get("error")
    if isinstance(err, dict):
        # JSON-RPC envelope from /a2a: error.data carries reason/why/fix.
        data = err.get("data") if isinstance(err.get("data"), dict) else {}
        if data.get("reason"):
            return {
                "reason": str(data["reason"]),
                "what": str(err.get("message", "")),
                "why": str(data.get("why", "")),
                "fix": str(data.get("fix", "")),
            }
    elif err is not None and resp.get("reason"):
        # Direct-shape guard envelope: {"error", "reason", "why", "fix"}.
        return {
            "reason": str(resp["reason"]),
            "what": str(err),
            "why": str(resp.get("why", "")),
            "fix": str(resp.get("fix", "")),
        }
    return None


def _guard_probe_result(cap_id: str, spec: CapabilitySpec, guard: dict) -> ProbeResult:
    """FAILING result for a probe the harness guard rejected — the handler
    never ran, so the What/Why/Fix must point at the guard, not the handler."""
    if guard["reason"] == "missing_proof":
        fix = (
            "the agent enforces signatures (strict mode) and these probes "
            "are unsigned — probe BEFORE enabling strict, probe in-process "
            "via agent.verify_capabilities(post=...) against create_app(), "
            "or temporarily set signature_mode='warn'"
        )
    else:
        fix = guard["fix"] or (
            f"resolve the {guard['reason']} rejection, then re-run the probe"
        )
    return ProbeResult(
        id=cap_id,
        state=CapabilityState.FAILING,
        probe_input=spec.probe.example_input,
        assertion=spec.probe.expect.kind,
        detail=f"harness guard rejected the probe ({guard['reason']})",
        what=(
            f"probe for {cap_id!r} was rejected by the agent's "
            f"{guard['reason']} guard — the handler never ran"
        ),
        why=guard["why"] or guard["what"]
        or "the guard pipeline rejected the request before the handler",
        fix=fix,
    )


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
        resp = post(_a2a_body(spec.probe.example_input))
        guard = _guard_rejection(resp)
        if guard is not None:
            results.append(_guard_probe_result(cap_id, spec, guard))
            continue
        reply = _extract_reply(resp)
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
