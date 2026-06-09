"""Project context collection + hosted analyzer client.

When the user runs ``gjallar wrap`` after ``gjallar login``, this module
scans their project directory and assembles a budgeted ProjectContext
that gets POSTed to Gjallar's hosted analyzer endpoint
(``${GJALLAR_API_BASE}/api/v1/sdk/analyze``).

Privacy:
  - Files matching the path-based skip list are never read.
  - Files containing secret patterns are skipped on the client AND the
    server runs its own secret scan (defense in depth — the server scan
    is load-bearing because this SDK is open source).
  - The collected text is ephemeral; it lives in memory for the duration
    of one request_analysis() call and is dropped after the response is
    parsed. No disk persistence on the client. No DB persistence on the
    server.

Spec: docs/superpowers/specs/2026-05-21-sdk-llm-driven-wrap-design.md, §5.7
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Tokens-per-char heuristic per the spec (avoids the tiktoken dependency).
# The server uses Anthropic's actual tokenizer — this estimate is only for
# client-side budget enforcement (showing the user "~30K tokens" before
# the request goes out).
CHARS_PER_TOKEN = 4
DEFAULT_MAX_CHARS = 120_000          # ~30K tokens at 4 chars/token

# ---------------------------------------------------------------------------
# Path-based skip list
# ---------------------------------------------------------------------------
# Applied first (no I/O). If the path matches any of these patterns the file
# is recorded in `skipped` with reason="path-excluded" and never read.

_SKIP_PATH_PATTERNS = (
    ".env",
    ".env.",                     # .env.local, .env.production, etc.
    ".secrets",
    "gjallar_deploy.py",        # don't feed prior LLM output back
)

_SKIP_PATH_SUFFIXES = (".pem", ".key")

_SKIP_DIR_NAMES = frozenset({
    ".git", ".venv", "venv", "__pycache__", "node_modules",
    "dist", "build", ".next", "target", "out",
})

# ---------------------------------------------------------------------------
# Content-based secret scan (regex)
# ---------------------------------------------------------------------------
# Applied AFTER reading the file. If any pattern matches the content, the
# file is recorded in `skipped` with reason="contains-secret-pattern" and
# its content is NOT added to the context.

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai_or_anthropic_key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("github_pat",              re.compile(r"ghp_[A-Za-z0-9]{36}")),
    ("aws_access_key",          re.compile(r"AKIA[0-9A-Z]{16}")),
    ("password_assignment",     re.compile(r"""password\s*=\s*['"][^'"]{8,}""", re.IGNORECASE)),
    ("api_key_assignment",      re.compile(r"""api[_-]?key\s*=\s*['"][^'"]{16,}""", re.IGNORECASE)),
)

# ---------------------------------------------------------------------------
# Inclusion order (when budget is tight, earlier categories win)
# ---------------------------------------------------------------------------

_README_NAMES = frozenset({"readme.md", "readme.rst", "readme"})
_MANIFEST_NAMES = frozenset({
    "pyproject.toml", "package.json", "setup.py",
    "cargo.toml", "go.mod", "gemfile", "build.gradle",
})
_ENTRY_NAMES = frozenset({
    "main.py", "app.py", "handler.py", "agent.py",
    "index.ts", "index.js", "server.ts", "server.py",
})
_FRAMEWORK_IMPORT_HINTS = (
    "from google.adk", "import google.adk",
    "from langgraph", "import langgraph",
    "from langchain", "import langchain",
    "from crewai", "import crewai",
    "from openai.beta.threads", "from openai import",
    "import anthropic",
    "from gjallar", "import gjallar",
)

_TRUNCATION_MARKER = "\n\n... [TRUNCATED] ...\n\n"


@dataclass(frozen=True)
class ProjectFile:
    """One file we're including in the analyzer payload."""

    relpath: str       # POSIX, relative to project root
    content: str       # possibly truncated
    bytes: int         # original on-disk size
    truncated: bool = False


@dataclass(frozen=True)
class SkippedFile:
    """One file we deliberately excluded, with reason."""

    relpath: str
    reason: Literal[
        "path-excluded",
        "binary",
        "unreadable",
        "contains-secret-pattern",
        "budget-exhausted",
    ]
    detail: str | None = None     # e.g. which secret pattern matched


@dataclass(frozen=True)
class ProjectContext:
    """Assembled context for the analyzer."""

    framework: str | None
    files: tuple[ProjectFile, ...] = field(default_factory=tuple)
    skipped: tuple[SkippedFile, ...] = field(default_factory=tuple)

    @property
    def estimated_tokens(self) -> int:
        total_chars = sum(len(f.content) for f in self.files)
        return total_chars // CHARS_PER_TOKEN


def collect_project_context(
    path: Path,
    *,
    framework: str | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> ProjectContext:
    """Walk `path`, filter, and assemble a ProjectContext within char budget.

    Args:
        path: project root (typically Path.cwd()).
        framework: detected framework name (informational; doesn't affect
            file selection beyond the framework_import_hints heuristic).
        max_chars: hard cap on total character count across included files.

    Returns:
        A ProjectContext with files prioritized per inclusion-order rules.
    """
    if not path.exists() or not path.is_dir():
        return ProjectContext(framework=framework)

    candidates: list[Path] = []
    skipped: list[SkippedFile] = []

    # Walk + path-filter
    for p in _walk(path):
        rel = p.relative_to(path).as_posix()
        skip_reason = _path_skip_reason(rel, p)
        if skip_reason:
            skipped.append(SkippedFile(relpath=rel, reason="path-excluded", detail=skip_reason))
            continue
        candidates.append(p)

    # Read + content-filter
    readable: list[tuple[Path, str, int]] = []  # (path, content, bytes)
    for p in candidates:
        rel = p.relative_to(path).as_posix()
        try:
            raw = p.read_bytes()
        except OSError as exc:
            skipped.append(SkippedFile(relpath=rel, reason="unreadable", detail=str(exc)))
            continue
        # Skip likely-binary (null bytes in first 8KB is the cheap heuristic)
        if b"\x00" in raw[:8192]:
            skipped.append(SkippedFile(relpath=rel, reason="binary"))
            continue
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError:
            skipped.append(SkippedFile(relpath=rel, reason="binary", detail="non-utf8"))
            continue
        # Secret scan
        matched = _scan_secrets(content)
        if matched:
            skipped.append(SkippedFile(
                relpath=rel, reason="contains-secret-pattern", detail=matched,
            ))
            continue
        readable.append((p, content, len(raw)))

    # Prioritize via inclusion order
    prioritized = _prioritize(readable, path)

    # Budget enforcement with mid-file truncation
    included: list[ProjectFile] = []
    remaining = max_chars
    for p, content, bytes_size in prioritized:
        rel = p.relative_to(path).as_posix()
        if remaining <= 0:
            skipped.append(SkippedFile(relpath=rel, reason="budget-exhausted"))
            continue
        if len(content) <= remaining:
            included.append(ProjectFile(relpath=rel, content=content, bytes=bytes_size))
            remaining -= len(content)
        else:
            # Mid-file truncate: keep head and tail, with marker
            keep = remaining - len(_TRUNCATION_MARKER)
            if keep < 200:
                # Not enough room for a useful truncation; skip entirely
                skipped.append(SkippedFile(relpath=rel, reason="budget-exhausted"))
                continue
            head_n = keep // 2
            tail_n = keep - head_n
            truncated = content[:head_n] + _TRUNCATION_MARKER + content[-tail_n:]
            included.append(ProjectFile(
                relpath=rel, content=truncated, bytes=bytes_size, truncated=True,
            ))
            remaining = 0

    return ProjectContext(
        framework=framework,
        files=tuple(included),
        skipped=tuple(skipped),
    )


# ---------------------------------------------------------------------------
# Internal helpers (project scanning)
# ---------------------------------------------------------------------------


def _walk(root: Path):
    """Yield regular files under `root`, pruning skip-listed directories.

    Uses iterdir-recurse so we can skip whole subtrees (e.g. node_modules)
    without descending into them. Symlinks are NOT followed.
    """
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            entries = list(current.iterdir())
        except (OSError, PermissionError):
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name in _SKIP_DIR_NAMES:
                    continue
                if entry.name.startswith(".") and entry.name not in (".gitignore",):
                    # skip hidden dirs except a small allowlist
                    continue
                stack.append(entry)
            elif entry.is_file():
                yield entry


def _path_skip_reason(rel: str, path: Path) -> str | None:
    """Return a short reason string if `rel`/`path` should be path-skipped."""
    name = path.name
    name_lc = name.lower()

    # Exact-name skips
    if name in ("gjallar_deploy.py",):
        return "exact-name: gjallar_deploy.py"
    if name_lc == ".env" or name_lc.startswith(".env."):
        return "env-file"
    if name_lc == ".secrets":
        return "secrets-file"

    # Suffix-based
    for suffix in _SKIP_PATH_SUFFIXES:
        if name_lc.endswith(suffix):
            return f"suffix:{suffix}"

    # Dot-files at any level (except .gitignore which can have useful exclude info)
    parts = Path(rel).parts
    for part in parts[:-1]:  # check directory components
        if part in _SKIP_DIR_NAMES:
            return f"skip-dir:{part}"
    leading_dot_dirs = [p for p in parts[:-1] if p.startswith(".") and p not in (".gitignore",)]
    if leading_dot_dirs:
        return f"hidden-dir:{leading_dot_dirs[0]}"

    return None


def _scan_secrets(content: str) -> str | None:
    """Return the name of the first matching secret pattern, or None."""
    for name, pattern in _SECRET_PATTERNS:
        if pattern.search(content):
            return name
    return None


def _prioritize(
    files: list[tuple[Path, str, int]],
    root: Path,
) -> list[tuple[Path, str, int]]:
    """Sort files into inclusion order per spec §5.7:

    1. README files
    2. Manifest files (pyproject.toml, package.json, etc.)
    3. Files containing framework imports (Google ADK, LangGraph, etc.)
    4. Top-level entry candidates (main.py, app.py, agent.py, ...)
    5. Other source files, sorted by mtime DESC (most-recently-edited first)
    """
    readme: list[tuple[Path, str, int]] = []
    manifest: list[tuple[Path, str, int]] = []
    framework_imports: list[tuple[Path, str, int]] = []
    entry: list[tuple[Path, str, int]] = []
    other: list[tuple[Path, str, int]] = []

    for triple in files:
        p, content, _ = triple
        name_lc = p.name.lower()
        if name_lc in _README_NAMES:
            readme.append(triple)
        elif name_lc in _MANIFEST_NAMES:
            manifest.append(triple)
        elif any(hint in content for hint in _FRAMEWORK_IMPORT_HINTS):
            framework_imports.append(triple)
        elif name_lc in _ENTRY_NAMES:
            entry.append(triple)
        else:
            other.append(triple)

    # Other files: sort by mtime descending (newest first)
    other.sort(key=lambda t: t[0].stat().st_mtime, reverse=True)

    return readme + manifest + framework_imports + entry + other


# ---------------------------------------------------------------------------
# Hosted analyzer client
# ---------------------------------------------------------------------------

# Default API base — localhost-first while Gjallar is pre-PMF and
# the production deployment at ``api.gjallar.io`` doesn't exist yet.
#
# Resolution order (highest priority first; see ``_api_base()``):
#   1. ``GJALLAR_API_BASE`` env var — explicit URL override, wins all.
#   2. ``GJALLAR_ENV=production`` — well-known shortcut to the
#      production URL ``PRODUCTION_API_BASE``. Useful once the
#      production backend is deployed: operators flip ONE env var
#      instead of remembering the URL.
#   3. ``GJALLAR_ENV`` anything else (development, staging, blank) —
#      falls through to ``DEVELOPMENT_API_BASE`` below.
#
# When production deploys: update ``PRODUCTION_API_BASE`` to the real
# URL. Operators who set ``GJALLAR_ENV=production`` then get the right
# URL automatically; operators who don't keep developing against
# localhost (which is the goal — see CHANGELOG 0.9.1 + 0.9.2).
DEVELOPMENT_API_BASE = "http://localhost:8000"
PRODUCTION_API_BASE = "https://api.gjallar.io"   # FUTURE — not yet deployed

# Backward-compat alias for tests + downstream callers that imported
# the old name before 0.9.2.
DEFAULT_API_BASE = DEVELOPMENT_API_BASE

DEFAULT_TIMEOUT_S = 30.0


class AnalysisProposal(BaseModel):
    """Validated metadata proposal returned by the hosted analyzer.

    Schema mirrors what the backend's AnalyzeResponse returns. The fields
    map 1:1 to what gets written into ``gjallar_deploy.py``:
      name, description, industry, capabilities
    plus diagnostic fields used by the CLI (confidence band, reasoning),
    plus the optional auto-detected import line that replaces YOUR_MODULE.

    ``system_prompt`` is retained as an optional field for backward
    compatibility with hosted endpoints that still return it (pre-0.7.0a3).
    As of 0.7.0a3 the field is no longer used by the SDK — the wrap
    template doesn't render it (serve() doesn't accept it), and the
    operator's existing handler already carries its own system prompt.
    The `init` flow's system prompt lives on the LLM helper
    (``claude(system=...)`` / ``openai(system=...)``), not the analyzer.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=400)
    industry: str = Field(min_length=1, max_length=80)
    capabilities: list[str] = Field(min_length=1, max_length=12)
    system_prompt: str = Field(default="", max_length=800)
    agent_import_line: str | None = Field(default=None, max_length=200)
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str = Field(default="", max_length=2000)
    model_version: str = Field(default="", max_length=80)
    prompt_version: str = Field(default="v1", max_length=16)


class AnalyzerError(Exception):
    """Any failure that should trigger CLI fallback to manual prompts."""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


def _api_base() -> str:
    """Resolve the Gjallar API base URL.

    Resolution order (highest priority first):
      1. ``GJALLAR_API_BASE`` — explicit URL override, wins everything.
         (Useful for staging URLs, dev VPN-routed prods, or any
         non-canonical target.)
      2. ``GJALLAR_ENV=production`` — well-known shortcut to the
         production URL (``PRODUCTION_API_BASE``). Symmetric with the
         backend's ``GJALLAR_ENV`` env-file selection — operators
         flip one env var to point both at the same environment.
      3. Default — ``DEVELOPMENT_API_BASE`` (``http://localhost:8000``)
         while Gjallar is pre-PMF. Localhost-first means dev experience
         works out of the box without env-var contortions.
    """
    explicit = os.environ.get("GJALLAR_API_BASE")
    if explicit:
        return explicit.rstrip("/")
    env_mode = os.environ.get("GJALLAR_ENV", "").lower()
    if env_mode == "production":
        return PRODUCTION_API_BASE.rstrip("/")
    return DEVELOPMENT_API_BASE.rstrip("/")


def request_analysis(
    context: ProjectContext,
    *,
    access_token: str,
    sdk_version: str,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> AnalysisProposal:
    """Call Gjallar's hosted analyzer endpoint with the user's access token.

    The endpoint (Phase 1 backend, app/routers/sdk_analyze.py):
      - Validates the Bearer token against sdk_auth_tokens
      - Enforces per-account daily quota (20/day default)
      - Runs server-side secret scan
      - Calls Anthropic with Gjallar's own ANTHROPIC_API_KEY
      - Returns AnalyzeResponse JSON

    Raises:
        AnalyzerError with .reason in:
          - "empty-context": no project files
          - "unauthorized": 401 (token invalid/expired/revoked)
          - "rate-limited": 429 (per-account daily quota hit)
          - "payload-too-large": 413
          - "secret-detected": 422 (server-side scan caught a key)
          - "server-error": 5xx
          - "service-unavailable": 503 (global kill switch tripped)
          - "network-error": connection / DNS / timeout / TLS
          - "malformed-response": couldn't parse server's JSON
          - "schema-validation-failed": server JSON didn't fit AnalysisProposal
    """
    if not context.files:
        raise AnalyzerError(
            "empty-context",
            "no project files were collected; nothing to analyze",
        )

    import httpx

    url = f"{_api_base()}/api/v1/sdk/analyze"
    payload = {
        "sdk_version": sdk_version,
        "framework": context.framework,
        "files": [
            {"path": f.relpath, "content": f.content, "bytes": f.bytes}
            for f in context.files
        ],
    }
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }

    try:
        resp = httpx.post(url, json=payload, headers=headers, timeout=timeout_s)
    except httpx.TimeoutException as exc:
        raise AnalyzerError("network-error", f"timeout: {exc}") from exc
    except httpx.HTTPError as exc:
        raise AnalyzerError("network-error", f"{type(exc).__name__}: {exc}") from exc

    if resp.status_code == 401:
        raise AnalyzerError(
            "unauthorized",
            "token invalid or revoked — run `gjallar login` again",
        )
    if resp.status_code == 429:
        raise AnalyzerError(
            "rate-limited",
            "daily quota hit — resets at UTC midnight",
        )
    if resp.status_code == 413:
        raise AnalyzerError(
            "payload-too-large",
            "project too large (>800KB after filtering)",
        )
    if resp.status_code == 422:
        # Could be Pydantic validation OR our secret-scan 422
        try:
            detail = resp.json().get("detail", "validation failed")
        except Exception:
            detail = resp.text[:200]
        if "secret" in str(detail).lower():
            raise AnalyzerError("secret-detected", str(detail))
        raise AnalyzerError("schema-validation-failed", str(detail))
    if resp.status_code == 503:
        raise AnalyzerError(
            "service-unavailable",
            "server kill-switch tripped — try again later",
        )
    if resp.status_code >= 500:
        raise AnalyzerError(
            "server-error",
            f"HTTP {resp.status_code}: {resp.text[:200]}",
        )
    if resp.status_code != 200:
        raise AnalyzerError(
            "server-error",
            f"unexpected HTTP {resp.status_code}: {resp.text[:200]}",
        )

    try:
        payload_json = resp.json()
    except Exception as exc:
        raise AnalyzerError(
            "malformed-response",
            f"could not parse response JSON: {exc}",
        ) from exc

    try:
        return AnalysisProposal(**payload_json)
    except Exception as exc:
        raise AnalyzerError(
            "schema-validation-failed",
            f"{type(exc).__name__}: {exc}",
        ) from exc
