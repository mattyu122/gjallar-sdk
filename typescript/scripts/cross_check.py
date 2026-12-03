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
  5. Agent refusals  — a HarnessReject the handler throws and a blank reply
                       leave as the -32000 envelopes tests/vectors/
                       agent_outcomes.json pins, in both dialects, and
                       gjallar-api's reputation rule today (agent_fault, with
                       WP A1) counts neither: the upgrade moves no score while
                       accountability is in shadow. Once the accountability
                       classifier lands (WP A2), it must count both when
                       Gjallar's records clear Gjallar, and once its reader
                       lands (WP A3), read each as its signal; dormant before.
  6. Rate buckets    — at rate_limit 2/min, unsigned calls drain the IP bucket
                       (429 naming data.bucket "ip") while a verified Gjallar
                       call is still served; Gjallar's task and eval buckets
                       are separate and each 429 names its bucket.
  7. Key rotation    — an agent holding Gjallar's did.json from before a
                       rotation accepts a proof by the new key after exactly
                       one re-fetch, and keeps trusting the previous key.

Run with the gjallar-api venv (needs its models + signer + the pinned
published `gjallar` wheel), from the gjallar-api repo root:

    cd /Users/mattyu/AgentHub/gjallar-api && \
    SUPABASE_URL=https://stub.supabase.co SUPABASE_SERVICE_KEY=stub \
    OPENAI_API_KEY=stub ANTHROPIC_API_KEY=stub \
    .venv/bin/python /Users/mattyu/AgentHub/gjallar-sdk/typescript/scripts/cross_check.py

Exit 0 on full parity; non-zero with named failures otherwise.
"""

from __future__ import annotations

import contextlib
import importlib
import inspect
import json
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx

TS_DIR = Path(__file__).resolve().parent.parent
PUBLIC_URL = "https://cross.example.com"
# Mirrors scripts/cross-agent.mjs — what a TLS-terminating proxy hands the app.
PROXY_BASE_URL = "http://10.0.0.7:8080"
TEXT = "Book a table for 4 at 7pm"
NODE_PATH = "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin"
# Both SDKs replay this vector; the envelopes checked in section 5 are its cases.
OUTCOMES = json.loads(
    (TS_DIR.parent / "tests" / "vectors" / "agent_outcomes.json").read_text(encoding="utf-8")
)
REFUSAL_CASE = "the handler refuses with HarnessReject(429, -32003) ({dialect})"
BLANK_CASE = "the handler returns blank text ({dialect})"
# What cross-agent.mjs answers a message ending in these words with.
REFUSE, BLANK = "REFUSE", "BLANK"
ACCOUNTABILITY_MODULE = "app.services.agents.accountability"
# What the accountability reader must read each answer as (plan WP A3).
EXPECTED_SIGNAL = {REFUSE: "rpc_agent_refusal", BLANK: "blank_reply"}

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'✓' if ok else '✗'} {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(f"{name}: {detail}")


def outcome_case(name: str) -> dict[str, Any]:
    """The agent_outcomes.json case called ``name``."""
    return next(case for case in OUTCOMES["cases"] if case["name"] == name)


def fixture_branches() -> dict[str, str]:
    """The fixture env for its REFUSE and BLANK branches, taken from the vector's 1.0 cases."""
    raises = outcome_case(REFUSAL_CASE.format(dialect="1.0"))["agent"]["handler"]["raises"]
    refusal = {
        "httpStatus": raises["http_status"],
        "rpcCode": raises["rpc_code"],
        **{field: raises[field] for field in ("reason", "what", "why", "fix")},
    }
    blank = outcome_case(BLANK_CASE.format(dialect="1.0"))["agent"]["handler"]["returns"]
    return {"GJALLAR_XCHECK_REFUSAL": json.dumps(refusal), "GJALLAR_XCHECK_BLANK": blank}


@contextlib.contextmanager
def node_agent(label: str, env: dict[str, str]) -> Iterator[dict[str, Any] | None]:
    """A cross-agent.mjs fixture: its boot line ({base, card}), or None when it did not start.

    Killed on exit, with whatever it wrote to stderr printed."""
    proc = subprocess.Popen(
        ["node", str(TS_DIR / "scripts" / "cross-agent.mjs")],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={"PATH": NODE_PATH, **env},
        text=True,
    )
    try:
        try:
            boot = json.loads(proc.stdout.readline())
        except json.JSONDecodeError:
            proc.kill()
            check(f"{label} fixture starts", False, proc.stderr.read().strip()[:400])
            yield None
            return
        yield {"base": f"http://127.0.0.1:{boot['port']}", "card": boot["card"]}
    finally:
        proc.kill()
        err = proc.stderr.read() if proc.stderr else ""
        if err.strip():
            print("  [node stderr]", err.strip()[:400])


def rpc_error(r: httpx.Response) -> dict[str, Any]:
    """The JSON-RPC error member of ``r``, or {} when it has none."""
    try:
        body = r.json()
    except ValueError:
        return {}
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def without_request_id(error: dict[str, Any]) -> dict[str, Any]:
    """``error`` as the vector pins it: data's request_id is checked apart, not pinned."""
    data = error.get("data")
    if not isinstance(data, dict):
        return error
    return {**error, "data": {k: v for k, v in data.items() if k != "request_id"}}


def check_envelope(label: str, r: httpx.Response, case: dict[str, Any]) -> None:
    """``r`` is exactly the envelope ``case`` pins for its one call."""
    expected = case["calls"][0]["expect"]
    error = rpc_error(r)
    data = error.get("data")
    request_id = data.get("request_id") if isinstance(data, dict) else None
    check(
        f"{label}: {expected['http_status']} with the pinned error",
        r.status_code == expected["http_status"]
        and without_request_id(error) == expected["error"]
        and ("data" not in expected["error"] or (isinstance(request_id, str) and request_id != "")),
        f"HTTP {r.status_code}: {r.text[:300]}",
    )


def check_not_counted_today(label: str, error: dict[str, Any]) -> None:
    """gjallar-api's reputation rule today must not count ``error``, the new SDK's -32000.

    Until accountability enforces, that rule decides what counts; counting these would blame
    every operator who upgrades for what counts for nothing at the 0.35.0 SDK (WP A1)."""
    from app.services.agents import agent_fault

    name = f"today's rule (agent_fault) does not count the {label} -32000"
    if "rpc_data" not in inspect.signature(agent_fault.is_agents_failure).parameters:
        check(name, False, "agent_fault predates WP A1: it cannot see the message or data")
        return
    # Exactly the members the invoker hands the rule for a JSON-RPC error.
    counted = agent_fault.is_agents_failure(
        rpc_code=error.get("code"), rpc_message=error.get("message"), rpc_data=error.get("data")
    )
    check(
        name,
        error.get("code") == OUTCOMES["agent_refusal_rpc_code"] and not counted,
        f"code={error.get('code')!r}, counted={counted}",
    )


def accountability_classifier() -> Any:
    """gjallar-api's accountability package once WP A2 has landed in it, else None."""
    try:
        module = importlib.import_module(ACCOUNTABILITY_MODULE)
    except ModuleNotFoundError as e:
        if e.name != ACCOUNTABILITY_MODULE:
            raise
        return None
    names = ("classify", "Counts", "Purpose", "SendEvidence", "Signal", "TurnEvidence")
    return module if all(hasattr(module, name) for name in names) else None


def answer_reader(classifier: Any) -> Callable[[int, bytes], Any] | None:
    """The package's read_answer(http_status, body) once WP A3 has landed, else None.

    Its exact parameters are A3's to choose, so another shape leaves the check dormant with
    the signature printed rather than failing a gate the SDK did not break."""
    reader = getattr(classifier, "read_answer", None)
    if reader is None:
        print("  · no accountability reader yet (WP A3): its check is dormant")
        return None
    try:
        inspect.signature(reader).bind(0, b"")
    except TypeError:
        print(
            f"  · read_answer{inspect.signature(reader)} is not read_answer(http_status, body):"
            " its check is dormant until this script calls it the new way"
        )
        return None
    return reader


def check_classifier_counts(
    classifier: Any,
    reader: Callable[[int, bytes], Any] | None,
    word: str,
    label: str,
    r: httpx.Response,
) -> None:
    """The classifier counts ``word``'s signal when Gjallar's records clear Gjallar, and the
    reader, when there is one, reads the answer ``r`` as that signal."""
    signal = classifier.Signal(EXPECTED_SIGNAL[word])
    # A task invoke with no Gjallar endpoint failing in its window, the one Gjallar-side record
    # either rule reads: with every record clearing Gjallar, nothing can exempt the agent.
    send = classifier.SendEvidence(purpose=classifier.Purpose.INVOKE)
    verdict = classifier.classify(signal, send, classifier.TurnEvidence(endpoint_fault=False))
    check(
        f"the accountability classifier counts the {label} ({signal})",
        isinstance(verdict, classifier.Counts),
        repr(verdict)[:200],
    )
    if reader is not None:
        read = reader(r.status_code, r.content)
        check(
            f"the accountability reader reads the {label} as {signal}", read == signal, repr(read)
        )


def check_agent_refusals(base: str, attempt: Callable[..., Any]) -> None:
    """Section 5: the handler's HarnessReject and a blank reply, as Gjallar sends tasks."""
    from app.services.agents import a2a_outbound

    print("agent refusals and blank replies (no self-exemption)")
    classifier = accountability_classifier()
    reader = None
    if classifier is None:
        print("  · no accountability classifier yet (WP A2): its check is dormant")
    else:
        reader = answer_reader(classifier)
    for dialect, vector_dialect in (
        (a2a_outbound.DIALECT_1_0, "1.0"),
        (a2a_outbound.DIALECT_LEGACY, "legacy"),
    ):
        for word, case_name in ((REFUSE, REFUSAL_CASE), (BLANK, BLANK_CASE)):
            label = f"{word} ({vector_dialect})"
            r = httpx.post(f"{base}/a2a", json=attempt(dialect, f"{TEXT} {word}").body, timeout=10)
            check_envelope(label, r, outcome_case(case_name.format(dialect=vector_dialect)))
            check_not_counted_today(label, rpc_error(r))
            if classifier is not None:
                check_classifier_counts(classifier, reader, word, label, r)


def check_rate_buckets(env: dict[str, str], attempt: Callable[..., Any]) -> None:
    """Section 6: at rate_limit 2/min, drain the IP bucket, then Gjallar's task bucket."""
    from app.services.agents import a2a_outbound

    print("rate buckets (rate_limit 2/min)")
    with node_agent("rate-limited", {**env, "GJALLAR_XCHECK_RATE": "2/min"}) as agent:
        if agent is None:
            return

        def send(*, signed: bool = True, meta: dict | None = None) -> httpx.Response:
            sent = attempt(a2a_outbound.DIALECT_1_0, TEXT, signed=signed, meta=meta)
            return httpx.post(f"{agent['base']}/a2a", json=sent.body, timeout=10)

        def is_429(r: httpx.Response, bucket: str) -> bool:
            error = rpc_error(r)
            return (
                r.status_code == 429
                and error.get("code") == -32003
                and (error.get("data") or {}).get("bucket") == bucket
            )

        drained = [send(signed=False) for _ in range(3)]
        check(
            "two unsigned calls are refused (401) and charged to the IP",
            [r.status_code for r in drained[:2]] == [401, 401],
            repr([r.status_code for r in drained[:2]]),
        )
        check(
            "the third unsigned call: 429 naming bucket ip",
            is_429(drained[2], "ip"),
            f"HTTP {drained[2].status_code}: {drained[2].text[:200]}",
        )
        served = [send(), send()]
        check(
            "verified calls from the drained IP are still served (200)",
            [r.status_code for r in served] == [200, 200],
            repr([(r.status_code, r.text[:120]) for r in served]),
        )
        over = send()
        check(
            "the third verified task: 429 naming bucket gjallar:task",
            is_429(over, "gjallar:task"),
            f"HTTP {over.status_code}: {over.text[:200]}",
        )
        evaluated = send(meta={"intent": "self_evaluate"})
        check(
            "a verified self-eval is served from its own bucket (200)",
            evaluated.status_code == 200,
            f"HTTP {evaluated.status_code}: {evaluated.text[:200]}",
        )


def rotated_did_document(new: Any, previous: Any, domain: str) -> dict[str, Any]:
    """did.json after a rotation: the new signing key first, the previous one kept after it."""
    doc = new.get_did_document(domain)
    kept = {
        **previous.get_did_document(domain)["verificationMethod"][0],
        "id": f"did:web:{domain}#key-2",
    }
    return {**doc, "verificationMethod": [*doc["verificationMethod"], kept]}


def check_key_rotation(attempt: Callable[..., Any], old_key: Any, new_key: Any) -> None:
    """Section 7: did.json held from before a rotation, then the rotated one on re-fetch."""
    from app.core.config import settings
    from app.services.agents import a2a_outbound, a2a_wire

    print("key rotation (did.json before, then after, a rotation)")
    env = {
        "GJALLAR_XCHECK_DID_A": json.dumps(old_key.get_did_document(settings.issuer_domain)),
        "GJALLAR_XCHECK_DID_B": json.dumps(
            rotated_did_document(new_key, old_key, settings.issuer_domain)
        ),
    }
    with node_agent("rotation", env) as agent:
        if agent is None:
            return
        for name, signer, fetches in (
            ("the old key is accepted from the did.json held", old_key, 1),
            ("a proof by the new key is accepted after exactly one re-fetch", new_key, 2),
            ("the previous key stays trusted with no further fetch", old_key, 2),
        ):
            sent = attempt(a2a_outbound.DIALECT_1_0, TEXT, signer=signer)
            r = httpx.post(f"{agent['base']}/a2a", json=sent.body, timeout=10)
            text = a2a_wire.result_text(r.json().get("result", {})) if r.status_code == 200 else ""
            check(
                name,
                text == f"did_fetches={fetches}",
                f"HTTP {r.status_code}: {(text or r.text)[:200]}",
            )


def main() -> int:
    import copy

    # The api checked is the checkout this runs from (see above), not the one the venv's editable
    # install names: run from a worktree, that would be the main checkout.
    sys.path.insert(0, str(Path.cwd()))
    from app.models.gjallar import GjallarCapability, GjallarCard
    from app.services.agents import a2a_outbound, a2a_wire
    from app.services.network.credential_service import CredentialService

    svc = CredentialService()  # ephemeral key, this check only

    def attempt(
        dialect: str,
        message: str,
        *,
        signed: bool = True,
        meta: dict | None = None,
        signer: CredentialService = svc,
    ) -> a2a_outbound.Attempt:
        """One send, built and signed exactly as gjallar-api builds it."""

        def sign(task_id: str | None, message_id: str | None) -> dict | None:
            if not signed:
                return None
            return signer.sign_invocation_for_message(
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
    strict_env = {"GJALLAR_XCHECK_PUBKEY": svc.get_public_key_b64(), **fixture_branches()}
    with node_agent("strict", strict_env) as agent:
        if agent is None:
            return summary()
        base, node_card = agent["base"], agent["card"]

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

        # ── 5. agent refusals and blank replies ───────────────────────────
        check_agent_refusals(base, attempt)

    # ── 6. rate buckets / 7. key rotation (each its own fixture) ──────────
    check_rate_buckets(strict_env, attempt)
    check_key_rotation(attempt, old_key=svc, new_key=CredentialService())
    return summary()


def summary() -> int:
    """The verdict on every check run: 0 when none failed."""
    if failures:
        print(f"\nFAIL — {len(failures)} cross-language check(s) failed")
        return 1
    print("\nOK — npm gjallar-sdk is wire-aligned with the Python/network side")
    return 0


if __name__ == "__main__":
    sys.exit(main())
