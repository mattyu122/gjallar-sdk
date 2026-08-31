"""Adapter templates for wrapping an existing agent with ``serve()``.

These are single-file stubs the user drops into an existing project. Each
template imports the user's framework, builds a minimal ``handler`` that
forwards ``message: str -> str``, and calls ``serve()`` with the card
metadata.

Every template leaves one or more ``TODO:`` lines where the user needs to
paste the import path to their existing agent. The templates intentionally
do NOT try to auto-detect the user's codebase — inspection across frameworks
is fragile, and a 30-second paste is better than a brittle magic probe.

Frameworks supported:
  - google-adk          : Google Agent Development Kit — project exports a
                          top-level Agent / LlmAgent instance. Template
                          wraps it in a fresh Runner.
  - google-adk-handler  : Google Agent Development Kit — project ALREADY
                          wraps its own Runner internally and exports a
                          ``handler(message) -> str`` callable. Template
                          forwards directly without building a second
                          Runner. (Auto-selected by wrap_detection when
                          a top-level ``def handler(`` is found AND no
                          top-level Agent/LlmAgent instance exists.)
  - langgraph           : LangGraph compiled StateGraph
  - crewai              : CrewAI Crew
  - openai-assistants   : OpenAI Assistants API (beta.threads)
  - openai-agents       : OpenAI Agents SDK — ``agents.Agent`` run through
                          ``Runner.run()``
  - claude-agent-sdk    : Claude Agent SDK — one-shot ``query()`` stream;
                          assistant text blocks are collected into the reply
  - bedrock             : AWS Bedrock AgentCore (invoke_agent)
  - openrouter          : Any OpenRouter-hosted model, through gjallar's own
                          httpx-based ``openai()`` handler with ``base_url``
                          pointed at https://openrouter.ai/api/v1. Unlike the
                          other targets there is no existing agent to import —
                          the generated file IS the agent, so it is also the
                          only template that renders a ``system=`` prompt
                          (see ``render_system_kwarg``). The TODOs left are
                          the API key, the system prompt, and the first
                          Action's copy.
  - custom              : Blank-slate function signature with TODOs
"""

from __future__ import annotations


# ---------------------------------------------------------------------------
# Action scaffold — parity with the TypeScript build
# ---------------------------------------------------------------------------

_PLACEHOLDER_CAPABILITY = "your_capability_id"


def render_actions_literal(capabilities) -> str:
    """Render the ``actions = [...]`` statement for a wrap template.

    Ported from the TypeScript build's ``renderActions`` (adapters.ts), which
    shipped this shape from day one; Python carried a commented example
    instead. The first capability is promoted to a full ``Action`` with
    ``description`` and ``tags`` TODOs; the rest stay routable strings with a
    nudge to grow them the same way.

    The ``probe=Probe(...)`` block these templates used to emit was removed in
    0.20.0 along with ``Probe`` itself. It wrote an unsatisfiable TODO into the
    user's own repo specifically so publish would refuse an unedited
    scaffold — a gate that stopped honest operators and stopped nobody else,
    since the operator also wrote the answer key.

    What is left carries real weight, but not the weight this docstring used to
    claim. Per-capability ``description`` and ``tags`` are embedded in their own
    rows, one per capability, and the registry reads those rows only while
    scoring agents a card-level search already returned. The text that decides
    whether an agent enters that candidate pool at all is the AGENT-level
    ``description`` passed to ``define_agent()``. The comment this function
    emits says so, because it is written into the operator's own repository and
    will outlive any doc page we publish.

    Ids are ``repr()``-rendered so an adversarial value stays an inert
    literal, matching how the rest of the template is rendered.
    """
    ids = list(capabilities) or [_PLACEHOLDER_CAPABILITY]
    first, rest = ids[0], ids[1:]
    desc_todo = f"TODO: what {first} does, in your customer's words"
    lines = [
        "# TODO (2 of 2): fill in the first Action below.",
        "#",
        "# Two fields, two different jobs. The agent-level `description` in",
        "# define_agent() below is the text a customer's question is matched",
        "# against — it is what decides whether you are found at all. The",
        "# per-capability `description` and `tags` here are your claim in your",
        "# own words: they are what a person reads before choosing you, and",
        "# they can raise your score once you are already a candidate. They",
        "# cannot make you one, so do not thin out the agent-level description",
        "# on the strength of these.",
        "#",
        "# The network checks neither. Write them the way you would describe",
        "# this agent to a customer.",
        "actions = [",
        "    Action(",
        f"        id={first!r},",
        f"        description={desc_todo!r},  # 1-2 sentences, e.g. \"Book, change or cancel a table\"",
        "        tags=(\"TODO: a search term\", \"TODO: another\"),  # 3-6 terms a customer would type, e.g. \"booking\", \"table\"",
        "    ),",
    ]
    lines += [
        f"    {rid!r},  # TODO: grow into an Action like the one above so it can be found"
        for rid in rest
    ]
    lines.append("]")
    return "\n".join(lines)


# The placeholder written when ``wrap`` renders an openrouter adapter and the
# operator passed no ``--system``. It follows ``gjallar init``'s convention —
# a value that starts with ``TODO:`` is a value still owed by the operator —
# rather than the numbered ``TODO (n of m)`` convention used for the file's
# structural edits, because this one is a field to write, not a line to fix.
#
# ``description`` is deliberately NOT interpolated here. ``wrap`` may itself
# have left the description as a TODO string, and a TODO nested inside a TODO
# reads as neither.
_SYSTEM_PROMPT_TODO = (
    "TODO: You are {name}. Add 2-3 sentences on this agent's role and "
    "key constraints."
)


def render_system_kwarg(system_prompt: str | None, name: str) -> str:
    """Render the ``system=`` argument for the openrouter adapter template.

    Only openrouter gets one, and the reason is structural rather than a
    preference. Every other template forwards to an agent the operator already
    built and configured elsewhere; that agent's own system prompt is the live
    one, so a prompt written here would be dead text at best and a silent
    override of the operator's configuration at worst. The openrouter file has
    no such agent to forward to — it *is* the agent — so this string is the
    entire personality of what gets published.

    Passing ``None`` (no ``--system`` given) renders the TODO placeholder, so
    an unedited scaffold says out loud that it is still shipping a stub
    personality instead of quietly publishing one.
    """
    body = (
        system_prompt
        if system_prompt is not None
        else _SYSTEM_PROMPT_TODO.format(name=name)
    )
    return "\n".join(
        [
            "    # The LLM's system prompt — shapes every response. 2-3",
            "    # sentences, specific to this agent's role and key",
            "    # constraints. There is no agent of your own behind this",
            "    # file, so nothing else decides how it answers: this string",
            "    # is the whole personality you are publishing.",
            f"    system={body!r},",
        ]
    )


# Design note (0.8.0a4, amended for wrap parity): the wrap templates emit
# only the required kwargs — name, description, industry, actions, brain —
# plus the ``actions = [...]`` statement ``render_actions_literal`` builds.
# The full signature accepts ~10 more (agent-level tags, location,
# languages, pricing_model, version, provider, eval_llm, ...), and we
# deliberately don't surface those in the generated ``gjallar_deploy.py``.
#
# Two documented exceptions, both for the same reason — the field can only be
# set here, because it has to be on the card the agent itself serves:
#   * per-capability ``Action(tags=...)`` on the promoted first capability;
#   * ``system=`` on the openrouter template's brain (``render_system_kwarg``),
#     which is not card metadata at all but the agent's own personality, and
#     that template has no wrapped agent to carry it.
#
# Reasoning for the rest: listing metadata can be edited later, in the console,
# without redeploying the agent — so putting it in generated code makes an
# operator redeploy to change a tag. Code stays minimal; the listing fields
# live where they can be revised.
#
# DO NOT re-introduce an optional-kwargs hint here without a strong product
# reason. The bar is the one the two exceptions clear: the value cannot be set
# anywhere else.


GOOGLE_ADK_TEMPLATE = '''\
"""Gjallar deployment adapter for a Google ADK agent.

Wraps the existing Google ADK agent so it speaks Gjallar. Your agent file stays
unchanged — this adapter imports it and forwards calls.
"""
from __future__ import annotations

import asyncio
import os

from gjallar import Action, define_agent

{agent_import_block}

# Google ADK imports. These are part of google-adk, not gjallar.
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai.types import Content, Part


# ADK requires a session service. In-memory is fine per-instance; swap to
# VertexAiSessionService or DatabaseSessionService for multi-replica setups.
_session_service = InMemorySessionService()
_runner = Runner(
    agent=my_agent,
    app_name="{name_slug}",
    session_service=_session_service,
)


async def handler(message: str, ctx) -> str:
    """Drive the ADK Runner; return the agent's final text response."""
    # Ensure an ADK ctx exists for this conversation. Gjallar supplies
    # a context_id we can reuse so multi-turn state works.
    adk_session_id = ctx.context_id
    try:
        await _session_service.create_session(
            app_name="{name_slug}",
            user_id="gjallar",
            # ADK's own kwarg. Gjallar calls this a context_id, ADK calls it a
            # session_id; do not rename it to match ours (0.17.0's Session ->
            # AgentContext sweep did, and every generated ADK adapter raised
            # TypeError on its first message until 0.20.0).
            session_id=adk_session_id,
        )
    except Exception:
        # already exists, that's fine
        pass

    content = Content(role="user", parts=[Part(text=message)])
    final_text = ""
    async for event in _runner.run_async(
        user_id="gjallar",
        session_id=adk_session_id,  # ADK's kwarg — see the note above
        new_message=content,
    ):
        if event.is_final_response() and event.content and event.content.parts:
            final_text = event.content.parts[0].text or ""
    return final_text or "(no response)"


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


GOOGLE_ADK_HANDLER_TEMPLATE = '''\
"""Gjallar deployment adapter for a Google ADK project (handler passthrough).

This pattern applies when your project already wraps its ADK Runner
internally and exposes a top-level ``handler(message: str) -> str``
callable (sync or async). The SDK introspects the callable via
``inspect.iscoroutinefunction`` and dispatches correctly — no second
Runner needed; ``brain=my_agent`` forwards directly.

When to use which Google ADK template:
  * ``--framework google-adk`` — your project exports an ``Agent`` /
    ``LlmAgent`` instance at module level. Template wraps it in a fresh
    Runner.
  * ``--framework google-adk-handler`` (this file) — your project exports
    a callable handler instead. Template forwards directly.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import Action, define_agent

{agent_import_block}


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=my_agent,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


LANGGRAPH_TEMPLATE = '''\
"""Gjallar deployment adapter for a LangGraph agent.

Wraps an existing compiled LangGraph so it speaks Gjallar. Your graph stays
unchanged.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import Action, define_agent

{agent_import_block}


async def handler(message: str, ctx) -> str:
    """Invoke the graph with the user's message; return last AI response."""
    config = {{"configurable": {{"thread_id": ctx.context_id}}}}
    result = await my_agent.ainvoke(
        {{"messages": [{{"role": "user", "content": message}}]}},
        config=config,
    )
    # Extract the last assistant message. LangGraph state shapes vary —
    # adjust this if your graph stores messages under a different key.
    messages = result.get("messages", [])
    if not messages:
        return "(no response)"
    last = messages[-1]
    # Support both langchain_core.messages objects and plain dicts
    content = getattr(last, "content", None) or last.get("content", "")
    return content or "(no response)"


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


CREWAI_TEMPLATE = '''\
"""Gjallar deployment adapter for a CrewAI crew.

Wraps an existing Crew so it speaks Gjallar. Your crew stays unchanged.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import Action, define_agent

{agent_import_block}


async def handler(message: str) -> str:
    """Kick off the crew with the user's message; return the final output."""
    result = await my_agent.kickoff_async(inputs={{"user_message": message}})
    # CrewOutput has .raw for the final synthesized text.
    return getattr(result, "raw", None) or str(result)


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


OPENAI_ASSISTANTS_TEMPLATE = '''\
"""Gjallar deployment adapter for an OpenAI Assistants API assistant.

Wraps an existing assistant (already created via the Assistants API) so it
speaks Gjallar. Uses the beta.threads runtime.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import Action, define_agent
from openai import AsyncOpenAI

{agent_import_block}

_client = AsyncOpenAI()


# One OpenAI thread per Gjallar conversation. AgentContext carries no scratch
# dict — Gjallar bundles prior turns into `message` instead — so the mapping
# lives here. A plain dict is fine for a single process; reach for Redis or a
# table if you run more than one replica.
_threads: dict[str, str] = {{}}


async def handler(message: str, ctx) -> str:
    """Run the assistant on a thread; return the last assistant message."""
    thread_id = _threads.get(ctx.context_id)
    if not thread_id:
        thread = await _client.beta.threads.create()
        thread_id = thread.id
        _threads[ctx.context_id] = thread_id

    await _client.beta.threads.messages.create(
        thread_id=thread_id, role="user", content=message,
    )
    run = await _client.beta.threads.runs.create_and_poll(
        thread_id=thread_id, assistant_id=my_agent,
    )
    if run.status != "completed":
        return f"(assistant run ended with status: {{run.status}})"

    msgs = await _client.beta.threads.messages.list(thread_id=thread_id, limit=1)
    if not msgs.data:
        return "(no response)"
    parts = [p.text.value for p in msgs.data[0].content if p.type == "text"]
    return "".join(parts) or "(no response)"


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


BEDROCK_TEMPLATE = '''\
"""Gjallar deployment adapter for an AWS Bedrock AgentCore agent.

Wraps an existing Bedrock agent (AGENT_ID, AGENT_ALIAS_ID) so it speaks Gjallar.
"""
# agent: {name_slug}
from __future__ import annotations

import os

import boto3
from gjallar import Action, define_agent

{agent_import_block}

AGENT_ID = os.environ["BEDROCK_AGENT_ID"]          # e.g. "ABCDEFGHIJ"
AGENT_ALIAS_ID = os.environ.get("BEDROCK_AGENT_ALIAS_ID", "TSTALIASID")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")

_client = boto3.client("bedrock-agent-runtime", region_name=AWS_REGION)


async def handler(message: str, ctx) -> str:
    """Invoke the Bedrock agent; stitch the streaming completion chunks."""
    # boto3 is synchronous. Run it in a thread so we don't block the
    # asyncio worker loop.
    import asyncio

    def _invoke_sync() -> str:
        resp = _client.invoke_agent(
            agentId=AGENT_ID,
            agentAliasId=AGENT_ALIAS_ID,
            sessionId=ctx.context_id,
            inputText=message,
        )
        pieces: list[str] = []
        for event in resp.get("completion", []):
            chunk = event.get("chunk")
            if chunk and "bytes" in chunk:
                pieces.append(chunk["bytes"].decode("utf-8"))
        return "".join(pieces) or "(no response)"

    return await asyncio.to_thread(_invoke_sync)


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


# NOTE: ``HTTP_TEMPLATE`` was removed in 0.9.0. It created a SECOND
# service that proxied to the operator's already-deployed agent —
# doubled infra surface and added 50-100ms per invoke for no
# architectural benefit. Operators with an existing endpoint now have
# better options:
#   * Mount Gjallar into your existing FastAPI app (one service, zero hop)
#   * Implement the 2-route Gjallar spec in any language (no Python needed)
# See ``docs/protocols/Gjallar-migration-http-shim.md`` for migration
# recipes (Express, Go net/http, FastAPI router-mount).


CUSTOM_TEMPLATE = '''\
"""Gjallar deployment adapter — custom.

Fill in the handler body. Anything works: call an LLM directly, drive a
framework, hit an internal service, etc. Must return a string.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import Action, define_agent

{agent_import_block}


async def handler(message: str, ctx) -> str:
    # TODO: replace with your agent invocation.
    # `message` is the user's text. `ctx` gives you:
    #   - ctx.context_id  (conversation id, stable across every turn)
    #   - ctx.task_id     (this one invocation)
    # That is all it carries. There is no scratch dict: Gjallar bundles the
    # earlier turns into `message` for you, and anything else you want to keep
    # per conversation you store yourself, keyed by ctx.context_id.
    #
    # Two lines, whatever your framework:
    #     result = await my_agent.run(message)
    #     return result.text or "(no response)"
    return f"You said: {{message}}"


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


OPENAI_AGENTS_TEMPLATE = '''\
"""Gjallar deployment adapter for an OpenAI Agents SDK agent.

Wraps an existing ``agents.Agent`` so it speaks Gjallar. Your agent stays
unchanged — this adapter imports it and forwards calls via the Runner.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import Action, define_agent
from agents import Runner

{agent_import_block}


async def handler(message: str, ctx) -> str:
    """Run the agent on the user's message; return the final output text."""
    result = await Runner.run(my_agent, message)
    return result.final_output or "(no response)"


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


CLAUDE_AGENT_SDK_TEMPLATE = '''\
"""Gjallar deployment adapter for a Claude Agent SDK agent.

Wraps the claude_agent_sdk one-shot ``query()`` so it speaks Gjallar. If your
project configures a ``ClaudeAgentOptions`` (system prompt, tools), pass it to
``query(prompt=message, options=my_agent)`` below.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import Action, define_agent
from claude_agent_sdk import AssistantMessage, TextBlock, query

{agent_import_block}


async def handler(message: str, ctx) -> str:
    """Stream the one-shot query and collect the assistant's text reply."""
    parts: list[str] = []
    async for msg in query(prompt=message):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    parts.append(block.text)
    return "".join(parts) or "(no response)"


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


OPENROUTER_TEMPLATE = '''\
"""Gjallar deployment adapter backed by OpenRouter.

There is no existing agent to wrap: this file IS the agent. The brain is
gjallar's own httpx-based ``openai()`` handler pointed at OpenRouter's
OpenAI-compatible endpoint — one API key, any model OpenRouter hosts, and
nothing to install beyond gjallar itself.

Because there is no agent behind this file, its ``system=`` prompt is this
agent's whole personality. Any value starting with ``TODO:`` is still owed.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import Action, define_agent, openai

{agent_import_block}

# Any model id on https://openrouter.ai/models works here — the default is
# a strong general-purpose pick. Other examples: "openai/gpt-4o-mini",
# "google/gemini-2.5-flash", "meta-llama/llama-3.3-70b-instruct".
OPENROUTER_MODEL = "anthropic/claude-sonnet-4.5"

handler = openai(
    api_key=os.environ["OPENROUTER_API_KEY"],
    base_url="https://openrouter.ai/api/v1",
    model=OPENROUTER_MODEL,
{system_block}
)


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


ADAPTER_TEMPLATES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    # framework-key : (template, filename, extra_pip_deps_to_suggest)
    "google-adk": (GOOGLE_ADK_TEMPLATE, "gjallar_deploy.py", ("google-adk",)),
    "google-adk-handler": (
        GOOGLE_ADK_HANDLER_TEMPLATE, "gjallar_deploy.py", ("google-adk",),
    ),
    "langgraph": (LANGGRAPH_TEMPLATE, "gjallar_deploy.py", ("langgraph",)),
    "crewai": (CREWAI_TEMPLATE, "gjallar_deploy.py", ("crewai",)),
    "openai-assistants": (
        OPENAI_ASSISTANTS_TEMPLATE, "gjallar_deploy.py", ("openai",),
    ),
    "openai-agents": (OPENAI_AGENTS_TEMPLATE, "gjallar_deploy.py", ("openai-agents",)),
    "claude-agent-sdk": (
        CLAUDE_AGENT_SDK_TEMPLATE, "gjallar_deploy.py", ("claude-agent-sdk",),
    ),
    "bedrock": (BEDROCK_TEMPLATE, "gjallar_deploy.py", ("boto3",)),
    # NOTE: the empty deps tuple is deliberate. The brain is gjallar's own
    # httpx-based openai() handler (llm.py) and httpx is already a core
    # dependency — suggesting the `openai` pip package here would append a
    # requirement the generated file never imports.
    "openrouter": (OPENROUTER_TEMPLATE, "gjallar_deploy.py", ()),
    # NOTE: ``"http"`` was removed in 0.9.0 — see the design note where
    # HTTP_TEMPLATE used to live. Existing gjallar_deploy.py files
    # generated by the old shim keep working forever (the runtime
    # doesn't care which framework generated them); only the wrap
    # CLI flag is gone.
    "custom": (CUSTOM_TEMPLATE, "gjallar_deploy.py", ()),
}

SUPPORTED_FRAMEWORKS: tuple[str, ...] = tuple(ADAPTER_TEMPLATES.keys())
