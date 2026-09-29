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
                          Runner. (Auto-selected by project_detection when
                          a top-level ``def handler(`` is found AND no
                          top-level Agent/LlmAgent instance exists.)
  - langgraph           : LangGraph compiled StateGraph
  - crewai              : CrewAI Crew
  - openai-agents       : OpenAI Agents SDK — ``agents.Agent`` run through
                          ``Runner.run()``
  - claude-agent-sdk    : Claude Agent SDK — one-shot ``query()`` stream;
                          assistant text blocks are collected into the reply
  - bedrock             : AWS Bedrock AgentCore (invoke_agent)
  - anthropic           : Anthropic Messages API, through gjallar's own
                          httpx-based ``claude()`` handler. No existing agent
                          to import — the generated file IS the agent.
  - openai              : OpenAI Chat Completions, through gjallar's own
                          ``openai()`` handler. Same shape as anthropic.
  - openrouter          : Any OpenRouter-hosted model, through the same
                          ``openai()`` handler with ``base_url`` pointed at
                          https://openrouter.ai/api/v1.
  - custom              : Blank-slate function signature with TODOs

The last four are CHOOSE-ONLY (``CHOOSE_ONLY_FRAMEWORKS``): a model provider
or a blank slate is not a project shape, so ``project_detection`` never returns
them and the operator names them with ``--framework``. The three
provider-backed ones (``SYSTEM_PROMPT_FRAMEWORKS``) are also the only
templates that render a ``system=`` prompt (see ``render_system_kwarg``):
there is no agent behind the file, so the prompt written here is the whole
personality. Their TODOs are the API key, the system prompt, and the first
Action's copy.

``gjallar init`` renders through ``render_adapter_source`` and adds the
project files around the result. A second command, ``wrap``, rendered the
same file from its own implementation until 0.22.0 routed both through here;
0.23.0 removed the name.
"""

from __future__ import annotations

from gjallar._adapter_blocks import _render_agent_import_block
from gjallar._adapter_sources import (
    ANTHROPIC_TEMPLATE,
    BEDROCK_TEMPLATE,
    CLAUDE_AGENT_SDK_TEMPLATE,
    CREWAI_TEMPLATE,
    CUSTOM_TEMPLATE,
    GOOGLE_ADK_HANDLER_TEMPLATE,
    GOOGLE_ADK_TEMPLATE,
    LANGGRAPH_TEMPLATE,
    OPENAI_AGENTS_TEMPLATE,
    OPENAI_TEMPLATE,
    OPENROUTER_TEMPLATE,
)

# ---------------------------------------------------------------------------
# Action scaffold — parity with the TypeScript build
# ---------------------------------------------------------------------------

_PLACEHOLDER_CAPABILITY = "your_capability_id"


def render_actions_literal(capabilities) -> str:
    """Render the ``actions = [...]`` statement for an adapter template.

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
        f'        description={desc_todo!r},  # 1-2 sentences, e.g. "Book, change or cancel a table"',
        '        tags=("TODO: a search term", "TODO: another"),  # 3-6 terms a customer would type, e.g. "booking", "table"',
        "    ),",
    ]
    lines += [
        f"    {rid!r},  # TODO: grow into an Action like the one above so it can be found"
        for rid in rest
    ]
    lines.append("]")
    return "\n".join(lines)


# The placeholder written when the scaffolder renders an openrouter adapter
# and the operator passed no ``--system``. It follows ``init``'s convention —
# a value that starts with ``TODO:`` is a value still owed by the operator —
# rather than the numbered ``TODO (n of m)`` convention used for the file's
# structural edits, because this one is a field to write, not a line to fix.
#
# ``description`` is deliberately NOT interpolated here. The scaffolder may
# itself have left the description as a TODO string, and a TODO nested inside
# a TODO reads as neither.
_SYSTEM_PROMPT_TODO = (
    "TODO: You are {name}. Add 2-3 sentences on this agent's role and key constraints."
)


def render_system_kwarg(system_prompt: str | None, name: str) -> str:
    """Render the ``system=`` argument for the provider-backed templates.

    Only ``SYSTEM_PROMPT_FRAMEWORKS`` get one, and the reason is structural
    rather than a preference. Every other template forwards to an agent the
    operator already built and configured elsewhere; that agent's own system
    prompt is the live one, so a prompt written here would be dead text at
    best and a silent override of the operator's configuration at worst. The
    anthropic / openai / openrouter files have no such agent to forward to —
    each *is* the agent — so this string is the entire personality of what
    gets published.

    Passing ``None`` (no ``--system`` given) renders the TODO placeholder, so
    an unedited scaffold says out loud that it is still shipping a stub
    personality instead of quietly publishing one.
    """
    body = system_prompt if system_prompt is not None else _SYSTEM_PROMPT_TODO.format(name=name)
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


ADAPTER_TEMPLATES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    # framework-key : (template, filename, extra_pip_deps_to_suggest)
    "google-adk": (GOOGLE_ADK_TEMPLATE, "gjallar_deploy.py", ("google-adk",)),
    "google-adk-handler": (
        GOOGLE_ADK_HANDLER_TEMPLATE,
        "gjallar_deploy.py",
        ("google-adk",),
    ),
    # langchain + langchain-openai: ask()'s own chat model (init_chat_model),
    # since a compiled graph exposes none to reuse.
    "langgraph": (
        LANGGRAPH_TEMPLATE,
        "gjallar_deploy.py",
        ("langgraph", "langchain", "langchain-openai"),
    ),
    "crewai": (CREWAI_TEMPLATE, "gjallar_deploy.py", ("crewai",)),
    # NOTE: ``"openai-assistants"`` was retired in 0.31.0 — OpenAI shut the
    # Assistants API down on 2026-08-26. The CLI answers the flag, and a
    # project still calling ``beta.threads``, with the successors.
    "openai-agents": (OPENAI_AGENTS_TEMPLATE, "gjallar_deploy.py", ("openai-agents",)),
    # 0.2.158 added the verbatim_prompts option the handler sets. The floor is
    # what upgrades an install that predates it: an unpinned line leaves it be.
    # A line the operator already has is kept as written; a pin below 0.2.158
    # raises TypeError on the first task rather than running without it.
    "claude-agent-sdk": (
        CLAUDE_AGENT_SDK_TEMPLATE,
        "gjallar_deploy.py",
        ("claude-agent-sdk>=0.2.158",),
    ),
    "bedrock": (BEDROCK_TEMPLATE, "gjallar_deploy.py", ("boto3",)),
    # NOTE: the empty deps tuples below are deliberate. The brain is gjallar's
    # own httpx-based claude() / openai() handler (llm.py) and httpx is already
    # a core dependency — suggesting the `anthropic` or `openai` pip package
    # here would append a requirement the generated file never imports.
    "anthropic": (ANTHROPIC_TEMPLATE, "gjallar_deploy.py", ()),
    "openai": (OPENAI_TEMPLATE, "gjallar_deploy.py", ()),
    "openrouter": (OPENROUTER_TEMPLATE, "gjallar_deploy.py", ()),
    # NOTE: ``"http"`` was removed in 0.9.0 — see the design note where
    # HTTP_TEMPLATE used to live. Existing gjallar_deploy.py files
    # generated by the old shim keep working forever (the runtime
    # doesn't care which framework generated them); only the CLI flag
    # is gone.
    # NOTE: ``"openai-assistants"`` was removed when OpenAI shut the
    # Assistants API down on 2026-08-26: every call its template made now
    # returns 404. No release can revive files generated from it; asking for
    # the key explains the way forward (_retired_frameworks.py).
    "custom": (CUSTOM_TEMPLATE, "gjallar_deploy.py", ()),
}

SUPPORTED_FRAMEWORKS: tuple[str, ...] = tuple(ADAPTER_TEMPLATES.keys())

# Keys the operator must name explicitly. ``project_detection`` has no detector
# for any of these and must never grow one: a model provider (or a blank
# slate) is not a project shape, and a LangGraph agent that merely calls
# OpenAI would otherwise trip "multiple frameworks detected".
CHOOSE_ONLY_FRAMEWORKS: frozenset[str] = frozenset({"anthropic", "openai", "openrouter", "custom"})

# The templates whose generated file IS the agent — no wrapped agent carries
# the system prompt, so these render ``system=`` (``render_system_kwarg``)
# and ``--system`` is meaningful for exactly these.
SYSTEM_PROMPT_FRAMEWORKS: frozenset[str] = frozenset({"anthropic", "openai", "openrouter"})


def slugify(name: str) -> str:
    """Lower-case, hyphen-joined slug used for the ``# agent:`` line and the
    ADK ``app_name``. Falls back to ``"agent"`` for an empty name."""
    cleaned = "".join(c if c.isalnum() else "-" for c in name.lower())
    return "-".join(filter(None, cleaned.split("-"))) or "agent"


def render_adapter_source(
    framework: str,
    *,
    name: str,
    description: str,
    capabilities: list[str],
    industry: str,
    system_prompt: str | None,
) -> str:
    """Render the entry file for ``framework`` exactly as the CLI writes it.

    The one render path. There were two scaffolding commands rendering
    their own copies of these templates, and every fix to one drifted from
    the other; routing the CLI through here is what stopped that
    structurally rather than by convention.

    Operator-supplied strings are ``repr()``-rendered so a quote, newline or
    backslash in a name or description stays an inert literal. ``capabilities``
    may be empty: the actions block then promotes a placeholder id whose
    ``description`` and ``tags`` are ``TODO:`` values. ``system_prompt`` is
    ``None`` when the operator passed no ``--system``; only the templates in
    ``SYSTEM_PROMPT_FRAMEWORKS`` reference the resulting block, ``str.format``
    ignores the kwarg for the rest.
    """
    template = ADAPTER_TEMPLATES[framework][0]
    return template.format(
        name=repr(name),
        name_slug=slugify(name),
        description=repr(description),
        industry=repr(industry),
        actions_block=render_actions_literal(capabilities),
        agent_import_block=_render_agent_import_block(framework),
        system_block=render_system_kwarg(system_prompt, name),
    )
