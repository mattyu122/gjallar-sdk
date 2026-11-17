"""One memory tool, every LLM provider's envelope.

:func:`gjallar.history.recall` lets an agent search what THIS customer said in
EARLIER conversations. Wiring it up as a native LLM tool is the most precise
way to use it — the model decides when a lookup is worth doing and what to ask
— but every vendor wraps tools in its own JSON envelope, so the wiring step is
where developers stall.

This module removes that step. The tool itself — name, description, parameter
schema — is defined exactly ONCE below; what varies per provider is only the
envelope around it. Providers collapse into five envelope families:

  openai            {"type": "function", "function": {...}}
             The de-facto industry standard — the CHAT COMPLETIONS shape.
             OpenAI, DeepSeek, Qwen, Groq, Kimi/Moonshot, MiniMax, Meta
             Llama, Mistral, xAI Grok, Zhipu, Together, Fireworks,
             OpenRouter, Ollama, vLLM ... all speak it.
  openai-responses  {"type": "function", "name", "description", "parameters"}
             OpenAI's newer Responses API, which FLATTENS the above. Its own
             family because sending it the Chat Completions shape 400s.
  anthropic  {"name", "description", "input_schema"}      — Claude
  gemini     {"function_declarations": [{... "parameters"}]} — Google Gemini
  bedrock    {"toolSpec": {... "inputSchema": {"json"}}}   — AWS Bedrock Converse

Pick by provider or by model name; both work:

    from gjallar import history

    tools = [history.recall_tool("deepseek")]        # provider name
    tools = [history.recall_tool("claude-opus-5")]  # model name
    tools = [history.recall_tool()]                  # default: openai envelope

Frameworks that ingest plain Python functions (LangChain, CrewAI, Google ADK,
Anthropic's tool runner) skip envelopes entirely:

    fn = history.recall_tool_function()   # schema AND execution in one callable

The description below is the load-bearing part — it is what makes the model
call the tool at the right moments and, just as importantly, NOT call it for
things already visible in the current conversation.

TOOL_NAME, TOOL_DESCRIPTION, and PARAMETERS_SCHEMA are pinned byte-for-byte
against the TypeScript twin (typescript/src/toolFormats.ts) by
TestCrossBuildParity in tests/test_tool_formats.py, which reads that file's
source. Editing any of the three here means editing it there in the same
commit. The ENVELOPES are deliberately NOT pinned: the two google-genai SDKs
disagree about casing, so this module emits function_declarations where the
twin emits functionDeclarations.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from enum import StrEnum
from typing import Any, NamedTuple

from gjallar.history_tool import (
    FETCH_TOOL_DESCRIPTION,
    FETCH_TOOL_NAME,
    FETCH_TOOL_PARAMETERS_SCHEMA,
)
from gjallar.needs import (
    NEED_INPUT_PARAMETERS_SCHEMA,
    NEED_INPUT_TOOL_DESCRIPTION,
    NEED_INPUT_TOOL_NAME,
)

# =============================================================================
# The tool itself — defined once, wrapped many ways
# =============================================================================

TOOL_NAME = "recall_past_conversations"

TOOL_DESCRIPTION = (
    "Look up what THIS same customer said in EARLIER conversations with us. "
    "Use it when the customer refers to a previous visit or order, says "
    "'the usual' or 'same as last time', asks what they told us before, or "
    "when knowing their stated preferences would change your answer. "
    "Do NOT use it for anything said earlier in the CURRENT conversation — "
    "that is already visible to you. "
    "Results may be empty: the customer may be new or may not have consented "
    "to cross-conversation memory; answer normally in that case."
)

_QUERY_DESCRIPTION = (
    "What you want to know, as a short natural-language phrase — e.g. "
    "'seating preference', 'food allergies', 'what they ordered last time'. "
    "Phrase the INFORMATION NEED, not the customer's literal words."
)

# Canonical JSON Schema for the tool's single parameter. Every envelope embeds
# THIS object (never a copy that could drift).
PARAMETERS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"query": {"type": "string", "description": _QUERY_DESCRIPTION}},
    "required": ["query"],
}


class _Tool(NamedTuple):
    """One tool as every envelope sees it: a name, what it is for, its schema."""

    name: str
    description: str
    schema: dict[str, Any]


_RECALL = _Tool(TOOL_NAME, TOOL_DESCRIPTION, PARAMETERS_SCHEMA)
_NEED_INPUT = _Tool(NEED_INPUT_TOOL_NAME, NEED_INPUT_TOOL_DESCRIPTION, NEED_INPUT_PARAMETERS_SCHEMA)
_FETCH = _Tool(FETCH_TOOL_NAME, FETCH_TOOL_DESCRIPTION, FETCH_TOOL_PARAMETERS_SCHEMA)


# =============================================================================
# Envelope builders — one per family
# =============================================================================


def _openai_envelope(tool: _Tool) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.schema,
        },
    }


def _openai_responses_envelope(tool: _Tool) -> dict[str, Any]:
    # OpenAI's Responses API flattens the definition — name/description/
    # parameters at top level, no nested "function" key. Passing the Chat
    # Completions shape there 400s with "Missing required parameter:
    # 'tools[0].name'", which is why this is its own family and not a note.
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.schema,
    }


def _anthropic_envelope(tool: _Tool) -> dict[str, Any]:
    return {
        "name": tool.name,
        "description": tool.description,
        "input_schema": tool.schema,
    }


def _gemini_envelope(tool: _Tool) -> dict[str, Any]:
    # snake_case keys: the google-genai SDK accepts these directly in
    # GenerateContentConfig(tools=[...]). Raw REST callers need camelCase
    # ("functionDeclarations"); that spelling is on them, not baked in here.
    # FunctionDeclaration.parameters is Google's restricted OpenAPI Schema.
    # The need's strict JSON Schema uses additionalProperties/uniqueItems;
    # preserve those through the mutually exclusive JSON Schema surface.
    # https://ai.google.dev/api/caching#FunctionDeclaration
    schema_key = "parameters_json_schema" if tool.name == NEED_INPUT_TOOL_NAME else "parameters"
    return {
        "function_declarations": [
            {
                "name": tool.name,
                "description": tool.description,
                schema_key: tool.schema,
            }
        ]
    }


def _bedrock_envelope(tool: _Tool) -> dict[str, Any]:
    # Bedrock's Converse API wraps the JSON Schema one level deeper.
    return {
        "toolSpec": {
            "name": tool.name,
            "description": tool.description,
            "inputSchema": {"json": tool.schema},
        }
    }


_FAMILIES: dict[str, Callable[[_Tool], dict[str, Any]]] = {
    "openai": _openai_envelope,
    "openai-responses": _openai_responses_envelope,
    "anthropic": _anthropic_envelope,
    "gemini": _gemini_envelope,
    "bedrock": _bedrock_envelope,
}


# =============================================================================
# Provider registry — who speaks which envelope
# =============================================================================

# Provider/alias -> envelope family. Mis-mapping WITHIN the openai family is
# harmless (the envelope is identical); the registry only has to get three
# boundaries right: anthropic, gemini, bedrock.
PROVIDER_FORMATS: dict[str, str] = {
    # -- OpenAI envelope: the industry-standard CHAT COMPLETIONS shape -------
    # (OpenAI's newer Responses API flattens it — that is the
    #  "openai-responses" family below, not this one.)
    "openai": "openai",
    "openai-responses": "openai-responses",
    "responses": "openai-responses",
    "deepseek": "openai",
    "qwen": "openai",  # Alibaba DashScope, OpenAI-compatible mode
    "dashscope": "openai",
    "groq": "openai",
    "kimi": "openai",  # Moonshot AI
    "moonshot": "openai",
    "minimax": "openai",
    "meta": "openai",  # Llama API and every OpenAI-compatible host
    "llama": "openai",
    "mistral": "openai",
    "xai": "openai",
    "grok": "openai",
    "zhipu": "openai",
    "glm": "openai",
    "yi": "openai",  # 01.AI
    "stepfun": "openai",
    "doubao": "openai",  # ByteDance Volcano
    "hunyuan": "openai",  # Tencent, OpenAI-compatible mode
    "baichuan": "openai",
    "cohere": "openai",  # Cohere v2 chat API
    "together": "openai",
    "fireworks": "openai",
    "openrouter": "openai",
    # Perplexity is OpenAI-compatible for chat but exposes NO tools
    # parameter as of 2026-08 — the envelope is right if they ship it,
    # but do not expect sonar models to call this tool today.
    "perplexity": "openai",
    "ollama": "openai",
    "vllm": "openai",
    "nvidia": "openai",  # NIM endpoints
    "azure": "openai",
    "azure-openai": "openai",
    # -- Anthropic ------------------------------------------------------------
    "anthropic": "anthropic",
    "claude": "anthropic",
    # -- Google Gemini --------------------------------------------------------
    "google": "gemini",
    "gemini": "gemini",
    # -- AWS Bedrock Converse -------------------------------------------------
    "bedrock": "bedrock",
    "aws": "bedrock",
}


class Model(StrEnum):
    """Every provider the registry knows, as an importable enum.

    The string registry stays the source of truth (it also absorbs model-name
    sniffing); this enum is the ERGONOMIC face of the same data — IDE
    autocomplete lists every provider, and a typo becomes an AttributeError at
    the call site instead of a ValueError at request time:

        from gjallar import history, model

        tools = [history.recall_tool(model.deepseek)]
        tools = [history.recall_tool(model.claude)]

    Members are StrEnum, so each IS its registry key — ``model.claude ==
    "claude"`` — and anything accepting the string form accepts the enum form
    unchanged. A test pins ``set(Model) == set(PROVIDER_FORMATS)`` so the two
    can never drift.
    """

    # -- OpenAI envelope ------------------------------------------------------
    openai = "openai"
    deepseek = "deepseek"
    qwen = "qwen"
    dashscope = "dashscope"
    groq = "groq"
    kimi = "kimi"
    moonshot = "moonshot"
    minimax = "minimax"
    meta = "meta"
    llama = "llama"
    mistral = "mistral"
    xai = "xai"
    grok = "grok"
    zhipu = "zhipu"
    glm = "glm"
    yi = "yi"
    stepfun = "stepfun"
    doubao = "doubao"
    hunyuan = "hunyuan"
    baichuan = "baichuan"
    cohere = "cohere"
    together = "together"
    fireworks = "fireworks"
    openrouter = "openrouter"
    perplexity = "perplexity"
    ollama = "ollama"
    vllm = "vllm"
    nvidia = "nvidia"
    azure = "azure"
    azure_openai = "azure-openai"
    openai_responses = "openai-responses"
    responses = "responses"
    # -- Anthropic ------------------------------------------------------------
    anthropic = "anthropic"
    claude = "claude"
    # -- Google Gemini --------------------------------------------------------
    google = "google"
    gemini = "gemini"
    # -- AWS Bedrock Converse -------------------------------------------------
    bedrock = "bedrock"
    aws = "aws"


# The surface requested in review: ``from gjallar import model`` reads as a
# namespace, ``Model`` as a type. Same object; both spellings are public.
model = Model


# Bedrock model IDs embed the ORIGINAL vendor's name — "anthropic.claude-3-5-
# sonnet-20240620-v1:0", "us.meta.llama3-2-90b..." — so vendor-prefix sniffing
# alone would route them to the vendor's own envelope, which Bedrock rejects.
# Match the id shape first; it wins over everything below.
_BEDROCK_MODEL_ID = re.compile(
    # Geo prefix: us. / eu. / apac. / us-gov. — the hyphen matters for GovCloud.
    r"^(?:[a-z]{2,6}(?:-[a-z]{2,6})?\.)?"
    # Vendor roster as shipped on Bedrock; extend as AWS onboards vendors.
    # Safe to include names like qwen/openai/minimax: exact provider-name
    # lookups hit PROVIDER_FORMATS before this regex ever runs, and vendors'
    # own model names (qwen-max, deepseek-chat) have no dot after the word.
    r"(?:anthropic|amazon|meta|mistral|cohere|ai21|deepseek|qwen|openai"
    r"|minimax|moonshotai|xai|zai|writer|google|nvidia)\.",
)

# Model-name prefixes for the names people actually paste. Ordered; first hit
# wins. Only three boundaries matter (see PROVIDER_FORMATS note), so this list
# does not chase every model family that lands on "openai" anyway.
_MODEL_PREFIXES: list[tuple[str, str]] = [
    ("claude", "anthropic"),
    ("gemini", "gemini"),
    ("gpt-", "openai"),
    ("o1", "openai"),
    ("o3", "openai"),
    ("o4", "openai"),
    ("deepseek", "openai"),
    ("qwen", "openai"),
    ("qwq", "openai"),
    ("moonshot", "openai"),
    ("kimi", "openai"),
    ("abab", "openai"),  # MiniMax's abab* series
    ("minimax", "openai"),
    ("llama", "openai"),
    ("mistral", "openai"),
    ("mixtral", "openai"),
    ("grok", "openai"),
    ("glm", "openai"),
    ("yi-", "openai"),
    ("step-", "openai"),
    ("doubao", "openai"),
    ("hunyuan", "openai"),
    ("command", "openai"),  # Cohere command-r*
    ("sonar", "openai"),  # Perplexity
]


def resolve_format(target: str) -> str:
    """Map a provider name, alias, or model name to an envelope family.

    Raises ``ValueError`` with the full provider list for anything
    unrecognised — a wrong envelope fails LATER, at the vendor's API with a
    confusing 400, so failing loudly HERE with advice is kinder.
    """
    t = (target or "").strip().lower()
    if not t:
        return "openai"
    if t in _FAMILIES:
        return t
    if t in PROVIDER_FORMATS:
        return PROVIDER_FORMATS[t]
    if _BEDROCK_MODEL_ID.match(t):
        return "bedrock"
    for prefix, family in _MODEL_PREFIXES:
        if t.startswith(prefix):
            return family
    raise ValueError(
        f"Unknown provider or model {target!r}. Known providers: "
        f"{', '.join(sorted(PROVIDER_FORMATS))}. "
        "If your provider exposes an OpenAI-compatible API (most do), "
        "use recall_tool('openai')."
    )


def need_input_tool_spec(target: str = "openai") -> dict[str, Any]:
    """The ``ask_for_detail`` tool (see :mod:`gjallar.needs`) in the envelope
    ``target``'s API expects — the schema half; :func:`gjallar.need_input_tool`
    is the execution half, and :func:`gjallar.needs.need_input_from_tool_call`
    turns a raw tool call into the ``NeedInput`` to return."""
    return _FAMILIES[resolve_format(target)](_NEED_INPUT)


def fetch_tool(target: str = "openai") -> dict[str, Any]:
    """The current-conversation history tool (see :mod:`gjallar.history_tool`),
    in the envelope ``target``'s API expects.

    ``target`` is a provider name, an envelope family or a model name, as for
    :func:`recall_tool`. Returns the dict you place in that API's ``tools``
    list.

    This is the SCHEMA half only: it reads nothing. When the model calls the
    tool, run the call with ``history.run_fetch_tool(arguments)`` (or
    ``history.run_fetch_tool_async``) and hand the result back as the tool
    result. :func:`gjallar.history.fetch_tool_function` bundles both halves
    for frameworks that take a function.
    """
    return _FAMILIES[resolve_format(target)](_FETCH)


def recall_tool(target: str = "openai") -> dict[str, Any]:
    """The recall tool, in the envelope ``target``'s API expects.

    ``target`` is a provider name (``"deepseek"``), an envelope family
    (``"anthropic"``), or a model name (``"claude-opus-5"``,
    ``"gemini-2.0-flash"``). Returns the dict you place in that API's
    ``tools`` list.

    This is the SCHEMA half only. When the model calls the tool, execute it
    with ``history.recall(query)`` (plus ``history.format_recall``), or use
    :func:`recall_tool_function`, which bundles schema and execution.
    """
    return _FAMILIES[resolve_format(target)](_RECALL)


def recall_tool_function() -> Callable[[str], str]:
    """The recall tool as a plain Python callable — schema AND execution.

    For frameworks that ingest functions directly and derive the schema from
    the signature and docstring: LangChain (``@tool`` /
    ``StructuredTool.from_function``), CrewAI, Google ADK, Anthropic's tool
    runner. Also the executor for the dict path: call it with the ``query``
    the model produced.

    Never raises in normal operation — outside a handler, or without customer
    consent, it returns a sentence the model can act on rather than an
    exception the developer has to route.
    """

    def recall_past_conversations(query: str) -> str:
        """Look up what this same customer said in earlier conversations.

        Use for references to previous visits ('the usual', 'same as last
        time') or stated preferences. Do not use for things said earlier in
        the current conversation — those are already visible.
        """
        from gjallar import history  # lazy: avoids import cycle with history

        if not history.recall_available():
            return (
                "Cross-conversation memory is not available here "
                "(new customer, no consent, or not inside an invocation)."
            )
        try:
            block = history.format_recall(history.recall(query))
        except Exception:
            return "Memory lookup failed; answer from the current conversation."
        return block or "No relevant past conversations found."

    return recall_past_conversations
