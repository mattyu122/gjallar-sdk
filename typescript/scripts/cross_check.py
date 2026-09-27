"""Cross-language alignment gate: the npm gjallar-sdk vs the Gjallar network.

Proves, against REAL counterparties (no mocks of the other side):

  1. Card parity     — the node-built card deep-equals the card the PUBLISHED
                       Python `gjallar` wheel builds for the same agent config
                       (including uuid5 agent_id parity), and the gjallar-api
                       server models ingest it.
  2. Strict gate     — an envelope built by the api's own
                       build_a2a_message_send_body and signed by the api's own
                       CredentialService is ACCEPTED by a strict-mode node
                       agent (200 + parsed identity echo), while UNSIGNED and
                       REPLAYED envelopes are rejected with 401.
  3. Eval routing    — metadata.gjallar.intent="self_evaluate" reaches the
                       node agent's eval handler.
  4. Direct shape    — the flat {message} form is guarded identically.

Run with the gjallar-api venv (needs its models + signer + the pinned
published `gjallar` wheel), from the gjallar-api repo root:

    cd /Users/mattyu/AgentHub/gjallar-api && \
    SUPABASE_URL=https://stub.supabase.co SUPABASE_SERVICE_KEY=stub \
    OPENAI_API_KEY=stub ANTHROPIC_API_KEY=stub \
    .venv/bin/python /Users/mattyu/AgentHub/gjallar-sdk/typescript/scripts/cross_check.py

Exit 0 on full parity; non-zero with named failures otherwise.
"""

from __future__ import annotations

import json
import subprocess
import sys
import uuid
from pathlib import Path

import httpx

TS_DIR = Path(__file__).resolve().parent.parent
PUBLIC_URL = "https://cross.example.com"
# Mirrors scripts/cross-agent.mjs — what a TLS-terminating proxy hands the app.
PROXY_BASE_URL = "http://10.0.0.7:8080"
TEXT = "Book a table for 4 at 7pm"

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'✓' if ok else '✗'} {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(f"{name}: {detail}")


def main() -> int:
    from app.models.gjallar import GjallarCapability, GjallarCard
    from app.services.agents.invoker import build_a2a_message_send_body
    from app.services.network.credential_service import CredentialService

    svc = CredentialService()  # ephemeral key, this check only

    # ── spawn the strict node agent with the pinned issuer key ────────────
    proc = subprocess.Popen(
        ["node", str(TS_DIR / "scripts" / "cross-agent.mjs")],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin",
            "GJALLAR_XCHECK_PUBKEY": svc.get_public_key_b64(),
        },
        text=True,
    )
    try:
        line = proc.stdout.readline()
        boot = json.loads(line)
        port, node_card = boot["port"], boot["card"]
        base = f"http://127.0.0.1:{port}"

        # ── 1. card parity ────────────────────────────────────────────────
        print("card parity")
        try:
            GjallarCard.model_validate(node_card)
            check("server GjallarCard ingests the node card", True)
        except Exception as e:  # noqa: BLE001
            check("server GjallarCard ingests the node card", False, str(e)[:200])
        for i, cap in enumerate(node_card.get("capabilities") or []):
            try:
                GjallarCapability.model_validate(cap)
            except Exception as e:  # noqa: BLE001
                check(f"capabilities[{i}] valid", False, str(e)[:150])
        check(
            "endpoints.invoke",
            node_card.get("endpoints", {}).get("invoke") == f"{PUBLIC_URL}/a2a",
        )

        import gjallar  # the PUBLISHED wheel pinned by gjallar-api

        # public_url is set here on purpose, and the card is built from the
        # PROXY base url the node fixture also uses. Building without it made
        # both SDKs fall back to base_url and emit identical cards, so a
        # publicUrl override broken on one side passed this check green.
        py_agent = gjallar.build_agent(
            name="Cross Probe",
            capabilities=["reservations", {"id": "menu", "name": "Menu"}],
            industry="restaurant",
            handler=lambda m: "ok",
            public_url=PUBLIC_URL,
        )
        py_card = py_agent.get_card(PROXY_BASE_URL)
        if node_card == py_card:
            check("node card deep-equals published-Python card", True)
        else:
            diffs = {
                k: (py_card.get(k), node_card.get(k))
                for k in set(py_card) | set(node_card)
                if py_card.get(k) != node_card.get(k)
            }
            check("node card deep-equals published-Python card", False, repr(diffs)[:400])

        # ── 2. strict signature gate ──────────────────────────────────────
        print("strict signature gate (api signer → node agent)")
        task_id = str(uuid.uuid4())
        proof = svc.sign_invocation_for_message(
            endpoint_url=PUBLIC_URL,
            message=TEXT,
            task_id=task_id,
        )
        signed = build_a2a_message_send_body(
            message=TEXT,
            task_id=task_id,
            message_id=str(uuid.uuid4()),
            context_id="ctx-cross",
            gjallar_meta={"invocationProof": proof},
        )
        r = httpx.post(f"{base}/a2a", json=signed, timeout=10)
        check(
            "signed envelope accepted (200)",
            r.status_code == 200,
            f"HTTP {r.status_code}: {r.text[:200]}",
        )
        if r.status_code == 200:
            rpc = r.json()
            text = "".join(
                p.get("text", "")
                for a in rpc.get("result", {}).get("artifacts", [])
                for p in a.get("parts", [])
            )
            check("contextId parsed", "ctx=ctx-cross" in text, text[:200])
            check("taskId parsed", f"task={task_id}" in text, text[:200])
            check("message text parsed", f"msg={TEXT}" in text, text[:200])
            check("result.taskId echoed", rpc["result"].get("taskId") == task_id)

        replay = httpx.post(f"{base}/a2a", json=signed, timeout=10)
        check(
            "replayed proof rejected (401)", replay.status_code == 401, f"HTTP {replay.status_code}"
        )

        unsigned = build_a2a_message_send_body(
            message=TEXT,
            task_id=str(uuid.uuid4()),
            message_id=str(uuid.uuid4()),
            context_id="ctx-cross",
            gjallar_meta={},
        )
        ru = httpx.post(f"{base}/a2a", json=unsigned, timeout=10)
        reason = (
            (ru.json().get("error", {}).get("data", {}) or {}).get("reason")
            if ru.headers.get("content-type", "").startswith("application/json")
            else None
        )
        check(
            "unsigned rejected (401, missing_proof)",
            ru.status_code == 401 and reason == "missing_proof",
            f"HTTP {ru.status_code}, reason={reason!r}",
        )

        # ── 3. self-eval routing ──────────────────────────────────────────
        print("self-eval routing")
        eval_task = str(uuid.uuid4())
        eval_proof = svc.sign_invocation_for_message(
            endpoint_url=PUBLIC_URL,
            message="<<<eval prompt>>>",
            task_id=eval_task,
        )
        eval_body = build_a2a_message_send_body(
            message="<<<eval prompt>>>",
            task_id=eval_task,
            message_id=str(uuid.uuid4()),
            context_id="ctx-cross",
            gjallar_meta={"intent": "self_evaluate", "invocationProof": eval_proof},
        )
        re_ = httpx.post(f"{base}/a2a", json=eval_body, timeout=10)
        eval_text = (
            "".join(
                p.get("text", "")
                for a in re_.json().get("result", {}).get("artifacts", [])
                for p in a.get("parts", [])
            )
            if re_.status_code == 200
            else ""
        )
        check(
            "intent=self_evaluate routed to eval handler",
            eval_text == "EVAL_HANDLER",
            f"HTTP {re_.status_code}: {eval_text[:100]}",
        )

        # ── 4. direct shape guarded ───────────────────────────────────────
        print("direct shape")
        rd = httpx.post(f"{base}/a2a", json={"message": "hi"}, timeout=10)
        check(
            "unsigned direct form rejected (401, missing_proof)",
            rd.status_code == 401 and rd.json().get("reason") == "missing_proof",
            f"HTTP {rd.status_code}: {rd.text[:150]}",
        )
    finally:
        proc.kill()
        err = proc.stderr.read() if proc.stderr else ""
        if err.strip():
            print("  [node stderr]", err.strip()[:400])

    if failures:
        print(f"\nFAIL — {len(failures)} cross-language check(s) failed")
        return 1
    print("\nOK — npm gjallar-sdk is wire-aligned with the Python/network side")
    return 0


if __name__ == "__main__":
    sys.exit(main())
