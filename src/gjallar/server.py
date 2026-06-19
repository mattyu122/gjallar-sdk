"""FastAPI server that exposes all Gjallar protocol endpoints for a GjallarAgent."""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from gjallar.history import Callback, _reset_callback, _set_callback
from gjallar.models import Session

if TYPE_CHECKING:
    from gjallar.agent import GjallarAgent

logger = logging.getLogger(__name__)


def _extract_callback(gjallar_meta: dict) -> Callback | None:
    """Build a Callback from ``metadata.gjallar.callback``, or None.

    Gjallar sends ``{url, token, expires_at}``. Both url and token are
    required; a malformed or absent block yields None, in which case
    ``history.fetch()`` raises a clear RuntimeError if the handler tries it.
    """
    cb = gjallar_meta.get("callback")
    if not isinstance(cb, dict):
        return None
    url, token = cb.get("url"), cb.get("token")
    if not url or not token:
        return None
    return Callback(
        url=str(url), token=str(token), expires_at=str(cb.get("expires_at", ""))
    )


def create_gjallar_app(agent: GjallarAgent) -> FastAPI:
    """Create a FastAPI app serving the Gjallar protocol endpoints."""

    app = FastAPI(
        title=f"{agent.name} — Gjallar Agent",
        description=f"Gjallar Protocol endpoints for {agent.name}",
        version=agent.version,
    )

    # -----------------------------------------------------------------
    # Gjallar Agent Card
    # -----------------------------------------------------------------

    @app.get("/.well-known/gjallar.json")
    async def get_agent_card(request: Request) -> dict:
        base_url = str(request.base_url).rstrip("/")
        return agent.get_card(base_url)

    # Also serve A2A agent card for compatibility
    @app.get("/.well-known/agent.json")
    async def get_a2a_card(request: Request) -> dict:
        base_url = str(request.base_url).rstrip("/")
        card = agent.get_card(base_url)
        # A2A format
        return {
            "name": card["name"],
            "description": card["description"],
            "url": f"{base_url}/a2a",
            "capabilities": {
                "streaming": False,
                "pushNotifications": False,
            },
            "skills": [
                {"id": c["id"], "name": c.get("name", c["id"])}
                for c in card.get("capabilities", [])
            ],
            "version": card["version"],
        }

    # -----------------------------------------------------------------
    # A2A Invoke (JSON-RPC 2.0)
    # -----------------------------------------------------------------

    @app.post("/a2a")
    async def handle_a2a(request: Request) -> JSONResponse:
        body = await request.json()

        # Direct-invoke form: ``{"message": "..."}`` → ``{"response": "..."}``.
        # Clients that don't want to wrangle a JSON-RPC envelope (scripts,
        # curl, simple integrations, legacy probes) can POST the message
        # directly and receive a flat response. JSON-RPC callers are detected
        # by the presence of either ``jsonrpc`` or ``method`` and get the
        # full envelope back.
        if (
            "message" in body
            and "method" not in body
            and "jsonrpc" not in body
        ):
            return await _handle_direct_message(body)

        method = body.get("method", "")
        rpc_id = body.get("id", str(uuid4()))
        params = body.get("params", {})

        if method == "message/send":
            return await _handle_message_send(rpc_id, params)

        if method == "tasks/get":
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {"status": "completed"},
            })

        if method == "tasks/cancel":
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {"cancelled": True},
            })

        return JSONResponse({
            "jsonrpc": "2.0",
            "id": rpc_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        })

    async def _handle_direct_message(body: dict) -> JSONResponse:
        """Flat ``{"message": ...}`` → flat ``{"response": ...}`` invoke.

        No JSON-RPC envelope either direction. Useful for curl, smoke
        tests, and simple integrations that don't speak A2A.
        """
        message = str(body.get("message") or "")
        session = Session(
            id=str(body.get("session_id") or body.get("sessionId") or uuid4()),
            task_id=str(body.get("task_id") or body.get("taskId") or uuid4()),
        )

        try:
            response_text = agent.handle_invoke(message, session)
        except Exception as e:
            # Server-side gets the full traceback; the wire body gets the
            # exception class name only. The handler exception body could
            # carry user data / internal paths / secrets, and Gjallar or
            # any other caller has no need for that detail.
            logger.exception("Agent invoke failed (direct shape)")
            return JSONResponse(
                {"error": f"Internal handler error ({type(e).__name__})"},
                status_code=500,
            )

        return JSONResponse({
            "response": response_text,
            "taskId": session.task_id,
        })

    async def _handle_message_send(rpc_id: Any, params: dict) -> JSONResponse:
        """Handle A2A message/send — the main agent invocation."""
        message_data = params.get("message", {})
        parts = message_data.get("parts", [])

        # Extract text from message parts
        text = ""
        for part in parts:
            if isinstance(part, dict) and "text" in part:
                text = part["text"]
                break
            if isinstance(part, str):
                text = part
                break

        if not text:
            text = json.dumps(params) if params else "Hello"

        # A2A 1.0 puts the stable conversation identity on the message
        # itself (``params.message.contextId``), not on the params envelope.
        # Gjallar's invoker.py sets it there; older / direct callers may
        # use ``params.sessionId``; if neither is present we mint a UUID.
        # taskId is per-invocation and lives in the same place.
        session = Session(
            id=str(
                message_data.get("contextId")
                or params.get("sessionId")
                or uuid4()
            ),
            task_id=str(
                message_data.get("taskId")
                or params.get("taskId")
                or uuid4()
            ),
        )

        # Intent-based dispatch (added 0.8.0a2):
        #   Gjallar flags self-evaluation prompts with
        #   ``params.metadata.gjallar.intent == "self_evaluate"``. When
        #   the operator passed ``eval_llm=`` to serve(), we route to
        #   their cheap eval handler — skipping any tool calls / runner
        #   setup / large context the main handler would build. When no
        #   eval handler is registered (the 0.8.0a1 default), route
        #   eval prompts to the main handler exactly as before.
        #
        # The intent flag lives in metadata, not in the message text
        # itself, so the agent's main handler (when used for evals)
        # doesn't see protocol-level noise — just the prompt the LLM
        # needs to follow.
        gjallar_meta = params.get("metadata", {}).get("gjallar", {})
        is_eval = gjallar_meta.get("intent") == "self_evaluate"

        # --- Proof-of-life logging --------------------------------------------
        # Make it visible in the agent's console that the GJALLAR NETWORK is
        # really invoking this agent. A request carrying ``metadata.gjallar``
        # came from the Gjallar orchestrator (not a random A2A/curl client); an
        # ``invocationProof`` means the call was cryptographically signed by the
        # network. ``intent`` shows whether this is the broadcast self-eval pass
        # or a real task. Logged at INFO so operators see it without DEBUG.
        _intent = "self_evaluate" if is_eval else "task"
        if gjallar_meta:
            logger.info(
                "<== GJALLAR NETWORK invoked this agent | intent=%s | context=%s task=%s "
                "| invocationProof=%s | msg=%r",
                _intent, session.id[:8], session.task_id[:8],
                "present(signed)" if gjallar_meta.get("invocationProof") else "absent",
                text[:140],
            )
        else:
            logger.info(
                "<== A2A invoke (no gjallar metadata; direct/non-network caller) "
                "| task=%s | msg=%r",
                session.task_id[:8], text[:140],
            )
        _t0 = time.perf_counter()

        # Stash the history-callback token (if Gjallar sent one) for the
        # duration of this handler call so the handler can use
        # ``gjallar.history.fetch()`` without token wrangling. Scoped via
        # a ContextVar and always reset in ``finally`` so it never leaks into
        # the next request.
        callback = _extract_callback(gjallar_meta)
        cb_reset = _set_callback(callback)
        try:
            if is_eval and agent._eval_handler is not None:
                response_text = agent.handle_eval_invoke(text, session)
            else:
                response_text = agent.handle_invoke(text, session)
        except Exception as e:
            # See note above: full traceback to logs, exception class only
            # on the wire so we don't leak handler-side detail.
            logger.exception(
                "Agent %s failed (message/send, intent=%s)",
                "eval handler" if is_eval and agent._eval_handler else "invoke handler",
                "self_evaluate" if is_eval else "task",
            )
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {
                    "code": -32000,
                    "message": f"Internal handler error ({type(e).__name__})",
                },
            })
        finally:
            _reset_callback(cb_reset)

        logger.info(
            "==> replied to %s | task=%s intent=%s elapsed=%dms len=%d | reply=%r",
            "GJALLAR NETWORK" if gjallar_meta else "caller",
            session.task_id[:8], _intent,
            int((time.perf_counter() - _t0) * 1000),
            len(response_text), response_text[:140],
        )
        return JSONResponse({
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "taskId": session.task_id,
                "status": {"state": "completed"},
                "artifacts": [
                    {
                        "parts": [{"kind": "text", "text": response_text}],
                    }
                ],
            },
        })

    # Note: as of 0.8.0, ``agenthub/self_evaluate`` is no longer a
    # separate JSON-RPC method. Gjallar now sends self-evaluation
    # prompts via ``message/send`` (with intent flagged in
    # ``metadata.gjallar.intent``). By default the agent's main handler
    # processes the prompt and its LLM follows the embedded JSON-format
    # spec. As of 0.8.0a2, agents can optionally pass ``eval_llm=`` to
    # ``serve()`` for a cheaper code path that skips the main handler
    # on eval prompts.

    return app
