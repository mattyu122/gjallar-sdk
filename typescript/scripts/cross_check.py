"""Cross-language alignment gate: the npm gjallar-sdk vs the Gjallar network.

Proves, against REAL counterparties (no mocks of the other side):

  1. Card parity     — the node-built card deep-equals the card the PUBLISHED
                       Python `gjallar` wheel builds for the same agent config
                       (including uuid5 agent_id parity), and the gjallar-api
                       server models ingest it.
  1b. A2A card       — the node agent SERVES /.well-known/agent-card.json, the
                       api's own reader (card_dialect) accepts it, and it reads
                       as the same record as gjallar.json with no stored
                       invoke_url. Deep-equals the Python A2A card once the
                       pinned wheel builds one (>= 0.31); dormant before.
  2. Strict gate     — envelopes built by the api's own
                       a2a_outbound.build_attempt and signed by the api's own
                       CredentialService are ACCEPTED by a strict-mode node
                       agent in BOTH dialects: SendMessage (A2A 1.0, wrapped
                       result, proof bound to messageId) and the legacy
                       message/send (bare result, proof bound to taskId).
                       UNSIGNED, REPLAYED and messageId-LIFTED envelopes are
                       rejected with 401.
  3. Eval routing    — metadata.gjallar.intent="self_evaluate" on a
                       SendMessage reaches the node agent's eval handler.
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
    import copy

    from app.models.gjallar import GjallarCapability, GjallarCard
    from app.services.agents import a2a_outbound, a2a_wire
    from app.services.network.credential_service import CredentialService

    svc = CredentialService()  # ephemeral key, this check only

    def attempt(
        dialect: str, message: str, *, signed: bool = True, meta: dict | None = None
    ) -> a2a_outbound.Attempt:
        """One send, built and signed exactly as gjallar-api builds it."""

        def sign(task_id: str | None, message_id: str | None) -> dict | None:
            if not signed:
                return None
            return svc.sign_invocation_for_message(
                endpoint_url=PUBLIC_URL,
                message=message,
                task_id=task_id,
                message_id=message_id,
            )

        return a2a_outbound.build_attempt(
            dialect,
            message=message,
            message_id=str(uuid.uuid4()),
            context_id="ctx-cross",
            continuation_task_id=None,
            legacy_task_id=str(uuid.uuid4()),
            gjallar_meta=meta or {},
            sign=sign,
        )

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

        # ── 1b. A2A card (Gjallar Card Profile v1) ────────────────────────
        print("A2A card")
        from app.services.agents.card_dialect import card_error, project_card
        from app.services.network.registration import (
            RegistrationService,
            _invoke_url_override,
        )

        served = httpx.get(f"{base}/.well-known/agent-card.json", timeout=10)
        check(
            "node agent serves /.well-known/agent-card.json",
            served.status_code == 200,
            f"status {served.status_code}",
        )
        a2a_card = served.json() if served.status_code == 200 else {}
        error = card_error(a2a_card)
        check("gjallar-api reads the node A2A card", error is None, str(error))
        legacy_view, a2a_view = project_card(node_card), project_card(a2a_card)
        differing = {
            field: (legacy_view.get(field), a2a_view.get(field))
            for field in (
                "agent_id",
                "name",
                "description",
                "industry",
                "tags",
                "location",
                "endpoints",
            )
            if legacy_view.get(field) != a2a_view.get(field)
        }
        check("both node cards are one registry record", not differing, repr(differing)[:400])
        check(
            "same capability ids",
            [c.get("id") for c in legacy_view.get("capabilities") or []]
            == [c.get("id") for c in a2a_view.get("capabilities") or []],
        )
        override = _invoke_url_override(a2a_view, RegistrationService._extract_base_url(a2a_view))
        check("an SDK agent needs no stored invoke_url", override is None, repr(override))
        if hasattr(py_agent, "get_a2a_card"):
            py_a2a = py_agent.get_a2a_card(PROXY_BASE_URL)
            check(
                "node A2A card deep-equals the Python A2A card",
                a2a_card == py_a2a,
                repr(
                    {
                        k: (py_a2a.get(k), a2a_card.get(k))
                        for k in set(py_a2a) | set(a2a_card)
                        if py_a2a.get(k) != a2a_card.get(k)
                    }
                )[:400],
            )
        else:
            print("  · pinned wheel builds no A2A card: Python parity is dormant")

        # ── 2. strict signature gate ──────────────────────────────────────
        print("strict signature gate, SendMessage (api signer → node agent)")
        sent = attempt(a2a_outbound.DIALECT_1_0, TEXT)
        r = httpx.post(f"{base}/a2a", json=sent.body, timeout=10)
        check(
            "signed SendMessage accepted (200)",
            r.status_code == 200,
            f"HTTP {r.status_code}: {r.text[:200]}",
        )
        if r.status_code == 200:
            result = r.json().get("result", {})
            check("result is the 1.0 oneof {task}", set(result) == {"task"}, repr(sorted(result)))
            task = a2a_wire.unwrap_send_result(result)
            check(
                "Task carries no legacy taskId member",
                "taskId" not in task,
                repr(sorted(task))[:200],
            )
            text = a2a_wire.result_text(result) or ""
            check("contextId parsed", "ctx=ctx-cross" in text, text[:200])
            check("task id is the agent's own", f"task={task.get('id')}" in text, text[:200])
            # The 0.35.0 default notice is part of the handler input. Compare
            # the entire fixture echo, including the exact published-Python
            # notice, so lost attribution or extra/dropped text cannot pass.
            expected_message = f"{gjallar.GJALLAR_NOTICE}\n\n{TEXT}"
            expected_echo = f"ctx=ctx-cross|task={task.get('id')}|msg={expected_message}"
            check(
                "message text parsed with exact default notice", text == expected_echo, text[:200]
            )

        replay = httpx.post(f"{base}/a2a", json=sent.body, timeout=10)
        check(
            "replayed proof rejected (401)", replay.status_code == 401, f"HTTP {replay.status_code}"
        )

        lifted = copy.deepcopy(attempt(a2a_outbound.DIALECT_1_0, TEXT).body)
        lifted["params"]["message"]["messageId"] = str(uuid.uuid4())
        rl = httpx.post(f"{base}/a2a", json=lifted, timeout=10)
        check(
            "proof lifted onto another messageId rejected (401)",
            rl.status_code == 401,
            f"HTTP {rl.status_code}",
        )

        unsigned = attempt(a2a_outbound.DIALECT_1_0, TEXT, signed=False)
        ru = httpx.post(f"{base}/a2a", json=unsigned.body, timeout=10)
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

        print("strict signature gate, legacy message/send (every pre-1.0-fix Gjallar)")
        legacy = attempt(a2a_outbound.DIALECT_LEGACY, TEXT)
        rlg = httpx.post(f"{base}/a2a", json=legacy.body, timeout=10)
        check(
            "signed legacy message/send accepted (200)",
            rlg.status_code == 200,
            f"HTTP {rlg.status_code}: {rlg.text[:200]}",
        )
        if rlg.status_code == 200:
            bare = rlg.json().get("result", {})
            check("legacy result is a bare Task", "task" not in bare, repr(sorted(bare)))
            check("result.taskId echoed", bare.get("taskId") == legacy.task_id)
            text = a2a_wire.result_text(bare) or ""
            check("legacy taskId parsed", f"task={legacy.task_id}" in text, text[:200])

        # ── 3. self-eval routing ──────────────────────────────────────────
        print("self-eval routing")
        eval_attempt = attempt(
            a2a_outbound.DIALECT_1_0,
            "<<<eval prompt>>>",
            meta={"intent": "self_evaluate"},
        )
        re_ = httpx.post(f"{base}/a2a", json=eval_attempt.body, timeout=10)
        eval_text = (
            a2a_wire.result_text(re_.json().get("result", {})) or ""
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
