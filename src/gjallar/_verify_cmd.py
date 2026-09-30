"""``gjallar verify`` subcommand — checks a running agent against the Gjallar
unified contract.

Overlaps the registration-time checks in
``gjallar-api/app/services/network/registration.py`` — the card fetch and the
``/a2a`` call, which rung 3 sends exactly as registration does. It is stricter
than the registry on the card fetch's timing and on the reply, and looser on
the card itself, reading only ``endpoints.invoke``. It is NOT the same list:
registration additionally validates the rest of the card, requires a non-empty
capability list and description, and reads the domain's RDAP age and DNS
records, none of which this command can see.
Passing here is good evidence for registration, not a guarantee of it.

Six checks. Since 0.8.0 removed the standalone ``agenthub/self_evaluate``
probe, self-evaluation rides on the send method flagged
``intent=self_evaluate``, which the SDK hands to ``eval_llm``. Rung 2's smoke
message carries no intent, so it never reaches that path; rung 3 sends the
flagged call itself.

Every send (rungs 2, 3 and 6) goes out as Gjallar sends it: A2A 1.0's
``SendMessage`` first, and the legacy ``message/send`` body once more only
when the agent answered -32601 — an agent built before 1.0 names answers
nothing else (``a2a_wire.post_send_message``).

1. Card fetch from ``/.well-known/gjallar.json`` (latency-bucketed)
2. ``SendMessage`` via ``/a2a`` — JSON-RPC 2.0 / A2A 1.0 shape, AND a
   non-empty reply actually comes back. Unflagged, so it exercises the main
   handler only
3. Registration's self-evaluation call — the text ``probe`` flagged
   ``intent=self_evaluate``, which reaches ``eval_llm`` (the main handler when
   none is registered). Graded as registration grades it, on registration's
   own time budget: a non-200, a non-JSON body or a JSON-RPC ``error`` fails.
   Unsigned, so a signed-only agent leaves it untested, as rung 2
4. Unknown JSON-RPC method returns ``-32601``
5. HTTPS required for remote agents + card-origin matches invoke-origin
6. Signature gate: one deliberately UNSIGNED send — a 401/403
   means the agent enforces the network's invocation proof (strict); a 200
   means it will answer anyone, which is a WARN pointing at
   ``GJALLAR_PUBLIC_URL``. A warn-mode agent dispatches the unsigned call to
   its brain exactly like rung 2, so the probe gets rung 2's time budget, and
   a probe that gets no answer after the card was fetched is a WARN too — the
   card already proved the agent reachable, so "unreachable" would be false

Removed in 0.20.0: the ``--probes`` section, which ran the operator's own
capability probes — their question, their answer key, their machine. Nothing
downstream ever saw the result, so it proved nothing to anybody but the person
who wrote it. What remains is the check that does mean something to a third
party, because the registry independently repeats it: **the endpoint answers a
real call**. That is a fact about the agent, not a claim by its author.

Extracted from ``cli.py`` so the file stays under the 800-line cohesion
budget. This is the largest single subcommand by line count, so moving
it has the biggest impact on cli.py's size.
"""

from __future__ import annotations

import argparse
import shlex
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from gjallar import _urls, a2a_wire

# Threshold table:
#   card fetch:      <1s OK, 1-3s WARN, >5s/non-200/invalid-JSON FAIL
#   send:            no time threshold (variable by handler), only shape FAIL;
#                    the transport gives up after _SEND_TIMEOUT_S
#   self-evaluation: registration's verdict, on registration's budget
#                    (_EVAL_TIMEOUT_S)
#   unknown method:  must return JSON-RPC error -32601
#
# The standalone ``agenthub/self_evaluate`` probe and its thresholds went away
# in 0.8.0. Eval rides on a flagged send now, and rung 3 grades it the way
# registration does.

_CARD_OK_S = 1.0
_CARD_WARN_S = 3.0
_CARD_FAIL_S = 5.0

# Transport budget for the smoke probe and the unsigned probe alike. Both reach
# the operator's brain on a warn-mode agent (the gate only logs there), so a
# shorter budget on the unsigned probe would fail agents whose handler takes
# 10-30 s while rung 2 passed them. The self-evaluation call has its own.
_SEND_TIMEOUT_S = 30

# Registration's budget for its self-evaluation call — gjallar-api's
# ``settings.gjallar_evaluate_timeout``. Rung 3 gives up when registration
# would, so an evaluator slow enough to fail registration cannot pass here on
# rung 2's longer budget.
_EVAL_TIMEOUT_S = 20

# Signature-gate probe. The HTTP statuses a strict SignatureGate answers an
# unsigned call with; anything else is either "accepted" (200) or "not an
# agent we understand".
_UNSIGNED_REJECTED = (401, 403)

# Column the detail text starts at — the longest check name plus the tag.
_DETAIL_COL = 55

# The one refusal that means the agent's own gate did its job. Every other
# reason string reaches this probe only if something ahead of the gate is
# broken, and an absent reason means the refusal never came from a Gjallar
# agent at all. See ``harness/signature.py`` — an unsigned call short-circuits
# at the ``if not proof`` branch, so no other reason is reachable from here.
GATE_HEALTHY_REASON = "missing_proof"

# Display names. Each says what the developer gets, not what was measured:
# error codes and protocol nouns belong in the detail line, where someone
# debugging will look, and nowhere near the name someone is skimming.
N_CARD = "agent card loads"
N_REPLY = "replies to a real message"
N_EVAL = "answers registration's self-evaluation check"
N_PROTO = "speaks the Gjallar protocol"
N_HTTPS = "served over HTTPS"
N_ORIGIN = "card points back to this same address"
N_GATE = "who can call your agent"

UNSIGNED_ACCEPTED_HINT = "anyone on the internet — set GJALLAR_PUBLIC_URL to require signed calls"
UNSIGNED_TIMED_OUT_HINT = "no answer in time — could not tell who is allowed to call it"
GATE_NO_ENVELOPE_HINT = "nobody — something in front of the agent refused us, not the agent itself"
REPLY_UNTESTED_HINT = "NOT TESTED — this agent only accepts signed calls"
EVAL_ERRORED_HINT = "registration fails an agent that errors on this check"


def unsigned_send_payload() -> dict:
    """A ``SendMessage`` request carrying NO invocation proof.

    Distinct ``id`` / ``messageId`` from the smoke probe so a transcript (or a
    test mock) can tell the two apart. Nothing about the body is what makes it
    unsigned — the absence of ``metadata.gjallar.invocationProof`` is.
    """
    return a2a_wire.build_send_message_body(
        message="verify signature gate probe",
        message_id="verify-unsigned-1",
        context_id=None,
        rpc_id="verify-unsigned",
    )


def legacy_unsigned_send_payload() -> dict:
    """The same probe as the legacy ``message/send``, exactly as verify always
    sent it: the retry after an agent answered ``SendMessage`` -32601."""
    return a2a_wire.build_legacy_message_send_body(
        message="verify signature gate probe",
        task_id="verify-unsigned-task",
        message_id="verify-unsigned-1",
        context_id=None,
        rpc_id="verify-unsigned",
    )


@dataclass(frozen=True)
class GateProbe:
    """What one unsigned call learned: the status, and who answered it.

    ``reason`` is ``error.data.reason`` from the agent's own rejection body,
    and ``None`` when the response carried no Gjallar error envelope. That
    distinction is the whole point of the type: a bare 401 cannot tell an
    agent's own signature check apart from a load balancer refusing every
    caller before the agent is reached, and those two need opposite advice.
    """

    status: int | None
    reason: str | None = None


def gate_reason(response) -> str | None:
    """Dig ``error.data.reason`` out of a response, or ``None``.

    Every access is defensive: this runs on whatever a stranger's
    infrastructure returned, which may be HTML, empty, or JSON of an entirely
    different shape. Any surprise means "no Gjallar envelope here", which is
    itself the finding — never an exception.
    """
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 — a non-JSON body is a finding, not a crash
        return None
    if not isinstance(body, dict):
        return None
    err = body.get("error")
    if not isinstance(err, dict):
        return None
    data = err.get("data")
    if not isinstance(data, dict):
        return None
    reason = data.get("reason")
    return reason if isinstance(reason, str) and reason else None


def probe_gate(
    base: str,
    *,
    http_post: Callable[..., object] | None = None,
) -> GateProbe:
    """POST one unsigned send to ``base/a2a`` and read the refusal.

    ``SendMessage`` first. A strict agent of this SDK refuses it with the
    signature gate's 401; an agent built before 1.0 names answers -32601
    before any guard runs, so its gate is visible only to the legacy retry,
    which ``post_send_message`` sends then.

    A ``status`` of ``None`` means the agent could not be reached at all —
    that is the card-fetch rung's finding, not this one's. ``http_post(url,
    json=..., timeout=...)`` is injectable so publish and verify share one
    probe and both stay unit-testable without a network.
    """
    import httpx

    post = http_post or httpx.post
    try:
        resp = a2a_wire.post_send_message(
            post,
            f"{base.rstrip('/')}/a2a",
            body=unsigned_send_payload(),
            legacy_body=legacy_unsigned_send_payload,
            timeout=_SEND_TIMEOUT_S,
            # Without this the probe introduces itself as a 0.3 client (an
            # absent header MEANS 0.3), so a strict 1.0 agent could refuse it
            # on VERSION grounds and we would read that refusal as its
            # signature gate working. The two must stay distinguishable.
            headers=a2a_wire.version_headers(),
        )
    except (httpx.HTTPError, httpx.InvalidURL):
        # InvalidURL is not an HTTPError: httpx raises it for a URL it cannot
        # build a request from (a port that is not a number, an unbalanced
        # bracket). No request went out, so there is no response to read.
        return GateProbe(None)
    return GateProbe(getattr(resp, "status_code", None), gate_reason(resp))


def probe_unsigned_send(
    base: str,
    *,
    http_post: Callable[..., object] | None = None,
) -> int | None:
    """The status alone, for callers that do not need to know why.

    ``gjallar publish`` asks this probe one question — did the agent answer a
    caller who proved nothing? — so it keeps the narrow view.
    """
    return probe_gate(base, http_post=http_post).status


def signature_gate_verdict(probe, *, card_fetched: bool) -> tuple[str, str]:
    """Map an unsigned probe to a verify ``(status, detail)`` pair.

    ``probe`` is a :class:`GateProbe`; a bare status is still accepted so an
    older caller keeps working, but it can never earn a PASS — without the
    body there is no way to know the agent refused us rather than a proxy.

    A strict gate rejects before dispatch, so 401/403 that NAMES the missing
    signature is the only PASS. The same status with any other reason means
    the gate is answering wrongly, and with no reason at all means something
    ahead of the agent is answering instead. A 200
    is the agent answering a caller who proved nothing — a WARN rather than a
    FAIL because a local ``gjallar dev`` run legitimately runs in warn mode.

    ``None`` means the probe got no HTTP response. Whether that is a FAIL
    depends on what rung 1 saw: if the card fetch already succeeded the agent
    is reachable and the probe most likely timed out inside the brain, which
    this rung cannot grade — a WARN, so a slow handler never flips a passing
    verify to exit 1 on timing alone. Only when the card fetch also failed is
    the agent really unreachable.
    """
    status, reason = (probe.status, probe.reason) if isinstance(probe, GateProbe) else (probe, None)
    if status in _UNSIGNED_REJECTED:
        if reason == GATE_HEALTHY_REASON:
            return "PASS", "only the Gjallar network — it turned us away"
        if reason:
            # A Gjallar envelope, but refusing for a cause an unsigned caller
            # cannot have triggered. The gate is answering, and answering
            # wrongly — a signed call from the network would fare no better.
            return "FAIL", f"the gate is misconfigured: {reason}"
        return "FAIL", GATE_NO_ENVELOPE_HINT
    if status == 200:
        return "WARN", UNSIGNED_ACCEPTED_HINT
    if status is None:
        if card_fetched:
            return "WARN", UNSIGNED_TIMED_OUT_HINT
        return "FAIL", "agent unreachable"
    if reason:
        return "FAIL", f"the gate is misconfigured: {reason} (status {status})"
    return "FAIL", f"status {status}"


def self_evaluation_payload() -> dict:
    """Registration's self-evaluation call, built as registration builds it.

    gjallar-api's ``_build_signed_invoke_probe`` sends the literal text
    ``probe`` flagged ``intent=self_evaluate``, with message and JSON-RPC ids
    of ``probe``: first as ``SendMessage``, which names no task. This is that
    body minus the invocation proof, which verify holds no key to make.
    """
    return a2a_wire.build_send_message_body(
        message="probe",
        message_id="probe",
        context_id=None,
        gjallar_meta={"intent": "self_evaluate"},
        rpc_id="probe",
    )


def legacy_self_evaluation_payload() -> dict:
    """Registration's legacy ``message/send`` retry of the same call: a fresh
    uuid task id, as it always had."""
    return a2a_wire.build_legacy_message_send_body(
        message="probe",
        task_id=str(uuid.uuid4()),
        message_id="probe",
        context_id=None,
        gjallar_meta={"intent": "self_evaluate"},
        rpc_id="probe",
    )


def smoke_payload() -> dict:
    """Rung 2's unflagged message, as ``SendMessage``."""
    return a2a_wire.build_send_message_body(
        message="verify smoke probe",
        message_id="verify-1",
        context_id=None,
        rpc_id="verify-msg",
    )


def legacy_smoke_payload() -> dict:
    """Rung 2's message as the legacy ``message/send``, exactly as verify
    always sent it: the retry after a -32601."""
    return a2a_wire.build_legacy_message_send_body(
        message="verify smoke probe",
        task_id="verify-task",
        message_id="verify-1",
        context_id=None,
        rpc_id="verify-msg",
    )


def _rpc_error_label(err) -> str:
    """``JSON-RPC error <code>: <message>``, naming only the parts the agent sent.

    Like registration, a non-dict error member is itself the message.
    """
    code = err.get("code") if isinstance(err, dict) else None
    message = err.get("message") if isinstance(err, dict) else err
    label = "JSON-RPC error"
    if isinstance(code, int) and not isinstance(code, bool):
        label += f" {code}"
    if isinstance(message, str) and message:
        label += f": {message}"
    return label


def self_evaluation_verdict(response) -> tuple[str, str]:
    """Grade the self-evaluation call exactly as registration grades it.

    Registration fails the agent on a non-200, on a body that is not JSON, and
    on a JSON-RPC ``error`` member that is truthy (it tests ``if rpc_error:``).
    Every other 200 passes, because registration reads nothing else — so this
    rung reads nothing else either; whether the reply is well-formed is rung
    2's question. The one exception is the agent's own strict gate naming the
    missing signature: that says verify cannot sign, not that the agent is
    broken, so the call is untested, exactly as rung 2 treats it.
    """
    status = response.status_code
    if status in _UNSIGNED_REJECTED and gate_reason(response) == GATE_HEALTHY_REASON:
        return "SKIP", REPLY_UNTESTED_HINT
    if status != 200:
        return "FAIL", f"status {status}"
    try:
        body = response.json()
    except (ValueError, RecursionError) as exc:
        return "FAIL", f"non-JSON response: {exc}"
    err = body.get("error") if isinstance(body, dict) else None
    if err:
        return "FAIL", f"{_rpc_error_label(err)} — {EVAL_ERRORED_HINT}"
    return "PASS", ""


def _joined_text(parts: list) -> str:
    """The text of ``parts`` run together, taking any part that has a ``text``."""
    return "".join(p.get("text", "") for p in parts if isinstance(p, dict))


def _extract_reply(body: dict) -> str:
    """Pull the agent's reply text out of a send's result.

    Unwraps a 1.0 ``{"task": ...}`` / ``{"message": ...}`` result first, then
    reads the artifact shape, the task's ``status.message``, a Message's own
    ``parts``, and the direct ``{"response": ...}`` shape the SDK's own server
    also accepts. Returns "" when none carries text — which is the case worth
    reporting, so it must not raise.
    """
    result = a2a_wire.unwrap_send_result(body.get("result"))
    try:
        text = _joined_text(result["artifacts"][0]["parts"])
        if text:
            return text
    except (KeyError, IndexError, TypeError):
        pass
    # An input-required task (the agent needs a detail) carries its question
    # in ``status.message``; that is a reply, not an empty one.
    try:
        text = _joined_text(result["status"]["message"]["parts"])
        if text:
            return text
    except (KeyError, IndexError, TypeError):
        pass
    # A 1.0 agent may answer with a Message rather than a Task.
    try:
        text = _joined_text(result["parts"])
        if text:
            return text
    except (KeyError, IndexError, TypeError):
        pass
    if isinstance(result, dict) and isinstance(result.get("response"), str):
        return result["response"]
    if isinstance(body.get("response"), str):
        return body["response"]
    return ""


def _looks_like_wrong_server(html_404_seen: list[bool]) -> bool:
    """Heuristic: did at least one probe receive an HTML 404 response?

    Used by the end-of-run hint to distinguish "no server on port" from
    "wrong server on port". One HTML 404 is enough — a real Gjallar agent
    would never return that on any of our routes. Operators in this state
    need to find and kill the squatter, not start their agent harder.
    """
    return any(html_404_seen)


def _is_localhost(url: str) -> bool:
    host = _urls.host_and_port(url)[0].lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def _origin(url: str) -> str:
    scheme, netloc = _urls.scheme_and_netloc(url)
    return f"{scheme}://{netloc}"


def cmd_verify(args: argparse.Namespace) -> int:
    """Check a running agent against the unified Gjallar contract.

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

    # What fails one check and lets the next run, as npm's catch around each
    # probe does. A call that got no HTTP response raises a transport failure,
    # or InvalidURL for a URL httpx cannot build a request from (it is not an
    # HTTPError). A reply nested too deep to quote back raises RecursionError:
    # from 3.14 json.loads is bounded by the C stack, and on macOS it reads
    # bodies (about 116,000 levels) deeper than repr() and str() can follow
    # (about 70,000).
    fails_the_check = (httpx.HTTPError, httpx.InvalidURL, RecursionError)

    base = args.url.rstrip("/")
    print(f"\n  gjallar verify · {base}")
    print("  " + "─" * 62)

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
            # Pad to a fixed column so the names form one scannable column
            # and the details another. Unpadded, "replies to a real message
            # NOT TESTED" reads as a single run-on phrase.
            line = f"{line.ljust(_DETAIL_COL)} {detail}"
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
            emit("FAIL", N_CARD, f"({elapsed:.1f}s) status {r.status_code}")
        else:
            try:
                parsed = r.json()
            except (ValueError, RecursionError) as exc:
                emit("FAIL", N_CARD, f"({elapsed:.1f}s) invalid JSON: {exc}")
            else:
                # The card is whatever JSON the agent served — `null`, a list,
                # an `endpoints` that is a string — so check each type before
                # reading through it.
                endpoints = parsed.get("endpoints") if isinstance(parsed, dict) else None
                if not isinstance(endpoints, dict) or "invoke" not in endpoints:
                    emit("FAIL", N_CARD, "(missing endpoints.invoke)")
                # Store the parsed card for downstream origin check on any
                # non-FAIL outcome (PASS or WARN). Only a hard FAIL leaves
                # card_body unset so origin-match is skipped.
                elif elapsed > _CARD_FAIL_S:
                    emit("FAIL", N_CARD, f"({elapsed:.1f}s - exceeds {_CARD_FAIL_S}s budget)")
                else:
                    card_body = parsed
                    if elapsed > _CARD_WARN_S:
                        emit("WARN", N_CARD, f"({elapsed:.1f}s - slow)")
                    elif elapsed > _CARD_OK_S:
                        emit("WARN", N_CARD, f"({elapsed:.1f}s)")
                    else:
                        emit("PASS", N_CARD, f"({elapsed:.1f}s)")
    except fails_the_check as exc:
        emit("FAIL", N_CARD, f"{type(exc).__name__}: {exc}")

    # --- 2. a real message --------------------------------------------------
    try:
        r = a2a_wire.post_send_message(
            httpx.post,
            f"{base}/a2a",
            body=smoke_payload(),
            legacy_body=legacy_smoke_payload,
            headers=a2a_wire.version_headers(),
            timeout=_SEND_TIMEOUT_S,
        )
        _note_html_404(r)
        if r.status_code in _UNSIGNED_REJECTED and gate_reason(r) == GATE_HEALTHY_REASON:
            # The agent named the missing signature, so this is its own gate
            # doing its job. verify carries no signing key and never can, so
            # the handler is unreachable from here — untested, not broken.
            emit("SKIP", N_REPLY, REPLY_UNTESTED_HINT)
        elif r.status_code != 200:
            emit("FAIL", N_REPLY, f"status {r.status_code}")
        else:
            # Defensive JSON parse: a 200 OK can still carry an HTML
            # body if the operator pointed verify at the wrong port
            # (e.g., a stray dev server). Don't let that crash the CLI.
            try:
                parsed = r.json()
            except (ValueError, RecursionError) as exc:
                emit("FAIL", N_REPLY, f"non-JSON response: {exc}")
            else:
                # JSON that is not an object (`null` included) has no
                # `jsonrpc` member, so it fails the shape check below.
                body = parsed if isinstance(parsed, dict) else {}
                if body.get("jsonrpc") != "2.0":
                    emit("FAIL", N_REPLY, "response not JSON-RPC 2.0")
                elif "error" in body:
                    err = body["error"] if isinstance(body["error"], dict) else {}
                    emit("FAIL", N_REPLY, f"JSON-RPC error {err.get('code')}: {err.get('message')}")
                elif "result" not in body:
                    emit("FAIL", N_REPLY, "response has neither result nor error")
                else:
                    # The shape being right is not the same as the agent
                    # having answered. This is the one thing verify can
                    # honestly prove to a third party — that a real call
                    # got a real reply — so check the reply is actually
                    # there. WARN, not FAIL: a handler may legitimately
                    # say nothing to a nonsense input, and this command
                    # reports facts rather than inventing a new refusal.
                    reply = _extract_reply(body)
                    if reply.strip():
                        emit("PASS", N_REPLY, f"({len(reply)} chars back)")
                    else:
                        emit(
                            "WARN",
                            N_REPLY,
                            "answered with an empty reply — the endpoint is "
                            "up but returned no text",
                        )
    except fails_the_check as exc:
        emit("FAIL", N_REPLY, f"{type(exc).__name__}: {exc}")

    # --- 3. registration's self-evaluation call ----------------------------
    # The call registration makes before it lists an agent, flagged so the SDK
    # hands it to eval_llm — a path rung 2's unflagged message never reaches.
    # Registration's verdict and registration's budget, not rung 2's.
    try:
        r = a2a_wire.post_send_message(
            httpx.post,
            f"{base}/a2a",
            body=self_evaluation_payload(),
            legacy_body=legacy_self_evaluation_payload,
            headers=a2a_wire.version_headers(),
            timeout=_EVAL_TIMEOUT_S,
        )
        _note_html_404(r)
        eval_status, eval_detail = self_evaluation_verdict(r)
        emit(eval_status, N_EVAL, eval_detail)
    except fails_the_check as exc:
        emit("FAIL", N_EVAL, f"{type(exc).__name__}: {exc}")

    # --- 4. unknown method must return -32601 -----------------------------
    #        (The 0.7.x ``agenthub/self_evaluate`` method is gone since
    #        0.8.0; self-evaluation is rung 3's flagged send.)
    try:
        r = httpx.post(
            f"{base}/a2a",
            json={"jsonrpc": "2.0", "id": "verify-unk", "method": "nonexistent/foo"},
            timeout=10,
            headers=a2a_wire.version_headers(),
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
                N_PROTO,
                f"status {r.status_code} (expected 200 with JSON-RPC error body)",
            )
        else:
            try:
                body = r.json()
            except (ValueError, RecursionError) as exc:
                emit("FAIL", N_PROTO, f"non-JSON response: {exc}")
            else:
                err = body.get("error") if isinstance(body, dict) else None
                if isinstance(err, dict) and err.get("code") == -32601:
                    emit("PASS", N_PROTO, "")
                else:
                    emit("FAIL", N_PROTO, f"got {body!r}")
    except fails_the_check as exc:
        emit("FAIL", N_PROTO, f"{type(exc).__name__}: {exc}")

    # --- 5. HTTPS + origin -------------------------------------------------
    if _is_localhost(base):
        emit("PASS", N_HTTPS, "skipped — localhost")
    elif not base.startswith("https://"):
        emit("FAIL", N_HTTPS, "a remote agent must use https")
    else:
        emit("PASS", N_HTTPS, "")

    if card_body is not None:
        invoke = card_body["endpoints"]["invoke"]
        # The card is the agent's JSON, so invoke may be any JSON value, and
        # only a string can name an origin: anything else has the empty one.
        invoke_origin = _origin(invoke if isinstance(invoke, str) else "")
        if invoke_origin != _origin(base):
            emit(
                "FAIL",
                N_ORIGIN,
                f"card_url={_origin(base)} invoke={invoke_origin}",
            )
        else:
            emit("PASS", N_ORIGIN, "")

    # --- 6. signature gate -------------------------------------------------
    # Does the agent reject a call that carries no invocation proof? This is
    # the one rung where a rejection is the good outcome. It reports what the
    # gate does; it does not change how the other rungs call the agent. A
    # fetched card tells the verdict the agent is reachable, so a silent probe
    # is graded as a timeout rather than as an unreachable agent.
    gate_status, gate_detail = signature_gate_verdict(
        probe_gate(base),
        card_fetched=card_body is not None,
    )
    emit(gate_status, N_GATE, gate_detail)

    n_pass = sum(1 for s, _, _ in results if s == "PASS")
    n_warn = sum(1 for s, _, _ in results if s == "WARN")
    n_fail = sum(1 for s, _, _ in results if s == "FAIL")
    n_skip = sum(1 for s, _, _ in results if s == "SKIP")
    untested = any(s == "SKIP" and name == N_REPLY for s, name, _ in results)
    print()
    # The verdict word comes first: the last line of a long run is the one a
    # tired reader actually sees, and a bare tally makes them do arithmetic
    # to find out whether they are in trouble.
    verdict = "PROBLEMS FOUND" if n_fail else "worth a look" if n_warn else "no problems found"
    counts = f"{n_pass} ok"
    if n_skip:
        counts += f", {n_skip} not tested"
    if n_warn:
        counts += f", {n_warn} worth a look"
    counts += f", {n_fail} failed"
    print(f"verify: {verdict} · {counts}")

    if untested:
        print()
        print("  Not tested: your agent accepts only calls signed by the Gjallar")
        print("  network, and this command has no signing key — so our message")
        print("  never reached your handler. That is the correct setting for a")
        print("  deployed agent. But nothing above tells you whether your handler")
        print("  actually answers; do not read the ok's as if it did.")
        print()
        print("  To prove that yourself, run the same build with no public URL,")
        print("  which leaves the signature requirement off:")
        print("    PORT=8088 python gjallar_deploy.py")
        print("    gjallar verify http://localhost:8088")

    # When card fetch + the real message both fail with the most common
    # symptom (non-200 / non-JSON response), the operator's agent
    # almost certainly isn't running at the URL they passed. Print a
    # one-line hint instead of leaving them to puzzle out the trace.
    card_failed = any(s == "FAIL" and N_CARD in name for s, name, _ in results)
    invoke_failed = any(s == "FAIL" and name == N_REPLY for s, name, _ in results)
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
        # hint reflects the actual port the operator is targeting. A port
        # that is not a number from 0 to 65535 names nothing to look up.
        display_port = _urls.port(base) or 8080
        wrong_server = _looks_like_wrong_server(html_404_seen)
        if wrong_server:
            print(f"  hint: a process IS listening at {base}, but it's NOT your agent.")
            print("        every check got HTTP 404 with an HTML body — that's a")
            print("        web server / proxy / stale dev server, not a Gjallar agent.")
            print()
            print("        find the squatter and kill it (or use a different port):")
            print(f"          lsof -i :{display_port}                # what's on the port?")
            print("          kill <pid>                   # stop the squatter")
            print("          # then in your agent's directory:")
            print("          python gjallar_deploy.py")
            print()
            print("        prefer to use a different port for your agent?")
            print("          PORT=8081 python gjallar_deploy.py    # in agent terminal")
            print("          gjallar verify http://localhost:8081  # in this terminal")
        else:
            print(f"  hint: nothing Gjallar-shaped is responding at {base}.")
            print("        your agent runs as a long-lived foreground process — if")
            print("        you closed that terminal or Ctrl-C'd it, the agent died.")
            print()
            print("        in your agent's project directory, open a SECOND terminal")
            print("        and start it there (leave it running):")
            print("          python gjallar_deploy.py     # or python main.py")
            print()
            print("        single-terminal alternative (background the process):")
            print("          python gjallar_deploy.py > /tmp/agent.log 2>&1 &")
            print(f"          sleep 2 && gjallar verify {base_q}")

    if n_fail == 0 and card_body is not None:
        base_q = shlex.quote(base)
        print()
        print("  ready to publish")
        print()
        print("    paste this card URL at https://gjallarai.com/connect")
        print(f"      {base}/.well-known/gjallar.json")
        print()
        print("    or from this terminal — note this puts you live:")
        print(f"      gjallar publish {base_q} --email you@example.com")
        print()
        print("    (the form wants the card URL above; the command wants the")
        print("     base URL — they are deliberately different)")

    return 0 if n_fail == 0 else 1
