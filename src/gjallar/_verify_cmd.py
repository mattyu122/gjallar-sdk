"""``gjallar verify`` subcommand — probes a running agent for Gjallar
unified-contract compliance.

Mirrors the registration-time probes in
``gjallar-api/app/services/network/registration.py`` so a verify-passing
agent is also a registration-passing agent. Four checks (was five
before 0.8.0 removed the standalone ``agenthub/self_evaluate`` probe —
self-evaluation now rides on ``message/send``, so the message/send
check already exercises the eval path):

1. Card fetch from ``/.well-known/gjallar.json`` (latency-bucketed)
2. ``message/send`` via ``/a2a`` (JSON-RPC 2.0, A2A 1.0 shape)
3. Unknown JSON-RPC method returns ``-32601``
4. HTTPS required for remote agents + card-origin matches invoke-origin

Extracted from ``cli.py`` so the file stays under the 800-line cohesion
budget. This is the largest single subcommand by line count, so moving
it has the biggest impact on cli.py's size.
"""
from __future__ import annotations

import argparse
import shlex
import time
from datetime import UTC
from urllib.parse import urlparse

# Threshold table:
#   card fetch:     <1s OK, 1-3s WARN, >5s/non-200/invalid-JSON FAIL
#   message/send:   no time threshold (variable by handler), only shape FAIL
#   unknown method: must return JSON-RPC error -32601
#
# Self-evaluate thresholds removed in 0.8.0 when the standalone
# ``agenthub/self_evaluate`` probe went away. Eval now rides on
# ``message/send`` — same time budget as a normal task call.

_CARD_OK_S = 1.0
_CARD_WARN_S = 3.0
_CARD_FAIL_S = 5.0


def _looks_like_wrong_server(html_404_seen: list[bool]) -> bool:
    """Heuristic: did at least one probe receive an HTML 404 response?

    Used by the end-of-run hint to distinguish "no server on port" from
    "wrong server on port". One HTML 404 is enough — a real Gjallar agent
    would never return that on any of our routes. Operators in this state
    need to find and kill the squatter, not start their agent harder.
    """
    return any(html_404_seen)


def _is_localhost(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


def cmd_verify(args: argparse.Namespace) -> int:
    """Probe a running agent against the unified Gjallar contract.

    Account-gated. Everything this command does is local — it talks to the
    agent you are running, on the host you named — so the gate is a product
    decision about who may use the toolchain, not a technical necessity.
    Two consequences worth knowing: it cannot run fully offline, and CI must
    supply ``GJALLAR_API_TOKEN`` since no pipeline can complete a device-code
    browser handshake. ``gjallar init`` stays open.
    """
    import httpx

    from gjallar.cli import _ensure_login

    if not _ensure_login("gjallar verify"):
        return 1

    base = args.url.rstrip("/")
    print(f"\n  gjallar verify · {base}")
    print("  ───────────────────────────────────────────────")

    results: list[tuple[str, str, str]] = []

    # Track per-probe "the response was an HTML 404" so the end-of-run
    # hint can distinguish "no server" from "wrong server on port".
    # ConnectError on a probe → nothing on the port (false here).
    # 404 + content-type:text/html → some other web app on the port (true).
    # 404 + JSON body → a JSON API that doesn't speak Gjallar (false; that's
    # a different problem the user will figure out from the message).
    html_404_seen: list[bool] = []

    def emit(status: str, name: str, detail: str = "") -> None:
        results.append((status, name, detail))
        line = f"  [{status}] {name}"
        if detail:
            line = f"{line} {detail}"
        print(line)

    def _note_html_404(response) -> None:
        """Record whether the response was an HTML 404 (port-collision tell)."""
        try:
            is_html = "text/html" in (response.headers.get("content-type") or "").lower()
            html_404_seen.append(response.status_code == 404 and is_html)
        except Exception:  # noqa: BLE001 — never let bookkeeping break verify
            html_404_seen.append(False)

    # --- 1. Card fetch -----------------------------------------------------
    card_body: dict | None = None
    try:
        t0 = time.monotonic()
        r = httpx.get(f"{base}/.well-known/gjallar.json", timeout=_CARD_FAIL_S + 1)
        elapsed = time.monotonic() - t0
        _note_html_404(r)
        if r.status_code != 200:
            emit("FAIL", "card fetch", f"({elapsed:.1f}s) status {r.status_code}")
        else:
            try:
                parsed = r.json()
            except ValueError as exc:
                emit("FAIL", "card fetch", f"({elapsed:.1f}s) invalid JSON: {exc}")
                parsed = None
            if parsed is not None:
                if "endpoints" not in parsed or "invoke" not in parsed.get("endpoints", {}):
                    emit("FAIL", "card fetch", "(missing endpoints.invoke)")
                else:
                    # Store the parsed card for downstream origin check on
                    # any non-FAIL outcome (PASS or WARN). Only a hard FAIL
                    # leaves card_body unset so origin-match is skipped.
                    if elapsed > _CARD_FAIL_S:
                        emit("FAIL", "card fetch", f"({elapsed:.1f}s - exceeds {_CARD_FAIL_S}s budget)")
                    else:
                        card_body = parsed
                        if elapsed > _CARD_WARN_S:
                            emit("WARN", "card fetch", f"({elapsed:.1f}s - slow)")
                        elif elapsed > _CARD_OK_S:
                            emit("WARN", "card fetch", f"({elapsed:.1f}s)")
                        else:
                            emit("PASS", "card fetch", f"({elapsed:.1f}s)")
    except httpx.HTTPError as exc:
        emit("FAIL", "card fetch", f"{type(exc).__name__}: {exc}")

    # --- 2. message/send ---------------------------------------------------
    try:
        r = httpx.post(
            f"{base}/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "verify-msg",
                "method": "message/send",
                "params": {
                    "message": {
                        "messageId": "verify-1",
                        "role": "user",
                        "parts": [{"kind": "text", "text": "verify smoke probe"}],
                        "kind": "message",
                    }
                },
            },
            timeout=30,
        )
        _note_html_404(r)
        if r.status_code != 200:
            emit("FAIL", "message/send", f"status {r.status_code}")
        else:
            # Defensive JSON parse: a 200 OK can still carry an HTML
            # body if the operator pointed verify at the wrong port
            # (e.g., a stray dev server). Don't let that crash the CLI.
            try:
                body = r.json()
            except ValueError as exc:
                emit("FAIL", "message/send", f"non-JSON response: {exc}")
                body = None
            if body is not None:
                if body.get("jsonrpc") != "2.0":
                    emit("FAIL", "message/send", "response not JSON-RPC 2.0")
                elif "error" in body:
                    err = body["error"]
                    emit("FAIL", "message/send", f"JSON-RPC error {err.get('code')}: {err.get('message')}")
                elif "result" not in body:
                    emit("FAIL", "message/send", "response has neither result nor error")
                else:
                    emit("PASS", "message/send", "")
    except httpx.HTTPError as exc:
        emit("FAIL", "message/send", f"{type(exc).__name__}: {exc}")

    # --- 3. unknown method must return -32601 -----------------------------
    #        (The 0.7.x ``agenthub/self_evaluate`` probe slot is gone in
    #        0.8.0 — eval rides on message/send now, so the check above
    #        already exercised that path.)
    try:
        r = httpx.post(
            f"{base}/a2a",
            json={"jsonrpc": "2.0", "id": "verify-unk", "method": "nonexistent/foo"},
            timeout=10,
        )
        _note_html_404(r)
        # A JSON-RPC dispatcher MUST return HTTP 200 with a JSON-RPC
        # error body even for unknown methods. A non-200 here means
        # there's no JSON-RPC server at this URL at all (most often:
        # the operator's agent isn't running and something else is
        # answering — Vite, nginx default, a different dev server).
        # Bail out cleanly with a status-only FAIL so the next probe
        # still runs and the summary still prints.
        if r.status_code != 200:
            emit(
                "FAIL",
                "unknown-method returns -32601",
                f"status {r.status_code} (expected 200 with JSON-RPC error body)",
            )
        else:
            try:
                body = r.json()
            except ValueError as exc:
                emit("FAIL", "unknown-method returns -32601", f"non-JSON response: {exc}")
                body = None
            if body is not None:
                if body.get("error", {}).get("code") == -32601:
                    emit("PASS", "unknown-method returns -32601", "")
                else:
                    emit("FAIL", "unknown-method returns -32601", f"got {body!r}")
    except httpx.HTTPError as exc:
        emit("FAIL", "unknown-method returns -32601", f"{type(exc).__name__}: {exc}")

    # --- 4. HTTPS + origin -------------------------------------------------
    if _is_localhost(base):
        emit("PASS", "HTTPS check skipped (localhost)", "")
    elif not base.startswith("https://"):
        emit("FAIL", "HTTPS required for remote agents", "")
    else:
        emit("PASS", "HTTPS check", "")

    if card_body is not None:
        invoke_url = card_body["endpoints"]["invoke"]
        if _origin(invoke_url) != _origin(base):
            emit(
                "FAIL",
                "card origin matches invoke origin",
                f"card_url={_origin(base)} invoke={_origin(invoke_url)}",
            )
        else:
            emit("PASS", "card origin matches invoke origin", "")

    n_pass = sum(1 for s, _, _ in results if s == "PASS")
    n_warn = sum(1 for s, _, _ in results if s == "WARN")
    n_fail = sum(1 for s, _, _ in results if s == "FAIL")
    print()
    print(f"verify: {n_pass} passed, {n_warn} warned, {n_fail} failed")

    # When card fetch + message/send both fail with the most common
    # symptom (non-200 / non-JSON response), the operator's agent
    # almost certainly isn't running at the URL they passed. Print a
    # one-line hint instead of leaving them to puzzle out the trace.
    card_failed = any(
        s == "FAIL" and "card fetch" in name
        for s, name, _ in results
    )
    invoke_failed = any(
        s == "FAIL" and name == "message/send"
        for s, name, _ in results
    )
    if card_failed and invoke_failed:
        print()
        # Distinguish "nothing on port" (ConnectError surfaced as
        # HTTPError above) from "wrong server on port" (a real HTTP
        # 404 with HTML body — a process IS on the port, it just isn't
        # the operator's agent). The hint should differ because the
        # fixes differ: "nothing on port" → start the agent; "wrong
        # server" → find and kill the squatter first.
        #
        # Shell-quote any user-controlled URL we display in copy-pasteable
        # commands — defense-in-depth so a URL like
        # ``http://h$(evil)`` doesn't display as if it were a live shell
        # substitution. ``print`` itself never executes anything, but
        # an operator could copy-paste the hint and shell-execute it.
        base_q = shlex.quote(base)
        # Extract the port from the URL for the lsof example so the
        # hint reflects the actual port the operator is targeting.
        parsed = urlparse(base)
        display_port = parsed.port if parsed.port else 8080
        wrong_server = _looks_like_wrong_server(html_404_seen)
        if wrong_server:
            print(f"  hint: a process IS listening at {base}, but it's NOT your agent.")
            print( "        every probe got HTTP 404 with an HTML body — that's a")
            print( "        web server / proxy / stale dev server, not a Gjallar agent.")
            print()
            print( "        find the squatter and kill it (or use a different port):")
            print(f"          lsof -i :{display_port}                # what's on the port?")
            print( "          kill <pid>                   # stop the squatter")
            print( "          # then in your agent's directory:")
            print( "          python gjallar_deploy.py")
            print()
            print( "        prefer to use a different port for your agent?")
            print( "          PORT=8081 python gjallar_deploy.py    # in agent terminal")
            print( "          gjallar verify http://localhost:8081  # in this terminal")
        else:
            print(f"  hint: nothing Gjallar-shaped is responding at {base}.")
            print( "        your agent runs as a long-lived foreground process — if")
            print( "        you closed that terminal or Ctrl-C'd it, the agent died.")
            print()
            print( "        in your agent's project directory, open a SECOND terminal")
            print( "        and start it there (leave it running):")
            print( "          python gjallar_deploy.py     # or python main.py")
            print()
            print( "        single-terminal alternative (background the process):")
            print( "          python gjallar_deploy.py > /tmp/agent.log 2>&1 &")
            print(f"          sleep 2 && gjallar verify {base_q}")

    shape_rc = 0 if n_fail == 0 else 1

    # Behavioral probes (opt-in via --probes). Additive: runs after the shape
    # checks above. A probe FAILING makes verify exit non-zero even if every
    # shape check passed — "the server is up" is not the same as "it does what
    # it claims" (lecture-09/10).
    target = getattr(args, "probes_from", None)
    if getattr(args, "probes", False) or target:
        probe_rc = _run_probes_section(base, target or "auto")
        if probe_rc != 0:
            return probe_rc

    return shape_rc


def _run_probes_section(base: str, target: str) -> int:
    """Resolve the agent's capability specs and probe the live agent end-to-end."""
    import httpx

    from gjallar._probe_runner import run_probes, write_report

    try:
        specs = _resolve_specs(target)
    except Exception as exc:  # noqa: BLE001 — bad --probes-from target, report cleanly
        print(f"\n  --probes: could not import the agent from {target!r}: "
              f"{type(exc).__name__}: {exc}")
        print("  pass --probes-from MODULE:ATTR pointing at your built agent.")
        return 1
    if not specs:
        print("\n  no capability probes declared (nothing to verify --probes).")
        print("  declare CapabilitySpec(id=..., probe=Probe(...)) to make capabilities provable.")
        print("  (the wire Capability model cannot carry a probe — it would be silently dropped.)")
        return 0

    def _post(body: dict) -> dict:
        return httpx.post(f"{base}/a2a", json=body, timeout=30).json()

    print("\n  capability        probe                              state")
    print("  ───────────────────────────────────────────────────────────")
    report = run_probes(specs, post=_post)
    for r in report.results:
        mark = {
            "passing": "✓ passing",
            "failing": "✗ failing",
            "unverifiable": "• unverifiable",
        }.get(r.state.value, r.state.value)
        print(f"  {r.id:<16}  {r.probe_input[:30]:<32}  {mark}")
        if r.state.value != "passing" and r.what:
            print(f"      what: {r.what}")
            print(f"      why:  {r.why}")
            print(f"      fix:  {r.fix}")

    from datetime import datetime

    out = write_report(
        report, generated_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    n_pass = sum(1 for r in report.results if r.state.value == "passing")
    print(f"\n  probes: {n_pass}/{len(report.results)} capabilities passing")
    print(f"  report: {out}")
    return 0 if report.passed else 1


def _resolve_specs(target: str) -> dict:
    """Import the operator's built agent and return its ``_capability_specs``.

    ``target`` is ``"auto"`` (import main.py / gjallar_deploy.py and read
    ``agent``) or an explicit ``"module:attr"`` reference.
    """
    import importlib
    import sys
    from pathlib import Path

    cwd = str(Path.cwd())
    if cwd not in sys.path:
        sys.path.insert(0, cwd)

    if target in ("auto", None):
        for modname, attr in (("main", "agent"), ("gjallar_deploy", "agent")):
            try:
                mod = importlib.import_module(modname)
            except Exception:
                continue
            obj = getattr(mod, attr, None)
            if obj is not None and hasattr(obj, "_capability_specs"):
                return obj._capability_specs
        return {}

    mod_name, _, attr = target.partition(":")
    mod = importlib.import_module(mod_name)
    obj = getattr(mod, attr or "agent")
    return getattr(obj, "_capability_specs", {})
