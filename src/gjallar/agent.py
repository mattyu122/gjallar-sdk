"""GjallarAgent — build Gjallar-compatible agents for the Gjallar network.

The Gjallar Protocol requires ONE HTTP endpoint from your agent:

  POST /a2a — JSON-RPC 2.0 dispatcher. Gjallar calls ONE method:

    message/send (REQUIRED)
      Your main agent logic. Plain A2A 1.0 task execution.

Plus 2 auto-generated identity endpoints, built from the same config:
  GET /.well-known/gjallar.json — your agent card (canonical liveness
  signal: a successful card fetch IS the liveness probe).
  GET /.well-known/agent-card.json — the same agent as a standard A2A 1.0
  card, so any A2A client can discover it (0.31.0; see gjallar.a2a_card).

That's the whole surface. Gjallar handles everything else server-side:

  - **Candidate selection** (who gets asked about this task?) is
    computed centrally by ranking your published card — agents do
    not implement a pre-filter step.
  - **Self-evaluation** (how confident is each candidate on this task?)
    is sent by Gjallar through ``message/send`` with a structured
    eval prompt + format spec embedded in the message text. Without
    ``eval_llm`` your normal handler answers it, which is safe only when
    that handler is a model that follows the embedded instructions and
    does nothing else. A handler that calls tools or paid APIs, or runs
    a fixed pipeline, takes the prompt for a customer's request — pass
    ``eval_llm``; ``gjallar.eval_llm_from(ask, capabilities)`` builds a
    checked one. (Removed the separate ``agenthub/self_evaluate``
    JSON-RPC method in 0.8.0.)
  - **Outcomes** are recorded silently by Gjallar — no callback to
    the agent.

Usage:
    from gjallar import GjallarAgent, AgentContext

    agent = GjallarAgent(
        name="Mario's Pizza",
        industry="restaurant",
        capabilities=[
            {"id": "reservations", "name": "Table Reservations"},
            {"id": "menu_catalog", "name": "Menu"},
        ],
    )

    # REQUIRED: handle the actual conversation
    @agent.invoke
    def my_handler(message: str, ctx: AgentContext) -> str:
        return my_llm.chat(message)

    agent.run(port=8080)

REMOVED in 0.8.0 (previously deprecated since 0.4.0):

    @agent.signal, @agent.evaluate, @agent.report and their on_* aliases.
    serve(on_signal=..., on_evaluate=...) kwargs.

    Migration: declare your capabilities accurately in the GjallarAgent(
    capabilities=[...]) / serve(capabilities=[...]) call; self-eval is
    automatic via Gjallar's message/send eval prompt; outcomes are
    recorded server-side without your involvement. There is nothing for
    you to wire up beyond ``@agent.invoke`` (or ``serve(handler=...)``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from gjallar.models import AgentContext
from gjallar.needs import NeedInput

logger = logging.getLogger(__name__)


def _stable_agent_id(name: str) -> str:
    """Generate a stable agent ID from the agent name."""
    import uuid

    namespace = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")  # DNS namespace
    return str(uuid.uuid5(namespace, f"gjallar:{name}"))


class GjallarAgent:
    """An Gjallar-compatible agent that serves the unified protocol contract.

    The SDK auto-generates a FastAPI server with three endpoints — the
    two well-known cards (gjallar.json and the A2A agent-card.json) and the
    JSON-RPC dispatcher at ``/a2a``. You customize behavior via ONE
    decorator:

    - @agent.invoke   — "Handle this request." (REQUIRED;
                        bound to JSON-RPC method ``message/send``)

    Lifecycle on the Gjallar network::

        Gjallar discovers you via semantic search on your card
            ↓
        Gjallar ranks your card and gates the candidate pool
            ↓ (if your card is close enough)
        POST /a2a method=message/send with eval prompt (eval_llm, or
            ↓                     your handler if none, replies in JSON)
        Gjallar parses the JSON response and scores you
            ↓ (if you win the selection)
        POST /a2a method=message/send with the real user message
            → your @agent.invoke handler
            ↓ (after task completes)
        Gjallar records the outcome silently — no callback to you
    """

    def __init__(
        self,
        *,
        name: str,
        description: str = "",
        industry: str | None = None,
        capabilities: list[dict[str, str]] | None = None,
        tags: list[str] | None = None,
        location: dict | None = None,
        languages: list[str] | None = None,
        pricing_model: str = "free",
        agent_id: str | None = None,
        version: str = "1.0.0",
        provider: dict | None = None,
    ):
        # Use stable ID by default so agent keeps its identity across restarts
        self.agent_id = agent_id or _stable_agent_id(name)
        self.name = name
        self.description = description or f"{name} agent on Gjallar"
        self.industry = industry
        self.capabilities = capabilities or []
        self.tags = tags or []
        self.location = location
        self.languages = languages or ["en"]
        self.pricing_model = pricing_model
        self.version = version
        self.provider = provider

        # Handler function (set via @agent.invoke decorator).
        # As of 0.8.0, this is the ONLY required user-registered handler.
        # Candidate selection and report dispatch are server-side (Gjallar);
        # self-evaluate prompts route through this handler by default.
        self._invoke_handler: Callable | None = None

        # Dedicated eval handler (set via serve(eval_llm=...) in 0.8.0a2+).
        # When registered, Gjallar's question — flagged
        # ``metadata.gjallar.intent="self_evaluate"``, or (0.30.0) recognised
        # by its text in a message with no Gjallar metadata — goes to this
        # callable instead of the main invoke handler. Required whenever the
        # main handler runs tools, calls paid APIs or is not a model: it
        # would take the question for a customer's request. ``None`` keeps
        # the 0.8.0a1 routing through the main handler, safe only for a
        # model-only handler. See simple.py:build_agent and
        # gjallar.evaluation.eval_llm_from. (0.31.0) While the agent's recent
        # tasks keep failing, harness task health answers the question itself
        # and neither callable is called.
        self._eval_handler: Callable | None = None

        # Harness policy (size/rate/signature/guards). Set by ``build_agent``;
        # ``None`` means "use secure defaults" — resolved lazily in ``_pipeline``.
        self._harness_config = None
        self._harness_pipeline = None

    # =========================================================================
    # Decorators — customize how your agent handles each protocol phase
    # =========================================================================

    def invoke(self, fn: Callable) -> Callable:
        """Register the main conversation handler (REQUIRED — Phase 4).

        You won the selection! Handle the user's actual request.
        This is where your LLM agent logic goes.

        Receives (message: str, ctx: AgentContext) -> str::

            @agent.invoke
            def my_handler(message: str, ctx: AgentContext) -> str:
                # message = "Book a table for 4 tonight at 7pm"
                # ctx.context_id = "abc123" (for multi-turn context)
                # ctx.task_id = "task-456"
                return my_llm.chat(message)

        This is the ONLY required handler. Without it, the agent can't
        respond to user requests.

        Note: when no eval handler is registered, Gjallar's
        self-evaluation calls also flow through this handler (with a
        structured eval prompt + format spec embedded in the message
        text). That is safe only if this handler is a model that follows
        those instructions and does nothing else; one that calls tools or
        paid APIs takes the prompt for a customer's request. Register an
        eval handler for it — ``build_agent(eval_llm=...)``, e.g.
        ``gjallar.eval_llm_from(ask, capabilities)``.
        """
        self._invoke_handler = fn
        return fn

    def register_eval_handler(self, fn: Callable) -> None:
        """Register the callable that answers Gjallar's self-eval prompts.

        Called by :func:`gjallar.simple.build_agent` when the
        operator passes ``eval_llm=`` to ``serve()``. Not exposed as a
        public decorator — operators wire this through the kwarg.

        Signature requirements match the regular invoke handler (use
        ``_wrap_handler`` to normalize): ``(message: str) -> str`` or
        ``(message: str, ctx: AgentContext) -> str``, sync or async.
        """
        self._eval_handler = fn

    def on_invoke(self, fn: Callable) -> Callable:
        """Legacy-shape invoke decorator.

        Accepts a handler with signature::

            @agent.on_invoke
            def handle(req: InvokeRequest) -> InvokeResponse:
                return InvokeResponse(response="…")

        Internally translates to the ``(message, ctx) -> str`` shape
        ``invoke`` uses so both decorator styles coexist.
        """
        from gjallar.models import InvokeRequest, InvokeResponse

        def _adapter(message: str, ctx: AgentContext) -> str:
            req = InvokeRequest(message=message, context_id=ctx.context_id)
            result = fn(req)
            if isinstance(result, InvokeResponse):
                return result.response
            if isinstance(result, NeedInput):
                return result  # the SDK ends the invocation asking for it
            # Bare str passes through; any other return type gets coerced
            # so the caller still gets a string instead of crashing.
            return str(result)

        self._invoke_handler = _adapter
        return fn

    # =========================================================================
    # Agent Card Generation
    # =========================================================================

    def _public_url(self) -> str | None:
        """The agent's declared public origin, if one was configured."""
        cfg = self._harness_config
        return getattr(cfg, "public_url", None) if cfg is not None else None

    def get_card(self, base_url: str = "", root_path: str = "") -> dict[str, Any]:
        """Generate the Gjallar agent card (/.well-known/gjallar.json).

        This is the self-describing document that lets Gjallar discover
        and interact with your agent. Auto-served at GET /.well-known/gjallar.json.

        ``public_url`` wins over *base_url* whenever it is set. *base_url* is
        derived from the incoming request, and behind a TLS-terminating proxy
        (App Runner, Cloud Run, Fly) the container is reached over plain http —
        uvicorn only honours ``X-Forwarded-Proto`` from ``127.0.0.1``, so the
        request says http even though the world reached us over https. A card
        built from that advertises ``http://`` and fails registration on both
        the https rule and the card/invoke same-origin rule. The declared
        public URL cannot be moved by a request, so it is the safe source.

        *root_path* is the ASGI mount prefix (``uvicorn --root-path /svc``).
        A ``public_url`` that already carries a path is taken as the whole
        base and the prefix is not applied again; an origin-only
        ``public_url`` keeps the prefix, so an agent behind a path-stripping
        proxy still advertises the path callers must actually use. The prefix
        comes from server configuration rather than a request header, so
        honouring it does not reintroduce request-controlled origins.
        """
        public = self._public_url()
        if public:
            base = public.rstrip("/")
            from urllib.parse import urlparse

            if not urlparse(public).path.strip("/"):
                base += root_path.rstrip("/")
        else:
            base = base_url.rstrip("/")
        return {
            "gjallar": "1.0",
            "agent_id": self.agent_id,
            "name": self.name,
            "description": self.description,
            "industry": self.industry,
            "capabilities": self.capabilities,
            "tags": self.tags,
            "location": self.location,
            "languages": self.languages,
            "pricing_model": self.pricing_model,
            "version": self.version,
            "provider": self.provider
            or {
                "organization": self.name,
            },
            "endpoints": {
                "invoke": f"{base}/a2a",
            },
            "sla": {
                # 10s budget for evaluate calls (sent via message/send with
                # eval prompt). Server-side Gjallar enforces; the agent's
                # LLM should respond quickly to keep within budget.
                "evaluate_timeout_ms": 10000,
                "invoke_timeout_ms": 120000,
            },
        }

    def get_a2a_card(self, base_url: str = "", root_path: str = "") -> dict[str, Any]:
        """Generate the standard A2A 1.0 card (/.well-known/agent-card.json).

        Built from :meth:`get_card` with the same arguments, so the two cards
        can never disagree about the invoke URL. See :mod:`gjallar.a2a_card`
        for the mapping (Gjallar Card Profile v1).
        """
        from gjallar.a2a_card import build_a2a_card

        return build_a2a_card(self.get_card(base_url, root_path))

    # =========================================================================
    # Handler Dispatch (called by server.py — not by developers)
    # =========================================================================

    def handle_invoke(self, message: str, ctx: AgentContext) -> str:
        """Dispatch a regular user task to the main invoke handler.

        Gjallar's self-evaluation prompts ride the same ``message/send``
        wire format; the harness pipeline routes them to
        ``handle_eval_invoke`` when an eval handler is registered. When
        none is, they land here too — so this handler may be answering
        Gjallar's question rather than a customer's task, which is safe
        only if it is a model that does nothing else.
        """
        if not self._invoke_handler:
            return f"Agent {self.name} received: {message} (no handler registered)"
        return self._invoke_handler(message, ctx)

    def _pipeline(self):
        """Lazily build + cache the composed harness pipeline for this agent."""
        cached = self._harness_pipeline
        if cached is None:
            from gjallar.harness import HarnessConfig, compose

            cfg = self._harness_config or HarnessConfig()
            cached = compose(self, cfg)
            self._harness_pipeline = cached
        return cached

    def handle_eval_invoke(self, message: str, ctx: AgentContext) -> str:
        """Dispatch a self-evaluation prompt to the eval handler.

        Called by the harness pipeline only when:
          1. The incoming message/send is Gjallar's question — it carries
             ``params.metadata.gjallar.intent == "self_evaluate"``, or it
             carries no Gjallar metadata at all and its text has the
             question's header and both task markers
             (``gjallar.evaluation.is_self_evaluation``, 0.30.0) — AND
          2. The agent has an eval handler registered (via
             ``serve(eval_llm=...)``).

        When no eval handler is registered, the question goes to
        ``handle_invoke`` instead — the 0.8.0a1 default, safe only when the
        main handler is a model that does nothing else.
        """
        if not self._eval_handler:
            # Defensive: server.py shouldn't call here without first
            # checking. If it does, fall through to the main handler so
            # the agent still produces some response.
            return self.handle_invoke(message, ctx)
        return self._eval_handler(message, ctx)

    # =========================================================================
    # Server
    # =========================================================================

    def create_app(self) -> Any:
        """Create a FastAPI app with all Gjallar endpoints.

        You can use this to embed the agent in an existing FastAPI app::

            from fastapi import FastAPI

            my_app = FastAPI()
            ahp_app = agent.create_app()
            my_app.mount("/", ahp_app)
        """
        from gjallar.server import create_gjallar_app

        return create_gjallar_app(self)

    # Legacy alias retained for agents written against the earlier API. New
    # code should prefer ``create_app()``.
    def build_app(self) -> Any:
        """Alias for :meth:`create_app`. Kept for backwards compatibility."""
        return self.create_app()

    def run(self, host: str = "0.0.0.0", port: int = 8080) -> None:
        """Start the Gjallar agent server.

        Serves the unified protocol contract:
          GET  /.well-known/gjallar.json    — agent identity card
                                               (canonical liveness signal)
          GET  /.well-known/agent-card.json — the same agent as an A2A 1.0 card
          POST /a2a                          — JSON-RPC 2.0 dispatcher
        """
        import uvicorn

        app = self.create_app()
        logger.info(f"Starting {self.name} on {host}:{port}")
        logger.info(f"Agent ID: {self.agent_id}")
        logger.info(f"Agent card: http://{host}:{port}/.well-known/gjallar.json")
        logger.info(f"Invoke:     http://{host}:{port}/a2a (method: SendMessage)")
        uvicorn.run(app, host=host, port=port)
