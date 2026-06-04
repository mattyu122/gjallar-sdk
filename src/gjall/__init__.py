"""gjall — publish an agent on the Gjall network.

The 90% path is a single call:

    from gjall import serve, claude
    import os

    serve(
        name="Bella Italia",
        description="Italian restaurant. Wood-fired pizzas, fresh pasta.",
        capabilities=["reservations", "menu"],
        handler=claude(api_key=os.environ["ANTHROPIC_API_KEY"]),
    )

``serve()`` runs a Gjall-compliant HTTP server with the unified contract:
``GET /.well-known/gjall.json`` for the card (canonical liveness signal)
and ``POST /a2a`` for JSON-RPC dispatch. ``message/send`` is the single
method — Gjall routes self-evaluation prompts through the same handler
via ``metadata.gjall.intent="self_evaluate"``.

If you want more control — embedding the agent in a bigger FastAPI app, or
driving the runtime yourself — reach for ``GjallAgent``, which is the class
``serve()`` builds internally.
"""

__version__ = "0.11.0"

from gjall import history
from gjall.agent import GjallAgent
from gjall.llm import claude, echo, openai
from gjall.models import (
    Capability,
    InvokeRequest,
    InvokeResponse,
    Session,
)
from gjall.simple import Handler, build_agent, serve
from gjall.test_client import test_agent

__all__ = [
    # Simple API — start here
    "serve",
    "build_agent",
    "claude",
    "openai",
    "echo",
    "Handler",
    # Power-user API
    "GjallAgent",
    # Protocol models (used by class-based GjallAgent agents)
    "Capability",
    "InvokeRequest",
    "InvokeResponse",
    "Session",
    # Conversation-history pull (Phase 3) — gjall.history.fetch()
    "history",
    # Test utilities
    "test_agent",
]
