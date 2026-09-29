"""Per-framework adapter-template fallback blocks.

The scaffolder does not try to work out where the operator's agent lives —
it drops one of these blocks into the rendered ``gjallar_deploy.py`` so the
user has a clear "replace this" anchor with a working example for their
framework. Guessing the import was what the hosted analyzer used to do;
a wrong guess reads as a working line and fails at import time, which is
worse than a TODO that cannot be mistaken for finished.

Extracted from ``cli.py`` so the rendering machinery's text fixtures live
next to the framework registry rather than inside the CLI flow.

Keys match ``SUPPORTED_FRAMEWORKS`` in ``adapters.py``. Public functions
are re-exported from ``cli`` so existing tests (which import via
``gjallar.cli._render_agent_import_block``) keep working.
"""

from __future__ import annotations

# Run-anywhere sys.path bootstrap prepended to every rendered import
# block. Without this, sibling imports (e.g., ``from agent import
# handler``) break when the file is launched via ``python -m`` or
# ``runpy.run_path`` because those launch modes do NOT auto-add the
# script's directory to sys.path the way ``python <script>`` does.
#
# Variable names use leading underscores so they don't shadow the
# operator's own ``Path`` / ``sys`` imports if they have any.
#
# CRITICAL: we add ONLY the script's own directory, NOT its parent. In
# monorepos / shared workspaces (e.g., ``deploy_agents/`` with many
# agent dirs side by side), the parent often contains loose ``.py``
# files that would SHADOW installed packages from PyPI. Real-world
# example that bit us: ``deploy_agents/gjallar.py`` (a legacy
# in-house stub shared across agents) silently won over the real
# ``gjallar`` PyPI package the moment the bootstrap put the parent
# on ``sys.path[0]`` — breaking ``from gjallar import serve``.
# The cost (shadowing) is worse than the benefit (package-prefixed
# imports), so we don't take it.
#
# DO NOT bring back parent-injection here: if a package-prefixed import
# is ever needed for an agent in a monorepo, rewrite it to sibling style
# during render instead.
_IMPORT_BOOTSTRAP = (
    "# Run-anywhere import bootstrap: make sibling imports (e.g.,\n"
    "# ``from agent import handler``) resolve whether this file is\n"
    "# launched as ``python gjallar_deploy.py``, ``python -m\n"
    "# <pkg>.gjallar_deploy``, via ``runpy.run_path``, or in Docker\n"
    "# with ``CMD ['python', 'gjallar_deploy.py']``.\n"
    "#\n"
    "# We deliberately do NOT add the parent directory — in monorepos /\n"
    "# shared workspaces the parent can contain loose .py files that\n"
    "# would shadow installed packages from PyPI.\n"
    "import sys as _sys\n"
    "from pathlib import Path as _Path\n"
    "_HERE = _Path(__file__).resolve().parent\n"
    "if str(_HERE) not in _sys.path:\n"
    "    _sys.path.insert(0, str(_HERE))\n"
)


# Every render uses one of these: the per-framework TODO + example +
# YOUR_MODULE placeholder block that ships in every template.
_AGENT_IMPORT_FALLBACK_BLOCKS: dict[str, str] = {
    "google-adk": (
        "# TODO (1 of 2): point this import at your existing ADK agent.\n"
        "# Example:\n"
        "#     from app.agents.menu_agent import root_agent as my_agent\n"
        "from YOUR_MODULE import YOUR_AGENT_VAR as my_agent  # noqa"
    ),
    "google-adk-handler": (
        "# TODO (1 of 2): point this import at your existing handler callable.\n"
        "# Example:\n"
        "#     from agent import handler as my_agent\n"
        "from YOUR_MODULE import YOUR_HANDLER as my_agent  # noqa"
    ),
    "langgraph": (
        "# TODO (1 of 2): point this import at your compiled LangGraph workflow.\n"
        "# Example:\n"
        "#     from app.graph import workflow as my_agent\n"
        "from YOUR_MODULE import YOUR_AGENT_VAR as my_agent  # noqa"
    ),
    "claude-agent-sdk": (
        "# TODO (1 of 2): point this import at your ClaudeAgentOptions.\n"
        "# Example:\n"
        "#     from app.agent import options as my_agent\n"
        "# No options of your own? Write my_agent = ClaudeAgentOptions() instead.\n"
        "from YOUR_MODULE import YOUR_OPTIONS as my_agent  # noqa"
    ),
    "crewai": (
        "# TODO (1 of 2): point this import at your CrewAI Crew instance.\n"
        "# Example:\n"
        "#     from app.crew import support_crew as my_agent\n"
        "from YOUR_MODULE import YOUR_AGENT_VAR as my_agent  # noqa"
    ),
    "openai-agents": (
        "# TODO (1 of 2): point this import at your existing OpenAI Agents SDK agent.\n"
        "# Example:\n"
        "#     from app.agents import triage_agent as my_agent\n"
        "from YOUR_MODULE import YOUR_AGENT_VAR as my_agent  # noqa"
    ),
    # The handler invokes the agent BEDROCK_AGENT_ID names; there is no Python
    # object to import, so the edit is the environment, as for the provider
    # targets below.
    "bedrock": (
        "# TODO (1 of 2): export BEDROCK_AGENT_ID (and BEDROCK_AGENT_ALIAS_ID\n"
        "# unless you use the test alias) before running this file. Nothing to\n"
        "# import: the handler below invokes the Bedrock agent that id names."
    ),
    # Commented out, as npm's is: the handler echoes until the operator
    # writes one, so a live placeholder would stop an otherwise runnable file
    # at import with nothing yet to point it at.
    "custom": (
        "# TODO (1 of 2): point this import at your existing agent, uncomment\n"
        "# it, and call it from handler() below.\n"
        "# Example:\n"
        "#     from app.my_agent import agent as my_agent\n"
        "# from YOUR_MODULE import YOUR_AGENT_VAR as my_agent"
    ),
    # The provider-backed targets (SYSTEM_PROMPT_FRAMEWORKS in adapters.py)
    # have NO existing agent to import — the brain is gjallar's own claude()
    # / openai() handler, so the generated file is already complete. A
    # YOUR_MODULE placeholder here would crash an otherwise runnable file at
    # import time; the TODO is the API key instead. Every key in that set
    # needs its own entry: falling through to "custom" is the bug
    # tests/test_adapter_templates.py guards against.
    "anthropic": (
        "# TODO (1 of 2): export ANTHROPIC_API_KEY before running this file\n"
        "# (create a key at https://console.anthropic.com/settings/keys).\n"
        "# Nothing to import: the brain below is gjallar's own claude()\n"
        "# handler, so this file is already a complete agent."
    ),
    "openai": (
        "# TODO (1 of 2): export OPENAI_API_KEY before running this file\n"
        "# (create a key at https://platform.openai.com/api-keys).\n"
        "# Nothing to import: the brain below is gjallar's own openai()\n"
        "# handler, so this file is already a complete agent."
    ),
    "openrouter": (
        "# TODO (1 of 2): export OPENROUTER_API_KEY before running this file\n"
        "# (create a key at https://openrouter.ai/keys). Nothing to import:\n"
        "# the brain below is gjallar's own openai() handler pointed at\n"
        "# OpenRouter, so this file is already a complete agent."
    ),
}


def _render_agent_import_block(framework: str) -> str:
    """Resolve the {agent_import_block} placeholder for the adapter template.

    Always prepends ``_IMPORT_BOOTSTRAP`` so the operator's existing-agent
    import resolves regardless of cwd / launch style, then emits the
    per-framework TODO + example + placeholder block.

    This used to take an optional import line proposed by the hosted
    analyzer and inline it instead of the TODO. Nothing proposes one now,
    so the parameter is gone rather than left as an argument no caller can
    fill.
    """
    body = _AGENT_IMPORT_FALLBACK_BLOCKS.get(framework, _AGENT_IMPORT_FALLBACK_BLOCKS["custom"])
    return f"{_IMPORT_BOOTSTRAP}\n{body}"
