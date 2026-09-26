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
``GET /.well-known/gjallar.json`` for the card (canonical liveness signal)
and ``POST /a2a`` for JSON-RPC dispatch. ``message/send`` is the single
method — Gjallar routes self-evaluation prompts through the same handler
via ``metadata.gjallar.intent="self_evaluate"``.

If you want more control — embedding the agent in a bigger FastAPI app, or
driving the runtime yourself — reach for ``GjallarAgent``, which is the class
``serve()`` builds internally.
"""

__version__ = "0.29.2"

from gjallar import history
from gjallar.agent import GjallarAgent
from gjallar.capabilities import Action, CapabilitySpec
from gjallar.harness import HarnessConfig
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
    need_input,
    need_input_from_tool_call,
    need_input_tool,
    parse_marked,
)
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
    "Need",
    "NEED_INPUT_TOOL_NAME",
    "NEED_INPUT_TOOL_DESCRIPTION",
    "NEED_INPUT_PARAMETERS_SCHEMA",
    "Answer",
    # Conversation-history pull (Phase 3) — gjallar.history.fetch()
    "history",
    # Local probe helper. ``check_agent`` is the name to use; ``test_agent``
    # is the original one and stays exported for everyone already importing
    # it. Same function object either way — see test_client.py.
    "check_agent",
    "test_agent",
]
