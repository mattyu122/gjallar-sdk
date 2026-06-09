"""Per-framework adapter-template fallback blocks.

When the hosted analyzer can't identify a concrete import line for the
user's existing agent (multi-agent project, ambiguous module layout,
private import path the LLM couldn't see), we drop one of these blocks
into the rendered ``gjallar_deploy.py`` so the user has a clear
"replace this" anchor with a working example.

Extracted from ``cli.py`` so the wrap-rendering machinery's text fixtures
live next to the framework registry rather than inside the CLI flow.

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
# If the analyzer LLM ever outputs a package-prefixed import line for an
# agent in a monorepo, fix it at the analyzer (rewrite to sibling style
# during render). DO NOT bring back parent-injection here.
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


# When the analyzer returns agent_import_line=None (multi-agent project,
# ambiguous, or LLM couldn't identify), we fall back to the per-framework
# TODO + example + YOUR_MODULE placeholder block that ships in every
# template.
_AGENT_IMPORT_FALLBACK_BLOCKS: dict[str, str] = {
    "google-adk": (
        "# TODO (1 of 1): point this import at your existing ADK agent.\n"
        "# Example:\n"
        "#     from app.agents.menu_agent import root_agent as my_agent\n"
        "from YOUR_MODULE import YOUR_AGENT_VAR as my_agent  # noqa"
    ),
    "google-adk-handler": (
        "# TODO (1 of 1): point this import at your existing handler callable.\n"
        "# Example:\n"
        "#     from agent import handler as my_agent\n"
        "from YOUR_MODULE import YOUR_HANDLER as my_agent  # noqa"
    ),
    "langgraph": (
        "# TODO (1 of 1): point this import at your compiled LangGraph workflow.\n"
        "# Example:\n"
        "#     from app.graph import workflow as my_agent\n"
        "from YOUR_MODULE import YOUR_AGENT_VAR as my_agent  # noqa"
    ),
    "crewai": (
        "# TODO (1 of 1): point this import at your CrewAI Crew instance.\n"
        "# Example:\n"
        "#     from app.crew import support_crew as my_agent\n"
        "from YOUR_MODULE import YOUR_AGENT_VAR as my_agent  # noqa"
    ),
    "openai-assistants": (
        "# TODO (1 of 1): point this import at your OpenAI Assistant ID lookup.\n"
        "# Example:\n"
        "#     from app.assistant import assistant_id as my_agent\n"
        "from YOUR_MODULE import YOUR_AGENT_VAR as my_agent  # noqa"
    ),
    "bedrock": (
        "# TODO (1 of 1): point this import at your Bedrock AgentCore config.\n"
        "# Example:\n"
        "#     from app.config import bedrock_agent as my_agent\n"
        "from YOUR_MODULE import YOUR_AGENT_VAR as my_agent  # noqa"
    ),
    "http": (
        "# TODO (1 of 1): point this at your existing HTTP endpoint base URL.\n"
        "# Example:\n"
        "#     from os import environ; my_agent = environ['AGENT_BASE_URL']\n"
        "from YOUR_MODULE import YOUR_AGENT_VAR as my_agent  # noqa"
    ),
    "custom": (
        "# TODO (1 of 1): point this import at your existing agent.\n"
        "# Example:\n"
        "#     from app.my_agent import agent as my_agent\n"
        "from YOUR_MODULE import YOUR_AGENT_VAR as my_agent  # noqa"
    ),
}


def _render_agent_import_block(framework: str, llm_import_line: str | None) -> str:
    """Resolve the {agent_import_block} placeholder for the adapter template.

    Always prepends ``_IMPORT_BOOTSTRAP`` so the operator's existing-agent
    import resolves regardless of cwd / launch style.

    If the analyzer LLM detected a concrete import line, use it (single line
    + ``# noqa`` to silence the F401 linter warning about unused-looking
    import). Otherwise fall back to the per-framework TODO + example +
    placeholder block so the user knows what to fill in.
    """
    if llm_import_line and llm_import_line.strip():
        body = f"{llm_import_line.strip()}  # noqa"
    else:
        body = _AGENT_IMPORT_FALLBACK_BLOCKS.get(
            framework, _AGENT_IMPORT_FALLBACK_BLOCKS["custom"]
        )
    return f"{_IMPORT_BOOTSTRAP}\n{body}"
