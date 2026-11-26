"""gjallar — publish an agent on the Gjallar network.

The 90% path is a single call:

    from gjallar import serve, claude
    import os

    serve(
        name="Bella Italia",
        description="Italian restaurant. Wood-fired pizzas, fresh pasta.",
        capabilities=["reservations", "menu"],
        handler=claude(api_key=os.environ["ANTHROPIC_API_KEY"]),
    )

``serve()`` runs a Gjallar-compliant HTTP server with the unified contract:
``GET /.well-known/gjallar.json`` for the card (canonical liveness signal),
the same agent as a standard A2A 1.0 card at ``GET
/.well-known/agent-card.json``, and ``POST /a2a`` for JSON-RPC dispatch. ``message/send`` is the single
method — Gjallar's self-evaluation prompts arrive on it too, flagged
``metadata.gjallar.intent="self_evaluate"``. They go to ``eval_llm`` when
you pass one, else to your handler: fine for a model-only handler like
``claude(...)`` above, not for one that runs tools or paid APIs — pass
``eval_llm=eval_llm_from(ask, capabilities)`` for those.

If you want more control — embedding the agent in a bigger FastAPI app, or
driving the runtime yourself — reach for ``GjallarAgent``, which is the class
``serve()`` builds internally.
"""

__version__ = "0.36.0"

from gjallar import history
from gjallar.agent import GjallarAgent
from gjallar.capabilities import Action, CapabilitySpec
from gjallar.evaluation import (
    DEFAULT_EVALUATION_PROMPT,
    EVALUATION_UNAVAILABLE,
    InvalidVerdict,
    decline_verdict,
    eval_llm_from,
    evaluation_task,
    is_self_evaluation,
    verdict_from_reply,
)
from gjallar.guard import guarded, idempotency_key
from gjallar.harness import HarnessConfig, TaskHealth
from gjallar.harness.task_health import RecentTasksFailed
from gjallar.llm import claude, echo, openai
from gjallar.models import (
    AgentContext,
    Answer,
    Capability,
    InvokeRequest,
    InvokeResponse,
)
from gjallar.needs import (
    NEED_INPUT_PARAMETERS_SCHEMA,
    NEED_INPUT_TOOL_DESCRIPTION,
    NEED_INPUT_TOOL_NAME,
    Need,
    NeedInput,
    NeedInputValidationError,
    need_input,
    need_input_from_tool_call,
    need_input_tool,
    parse_marked,
)
from gjallar.notice import GJALLAR_NOTICE
from gjallar.simple import Handler, build_agent, define_agent, serve
from gjallar.test_client import check_agent, test_agent
from gjallar.tool_formats import Model, model, need_input_tool_spec

__all__ = [
    # Simple API — start here
    "serve",
    "build_agent",
    "define_agent",
    "claude",
    "openai",
    "echo",
    "Handler",
    # Power-user API
    "GjallarAgent",
    # Verifiable capabilities (iteration 1)
    # Capability = wire model (id/name/description/tags); CapabilitySpec is the
    # same declaration as a plain dataclass, and Action adds `scopes`.
    # `Probe`/`Assertion` were removed in 0.20.0 — see capabilities.py.
    "Capability",
    "CapabilitySpec",
    "Action",
    "Model",
    "model",
    # Security/reliability harness (iteration 1) — secure defaults + escape hatches
    "HarnessConfig",
    # When recent task failures make the agent decline Gjallar's question (0.31.0)
    "TaskHealth",
    "RecentTasksFailed",
    # Protocol models (used by class-based GjallarAgent agents)
    "InvokeRequest",
    "InvokeResponse",
    "AgentContext",
    # What an agent needs before it can go on (0.29.0) — gjallar.needs. The
    # names the npm package's root exports too (typescript/src/index.ts).
    "need_input",
    "need_input_tool",
    "need_input_tool_spec",
    "need_input_from_tool_call",
    "parse_marked",
    "NeedInput",
    "NeedInputValidationError",
    "Need",
    "NEED_INPUT_TOOL_NAME",
    "NEED_INPUT_TOOL_DESCRIPTION",
    "NEED_INPUT_PARAMETERS_SCHEMA",
    "Answer",
    # The notice above each task's message that it comes from Gjallar (0.35.0)
    # — gjallar.notice. The npm package's root exports it too.
    "GJALLAR_NOTICE",
    # Gjallar's "can you do this?" question, answered by a model and checked in
    # code (0.30.0) — gjallar.evaluation. The npm package's root exports the
    # same names (typescript/src/index.ts).
    "eval_llm_from",
    "verdict_from_reply",
    "decline_verdict",
    "is_self_evaluation",
    "evaluation_task",
    "InvalidVerdict",
    "EVALUATION_UNAVAILABLE",
    "DEFAULT_EVALUATION_PROMPT",
    # Tools that act only on the customer's approval of exactly that action,
    # redeemed once with Gjallar — gjallar.guard / gjallar.consent. The npm
    # package's root exports guardedTool and idempotencyKey.
    "guarded",
    "idempotency_key",
    # Conversation-history pull (Phase 3) — gjallar.history.fetch()
    "history",
    # Local probe helper. ``check_agent`` is the name to use; ``test_agent``
    # is the original one and stays exported for everyone already importing
    # it. Same function object either way — see test_client.py.
    "check_agent",
    "test_agent",
]
