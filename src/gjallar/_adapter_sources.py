"""The adapter source templates ``gjallar init`` renders.

Split out of ``adapters.py`` when that file passed the project's 800-line
budget: the twelve templates are ~600 lines of generated-code text, and the
registry and render logic that use them are a different kind of thing. Only
``adapters.py`` imports from here — the templates are addressed through
``ADAPTER_TEMPLATES``, never by name — so this module has no API of its own
to keep stable.

Each template is a plain ``str`` with ``{placeholder}`` slots filled by
``adapters.render_adapter_source``. None is an f-string: the generated code
is full of braces, and interpolating at definition time would fight them.
"""

from __future__ import annotations

# Design note (0.8.0a4, amended when the two scaffolders merged): these
# templates emit only the required kwargs — name, description, industry,
# actions, brain —
# plus the ``actions = [...]`` statement ``render_actions_literal`` builds.
# The full signature accepts ~10 more (agent-level tags, location,
# languages, pricing_model, version, provider, ...), and we
# deliberately don't surface those in the generated ``gjallar_deploy.py``.
#
# Three documented exceptions, all for the same reason — the value can only be
# set here, in the agent's own code:
#   * per-capability ``Action(tags=...)`` on the promoted first capability,
#     which has to be on the card the agent itself serves;
#   * ``system=`` on the provider-backed templates' brain
#     (``render_system_kwarg``), which is not card metadata at all but the
#     agent's own personality, and those templates have no wrapped agent to
#     carry it;
#   * ``eval_llm=eval_llm_from(ask, actions)`` on every template whose handler
#     runs tools (0.31.0). Without it Gjallar's "can you do this?" question
#     reaches that handler and the tools run on the question's own words; five
#     of six production agents did. ``ask`` is one plain call on the
#     framework's own model client, and a callable is code, not listing
#     metadata. The provider-backed brains are already that one plain call, and
#     ``custom`` echoes, so neither gets one.
#
# Reasoning for the rest: listing metadata can be edited later, in the console,
# without redeploying the agent — so putting it in generated code makes an
# operator redeploy to change a tag. Code stays minimal; the listing fields
# live where they can be revised.
#
# DO NOT re-introduce an optional-kwargs hint here without a strong product
# reason. The bar is the one the three exceptions clear: the value cannot be
# set anywhere else.


GOOGLE_ADK_TEMPLATE = '''\
"""Gjallar deployment adapter for a Google ADK agent.

Wraps the existing Google ADK agent so it speaks Gjallar. Your agent file stays
unchanged — this adapter imports it and forwards calls.
"""
from __future__ import annotations

import asyncio
import functools
import os

from gjallar import Action, define_agent, eval_llm_from

{agent_import_block}

# Google ADK imports. These are part of google-adk, not gjallar.
from google import genai
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai.types import (
    AutomaticFunctionCallingConfig,
    Content,
    GenerateContentConfig,
    HttpOptions,
    Part,
)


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


# The model ask() below calls. Any Gemini model your key can use works; this
# is ADK's own default.
EVAL_MODEL = "gemini-3.5-flash"


@functools.cache
def _gemini() -> genai.Client:
    # Built on first use, not at import: with no key set the evaluator then
    # reports "unavailable" instead of the agent failing to start.
    return genai.Client()  # reads GOOGLE_API_KEY, GEMINI_API_KEY or Vertex AI settings


def ask(system: str, prompt: str) -> str:
    """One plain model call for Gjallar's self-evaluation: no tools, its own timeout."""
    # A plain def on purpose: the SDK runs it on the request's own thread, clear
    # of the event loop your agent's tools run on, so no tool can hold it up.
    reply = _gemini().models.generate_content(
        model=EVAL_MODEL,
        contents=prompt,
        config=GenerateContentConfig(
            system_instruction=system,
            http_options=HttpOptions(timeout=10_000),  # milliseconds, per read
            automatic_function_calling=AutomaticFunctionCallingConfig(disable=True),
        ),
    )
    return reply.text or ""


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
    # Without this, Gjallar's "can you do this?" question runs your agent's tools.
    eval_llm=eval_llm_from(ask, actions),
    # Lets your model say what it needs with no tool wired: the SDK adds one
    # instruction to each message and reads a GJALLAR_NEED line from the reply,
    # ending the turn asking Gjallar for that detail. See docs/guides/03-examples.md.
    auto_needs=True,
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

import functools
import os

from gjallar import Action, define_agent, eval_llm_from

{agent_import_block}

# google-genai comes with google-adk; ask() below calls it directly.
from google import genai
from google.genai.types import (
    AutomaticFunctionCallingConfig,
    GenerateContentConfig,
    HttpOptions,
)


# The model ask() below calls. Any Gemini model your key can use works; this
# is ADK's own default.
EVAL_MODEL = "gemini-3.5-flash"


@functools.cache
def _gemini() -> genai.Client:
    # Built on first use, not at import: with no key set the evaluator then
    # reports "unavailable" instead of the agent failing to start.
    return genai.Client()  # reads GOOGLE_API_KEY, GEMINI_API_KEY or Vertex AI settings


def ask(system: str, prompt: str) -> str:
    """One plain model call for Gjallar's self-evaluation: no tools, its own timeout."""
    # A plain def on purpose: the SDK runs it on the request's own thread, clear
    # of the event loop your agent's tools run on, so no tool can hold it up.
    reply = _gemini().models.generate_content(
        model=EVAL_MODEL,
        contents=prompt,
        config=GenerateContentConfig(
            system_instruction=system,
            http_options=HttpOptions(timeout=10_000),  # milliseconds, per read
            automatic_function_calling=AutomaticFunctionCallingConfig(disable=True),
        ),
    )
    return reply.text or ""


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=my_agent,
    # Without this, Gjallar's "can you do this?" question runs your agent's tools.
    eval_llm=eval_llm_from(ask, actions),
    # Lets your model say what it needs with no tool wired: the SDK adds one
    # instruction to each message and reads a GJALLAR_NEED line from the reply,
    # ending the turn asking Gjallar for that detail. See docs/guides/03-examples.md.
    auto_needs=True,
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

import asyncio
import functools
import os

import httpx
from gjallar import Action, define_agent, eval_llm_from
from langchain.chat_models import init_chat_model
from langchain_core.output_parsers import StrOutputParser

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
    # A message's content can be a list of blocks (OpenAI's Responses API,
    # Anthropic's thinking); its .text joins the text ones. .text is a method on
    # langchain-core 0.3, and missing before 0.3.37 and on a plain dict, which
    # have only their content. With no text, as when the graph stops on a tool
    # call, the customer gets no tool arguments.
    text = getattr(last, "text", None)
    if callable(text) and not isinstance(text, str):  # 0.3's method; 1.x's is a str
        text = text()
    if text is None:
        text = last.get("content") if isinstance(last, dict) else getattr(last, "content", None)
    return text if isinstance(text, str) and text else "(no response)"


# The model ask() below calls: any "provider:model" id init_chat_model takes,
# with that provider's package installed and its key set. This one needs
# langchain-openai and OPENAI_API_KEY. An OpenAI model gets a connection pool of
# its own below; an Anthropic one cannot, and shares one with any ChatAnthropic
# in your graph that has the same base URL and timeout.
EVAL_MODEL = "openai:gpt-4o-mini"


@functools.cache
def _evaluator():
    # Built on first use, not at import: without the key the evaluator then
    # reports "unavailable" instead of the agent failing to start.
    model = init_chat_model(EVAL_MODEL, max_retries=0)
    if "http_async_client" in type(model).model_fields and not getattr(
        model, "openai_proxy", None
    ):
        # A connection pool of its own: langchain shares one among every model
        # with the same URL and timeout, your graph's too, and the SDK runs ask
        # on an event loop apart from your graph's, where another loop's
        # connections fail. (With OPENAI_PROXY set, langchain already gives
        # each model its own pool, and refuses a second.)
        model = init_chat_model(EVAL_MODEL, max_retries=0, http_async_client=httpx.AsyncClient())
    return model | StrOutputParser()


async def ask(system: str, prompt: str) -> str:
    """One plain model call for Gjallar's self-evaluation: no tools, its own timeout."""
    # The model's timeout bounds each read; wait_for bounds the whole call.
    call = _evaluator().ainvoke([("system", system), ("user", prompt)])
    return await asyncio.wait_for(call, timeout=10)


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
    # Without this, Gjallar's "can you do this?" question runs your agent's tools.
    eval_llm=eval_llm_from(ask, actions),
    # Lets your model say what it needs with no tool wired: the SDK adds one
    # instruction to each message and reads a GJALLAR_NEED line from the reply,
    # ending the turn asking Gjallar for that detail. See docs/guides/03-examples.md.
    auto_needs=True,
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

import asyncio
import functools
import os

from gjallar import Action, define_agent, eval_llm_from
from crewai import LLM

{agent_import_block}

# Idle copies of your crew. A crew runs one request at a time (crewai raises
# "Executor is already running" on a second), so each request takes an idle
# copy, or makes one when all are busy. Your crew itself never runs: a copy of
# a crew that has run would answer that run's message again.
_idle_crews: list = []


async def handler(message: str) -> str:
    """Kick off a copy of your crew with the user's message; return the final output."""
    try:
        crew = _idle_crews.pop()
    except IndexError:
        crew = my_agent.copy()
    try:
        result = await crew.kickoff_async(inputs={{"user_message": message}})
    except asyncio.CancelledError:
        raise  # crewai's thread runs this kickoff on: the copy is still busy
    except Exception:
        _idle_crews.append(crew)  # it failed, but its run has ended
        raise
    _idle_crews.append(crew)
    # CrewOutput has .raw for the final synthesized text.
    return getattr(result, "raw", None) or str(result)


# The model ask() below calls: any model id crewai.LLM takes, with that
# provider's key set (OPENAI_API_KEY for this one). Not your crew's own LLM,
# whose reads may wait ten minutes.
EVAL_MODEL = "gpt-4o-mini"


@functools.cache
def _eval_llm() -> LLM:
    # Built on first use, not at import: a missing key can then only make the
    # evaluator report "unavailable", never stop the agent from starting.
    return LLM(model=EVAL_MODEL, timeout=10, max_retries=0)


async def ask(system: str, prompt: str) -> str:
    """One plain model call for Gjallar's self-evaluation: no tools, its own timeout."""
    messages = [
        {{"role": "system", "content": system}},
        {{"role": "user", "content": prompt}},
    ]
    # LLM's timeout bounds each read; wait_for bounds the whole call.
    return await asyncio.wait_for(_eval_llm().acall(messages), timeout=10)


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
    # Without this, Gjallar's "can you do this?" question runs your agent's tools.
    eval_llm=eval_llm_from(ask, actions),
    # Lets your model say what it needs with no tool wired: the SDK adds one
    # instruction to each message and reads a GJALLAR_NEED line from the reply,
    # ending the turn asking Gjallar for that detail. See docs/guides/03-examples.md.
    auto_needs=True,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


# NOTE: ``OPENAI_ASSISTANTS_TEMPLATE`` was retired in 0.31.0. OpenAI shut the
# Assistants API down on 2026-08-26 (/v1/threads answers 404), so the agent it
# scaffolded failed every task. ``gjallar init --framework openai-assistants``
# and a project still calling ``beta.threads`` get an error naming the
# successors (openai-agents, or openai for a plain model call); see
# ``gjallar._retired_frameworks``.


BEDROCK_TEMPLATE = '''\
"""Gjallar deployment adapter for an AWS Bedrock AgentCore agent.

Wraps an existing Bedrock agent (AGENT_ID, AGENT_ALIAS_ID) so it speaks Gjallar.
"""
# agent: {name_slug}
from __future__ import annotations

import os

import boto3
from botocore.config import Config
from gjallar import Action, define_agent, eval_llm_from

{agent_import_block}

AGENT_ID = os.environ["BEDROCK_AGENT_ID"]          # e.g. "ABCDEFGHIJ"
AGENT_ALIAS_ID = os.environ.get("BEDROCK_AGENT_ALIAS_ID", "TSTALIASID")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
# The model ask() below calls, on demand through Converse. The global profile
# answers from most regions but may process the prompt in any of them: to stay
# in one geography, set a us. or eu. profile id instead. The agent's role needs
# bedrock:InvokeModel on the profile and on the model behind it.
EVAL_MODEL_ID = os.environ.get("BEDROCK_EVAL_MODEL_ID") or "global.amazon.nova-2-lite-v1:0"

_client = boto3.client("bedrock-agent-runtime", region_name=AWS_REGION)
# One try, no retry: botocore's "max_attempts" would count retries instead.
_models = boto3.client(
    "bedrock-runtime",
    region_name=AWS_REGION,
    config=Config(connect_timeout=5, read_timeout=10, retries={{"total_max_attempts": 1}}),
)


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


def ask(system: str, prompt: str) -> str:
    """One plain model call for Gjallar's self-evaluation: no tools, its own timeout."""
    # A plain def on purpose: the SDK runs it on the request's own thread, not
    # in the thread pool the handler above shares with every task in flight.
    reply = _models.converse(
        modelId=EVAL_MODEL_ID,
        system=[{{"text": system}}],
        messages=[{{"role": "user", "content": [{{"text": prompt}}]}}],
        inferenceConfig={{"maxTokens": 400}},
    )
    content = reply["output"]["message"]["content"]
    return "".join(block.get("text", "") for block in content)


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
    # Without this, Gjallar's "can you do this?" question runs your agent's tools.
    eval_llm=eval_llm_from(ask, actions),
    # Lets your model say what it needs with no tool wired: the SDK adds one
    # instruction to each message and reads a GJALLAR_NEED line from the reply,
    # ending the turn asking Gjallar for that detail. See docs/guides/03-examples.md.
    auto_needs=True,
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
# See ``docs/protocols/GJALLAR-migration-http-shim.md`` for migration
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
    # Lets your model say what it needs with no tool wired: the SDK adds one
    # instruction to each message and reads a GJALLAR_NEED line from the reply,
    # ending the turn asking Gjallar for that detail. See docs/guides/03-examples.md.
    auto_needs=True,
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

import asyncio
import functools
import os

from gjallar import Action, define_agent, eval_llm_from
from agents import (
    Agent,
    MultiProvider,
    OpenAIChatCompletionsModel,
    OpenAIResponsesModel,
    RunConfig,
    Runner,
)
from openai import AsyncOpenAI

{agent_import_block}


async def handler(message: str, ctx) -> str:
    """Run the agent on the user's message; return the final output text."""
    result = await Runner.run(my_agent, message)
    return result.final_output or "(no response)"


@functools.cache
def _eval_client() -> AsyncOpenAI:
    # ask()'s own client, built on first use: the SDK runs every evaluation on
    # one event loop apart from your agent's, and a client's connections belong
    # to the loop that opened them. It reads OPENAI_API_KEY and OPENAI_BASE_URL;
    # if your agent's client is set up in code, set this one up the same way.
    return AsyncOpenAI(max_retries=0)


def _eval_model():
    """Your agent's model on ask()'s own client, through the same OpenAI API."""
    model = my_agent.model
    if isinstance(model, OpenAIChatCompletionsModel):
        return OpenAIChatCompletionsModel(model=model.model, openai_client=_eval_client())
    if isinstance(model, OpenAIResponsesModel):
        return OpenAIResponsesModel(model=model.model, openai_client=_eval_client())
    return model  # a model name, or None for the default: resolved on the client


async def ask(system: str, prompt: str) -> str:
    """One plain model call for Gjallar's self-evaluation: no tools, its own timeout."""
    # A fresh agent on your agent's model: none of its tools, handoffs or
    # output type come with it.
    evaluator = Agent(name="self-evaluation", instructions=system, model=_eval_model())
    config = RunConfig(
        model_provider=MultiProvider(openai_client=_eval_client()),
        tracing_disabled=True,  # no trace per evaluation in your dashboard
    )
    run = Runner.run(evaluator, prompt, max_turns=1, run_config=config)
    result = await asyncio.wait_for(run, timeout=10)
    return str(result.final_output or "")


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
    # Without this, Gjallar's "can you do this?" question runs your agent's tools.
    eval_llm=eval_llm_from(ask, actions),
    # Lets your model say what it needs with no tool wired: the SDK adds one
    # instruction to each message and reads a GJALLAR_NEED line from the reply,
    # ending the turn asking Gjallar for that detail. See docs/guides/03-examples.md.
    auto_needs=True,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


CLAUDE_AGENT_SDK_TEMPLATE = '''\
"""Gjallar deployment adapter for a Claude Agent SDK agent.

Wraps the claude_agent_sdk one-shot ``query()`` so it speaks Gjallar.
``my_agent`` is your ``ClaudeAgentOptions`` (system prompt, tools, model);
every task runs on a copy that ``for_customers()`` below makes fit for a
customer's text. Needs claude-agent-sdk 0.2.158 or later.
"""
# agent: {name_slug}
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os

from gjallar import Action, define_agent, eval_llm_from
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    query,
)

{agent_import_block}


def for_customers(options: ClaudeAgentOptions) -> ClaudeAgentOptions:
    """A copy of your options for a customer's message, with two defaults."""
    sources = options.setting_sources
    return dataclasses.replace(
        options,
        # Without it, "@/any/path" in a message puts that file in the prompt and
        # a message starting with "/" runs your slash command. Always on here:
        # ClaudeAgentOptions cannot tell a False you wrote from its default.
        verbatim_prompts=True,
        # Unless you chose: your project's own .claude/settings.json, CLAUDE.md,
        # skills and .mcp.json, not this machine's ~/.claude (its hooks, MCP
        # servers and CLAUDE.md) or the uncommitted .claude/settings.local.json.
        setting_sources=["project"] if sources is None else sources,
    )


def check_options_per_task(options: ClaudeAgentOptions) -> None:
    """Stop the agent at startup if its options cannot serve tasks side by side."""
    if options.continue_conversation:
        raise ValueError(
            "continue_conversation=True would start each task from the most recent "
            "conversation here, the previous customer's. Leave it out."
        )
    if options.resume and not options.fork_session:
        raise ValueError(
            "resume would put every customer in that one conversation. Add "
            "fork_session=True to start each task from a copy of it."
        )
    if options.session_id:
        raise ValueError(
            "session_id names one session for every task, and each after the first "
            'would fail: "already in use". Leave it out.'
        )


check_options_per_task(my_agent)


async def handler(message: str, ctx) -> str:
    """Stream the one-shot query and collect the assistant's text reply."""
    parts: list[str] = []
    async for msg in query(prompt=message, options=for_customers(my_agent)):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    parts.append(block.text)
    return "".join(parts) or "(no response)"


async def ask(system: str, prompt: str) -> str:
    """One plain model call for Gjallar's self-evaluation: no tools, its own timeout."""
    # Claude Code with every part a customer's text must not reach turned off.
    options = ClaudeAgentOptions(
        system_prompt=system,
        model="haiku",
        thinking={{"type": "disabled"}},
        tools=[],  # no tools at all; allowed_tools=[] would leave every one on
        max_turns=1,  # one model call: a refused tool call must not loop
        setting_sources=[],  # none of your settings, hooks, CLAUDE.md or skills
        strict_mcp_config=True,  # none of your MCP servers
        verbatim_prompts=True,  # "@/some/path" in the task is text, not a file read
        extra_args={{"no-session-persistence": None}},
        env={{
            # No background call repeating the prompt, no retries, and the
            # CLI's own timeout inside this one.
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_MAX_RETRIES": "0",
            "API_TIMEOUT_MS": "8000",
        }},
    )
    parts: list[str] = []
    stream = query(prompt=prompt, options=options)
    async with asyncio.timeout(10), contextlib.aclosing(stream):
        async for msg in stream:
            if isinstance(msg, AssistantMessage):
                if msg.error:  # a failed API call arrives as assistant text
                    raise RuntimeError(f"model call failed: {{msg.error}}")
                parts += [b.text for b in msg.content if isinstance(b, TextBlock)]
            elif isinstance(msg, ResultMessage) and msg.is_error:
                raise RuntimeError(f"model call failed: {{msg.subtype}}")
    return "".join(parts)


{actions_block}
agent = define_agent(
    name={name},
    description={description},
    industry={industry},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=actions,
    brain=handler,
    # Without this, Gjallar's "can you do this?" question runs your agent's tools.
    eval_llm=eval_llm_from(ask, actions),
    # Lets your model say what it needs with no tool wired: the SDK adds one
    # instruction to each message and reads a GJALLAR_NEED line from the reply,
    # ending the turn asking Gjallar for that detail. See docs/guides/03-examples.md.
    auto_needs=True,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''


ANTHROPIC_TEMPLATE = '''\
"""Gjallar deployment adapter backed by Anthropic.

There is no existing agent to wrap: this file IS the agent. The brain is
gjallar's own httpx-based ``claude()`` handler talking to the Anthropic
Messages API — one API key, and nothing to install beyond gjallar itself.

Because there is no agent behind this file, its ``system=`` prompt is this
agent's whole personality. Any value starting with ``TODO:`` is still owed.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import Action, claude, define_agent

{agent_import_block}

# Any Anthropic model id works here — the default is a strong general-purpose
# pick. Other examples: "claude-opus-4-1", "claude-haiku-4-5".
ANTHROPIC_MODEL = "claude-sonnet-4-5"

handler = claude(
    api_key=os.environ["ANTHROPIC_API_KEY"],
    model=ANTHROPIC_MODEL,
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


OPENAI_TEMPLATE = '''\
"""Gjallar deployment adapter backed by OpenAI.

There is no existing agent to wrap: this file IS the agent. The brain is
gjallar's own httpx-based ``openai()`` handler talking to the Chat
Completions API — one API key, and nothing to install beyond gjallar itself.

Because there is no agent behind this file, its ``system=`` prompt is this
agent's whole personality. Any value starting with ``TODO:`` is still owed.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import Action, define_agent, openai

{agent_import_block}

# Any OpenAI chat model id works here — the default is the cheap, capable
# pick. Other examples: "gpt-4o", "gpt-4.1-mini".
OPENAI_MODEL = "gpt-4o-mini"

handler = openai(
    api_key=os.environ["OPENAI_API_KEY"],
    model=OPENAI_MODEL,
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
