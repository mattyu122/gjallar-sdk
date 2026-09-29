"""Auto-detect the agent framework for ``gjallar init``.

Reads the project's dependency manifests + Python imports to infer which
adapter template fits. Lets ``gjallar init`` skip the framework prompt in
the common case — the user runs the command, the CLI announces what it
detected, the user accepts or overrides with ``--framework``.

Detection is signal-driven (deps + imports), never guesswork:

* ``google-adk``        — ``google-adk`` dep OR ``from google.adk`` import
* ``langgraph``         — ``langgraph`` dep OR ``from langgraph`` import
* ``crewai``            — ``crewai`` dep OR ``from crewai`` import
* ``beta.threads`` / ``beta.assistants`` — no longer a framework. OpenAI shut
                        the Assistants API down on 2026-08-26;
                        ``find_assistants_api_calls`` reports those lines so
                        ``init`` can say the agent is down instead of wrapping it.
* ``bedrock``           — ``boto3`` dep AND ``bedrock-agent-runtime`` usage
* ``anthropic`` / ``openai`` / ``openrouter``
                        — deliberately NOT auto-detected. These are model
                          providers, not project shapes: a LangGraph or CrewAI
                          agent that merely calls OpenAI (or OpenRouter, or
                          Anthropic) as its LLM would match any string or
                          dependency probe and turn today's clean
                          single-framework detection into a spurious
                          ambiguity error. They are the choose-only keys of
                          ``adapters.CHOOSE_ONLY_FRAMEWORKS`` and need an
                          explicit ``--framework``; ``_DETECTORS`` must never
                          grow an entry for one (tests/test_project_detection.py
                          locks that).
* ``custom``            — fallback when nothing else matches; also choose-only.

(``http`` was removed in 0.9.0 — the agent lived behind a URL, not in the
repo, so it was never detectable either.)

``detect_frameworks`` returns an ordered list of detected names (strongest
signal first). Empty list ⇒ nothing matched ⇒ caller falls back to
``custom``. Multiple entries ⇒ the project blends frameworks (rare, valid
— a monorepo with both an ADK and a CrewAI agent for example) and the
caller should surface the ambiguity to the user.

Design constraints
------------------
* **Cheap** — must complete in under 1s on any reasonable project. We cap
  the .py scan at 200 files and skip vendored directories (.venv, .git,
  node_modules, __pycache__, etc.).
* **Stdlib-only** — gjallar promises zero runtime deps beyond fastapi
  / uvicorn / pydantic / httpx. ``tomllib`` is stdlib on Python 3.11+ which
  matches the package's ``requires-python = ">=3.11"``.
* **Forgiving** — malformed manifests, syntax errors in user code, missing
  files, unreadable paths — all are treated as "no signal here, move on".
  Detection failing must never block ``gjallar init``.
"""

from __future__ import annotations

import logging
import os
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger(__name__)

# Directories we never recurse into — vendored deps, build outputs, VCS metadata.
_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".venv",
        "venv",
        ".env",
        "env",
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        "dist",
        "build",
        "site-packages",
        ".eggs",
    }
)

# Cap the .py scan so detection stays under ~100ms on huge monorepos.
_MAX_PY_FILES: int = 200

# Cap the manifest scan. Monorepos commonly nest agent projects 2-3 levels
# deep (apps/voyager/, services/foo/agents/bar/). Anything deeper is unusual
# and not worth the walk cost. Caps the total manifest files inspected at
# _MAX_MANIFEST_FILES to bound work on pathological layouts.
_MAX_MANIFEST_DEPTH: int = 3
_MAX_MANIFEST_FILES: int = 50


def _iter_py_files(root: Path, max_files: int = _MAX_PY_FILES) -> Iterable[Path]:
    """Yield up to ``max_files`` .py paths under ``root``, skipping vendored dirs.

    Uses ``os.walk`` with in-place ``dirnames[:] =`` pruning so we never
    descend into ``_SKIP_DIRS``. ``Path.rglob`` would lazily yield files but
    still traverse every directory — on a project with a populated ``.venv``
    that means walking thousands of site-packages files to filter them out
    one by one. Pruning at the directory level keeps detection well under
    the documented ``<1s`` budget even on real-world projects.
    """
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        # Mutate dirnames IN PLACE — os.walk reads this back to decide which
        # subdirectories to recurse into. Reassigning would have no effect.
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for fname in filenames:
            if fname.endswith(".py"):
                yield Path(dirpath) / fname
                count += 1
                if count >= max_files:
                    return


# ---------------------------------------------------------------------------
# Manifest parsing — requirements.txt, pyproject.toml, setup.py, Pipfile
# ---------------------------------------------------------------------------


_REQ_LINE_RE = re.compile(
    r"^\s*([a-zA-Z0-9_][a-zA-Z0-9_\-.]*)"  # package name
    r"(?:\[[^\]]+\])?"  # optional extras [foo,bar]
    r"\s*(?:[<>=!~]|$)"  # version spec or end-of-line
)


def _read_requirements_txt(path: Path) -> set[str]:
    """Lowercase package names declared in a requirements.txt file."""
    deps: set[str] = set()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return deps
    for raw in text.splitlines():
        # Strip comments + whitespace
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            # Skip blank lines, comments, and pip directives (-r, -e, --extra-index-url)
            continue
        match = _REQ_LINE_RE.match(line)
        if match:
            deps.add(match.group(1).lower())
    return deps


def _read_pyproject_toml(path: Path) -> set[str]:  # noqa: C901, PLR0912
    """Lowercase package names declared in a pyproject.toml file.

    Handles both PEP 621 ``[project] dependencies`` and Poetry's
    ``[tool.poetry.dependencies]`` layouts since both are widespread.

    The cyclomatic complexity is borderline (4 distinct layouts × 2 spec
    types) but splitting into smaller helpers fragments the data flow more
    than it clarifies it. The ``noqa`` is intentional, not a slip.
    """
    deps: set[str] = set()
    try:
        with path.open("rb") as fp:
            data = tomllib.load(fp)
    except (OSError, tomllib.TOMLDecodeError):
        return deps

    # PEP 621 — [project] dependencies + optional-dependencies
    project = data.get("project", {})
    for spec in project.get("dependencies", []) or []:
        if isinstance(spec, str):
            match = _REQ_LINE_RE.match(spec)
            if match:
                deps.add(match.group(1).lower())
    for group in (project.get("optional-dependencies", {}) or {}).values():
        for spec in group or []:
            if isinstance(spec, str):
                match = _REQ_LINE_RE.match(spec)
                if match:
                    deps.add(match.group(1).lower())

    # Poetry — [tool.poetry.dependencies] is a table keyed by package name
    poetry = data.get("tool", {}).get("poetry", {})
    for key in poetry.get("dependencies", {}) or {}:
        if isinstance(key, str) and key.lower() != "python":
            deps.add(key.lower())
    for group in (poetry.get("group", {}) or {}).values():
        for key in group.get("dependencies", {}) or {}:
            if isinstance(key, str) and key.lower() != "python":
                deps.add(key.lower())

    return deps


def _read_setup_py(path: Path) -> set[str]:
    """Best-effort extraction of install_requires from a setup.py.

    setup.py is arbitrary Python, so we cannot fully evaluate it without
    executing untrusted code. We do a regex sniff for ``install_requires=[...]``
    string lists — covers >90% of real-world setup.py files.
    """
    deps: set[str] = set()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return deps
    # Look for install_requires=[...] block, then pull quoted strings out
    block_match = re.search(r"install_requires\s*=\s*\[([^\]]*)\]", text, flags=re.DOTALL)
    if not block_match:
        return deps
    for spec_match in re.finditer(r"['\"]([^'\"]+)['\"]", block_match.group(1)):
        match = _REQ_LINE_RE.match(spec_match.group(1))
        if match:
            deps.add(match.group(1).lower())
    return deps


def _read_pipfile(path: Path) -> set[str]:
    """Pipfile uses TOML syntax — same parser as pyproject."""
    deps: set[str] = set()
    try:
        with path.open("rb") as fp:
            data = tomllib.load(fp)
    except (OSError, tomllib.TOMLDecodeError):
        return deps
    for section in ("packages", "dev-packages"):
        for key in data.get(section, {}) or {}:
            if isinstance(key, str):
                deps.add(key.lower())
    return deps


def _read_lockfile(path: Path) -> set[str]:
    """Lowercase package names declared in a uv.lock or poetry.lock file.

    Both formats use TOML arrays-of-tables under ``[[package]]`` keyed on
    ``name`` — one parser handles both. Lockfiles are authoritative (they
    list resolved deps), so they get equal weight with declared manifests.
    """
    deps: set[str] = set()
    try:
        with path.open("rb") as fp:
            data = tomllib.load(fp)
    except (OSError, tomllib.TOMLDecodeError):
        return deps
    for entry in data.get("package", []) or []:
        if isinstance(entry, dict):
            name = entry.get("name")
            if isinstance(name, str):
                deps.add(name.lower())
    return deps


# Mapping of filename / glob → reader. ``_collect_deps`` walks the project
# tree (capped depth + skip-dirs) and dispatches each matching manifest to
# its reader. Adding a new manifest type is one entry here.
_MANIFEST_READERS: tuple[tuple[str, Callable[[Path], set[str]]], ...] = (
    # Exact filenames first
    ("pyproject.toml", _read_pyproject_toml),
    ("setup.py", _read_setup_py),
    ("Pipfile", _read_pipfile),
    ("uv.lock", _read_lockfile),
    ("poetry.lock", _read_lockfile),
    # requirements*.txt — picked up by suffix match in _iter_manifest_files
)


def _is_manifest(path: Path) -> Callable[[Path], set[str]] | None:
    """Return the reader for ``path`` if its name matches a known manifest."""
    name = path.name
    for known, reader in _MANIFEST_READERS:
        if name == known:
            return reader
    # requirements*.txt (incl. requirements.txt, requirements-dev.txt,
    # requirements-prod.txt, requirements_extra.txt, etc.)
    if name.startswith("requirements") and name.endswith(".txt"):
        return _read_requirements_txt
    return None


def _iter_manifest_files(
    root: Path,
    max_depth: int = _MAX_MANIFEST_DEPTH,
    max_files: int = _MAX_MANIFEST_FILES,
) -> Iterable[tuple[Path, Callable[[Path], set[str]]]]:
    """Walk ``root`` to depth ``max_depth``, yielding (path, reader) pairs.

    Uses ``os.walk`` with the same vendored-dir pruning as ``_iter_py_files``
    so we don't slurp in deps from inside ``.venv`` (where every package
    has its own pyproject.toml). Capping depth keeps detection bounded on
    flat repos and monorepos alike.
    """
    root_depth = len(root.parts)
    count = 0
    for dirpath_str, dirnames, filenames in os.walk(root):
        dirpath = Path(dirpath_str)
        depth = len(dirpath.parts) - root_depth
        if depth >= max_depth:
            # Don't descend further; still inspect files at this depth.
            dirnames[:] = []
        else:
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for fname in filenames:
            reader = _is_manifest(dirpath / fname)
            if reader is not None:
                yield dirpath / fname, reader
                count += 1
                if count >= max_files:
                    return


def _collect_deps(root: Path) -> set[str]:
    """Union of declared dependencies across every manifest under ``root``.

    Walks subdirectories (capped depth, skip-dirs respected) so monorepo
    layouts like ``apps/voyager/requirements.txt`` are discovered even when
    the user invokes ``gjallar init`` from the monorepo root. Lockfiles
    (uv.lock, poetry.lock) and split requirement files (requirements-dev.txt,
    requirements-prod.txt) are picked up the same way.
    """
    deps: set[str] = set()
    for path, reader in _iter_manifest_files(root):
        try:
            deps |= reader(path)
        except Exception:
            # Reader-level failures are isolated per file — a malformed
            # nested manifest must not poison detection for the rest.
            logger.debug("manifest reader failed for %s", path, exc_info=True)
    return deps


# ---------------------------------------------------------------------------
# Per-framework detectors
# ---------------------------------------------------------------------------


# Import regex patterns. Matching at the start of a line (anchored with
# ^, re.MULTILINE) means commented-out imports (``# from google.adk ...``)
# and prose mentioning the package inside docstrings don't false-positive.
# ``\b`` after the package name distinguishes ``google.adk`` from a
# hypothetical ``google.adkbar`` and similar near-misses.
_GOOGLE_ADK_IMPORT_RE = re.compile(
    r"^\s*(?:from|import)\s+google\.adk\b",
    re.MULTILINE,
)
_LANGGRAPH_IMPORT_RE = re.compile(
    r"^\s*(?:from|import)\s+langgraph\b",
    re.MULTILINE,
)
_CREWAI_IMPORT_RE = re.compile(
    r"^\s*(?:from|import)\s+crewai\b",
    re.MULTILINE,
)
# OpenAI Agents SDK: pip package ``openai-agents``, imports as ``agents``.
_OPENAI_AGENTS_IMPORT_RE = re.compile(
    r"^\s*(?:from|import)\s+agents\b",
    re.MULTILINE,
)
# Claude Agent SDK: pip package ``claude-agent-sdk``, imports as ``claude_agent_sdk``.
_CLAUDE_AGENT_SDK_IMPORT_RE = re.compile(
    r"^\s*(?:from|import)\s+claude_agent_sdk\b",
    re.MULTILINE,
)
# The Assistants surface of an ``openai`` client: method-chain accesses such
# as ``client.beta.threads``, where ``\b`` rejects ``my_beta.threadsx``. OpenAI
# shut the API down on 2026-08-26, so a match is dead code to report
# (find_assistants_api_calls), not a framework to detect.
_ASSISTANTS_API_USAGE_RE = re.compile(r"\bbeta\.(?:threads|assistants)\b")
# bedrock-agent-runtime is always a string literal passed to boto3.client(...).
# Anchoring on the quote characters rejects matches in comments / docstrings.
_BEDROCK_AGENT_RUNTIME_RE = re.compile(r"['\"]bedrock-agent-runtime['\"]")


def _detect_google_adk(deps: set[str], src: str) -> bool:
    return "google-adk" in deps or bool(_GOOGLE_ADK_IMPORT_RE.search(src))


def _detect_langgraph(deps: set[str], src: str) -> bool:
    # langgraph !== langchain. We want the StateGraph-based framework
    # specifically, since the langgraph template calls graph.ainvoke().
    return "langgraph" in deps or bool(_LANGGRAPH_IMPORT_RE.search(src))


def _detect_crewai(deps: set[str], src: str) -> bool:
    return "crewai" in deps or bool(_CREWAI_IMPORT_RE.search(src))


def _detect_openai_agents(deps: set[str], src: str) -> bool:
    # The OpenAI Agents SDK (Runner.run); distinct from the Assistants beta API.
    return "openai-agents" in deps or bool(_OPENAI_AGENTS_IMPORT_RE.search(src))


def _detect_claude_agent_sdk(deps: set[str], src: str) -> bool:
    return "claude-agent-sdk" in deps or bool(_CLAUDE_AGENT_SDK_IMPORT_RE.search(src))


def _detect_bedrock(deps: set[str], src: str) -> bool:
    # `boto3` covers all AWS — narrow to AgentCore by requiring the agent-runtime
    # client name. Bedrock's foundation-model invoke uses a different client
    # ("bedrock-runtime") which is NOT what the bedrock template handles.
    if "boto3" not in deps:
        return False
    return bool(_BEDROCK_AGENT_RUNTIME_RE.search(src))


# Ordered to match the priority we'd want when multiple hit (most specific first).
# ``_Detector`` is the (deps, src) → bool signature shared by every detector.
_Detector = Callable[[set[str], str], bool]
_DETECTORS: tuple[tuple[str, _Detector], ...] = (
    ("google-adk", _detect_google_adk),
    ("langgraph", _detect_langgraph),
    ("crewai", _detect_crewai),
    ("openai-agents", _detect_openai_agents),
    ("claude-agent-sdk", _detect_claude_agent_sdk),
    ("bedrock", _detect_bedrock),
)


@dataclass(frozen=True)
class AssistantsApiScan:
    """Where a project still calls OpenAI's Assistants API.

    ``sites`` holds ``(path relative to the project root, 1-based line)``
    pairs in scan order. ``truncated`` is True when the ``_MAX_PY_FILES``
    budget ran out before the walk did, so a short list means "not found in
    the files read", never "not there".
    """

    sites: tuple[tuple[str, int], ...] = ()
    truncated: bool = False


def detect_frameworks(root: Path) -> list[str]:
    """Return a list of detected framework names for the project at ``root``.

    Empty list ⇒ nothing detected (caller should fall back to ``custom``).
    One entry ⇒ unambiguous match (caller can proceed silently).
    Multiple entries ⇒ ambiguous (caller should ask the user).

    The result is ordered by detector priority (``_DETECTORS``), not by
    signal strength. This is deterministic and easier to reason about
    than scoring.

    Execution shape
    ---------------
    1. Collect declared deps from every manifest at depth ≤ _MAX_MANIFEST_DEPTH.
       Detectors that fire on deps alone (e.g. ``google-adk`` in
       requirements.txt) are recorded immediately.
    2. If all detectors fire on deps, stop — no source scan needed.
    3. Otherwise stream ``.py`` files one at a time, re-checking only the
       un-fired detectors per chunk. Stop as soon as every detector has
       fired or the file budget (``_MAX_PY_FILES``) is exhausted.

    The streaming shape means a project where every detector matches via
    requirements.txt skips source reading entirely, and a project where
    the first .py file satisfies all unmatched detectors stops after one
    read. Worst case is still bounded by ``_MAX_PY_FILES`` files.
    """
    try:
        deps = _collect_deps(root)
    except Exception:
        # Detection must never block `gjallar init`. If anything throws
        # (permission errors, encoding nightmares), fall through to ``custom``.
        logger.debug("dep collection failed under %s", root, exc_info=True)
        return []

    fired: set[str] = set()
    total = len(_DETECTORS)

    # Pass 1: deps-only. Detectors checked against an empty src string —
    # those that match on deps alone (the common case) fire here without
    # ever touching the filesystem twice.
    for name, fn in _DETECTORS:
        try:
            if fn(deps, ""):
                fired.add(name)
        except Exception:
            logger.debug("detector %s failed on deps-only pass", name, exc_info=True)

    # Early exit: every detector matched on deps alone. This is the path
    # taken when requirements.txt names every framework the project uses.
    if len(fired) == total:
        return [name for name, _ in _DETECTORS if name in fired]

    # Pass 2: stream .py files. Each file is checked against only the
    # detectors that haven't fired yet — substring/regex detection is
    # per-file-safe (if a needle exists in any individual file, it exists
    # in the concatenation, and vice versa).
    try:
        for path in _iter_py_files(root):
            try:
                chunk = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for name, fn in _DETECTORS:
                if name in fired:
                    continue
                try:
                    if fn(deps, chunk):
                        fired.add(name)
                except Exception:
                    logger.debug(
                        "detector %s failed on %s",
                        name,
                        path,
                        exc_info=True,
                    )
            if len(fired) == total:
                break
    except Exception:
        # Walk-level failure (permissions on root, etc.) — keep whatever
        # we found in pass 1 rather than throwing it away.
        logger.debug("source walk failed under %s", root, exc_info=True)

    return [name for name, _ in _DETECTORS if name in fired]


def find_assistants_api_calls(root: Path) -> AssistantsApiScan:
    """Every non-comment line under ``root`` that calls OpenAI's Assistants API.

    The retired ``openai-assistants`` detector's signal, an ``openai``
    dependency AND ``beta.threads`` / ``beta.assistants`` in source, now
    recorded by line: the answer is "this code is down", and the operator
    needs the lines to act on it. Same walk, budget and forgiveness as
    ``detect_frameworks``: any failure means "no signal".
    """
    try:
        if "openai" not in _collect_deps(root):
            return AssistantsApiScan()
    except Exception:
        logger.debug("dep collection failed under %s", root, exc_info=True)
        return AssistantsApiScan()

    sites: list[tuple[str, int]] = []
    truncated = False
    try:
        # One file past the budget tells "stopped early" from "read them all".
        for index, path in enumerate(_iter_py_files(root, _MAX_PY_FILES + 1)):
            if index == _MAX_PY_FILES:
                truncated = True
                break
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel = path.relative_to(root).as_posix()
            for lineno, line in enumerate(text.split("\n"), start=1):
                if not line.lstrip().startswith("#") and _ASSISTANTS_API_USAGE_RE.search(line):
                    sites.append((rel, lineno))
    except Exception:
        logger.debug("assistants scan failed under %s", root, exc_info=True)
    return AssistantsApiScan(sites=tuple(sites), truncated=truncated)


# ---------------------------------------------------------------------------
# Workspace / monorepo detection
# ---------------------------------------------------------------------------
#
# Operators run ``gjallar init`` in a monorepo workspace ("deploy_agents/"
# containing voyager/, hermes/, openclaw/, ...) and hit the multi-framework
# error. The misleading bit: the error suggests ``--framework X`` to
# disambiguate, but picking one framework doesn't help — the operator is
# at the WORKSPACE level, not inside an agent project. ``gjallar_deploy.py``
# would land in the workspace root and import from somewhere ambiguous.
#
# Workspace shape: ≥ 2 direct-child subdirectories that each look like an
# agent project (have a manifest or canonical agent file at their top).
# When detected, the CLI lists the subprojects with their detected
# frameworks and tells the operator to cd into one of them.

# Files whose presence at a directory's top level signals "this is an
# agent project root" (vs a workspace containing agent projects).
_AGENT_PROJECT_MARKERS: frozenset[str] = frozenset(
    {
        "main.py",
        "agent.py",
        "gjallar_deploy.py",
        "pyproject.toml",
        "setup.py",
        "requirements.txt",
        "Pipfile",
    }
)


def _looks_like_agent_project(path: Path) -> bool:
    """True if ``path`` has at least one canonical agent-project marker
    file directly inside (no recursion). Used to distinguish workspace
    children that are themselves agent projects from non-agent dirs
    like ``scripts/`` or ``tests/``.
    """
    try:
        for marker in _AGENT_PROJECT_MARKERS:
            if (path / marker).exists():
                return True
    except OSError:
        # Permission errors, missing dirs, etc. — treat as "not a project"
        # rather than throwing. Detection must never block ``gjallar init``.
        return False
    return False


def detect_workspace_subprojects(
    root: Path,
) -> list[tuple[str, list[str]]]:
    """Find agent subprojects in ``root``. Empty list means ``root``
    is not a workspace (or has only one agent subproject).

    Returns a list of ``(subdir_name, [framework_names])`` tuples for
    each direct-child subdirectory that looks like an agent project.
    The caller decides what to do with the list — typically the CLI
    surfaces it as a "cd into one of these" hint.

    Bounded: iterates only direct children (no recursion past depth 1
    via ``detect_frameworks(child)``). Skips vendored dirs + hidden dirs
    so a project with ``.venv`` or ``.git`` at root doesn't trip the
    scan.
    """
    if not root.is_dir():
        return []

    subprojects: list[tuple[str, list[str]]] = []
    try:
        children = sorted(root.iterdir())
    except OSError:
        return []

    for child in children:
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        if child.name in _SKIP_DIRS or child.name.startswith("."):
            continue
        if not _looks_like_agent_project(child):
            continue
        # Detect each subproject's framework with the normal pipeline.
        # Cost: one detect_frameworks call per agent-shaped child.
        # On a 10-agent workspace that's ~10 calls × <100ms each = ~1s
        # total. Acceptable for the workspace-disambiguation path.
        try:
            frameworks = detect_frameworks(child)
        except Exception:
            logger.debug("detect_frameworks failed on %s", child, exc_info=True)
            frameworks = []
        subprojects.append((child.name, frameworks))

    return subprojects


# ---------------------------------------------------------------------------
# Google ADK shape detection — Agent-instance vs callable-handler
# ---------------------------------------------------------------------------
#
# Two valid Google ADK project shapes:
#
#   (a) "agent" shape: project exports a top-level ``root_agent = Agent(...)``
#       (or ``LlmAgent(...)``, ``SequentialAgent(...)``, etc). The
#       template's job is to import that instance, wrap it in a fresh
#       ``Runner``, and forward calls. This is GOOGLE_ADK_TEMPLATE.
#
#   (b) "callable" shape: project ALREADY wraps its own Runner internally
#       (e.g. inside an ``_ensure_runner()`` factory) and exports a
#       top-level ``def handler(message: str) -> str`` at module level.
#       The template's job here is to import that callable and pass
#       it directly to ``serve()`` — no second Runner needed. This is
#       GOOGLE_ADK_HANDLER_TEMPLATE.
#
# Picking the wrong shape is fatal at runtime:
#   * Wrap shape (b) with template (a) → ``Runner(agent=handler)`` rejects
#     a non-Agent callable with a TypeError at import time. This is the
#     Voyager case (see voyager/agent.py:742).
#   * Wrap shape (a) with template (b) → ``handler`` is an ADK Agent
#     instance, serve() calls it as a callable → crash.
#
# Heuristic: regex anchored to start-of-line (``^``, re.MULTILINE).
# Module-level identifiers are unindented in canonical Python; nested
# defs/assignments inside classes/functions are indented. Imperfect on
# files that mix indent styles, but correct on every real-world layout
# we've seen.

# ``...Agent(`` at column 0, assigned to a lowercase identifier.
# Matches an exact allowlist of canonical ADK class names — Agent,
# LlmAgent, SequentialAgent, ParallelAgent, LoopAgent.
#
# M2: narrowed from ``[A-Za-z_]\w*Agent\(`` to the exact allowlist
# because the wide regex matched harmless non-ADK identifiers like
# ``user = MyServiceAgent(...)`` (a generic class ending in ``Agent``)
# and triggered the wrong template. Operator subclasses are rare in
# practice — if they show up, we add them to the allowlist explicitly
# (false positives here pick the wrong template and break the
# agent at import time, so we err on the side of "miss → fall through
# to callable shape" which is the safer default).
_ADK_AGENT_INSTANCE_RE = re.compile(
    r"^[a-z_][a-z0-9_]*\s*=\s*"
    r"(?:LlmAgent|SequentialAgent|ParallelAgent|LoopAgent|Agent)"
    r"\s*\(",
    re.MULTILINE,
)
# Module-level ``def handler(`` or ``async def handler(``. ``handler``
# is the canonical agent callable name; less canonical names (``invoke``,
# ``ask``, ``chat``) fall through to ``unknown``.
_ADK_HANDLER_DEF_RE = re.compile(
    r"^(?:async\s+)?def\s+handler\s*\(",
    re.MULTILINE,
)


def detect_adk_handler_shape(
    root: Path,
) -> Literal["agent", "callable", "unknown"]:
    """Pick between the Agent-wrap and callable-passthrough ADK templates.

    Returns:
        ``"agent"`` — at least one module-level Agent / LlmAgent /
        SequentialAgent instance found. The Runner-wrap template
        (``GOOGLE_ADK_TEMPLATE``) is the right choice.

        ``"callable"`` — a module-level ``def handler(`` or
        ``async def handler(`` was found, and NO module-level Agent
        instance was found. The passthrough template
        (``GOOGLE_ADK_HANDLER_TEMPLATE``) is the right choice — wrapping
        a callable in a fresh Runner crashes at import time.

        ``"unknown"`` — neither shape detected cleanly. Caller should
        default to ``"agent"`` (more common) and let the user override
        with ``--framework google-adk-handler`` when wrong.

    Cheap (regex-only, no AST). Caps at the same ``_MAX_PY_FILES``
    budget as ``detect_frameworks`` and respects the same skip-dirs.
    Short-circuits to ``"agent"`` as soon as an Agent instance is found
    — that shape wins because the Runner-wrap template handles
    intermixed projects correctly while the passthrough template would
    skip Agent setup.
    """
    found_agent_instance = False
    found_handler_def = False

    try:
        for path in _iter_py_files(root):
            try:
                chunk = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            if not found_agent_instance and _ADK_AGENT_INSTANCE_RE.search(chunk):
                found_agent_instance = True
            if not found_handler_def and _ADK_HANDLER_DEF_RE.search(chunk):
                found_handler_def = True

            # Both shapes present: Agent-wrap template handles both. No
            # need to keep scanning.
            if found_agent_instance and found_handler_def:
                return "agent"
    except Exception:
        # Walk-level failures fall through to "unknown" — never block
        # the CLI on detection.
        logger.debug("ADK shape detection failed under %s", root, exc_info=True)
        return "unknown"

    if found_agent_instance:
        return "agent"
    if found_handler_def:
        return "callable"
    return "unknown"
