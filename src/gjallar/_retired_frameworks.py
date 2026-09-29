"""Framework keys ``gjallar init`` no longer accepts, each with its reason.

An operator arriving from old docs, a tutorial or muscle memory gets an
explanation and the way forward instead of the flat "unknown framework"
line. ``cli._validate_framework_flag`` checks this table before the
registry, and ``--framework`` carries no argparse ``choices`` so that a
retired key can reach it at all.

* ``http`` was removed in 0.9.0: the shim ran a second service in front of
  an already-deployed agent.
* ``openai-assistants`` was removed because OpenAI shut the Assistants API
  down on 2026-08-26. Its template drove ``beta.threads`` runs, and every
  one of those calls now returns 404, so a scaffolded agent could neither
  register nor finish a task. ``init`` also refuses, or warns, when a
  project still makes those calls: see
  ``project_detection.find_assistants_api_calls``.
"""

from __future__ import annotations

from collections.abc import Callable

from gjallar.adapters import SUPPORTED_FRAMEWORKS
from gjallar.project_detection import _MAX_PY_FILES, AssistantsApiScan

ASSISTANTS_API_SHUTDOWN = "2026-08-26"
ASSISTANTS_MIGRATION_URL = "https://developers.openai.com/api/docs/assistants/migration"

# Dead call sites listed before the rest are summarised as "... and N more".
_MAX_LISTED_SITES = 10


def _http_error(command: str) -> list[str]:
    return [
        "  error: --framework http was removed in 0.9.0.",
        "",
        "     The HTTP shim created a SECOND service that proxied to your",
        "     already-deployed agent. Doubled infra surface, added 50-100ms",
        "     per invoke for no architectural benefit. Migrate to one of:",
        "",
        "     1. Mount Gjallar routes into your existing FastAPI app:",
        "          from gjallar import build_agent",
        "          app.mount('/gjallar', build_agent(...).create_app())",
        "",
        "     2. Implement the Gjallar spec in your existing language (2 HTTP",
        "        routes, no Python dependency required):",
        "          run `gjallar spec` to print the spec, or see",
        "          docs/protocols/GJALLAR-spec.md",
        "",
        "     3. Use a framework-native template:",
        f"          {command} --framework <{'|'.join(sorted(SUPPORTED_FRAMEWORKS))}>",
        "",
        "     Full migration guide: docs/protocols/GJALLAR-migration-http-shim.md",
    ]


def _assistants_ways_forward(command: str) -> list[str]:
    return [
        "     Ways forward:",
        "",
        "     1. Rebuild the assistant as a Prompt in the OpenAI dashboard",
        "        (OpenAI's own migration path; old asst_ IDs cannot be reused),",
        "        then wrap it with the OpenAI Agents SDK:",
        "          from agents import Agent",
        '          my_agent = Agent(name="support", prompt={"id": "pmpt_..."})',
        f"          {command} --framework openai-agents",
        "",
        "     2. Let the generated file be the whole agent, with no agent of",
        "        your own:",
        f"          {command} --framework openai",
        "",
        "     3. Anything else:",
        f"          {command} --framework custom",
        "",
        f"     OpenAI's migration guide: {ASSISTANTS_MIGRATION_URL}",
    ]


def _openai_assistants_error(command: str) -> list[str]:
    return [
        "  error: --framework openai-assistants was removed. OpenAI shut the",
        f"  Assistants API down on {ASSISTANTS_API_SHUTDOWN}, and every call the template",
        "  made now returns 404, so an agent built on it can neither register",
        "  nor finish a task.",
        "",
        *_assistants_ways_forward(command),
    ]


_RETIRED: dict[str, Callable[[str], list[str]]] = {
    "http": _http_error,
    "openai-assistants": _openai_assistants_error,
}

RETIRED_FRAMEWORKS: frozenset[str] = frozenset(_RETIRED)


def retired_framework_error(key: str, *, command: str = "gjallar init") -> list[str]:
    """The explanation for a retired ``--framework`` key, one printed line per item."""
    return _RETIRED[key](command)


def _site_lines(scan: AssistantsApiScan) -> list[str]:
    lines = [f"       {path}:{line}" for path, line in scan.sites[:_MAX_LISTED_SITES]]
    hidden = len(scan.sites) - _MAX_LISTED_SITES
    if hidden > 0:
        lines.append(f"       ... and {hidden} more")
    if scan.truncated:
        lines.append(f"       (stopped after {_MAX_PY_FILES} files; there may be more)")
    return lines


def assistants_api_error(scan: AssistantsApiScan, *, command: str = "gjallar init") -> list[str]:
    """Why ``init`` refuses a project whose only agent calls the Assistants API."""
    return [
        "  error: this project calls OpenAI's Assistants API, which OpenAI shut",
        f"  down on {ASSISTANTS_API_SHUTDOWN}. Those calls now return 404, so the agent",
        "  is already down, and there is no gjallar template left to wrap it:",
        "",
        *_site_lines(scan),
        "     If these are not real calls (a comment or docstring, say), pass",
        "     --framework <key> to choose a template yourself.",
        "",
        *_assistants_ways_forward(command),
    ]


def assistants_api_warning(scan: AssistantsApiScan) -> list[str]:
    """Printed beside a live framework: these leftover lines will fail."""
    return [
        f"  warning: OpenAI shut the Assistants API down on {ASSISTANTS_API_SHUTDOWN};",
        "  these lines still call it and now return 404:",
        *_site_lines(scan),
    ]
