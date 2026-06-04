"""Test client for verifying your Gjall agent locally.

Simulates the unified Gjall protocol flow (v0.4.0+) against a running
agent:

  1. Fetch agent card  (GET /.well-known/gjall.json)
                        — also serves as the canonical liveness probe
  2. Self-evaluate     (POST /a2a method=agenthub/self_evaluate)
                        — JSON-RPC -32601 is treated as PASS (optional method)
  3. Invoke            (POST /a2a method=message/send)
                        — required path

Pre-task signal is computed centrally by Gjall from the card's declared
capabilities; agents do not implement signal directly. Outcome reports are
recorded silently by Gjall. Both phases are intentionally omitted from
this client.

Usage:
    from gjall.test_client import test_agent
    results = test_agent("http://localhost:8080", message="Book a table for 4")
    # Prints pass/fail for each phase

Or from command line:
    python -m gjall.test_client http://localhost:8080 "Book a table for 4"

For a production-grade probe matching the backend's registration checks,
see ``gjall verify`` in ``gjall.cli``.
"""

from __future__ import annotations

import sys
from uuid import uuid4

import httpx


def test_agent(
    base_url: str,
    message: str = "Hello, what can you help me with?",
    *,
    verbose: bool = True,
) -> dict:
    """Run the unified Gjall protocol flow against a local agent.

    Returns a dict with pass/fail status for each phase.
    """
    base = base_url.rstrip("/")
    results: dict = {"phases": {}, "passed": True}

    def _log(phase: str, status: str, detail: str = "") -> None:
        icon = "PASS" if status == "pass" else "FAIL" if status == "fail" else "SKIP"
        results["phases"][phase] = {"status": status, "detail": detail}
        if status == "fail":
            results["passed"] = False
        if verbose:
            print(f"  [{icon}] {phase}: {detail}" if detail else f"  [{icon}] {phase}")

    if verbose:
        print(f"\nTesting Gjall agent at {base}")
        print("=" * 60)

    # ── 1. Agent Card (canonical liveness signal) ──
    try:
        resp = httpx.get(f"{base}/.well-known/gjall.json", timeout=5)
        assert resp.status_code == 200, f"HTTP {resp.status_code}"
        card = resp.json()
        assert "gjall" in card, "Missing 'gjall' field"
        assert "name" in card, "Missing 'name' field"
        assert "capabilities" in card, "Missing 'capabilities' field"
        endpoints = card.get("endpoints", {})
        assert "invoke" in endpoints, "card.endpoints.invoke is required"
        _log(
            "Agent Card",
            "pass",
            f"{card['name']} — {len(card.get('capabilities', []))} capabilities",
        )
    except Exception as e:
        _log("Agent Card", "fail", str(e))
        return results

    # ── 2. Self-evaluate (POST /a2a method=agenthub/self_evaluate) ──
    # Optional protocol method. -32601 is a valid response (means
    # "agent did not register an evaluate handler; Gjall uses default").
    try:
        eval_req = {
            "jsonrpc": "2.0",
            "id": str(uuid4()),
            "method": "agenthub/self_evaluate",
            "params": {
                "task_id": str(uuid4()),
                "message": message,
                "signal_confidence": 0.8,
            },
        }
        resp = httpx.post(f"{base}/a2a", json=eval_req, timeout=15)
        assert resp.status_code == 200, f"HTTP {resp.status_code}"
        rpc = resp.json()
        assert rpc.get("jsonrpc") == "2.0", "response missing jsonrpc=2.0"
        if "error" in rpc and rpc["error"].get("code") == -32601:
            _log(
                "Self-evaluate",
                "pass",
                "agent does not implement (optional method, default rating used)",
            )
        elif "result" in rpc:
            evaluate = rpc["result"]
            conf = evaluate.get("confidence", 0)
            can_handle = evaluate.get("can_handle", False)
            reasoning = evaluate.get("reasoning", "")
            _log(
                "Self-evaluate",
                "pass",
                (
                    f"confidence={conf}, can_handle={can_handle}, "
                    f"reason={reasoning[:60]}"
                ),
            )
        else:
            _log("Self-evaluate", "fail", f"unexpected response: {rpc!r}")
    except Exception as e:
        _log("Self-evaluate", "fail", str(e))

    # ── 3. Invoke (POST /a2a method=message/send) ──
    try:
        a2a_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "message/send",
            "params": {
                "message": {
                    "messageId": str(uuid4()),
                    "role": "user",
                    "parts": [{"kind": "text", "text": message}],
                    "kind": "message",
                },
            },
        }
        resp = httpx.post(f"{base}/a2a", json=a2a_req, timeout=30)
        assert resp.status_code == 200, f"HTTP {resp.status_code}"
        rpc = resp.json()
        assert "result" in rpc, f"JSON-RPC error: {rpc.get('error', 'unknown')}"
        artifacts = rpc["result"].get("artifacts", [])
        if artifacts:
            text = artifacts[0].get("parts", [{}])[0].get("text", "")
            preview = text[:100] + ("..." if len(text) > 100 else "")
            _log("Invoke", "pass", f"Response: {preview}")
        else:
            _log("Invoke", "fail", "No artifacts in response")
    except Exception as e:
        _log("Invoke", "fail", str(e))

    # ── Summary ──
    if verbose:
        print("=" * 60)
        total = len(results["phases"])
        passed = sum(1 for p in results["phases"].values() if p["status"] == "pass")
        print(f"  Result: {passed}/{total} phases passed")
        if results["passed"]:
            print("  Ready to register on Gjall!")
        else:
            print("  Fix failing phases before registering.")
        print()

    return results


# CLI entry point
if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m gjall.test_client <url> [message]")
        print("Example: python -m gjall.test_client http://localhost:8080 'Book a table'")
        sys.exit(1)

    url = sys.argv[1]
    msg = sys.argv[2] if len(sys.argv) > 2 else "Hello, what can you help me with?"
    result = test_agent(url, msg)
    sys.exit(0 if result["passed"] else 1)
