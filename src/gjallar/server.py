"""FastAPI server that exposes all Gjallar protocol endpoints for a GjallarAgent."""

from __future__ import annotations

import functools
import json
import logging
import math
import os
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import anyio
import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from gjallar import a2a_wire
from gjallar.evaluation import is_self_evaluation
from gjallar.guard import _close_invocation, _open_invocation
from gjallar.harness import routes_to_evaluator
from gjallar.harness.errors import (
    AGENT_REFUSAL_RPC_CODE,
    EMPTY_REPLY_CLASS,
    AgentRefusal,
    EmptyReply,
)
from gjallar.harness.errors import HarnessReject as _HarnessReject
from gjallar.harness.floors import network_floor_problems
from gjallar.harness.guards import RateLimited
from gjallar.harness.task_health import RecentTasksFailed
from gjallar.history import Callback, _reset_callback, _set_callback
from gjallar.models import AgentContext
from gjallar.needs import (
    NeedInput,
    NeedInputValidationError,
    _close_recording,
    _open_recording,
    parse_answers,
)

# Handler dispatch gets its own CapacityLimiter, NOT anyio's process-global
# default (40 tokens, shared with everything else Starlette offloads):
# long-running LLM handlers hold their token for tens of seconds, and at
# >40 in flight the shared pool would silently re-freeze the agent — the
# exact symptom the threadpool dispatch exists to fix. Sized via
# GJALLAR_HANDLER_CONCURRENCY. The cheap guards (size, the proof's shape, the
# IP rate charge) run INLINE on the event loop via pipeline.screen BEFORE any
# limiter, so floods and junk proofs are shed in microseconds even when every
# handler slot is saturated — queued behind the limiter instead, each
# rejected-in-waiting request would pin its buffered body (up to
# max_body_bytes) in an unbounded FIFO. A proof still to verify is checked
# (blocking DID fetch) in slots of its own, and the call charged to Gjallar's
# bucket, before it waits for a handler slot: a verified call over its budget
# gets its 429 without queuing behind tasks either. Only the handler itself
# runs in the handler slots; card fetches never touch the pool and stay live
# regardless.
#
# Gjallar's self-evaluation question gets slots of its own when an eval_llm
# answers it, as many as the tasks get: with the slots shared, a question
# queued behind tasks that run for tens of seconds, and Gjallar allows about
# 20. GJALLAR_HANDLER_CONCURRENCY=1 still means no callable runs twice at once
# — one task at a time, one question at a time. A question the handler itself
# answers takes a task slot, so a handler that is not thread-safe never runs
# twice at once either.
_HANDLER_CONCURRENCY_DEFAULT = 64
_handler_limiter: anyio.CapacityLimiter | None = None
_eval_limiter: anyio.CapacityLimiter | None = None
_signature_limiter: anyio.CapacityLimiter | None = None


def _get_handler_limiter() -> anyio.CapacityLimiter:
    global _handler_limiter, _eval_limiter, _signature_limiter
    if _handler_limiter is None:
        raw = os.environ.get("GJALLAR_HANDLER_CONCURRENCY", "")
        try:
            tokens = max(1, int(raw))
        except ValueError:
            if raw:
                # Loud, not silent: this env var is the documented escape
                # hatch (=1) for non-thread-safe handlers, so a typo that
                # silently fell back to 64-way concurrency would hand the
                # operator the exact data races they tried to opt out of.
                # Unset stays silent — the default is the normal case.
                logger.warning(
                    "[gjallar] GJALLAR_HANDLER_CONCURRENCY=%r is not an "
                    "integer; using the default of %d concurrent handlers",
                    raw,
                    _HANDLER_CONCURRENCY_DEFAULT,
                )
            tokens = _HANDLER_CONCURRENCY_DEFAULT
        _handler_limiter = anyio.CapacityLimiter(tokens)
        # Rebuilt from these slots' count when next needed.
        _eval_limiter = None
        _signature_limiter = None
    return _handler_limiter


def _get_eval_limiter() -> anyio.CapacityLimiter:
    """The eval_llm's slots: as many as the tasks get, and never theirs."""
    global _eval_limiter
    # Task slots first: building them (on first use, or after a reset) drops
    # any question slots sized for the old count.
    tokens = _get_handler_limiter().total_tokens
    if _eval_limiter is None:
        _eval_limiter = anyio.CapacityLimiter(tokens)
    return _eval_limiter


def _get_signature_limiter() -> anyio.CapacityLimiter:
    """The slots a proof is verified in: as many as the tasks get, and never
    theirs, so verifying never waits behind a running task."""
    global _signature_limiter
    tokens = _get_handler_limiter().total_tokens
    if _signature_limiter is None:
        _signature_limiter = anyio.CapacityLimiter(tokens)
    return _signature_limiter


def _dispatch_limiter(agent: GjallarAgent, *, is_eval: bool) -> anyio.CapacityLimiter:
    """The slots one invocation waits for, by the rule the pipeline routes by:
    a question leaves the task slots only when the eval handler answers it."""
    if routes_to_evaluator(agent, is_eval):
        return _get_eval_limiter()
    return _get_handler_limiter()


async def _dispatch_through_pipeline(
    agent: GjallarAgent,
    *,
    message: str,
    ctx: AgentContext,
    client_ip: str,
    gjallar_meta: dict,
    request_id: str,
    is_eval: bool,
) -> str | NeedInput:
    """Run the guard pipeline + handler for one invocation, split correctly
    across the event loop and the threadpool.

    ``pipeline.screen`` runs INLINE here, before any limiter: size, the
    proof's shape and the IP rate charge, so floods and junk proofs are shed
    in microseconds even when every handler slot is saturated (see the
    limiter note at the top of this module). A proof still to verify is
    checked by ``pipeline.verify`` in the signature slots — it may fetch
    did.json — and the call charged to its bucket there. The rest — input
    guard, handler, output guard — runs in a handler slot: ``pipeline.run``
    blocks its calling thread for the whole handler call, and run inline it
    froze the event loop (a busy agent could not even serve its card). anyio
    copies the caller's contextvars into the thread, so the history-callback
    ContextVar set by the caller stays visible to the handler. Raises
    HarnessReject on guard rejection, AgentRefusal when the agent's own code
    refuses and EmptyReply on a blank reply — each route maps them to its own
    envelope shape.

    Both invoke routes MUST go through this helper: it is the single place
    that guarantees admission runs before any handler slot is waited for and
    is not re-run (double-billed) inside the thread, and that picks the
    invocation's slots.
    """
    pipeline = agent._pipeline()
    call = {
        "message": message,
        "ctx": ctx,
        "client_ip": client_ip,
        "gjallar_meta": gjallar_meta,
        "request_id": request_id,
    }
    verified = False
    if pipeline.screen(**call):
        verified = await anyio.to_thread.run_sync(
            functools.partial(pipeline.verify, **call, is_eval=is_eval),
            limiter=_get_signature_limiter(),
        )
    return await anyio.to_thread.run_sync(
        functools.partial(pipeline.run, **call, is_eval=is_eval, verified=verified),
        limiter=_dispatch_limiter(agent, is_eval=is_eval),
    )


if TYPE_CHECKING:
    from gjallar.agent import GjallarAgent

logger = logging.getLogger(__name__)


def _need_input_failure(error: NeedInputValidationError, request_id: str) -> dict[str, str]:
    """Report SDK parameter failures without logging arguments or a traceback."""
    data = error.as_dict()
    data["fix"] = "Correct the indicated need_input parameter and retry the tool call."
    data["request_id"] = request_id
    logger.warning(
        "Invalid need_input | req=%s parameter=%s issue=%s",
        request_id,
        data["parameter"],
        data["issue"],
    )
    return data


def _first_text_part(parts: Any) -> str | None:
    """Return the first TEXT part's text, or None when there is none.

    The A2A rule itself lives in :mod:`gjallar.a2a_wire`, shared verbatim with
    the network side so the two ends cannot disagree about what a Part is. In
    1.0 a Part carries exactly one of ``text`` / ``raw`` / ``url`` / ``data``
    and there is no discriminator; ``a2a_wire.part_text`` additionally refuses
    a leftover 0.3 discriminator that contradicts the member, which is what
    keeps ``{"kind": "file", "text": "receipt.pdf"}`` from becoming the
    request. That was a real bug here once: a filename was answered as if the
    customer had typed it.

    The ONE thing this wrapper adds is not A2A at all: a bare string in
    ``parts``. Nothing in any version of the spec permits it, but hand-written
    and ``curl``-driven callers send ``parts: ["hello"]`` constantly, and the
    direct-message convenience path exists precisely for them. Refusing it
    would break working agents to enforce a rule those callers were never
    claiming to follow.

    Returns None rather than "" so the caller can tell "no text part" from a
    part that legitimately carries the empty string.
    """
    for part in parts or []:
        if isinstance(part, str):
            return part
        text = a2a_wire.part_text(part)
        if text is not None:
            return text
    return None


def _rpc_response(rpc_id: Any, result: Any) -> JSONResponse:
    """One JSON-RPC 2.0 success envelope.

    The ``A2A-Version`` header is NOT added here — it is applied once, in
    middleware, so an error path or a future ninth return point cannot omit it.
    """
    return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": result})


def _rpc_error(rpc_id: Any, code: int, message: str) -> JSONResponse:
    """One JSON-RPC 2.0 error envelope, HTTP 200 as JSON-RPC requires."""
    return JSONResponse(
        {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}
    )


def _legacy_task_query(rpc_id: Any, method: str) -> JSONResponse:
    """``tasks/get`` / ``tasks/cancel``, answered as they were before 1.0 names.

    Neither answer is true — this SDK stores no tasks — but callers written
    against them read them, and they spoke the legacy name, so they get the
    legacy answer (design rule R1). A 1.0 caller gets "not found" instead.
    """
    if method == a2a_wire.METHOD_GET_TASK:
        return _rpc_response(rpc_id, {"status": {"state": a2a_wire.TASK_STATE_COMPLETED}})
    return _rpc_response(rpc_id, {"cancelled": True})


def _task_not_found(rpc_id: Any, params: Any) -> JSONResponse:
    """``GetTask`` / ``CancelTask`` in the 1.0 dialect: no task is ever held.

    The server keeps no task store, so every id is unknown, and saying so is
    the only answer a 1.0 client can trust: a fabricated COMPLETED Task is a
    false answer it has no way to detect.
    """
    task_id = params.get("id") if isinstance(params, dict) else None
    if not isinstance(task_id, str):
        return _rpc_error(
            rpc_id,
            a2a_wire.ERROR_INVALID_PARAMS,
            "Invalid params: params.id must be the task id, a string",
        )
    return _rpc_error(rpc_id, a2a_wire.ERROR_TASK_NOT_FOUND, f"Task not found: {task_id}")


def _refuse_constant(name: str) -> None:
    """``json.loads`` hook: NaN, Infinity and -Infinity are not JSON."""
    raise ValueError(f"{name} is not valid JSON")


def _finite_or_none(number: str) -> float | None:
    """``json.loads`` hook: a number too large for a double (1e400) reads as
    infinity, which JSON cannot carry back in an id. It is null, as in the npm
    SDK's answer."""
    value = float(number)
    return value if math.isfinite(value) else None


def _object_or_empty(value: Any) -> dict:
    """``value`` if it is a JSON object, else an empty one: what a field of the
    wrong type means, as in the npm SDK."""
    return value if isinstance(value, dict) else {}


def _extract_callback(gjallar_meta: dict) -> Callback | None:
    """Build a Callback from ``metadata.gjallar.callback``, or None.

    Gjallar sends ``{url, token, expires_at}`` plus an optional ``recall_url``.
    Both url and token are required; a malformed or absent block yields None, in
    which case ``history.fetch()`` raises a clear RuntimeError if the handler
    tries it. ``recall_url`` is present only when the network grants L3
    cross-session memory (customer consented); absent ⇒ ``history.recall()`` is
    locked for this invocation.
    """
    cb = gjallar_meta.get("callback")
    if not isinstance(cb, dict):
        return None
    url, token = cb.get("url"), cb.get("token")
    if not url or not token:
        return None
    return Callback(
        url=str(url),
        token=str(token),
        # ``or ""`` collapses a JSON null to "" — ``str(None)`` would be the
        # truthy string "None", which for recall_url would walk past the
        # consent gate. The empty default keeps recall locked when not granted.
        expires_at=str(cb.get("expires_at") or ""),
        recall_url=str(cb.get("recall_url") or ""),
    )


_EMPTY_REPLY_MESSAGE = f"Internal handler error ({EMPTY_REPLY_CLASS})"


def _rejection_data(rejection: _HarnessReject | AgentRefusal) -> dict:
    """The what/why/fix a guard's rejection or the agent's refusal carries,
    and the bucket a rate-limited call was charged to."""
    data = {
        "reason": rejection.reason,
        "what": rejection.what,
        "why": rejection.why,
        "fix": rejection.fix,
        "request_id": rejection.request_id,
    }
    if isinstance(rejection, RateLimited):
        data["bucket"] = rejection.bucket
    return data


def _flat_rejection(rejection: _HarnessReject | AgentRefusal) -> dict:
    """The same, in the direct ``{"message"}`` shape's flat body."""
    data = _rejection_data(rejection)
    return {"error": data.pop("what"), **data}


def _log_refusal(refusal: AgentRefusal, method: str, intent: str) -> None:
    logger.warning(
        "agent refused %s | req=%s reason=%s intent=%s",
        method,
        refusal.request_id,
        refusal.reason,
        intent,
    )


def _log_empty_reply(request_id: str, method: str, intent: str) -> None:
    logger.warning(
        "agent's reply to %s was blank after the output filters | req=%s intent=%s",
        method,
        request_id,
        intent,
    )


def create_gjallar_app(agent: GjallarAgent) -> FastAPI:
    """Create a FastAPI app serving the Gjallar protocol endpoints.

    The app publishes no request schema. FastAPI serves ``/docs``, ``/redoc``
    and ``/openapi.json`` by default, and an agent is a public network
    endpoint — so that default would hand anyone who asks a map of the attack
    surface plus a Try-it-out console aimed at a live handler. Nothing in the
    protocol reads them: Gjallar discovers an agent from
    ``/.well-known/gjallar.json`` or ``/.well-known/agent-card.json``, and a
    standard A2A client from the latter. Passing ``None`` is what actually
    removes those routes; there is no "hide" flag to forget.

    Unmounting them is not enough on its own. FastAPI builds the document on
    demand from the route table, so anything holding the app could still
    produce one describing the whole surface; every route below is therefore
    registered with ``include_in_schema=False``, which empties that document
    at the source rather than hiding the door to it. The agent still describes
    itself through its card, which says what it DOES — the request schema says
    how to construct calls against it, and no caller on this network needs
    that.
    """

    if agent._harness_config is not None:
        for problem in network_floor_problems(agent._harness_config):
            logger.warning("[gjallar] %s", problem)

    app = FastAPI(
        title=f"{agent.name} — Gjallar Agent",
        description=f"Gjallar Protocol endpoints for {agent.name}",
        version=agent.version,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def _declare_a2a_version(request: Request, call_next):  # type: ignore[no-untyped-def]
        """State which A2A version produced every ``/a2a`` answer.

        An ABSENT ``A2A-Version`` header MEANS 0.3 under the spec's own rule,
        so without this a caller negotiating with us concludes we are a 0.3
        agent no matter what we actually put in the body. Applied as
        middleware rather than at each return point because this route has
        eight of them, several on error paths, and a version header that is
        present on success and missing on failure is worse than none — it
        makes the failure look like it came from a different agent.
        """
        response = await call_next(request)
        if request.url.path.rstrip("/").endswith("/a2a"):
            response.headers[a2a_wire.A2A_VERSION_HEADER] = a2a_wire.A2A_VERSION
        return response

    # -----------------------------------------------------------------
    # Gjallar Agent Card
    # -----------------------------------------------------------------

    def _root_path(request: Request) -> str:
        """The ASGI mount prefix, from server config rather than any header.

        ``request.base_url`` already carries it, but a declared ``public_url``
        replaces base_url entirely — so the prefix has to be handed to
        ``get_card`` separately or a path-stripping proxy deployment
        advertises an invoke URL that 404s.
        """
        return str(request.scope.get("root_path") or "")

    @app.get("/.well-known/gjallar.json", include_in_schema=False)
    async def get_agent_card(request: Request) -> dict:
        base_url = str(request.base_url).rstrip("/")
        return agent.get_card(base_url, _root_path(request))

    # The same agent as a standard A2A 1.0 card, at the path A2A names, so
    # any A2A client can discover it (Gjallar Card Profile v1). Built from the
    # same base URL as gjallar.json, so the two cards cannot disagree about
    # where to call the agent. The pre-0.24.0 ``/.well-known/agent.json``
    # stays gone.
    @app.get("/.well-known/agent-card.json", include_in_schema=False)
    async def get_a2a_agent_card(request: Request) -> dict:
        base_url = str(request.base_url).rstrip("/")
        return agent.get_a2a_card(base_url, _root_path(request))

    # -----------------------------------------------------------------
    # A2A Invoke (JSON-RPC 2.0)
    # -----------------------------------------------------------------

    @app.post("/a2a", include_in_schema=False)
    async def handle_a2a(request: Request) -> JSONResponse:
        # Hard body cap BEFORE parsing — a huge or chunked body must not be
        # buffered/parsed into memory before any guard runs (transport DoS). We
        # stream and stop reading the instant we exceed the cap. The in-handler
        # SizeLimitGuard is a secondary check on the extracted message field.
        max_body = (
            agent._harness_config.max_body_bytes if agent._harness_config is not None else 1_048_576
        )
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if max_body is not None and len(raw) > max_body:
                return JSONResponse(
                    {
                        "error": f"request body exceeds the {max_body}-byte limit",
                        "reason": "body_too_large",
                        "request_id": str(uuid4()),
                    },
                    status_code=413,
                )
        try:
            body = (
                json.loads(raw, parse_constant=_refuse_constant, parse_float=_finite_or_none)
                if raw
                else {}
            )
        # RecursionError: nested past the decoder's limit, which depends on the
        # CPython version (near 1,000 levels on 3.11); the body cap admits it.
        except (ValueError, TypeError, RecursionError):
            return JSONResponse(
                {"error": "invalid JSON body", "reason": "bad_json"}, status_code=400
            )
        if not isinstance(body, dict):
            return JSONResponse(
                {"error": "JSON body must be an object", "reason": "bad_json"}, status_code=400
            )

        # Direct-invoke form: ``{"message": "..."}`` → ``{"response": "..."}``.
        # Clients that don't want to wrangle a JSON-RPC envelope (scripts,
        # curl, simple integrations, legacy probes) can POST the message
        # directly and receive a flat response. JSON-RPC callers are detected
        # by the presence of either ``jsonrpc`` or ``method`` and get the
        # full envelope back.
        if "message" in body and "method" not in body and "jsonrpc" not in body:
            return await _handle_direct_message(request, body)

        method = body.get("method", "")
        rpc_id = body.get("id", str(uuid4()))
        params = _object_or_empty(body.get("params"))

        # Both names of each method are answered; the one the caller used
        # decides the dialect of the answer (``a2a_wire`` holds the mapping).
        resolved = a2a_wire.resolve_method(method)
        if resolved is None:
            return _rpc_error(
                rpc_id, a2a_wire.ERROR_METHOD_NOT_FOUND, f"Method not found: {method}"
            )
        name, legacy = resolved
        if name == a2a_wire.METHOD_SEND_MESSAGE:
            return await _handle_message_send(request, rpc_id, params, legacy=legacy)
        if legacy:
            return _legacy_task_query(rpc_id, name)
        return _task_not_found(rpc_id, params)

    async def _handle_direct_message(request: Request, body: dict) -> JSONResponse:
        """Flat ``{"message": ...}`` → flat ``{"response": ...}`` invoke.

        No JSON-RPC envelope either direction. Useful for curl, smoke
        tests, and simple integrations that don't speak A2A.
        """
        message = str(body.get("message") or "")
        ctx = AgentContext(
            context_id=str(body.get("context_id") or body.get("sessionId") or uuid4()),
            task_id=str(body.get("task_id") or body.get("taskId") or uuid4()),
        )
        request_id = str(uuid4())
        client_ip = request.client.host if request.client else "unknown"

        needs_reset = _open_recording()
        invocation_reset = _open_invocation(is_eval=False, task_id=ctx.task_id, answers=ctx.answers)
        try:
            response_text = await _dispatch_through_pipeline(
                agent,
                message=message,
                ctx=ctx,
                client_ip=client_ip,
                gjallar_meta={},
                request_id=request_id,
                is_eval=False,
            )
        except _HarnessReject as hr:
            # Guard rejection (size/rate/signature) — actionable what/why/fix.
            return JSONResponse(_flat_rejection(hr), status_code=hr.http_status)
        except AgentRefusal as refusal:
            # The agent's own code refused: what/why/fix, but a failure's 500,
            # never the status the author chose.
            _log_refusal(refusal, "direct", "task")
            return JSONResponse(_flat_rejection(refusal), status_code=500)
        except EmptyReply:
            _log_empty_reply(request_id, "direct", "task")
            return JSONResponse({"error": _EMPTY_REPLY_MESSAGE}, status_code=500)
        except NeedInputValidationError as error:
            return JSONResponse(
                {
                    "error": "Agent produced invalid need_input parameters",
                    **_need_input_failure(error, request_id),
                },
                status_code=500,
            )
        except Exception as e:
            # Server-side gets the full traceback; the wire body gets the
            # exception class name only. The handler exception body could
            # carry user data / internal paths / secrets, and Gjallar or
            # any other caller has no need for that detail.
            logger.exception("Agent invoke failed (direct shape) req=%s", request_id)
            return JSONResponse(
                {"error": f"Internal handler error ({type(e).__name__})"},
                status_code=500,
            )
        finally:
            _close_invocation(invocation_reset)
            _close_recording(needs_reset)

        if isinstance(response_text, NeedInput):
            return JSONResponse(
                {
                    "response": response_text.question,
                    "taskId": ctx.task_id,
                    "state": a2a_wire.TASK_STATE_INPUT_REQUIRED,
                    "needs": response_text.as_wire(),
                }
            )
        return JSONResponse(
            {
                "response": response_text,
                "taskId": ctx.task_id,
            }
        )

    async def _handle_message_send(
        request: Request, rpc_id: Any, params: dict, *, legacy: bool
    ) -> JSONResponse:
        """Handle a send — the main agent invocation — in the caller's dialect.

        ``legacy`` is True when the caller used ``message/send`` rather than
        ``SendMessage``; it changes only the shape of a successful answer,
        which :func:`a2a_wire.send_message_result` renders at the one exit
        that produces a Task.
        """
        # The name the caller used, for the operator's log lines.
        method_name = (
            a2a_wire.LEGACY_METHOD_SEND_MESSAGE if legacy else a2a_wire.METHOD_SEND_MESSAGE
        )
        message_data = _object_or_empty(params.get("message"))
        raw_parts = message_data.get("parts")
        parts = raw_parts if isinstance(raw_parts, list) else []

        text = _first_text_part(parts)
        if text is None:
            # No text part anywhere. This used to fall back to
            # ``json.dumps(params)`` — handing the handler the entire JSON-RPC
            # envelope, invocation proof included, as if the customer had typed
            # it. The agent then spent a model call answering a JSON document,
            # and nothing logged an error, so the only visible symptom was a
            # nonsense reply that reads as "this agent is bad".
            #
            # A request we cannot read is a malformed request. Saying so lets
            # the caller fix it; guessing does not.
            logger.warning(
                "%s carried no text part (part members: %s) rpc_id=%s",
                method_name,
                a2a_wire.describe_parts(parts),
                rpc_id,
            )
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {
                        "code": -32602,
                        "message": (
                            "Invalid params: message.parts carries no text part. "
                            "Send at least one part shaped "
                            '{"text": "...", "mediaType": "text/plain"} '
                            "(A2A 1.0 parts are member-based; there is no 'kind')."
                        ),
                    },
                }
            )

        # A2A 1.0 puts the stable conversation identity on the message
        # itself (``params.message.contextId``), not on the params envelope.
        # Gjallar's invoker.py sets it there; older / direct callers may
        # use ``params.sessionId``; if neither is present we mint a UUID,
        # which the 1.0 answer returns. taskId lives in the same place: a 1.0
        # first send carries none and the id is minted here; a continuation
        # (and every legacy send) names one. messageId is what a 1.0
        # invocation proof binds.
        ctx = AgentContext(
            context_id=str(message_data.get("contextId") or params.get("sessionId") or uuid4()),
            task_id=str(message_data.get("taskId") or params.get("taskId") or uuid4()),
            message_id=str(message_data.get("messageId") or ""),
        )

        # Intent-based dispatch (added 0.8.0a2):
        #   Gjallar flags self-evaluation prompts with
        #   ``params.metadata.gjallar.intent == "self_evaluate"``. When
        #   the operator passed ``eval_llm=`` to serve(), we route to
        #   their eval handler — skipping any tool calls / runner
        #   setup / large context the main handler would build. When no
        #   eval handler is registered (the 0.8.0a1 default), route
        #   eval prompts to the main handler, which is safe only when that
        #   handler is a model and nothing else (see gjallar.evaluation).
        #
        # The intent flag lives in metadata, not in the message text
        # itself, so the agent's main handler (when used for evals)
        # doesn't see protocol-level noise — just the prompt the LLM
        # needs to follow. A message with NO Gjallar metadata is also read
        # by its text (0.30.0): the question copied by another caller used to
        # reach the main handler as a customer's request, whose tools then
        # ran on the question's own wording. A message that carries Gjallar
        # metadata is routed by the flag alone — Gjallar flags every question
        # and never a customer's task, so reading the text there would let a
        # task shaped like the question be answered with a verdict.
        # An explicit ``"metadata": null`` is no metadata, not a crash.
        metadata = params.get("metadata")
        gjallar_meta = metadata.get("gjallar") if isinstance(metadata, dict) else None
        gjallar_meta = gjallar_meta if isinstance(gjallar_meta, dict) else {}
        flagged = gjallar_meta.get("intent") == "self_evaluate"
        recognised = not gjallar_meta and is_self_evaluation(text)
        if recognised:
            logger.info(
                "%s routed as Gjallar's question by its text (no Gjallar metadata)", method_name
            )
        is_eval = flagged or recognised
        # Answers to a need this agent raised, on a continuation of that
        # task (see gjallar.needs). Empty on a first send.
        ctx = replace(ctx, answers=parse_answers(gjallar_meta))

        # --- Proof-of-life logging --------------------------------------------
        # Make it visible in the agent's console that the GJALLAR NETWORK is
        # really invoking this agent. A request carrying ``metadata.gjallar``
        # came from the Gjallar orchestrator (not a random A2A/curl client); an
        # ``invocationProof`` means the call was cryptographically signed by the
        # network. ``intent`` shows whether this is the broadcast self-eval pass
        # or a real task. Logged at INFO so operators see it without DEBUG.
        _intent = "self_evaluate" if is_eval else "task"
        # INFO logs metadata only (no message content) so the operator's log
        # sink never receives user PII by default; the verbatim preview is at
        # DEBUG for opt-in troubleshooting.
        if gjallar_meta:
            logger.info(
                "<== GJALLAR NETWORK invoked this agent | intent=%s | context=%s task=%s "
                "| invocationProof=%s | msglen=%d",
                _intent,
                ctx.context_id[:8],
                ctx.task_id[:8],
                "present(signed)" if gjallar_meta.get("invocationProof") else "absent",
                len(text),
            )
        else:
            logger.info(
                "<== A2A invoke (no gjallar metadata; direct/non-network caller) "
                "| task=%s | msglen=%d",
                ctx.task_id[:8],
                len(text),
            )
        logger.debug("    inbound msg preview: %r", text[:140])
        _t0 = time.perf_counter()

        # Stash the history-callback token (if Gjallar sent one) for the
        # duration of this handler call so the handler can use
        # ``gjallar.history.fetch()`` without token wrangling. Scoped via
        # a ContextVar and always reset in ``finally`` so it never leaks into
        # the next request.
        request_id = str(uuid4())
        client_ip = request.client.host if request.client else "unknown"
        callback = _extract_callback(gjallar_meta)
        cb_reset = _set_callback(callback)
        # The tool form of need_input records into this, and guarded tools
        # read what this request is (gjallar.guard); both are opened before
        # dispatch because the handler runs in a copied context.
        needs_reset = _open_recording()
        invocation_reset = _open_invocation(
            is_eval=is_eval, task_id=ctx.task_id, answers=ctx.answers
        )
        try:
            # The composed harness pipeline runs the signature gate and routes
            # eval vs task internally before invoking the handler.
            response_text = await _dispatch_through_pipeline(
                agent,
                message=text,
                ctx=ctx,
                client_ip=client_ip,
                gjallar_meta=gjallar_meta,
                request_id=request_id,
                is_eval=is_eval,
            )
        except _HarnessReject as hr:
            # Guard rejection — actionable what/why/fix, mapped to a JSON-RPC
            # error with the correlating request_id. Caught BEFORE the generic
            # Exception so it isn't mislabeled as an internal handler error.
            logger.warning(
                "guard rejected %s | req=%s reason=%s intent=%s",
                method_name,
                request_id,
                hr.reason,
                _intent,
            )
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {
                        "code": hr.rpc_code,
                        "message": hr.what,
                        "data": _rejection_data(hr),
                    },
                },
                status_code=hr.http_status,
            )
        except AgentRefusal as refusal:
            # The agent's own code refused (a validator, the handler, a filter,
            # the eval handler). It keeps its what/why/fix but leaves as the
            # handler error it is: only the SDK's guards answer 401/413/429.
            _log_refusal(refusal, method_name, _intent)
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {
                        "code": AGENT_REFUSAL_RPC_CODE,
                        "message": refusal.what,
                        "data": _rejection_data(refusal),
                    },
                }
            )
        except EmptyReply:
            _log_empty_reply(request_id, method_name, _intent)
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": AGENT_REFUSAL_RPC_CODE, "message": _EMPTY_REPLY_MESSAGE},
                }
            )
        except NeedInputValidationError as error:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {
                        "code": -32000,
                        "message": "Agent produced invalid need_input parameters",
                        "data": _need_input_failure(error, request_id),
                    },
                }
            )
        except Exception as e:
            if isinstance(e, RecentTasksFailed):
                # Registration's probe, answered on purpose while this agent's
                # recent tasks keep failing; the task-health log already said
                # why, so one line rather than a traceback.
                logger.warning(
                    "answered registration's probe with RecentTasksFailed | req=%s", request_id
                )
            else:
                # See note above: full traceback to logs, exception class only
                # on the wire so we don't leak handler-side detail.
                logger.exception(
                    "Agent %s failed (%s, intent=%s) req=%s",
                    "eval handler" if routes_to_evaluator(agent, is_eval) else "invoke handler",
                    method_name,
                    "self_evaluate" if is_eval else "task",
                    request_id,
                )
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {
                        "code": -32000,
                        "message": f"Internal handler error ({type(e).__name__})",
                    },
                }
            )
        finally:
            _close_invocation(invocation_reset)
            _close_recording(needs_reset)
            _reset_callback(cb_reset)

        logger.info(
            "==> replied to %s | task=%s intent=%s elapsed=%dms len=%d",
            "GJALLAR NETWORK" if gjallar_meta else "caller",
            ctx.task_id[:8],
            _intent,
            int((time.perf_counter() - _t0) * 1000),
            len(str(response_text)),
        )
        logger.debug("    reply preview: %r", str(response_text)[:140])
        if isinstance(response_text, NeedInput):
            # The handler cannot go on without a detail: the task is left in
            # input-required with what it needs, and Gjallar decides who
            # answers (see gjallar.needs).
            task = a2a_wire.build_input_required_task(
                task_id=ctx.task_id,
                question=response_text.question,
                needs=response_text.as_wire(),
                context_id=ctx.context_id,
            )
        else:
            task = a2a_wire.build_task_result(
                task_id=ctx.task_id,
                text=response_text,
                context_id=ctx.context_id,
            )
        return _rpc_response(rpc_id, a2a_wire.send_message_result(task, legacy=legacy))

    # Note: as of 0.8.0, ``agenthub/self_evaluate`` is no longer a
    # separate JSON-RPC method. Gjallar now sends self-evaluation
    # prompts via ``SendMessage`` / ``message/send`` (with intent flagged in
    # ``metadata.gjallar.intent``). Without ``eval_llm=`` the agent's
    # main handler processes the prompt, which is safe only for a
    # model-only handler: one that runs tools takes it for a customer's
    # request. ``eval_llm=`` (0.8.0a2) routes the prompt past the main
    # handler; ``gjallar.eval_llm_from`` (0.30.0) builds a checked one.

    return app
