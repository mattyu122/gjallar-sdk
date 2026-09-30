"""Test client for verifying your Gjallar agent locally.

Simulates the unified Gjallar protocol flow (v0.4.0+) against a running
agent:

  1. Fetch agent card  (GET /.well-known/gjallar.json)
                        — also serves as the canonical liveness probe
  2. Invoke            (POST /a2a method=SendMessage; message/send on -32601)
                        — required path

Candidate selection is computed centrally by Gjallar, by ranking the
published card; agents do not implement a pre-filter step. Outcome reports
are recorded silently by Gjallar. Neither is exercised by this client.

Usage:
    from gjallar import check_agent
    results = check_agent("http://localhost:8080", message="Book a table for 4")
    # Prints pass/fail for each phase

``test_agent`` is the original name and still works — it is the same
function object. Prefer ``check_agent`` in new code: a ``test_``-prefixed
public helper is indistinguishable from a pytest test function, and this
one takes a required argument pytest then tries (and fails) to supply as a
fixture. See the ``__test__`` note below the definition.

Or from command line:
    python -m gjallar.test_client http://localhost:8080 "Book a table for 4"

For a production-grade probe matching the backend's registration checks,
see ``gjallar verify`` in ``gjallar.cli``.
"""

from __future__ import annotations

import sys
from uuid import uuid4

import httpx

from gjallar import a2a_wire


def check_agent(
    base_url: str,
    message: str = "Hello, what can you help me with?",
    *,
    verbose: bool = True,
) -> dict:
    """Run the unified Gjallar protocol flow against a local agent.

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
        print(f"\nTesting Gjallar agent at {base}")
        print("=" * 60)

    # ── 1. Agent Card (canonical liveness signal) ──
    try:
        resp = httpx.get(f"{base}/.well-known/gjallar.json", timeout=5)
        assert resp.status_code == 200, f"HTTP {resp.status_code}"
        card = resp.json()
        assert "gjallar" in card, "Missing 'gjallar' field"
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

    # ── 2. Invoke (POST /a2a method=SendMessage) ──
    try:
        # Built by ``a2a_wire`` rather than by hand, so what this smoke test
        # proves is the wire the network actually speaks: ``SendMessage``
        # first, and the legacy ``message/send`` (fresh ids) only when an
        # agent built before 1.0 names answers -32601. A hand-copied envelope
        # can pass here and fail in production, which is the worst possible
        # outcome for a tool whose whole job is saying "you are ready to
        # register".
        resp = a2a_wire.post_send_message(
            httpx.post,
            f"{base}/a2a",
            body=a2a_wire.build_send_message_body(
                message=message,
                message_id=str(uuid4()),
                context_id=None,
            ),
            legacy_body=lambda: a2a_wire.build_legacy_message_send_body(
                message=message,
                task_id=str(uuid4()),
                message_id=str(uuid4()),
                context_id=None,
            ),
            timeout=30,
            headers=a2a_wire.version_headers(),
        )
        assert resp.status_code == 200, f"HTTP {resp.status_code}"
        rpc = resp.json()
        assert "result" in rpc, f"JSON-RPC error: {rpc.get('error', 'unknown')}"
        text = a2a_wire.result_text(a2a_wire.unwrap_send_result(rpc["result"]))
        if text is not None:
            preview = text[:100] + ("..." if len(text) > 100 else "")
            _log("Invoke", "pass", f"Response: {preview}")
        else:
            _log("Invoke", "fail", "No text in response")
    except Exception as e:
        _log("Invoke", "fail", str(e))

    # ── Summary ──
    if verbose:
        print("=" * 60)
        total = len(results["phases"])
        passed = sum(1 for p in results["phases"].values() if p["status"] == "pass")
        print(f"  Result: {passed}/{total} phases passed")
        if results["passed"]:
            print("  Ready to register on Gjallar!")
        else:
            print("  Fix failing phases before registering.")
        print()

    return results


# The original public name, kept working forever: it is exported from
# ``gjallar/__init__.py`` and appears in released docs and operator scripts.
test_agent = check_agent

# Opt out of pytest collection. Both names bind the SAME function object, so
# one attribute covers both, and it has to be set on the FUNCTION rather than
# on the module: a module-level ``__test__ = False`` suppresses collection of
# this file (which ``testpaths`` in pyproject.toml already does for our own
# suite) but NOT the case that actually reaches operators — someone writing
# ``from gjallar import test_agent`` at the top of their own ``test_*.py``,
# where pytest sees a module-global named ``test_agent``, collects it, and
# errors with "fixture 'base_url' not found" on a test they never wrote.
check_agent.__test__ = False


# CLI entry point
if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m gjallar.test_client <url> [message]")
        print("Example: python -m gjallar.test_client http://localhost:8080 'Book a table'")
        sys.exit(1)

    url = sys.argv[1]
    msg = sys.argv[2] if len(sys.argv) > 2 else "Hello, what can you help me with?"
    result = check_agent(url, msg)
    sys.exit(0 if result["passed"] else 1)
