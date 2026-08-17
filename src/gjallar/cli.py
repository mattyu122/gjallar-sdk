"""`gjallar` command-line interface.

Four subcommands keep the zero-to-live path short:

    gjallar init    scaffold a NEW agent project in a directory
    gjallar wrap    generate an adapter file for an EXISTING agent
    gjallar dev     run ./main.py locally
    gjallar verify  probe a running agent for Gjallar compliance

Design principles:

- Zero external deps beyond what the library already ships (stdlib argparse,
  httpx, stdlib pathlib).
- Every prompt has a non-interactive equivalent flag, so the CLI can be
  scripted.
- `init` generates a complete working project (main.py + Dockerfile +
  .env.example + README.md + requirements.txt) for greenfield use. The
  Dockerfile is host-agnostic; we intentionally do NOT ship host-specific
  configs (fly.toml, render.yaml, railway.json) — they bias the operator
  into one host. Operators run the host's own init against the container.
- `wrap` generates a single adapter file (gjallar_deploy.py) for existing
  projects — it does NOT overwrite Dockerfile, requirements.txt, or README.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from gjallar import __version__
from gjallar import analyzer as _analyzer
from gjallar import telemetry as _telemetry
from gjallar.analyzer import AnalysisProposal, AnalyzerError

# Telemetry events use ``_SDK_VERSION`` to make the call site self-documenting
# (the value carried in events is the SDK version, not "the version of gjallar").
_SDK_VERSION = __version__
from gjallar._init_templates import (
    DOCKERFILE,
    ENV_EXAMPLE,
    MAIN_PY_TEMPLATES,
    readme,
)
from gjallar.adapters import ADAPTER_TEMPLATES, SUPPORTED_FRAMEWORKS
from gjallar.wrap_detection import (
    detect_adk_handler_shape,
    detect_frameworks,
    detect_workspace_subprojects,
)


# ---------------------------------------------------------------------------
# Terminal color helpers — re-exported from ``_term`` so tests that
# import ``gjallar.cli._ok``, ``cli._BOLD`` etc. keep working.
# Lives in its own module so ``_proposal_editor`` and any future CLI
# submodule can share the ANSI codes without depending on ``cli`` itself.
# ---------------------------------------------------------------------------
from gjallar._term import (
    _BLUE,
    _BOLD,
    _CYAN,
    _DIM,
    _err,
    _GREEN,
    _hint,
    _MAGENTA,
    _ok,
    _RED,
    _RESET,
    _strip_ansi,
    _USE_COLOR,
    _warn,
    _YELLOW,
)


def _slug(name: str) -> str:
    cleaned = "".join(c if c.isalnum() else "-" for c in name.lower())
    return "-".join(filter(None, cleaned.split("-"))) or "agent"


# ``init`` subcommand + its directory-detection helpers live in their
# own module. Re-export so tests + main() can keep importing from
# ``gjallar.cli`` unchanged.
from gjallar._init_cmd import (  # noqa: E402  (cluster import — see header)
    _detect_existing_project,
    _looks_empty,
    cmd_init,
)
# ``dev`` subcommand.
from gjallar._dev_cmd import cmd_dev  # noqa: E402
# ``verify`` subcommand + its url helpers.
from gjallar._verify_cmd import (  # noqa: E402
    _is_localhost,
    _origin,
    cmd_verify,
)
# ``spec`` subcommand — prints the Gjallar protocol spec to stdout.
from gjallar._spec_cmd import cmd_spec  # noqa: E402


def _prompt(msg: str, default: str = "", *, prompt_name: str | None = None) -> str:
    """Interactive prompt with optional telemetry instrumentation.

    When ``prompt_name`` is provided, fires wrap_prompt_shown /
    wrap_prompt_answered / wrap_aborted events. Without it (default),
    behaves identically to the pre-telemetry version. This keeps
    cmd_init's prompts silent — Phase 0a is wrap-only.
    """
    if prompt_name:
        _telemetry.post_event(
            "wrap_prompt_shown",
            sdk_version=_SDK_VERSION,
            payload={"prompt_name": prompt_name},
        )
    suffix = f" [{default}]" if default else ""
    started_at = time.monotonic()
    try:
        value = input(f"  {msg}{suffix}: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        if prompt_name:
            _telemetry.post_event(
                "wrap_aborted",
                sdk_version=_SDK_VERSION,
                payload={
                    "at_prompt": prompt_name,
                    "duration_s": time.monotonic() - started_at,
                    "reason": "ctrl_c",
                },
            )
        sys.exit(130)
    if prompt_name:
        _telemetry.post_event(
            "wrap_prompt_answered",
            sdk_version=_SDK_VERSION,
            payload={
                "prompt_name": prompt_name,
                "duration_s": time.monotonic() - started_at,
                "was_empty": not value,
            },
        )
    return value or default


def _confirm(
    msg: str,
    *,
    default: bool = False,
    prompt_name: str | None = None,
) -> bool:
    """Yes/No confirmation prompt with explicit ``[y/N]`` / ``[Y/n]``
    rendering.

    Returns ``True`` iff the user typed ``y`` / ``yes`` (case-insensitive).
    Empty input returns the ``default`` value — Enter-to-accept-default
    is the conventional Unix CLI pattern.

    Why not reuse ``_prompt`` for this? ``_prompt`` is designed for
    "fill in this value" prompts where the default IS the returned
    value (``_prompt("Name", default="Voyager")`` → returns "Voyager"
    on empty). A y/N confirm has different semantics: the default is a
    BOOLEAN, the display needs both options shown, and the return is
    parsed against the y/yes whitelist. Mixing them produced an
    ambiguous ``[N]:`` rendering that operators couldn't read.

    Mirrors ``_prompt``'s telemetry pattern when ``prompt_name`` is
    provided — same wrap_prompt_shown / wrap_prompt_answered /
    wrap_aborted events fire so the analytics surface stays uniform.
    """
    if prompt_name:
        _telemetry.post_event(
            "wrap_prompt_shown",
            sdk_version=_SDK_VERSION,
            payload={"prompt_name": prompt_name},
        )
    # Render both options uppercased (``[Y/N]``) for a symmetric,
    # high-contrast prompt. The POSIX convention encodes the default in
    # the capitalization (``[y/N]`` = default no), but that signal can
    # be missed at a glance — operators have to actively parse case to
    # know which way Enter goes. We surface the default explicitly via
    # the ``(default: N)`` annotation instead. Same default-on-Enter
    # behavior, more obvious to read.
    default_letter = "Y" if default else "N"
    suffix = f" [Y/N] (default: {default_letter}): "
    started_at = time.monotonic()
    try:
        raw = input(f"  {msg}{suffix}").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        if prompt_name:
            _telemetry.post_event(
                "wrap_aborted",
                sdk_version=_SDK_VERSION,
                payload={
                    "at_prompt": prompt_name,
                    "duration_s": time.monotonic() - started_at,
                    "reason": "ctrl_c",
                },
            )
        sys.exit(130)
    if prompt_name:
        _telemetry.post_event(
            "wrap_prompt_answered",
            sdk_version=_SDK_VERSION,
            payload={
                "prompt_name": prompt_name,
                "duration_s": time.monotonic() - started_at,
                "was_empty": not raw,
            },
        )
    if not raw:
        return default
    return raw in ("y", "yes")


# NOTE: the per-agent README composer + main.py / Dockerfile /
# .env.example template constants live in `_init_templates.py`. They are
# imported above as `readme`, `MAIN_PY_TEMPLATES`, `DOCKERFILE`,
# `ENV_EXAMPLE`. Touch that file to update the scaffold output.


# ---------------------------------------------------------------------------
# Adapter file helpers (atomic write)
# ---------------------------------------------------------------------------


def _atomic_write(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` atomically via .tmp + ``os.replace()``.

    On POSIX, ``os.replace()`` is atomic. On Windows it's atomic on the same
    volume. If the process is killed mid-write, only the .tmp file is left
    behind — the real target is never partially overwritten.
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content)
    os.replace(tmp, path)


# Per-framework adapter-template fallback blocks + import-line renderer
# live in their own module. Re-export keeps test imports stable.
from gjallar._adapter_blocks import (  # noqa: E402
    _AGENT_IMPORT_FALLBACK_BLOCKS,
    _render_agent_import_block,
)


def _should_use_hosted_analyzer(args: argparse.Namespace) -> bool:
    """Decide whether to call the hosted analyzer.

    Returns True only when ALL conditions are met:
      - ``--no-llm`` is NOT set
      - none of ``--name`` / ``--description`` / ``--capabilities`` /
        ``--industry`` / ``--system`` is explicitly passed (those imply
        "user knows what they want, skip LLM").

    Whether the user is actually logged in is handled by
    ``_ensure_login`` — when this function returns True and no
    token is on disk, the wrap command triggers an interactive
    device-code login rather than silently degrading to manual prompts.
    """
    if getattr(args, "no_llm", False):
        return False
    for flag in ("name", "description", "capabilities", "industry", "system"):
        if getattr(args, flag, None) is not None:
            return False
    return True


# Proposal preview + editor flow lives in its own module so this file
# can focus on the wrap/init/dev orchestration. Re-export keeps test
# imports (e.g. ``from gjallar.cli import _edit_proposal_in_editor``)
# working unchanged.
from gjallar._proposal_editor import (
    _confidence_banner,
    _edit_proposal_in_editor,
    _GUI_EDITOR_WAIT_FLAGS,
    _proposal_from_toml,
    _proposal_to_toml,
    _prompt_accept_proposal,
    _render_proposal_preview,
    _resolve_editor_command,
)


def _print_workspace_error(
    subprojects: list[tuple[str, list[str]]],
) -> None:
    """Print the actionable error when the operator runs ``gjallar wrap``
    in a monorepo workspace instead of inside a specific agent project.

    Lists each detected subproject + its framework so the operator can
    pick the right one to ``cd`` into. Names a specific agent in the
    example command (the first detected subproject) instead of using
    ``<agent>`` — operators copy the exact text more often than they
    substitute placeholders.
    """
    print()
    print("  error: this looks like a workspace, not a single agent project.")
    print()
    print(f"  Found {len(subprojects)} agent project(s) as subdirectories:")
    for name, frameworks in subprojects:
        if frameworks:
            print(f"    - {name}    ({', '.join(frameworks)})")
        else:
            print(f"    - {name}    (framework: custom / undetected)")
    print()
    print("  gjallar wrap needs to run INSIDE the specific agent's")
    print("  directory (so the generated gjallar_deploy.py lands next to")
    print("  the code it wraps). Pick one and cd into it first:")
    print()
    example = subprojects[0][0]
    print(f"    cd {example}")
    print( "    gjallar wrap")
    print()


def _print_http_framework_removed_error() -> None:
    """Print the helpful error shown when someone invokes
    ``gjallar wrap --framework http`` post-0.9.0.

    The HTTP shim template was removed in 0.9.0 — see CHANGELOG and
    ``docs/protocols/Gjallar-migration-http-shim.md`` for rationale. This
    helper centralizes the "what to do instead" message so the wrap
    CLI surfaces three concrete migration paths instead of just
    "unknown framework" boilerplate.
    """
    print()
    print("  error: --framework http was removed in 0.9.0.")
    print()
    print("     The HTTP shim created a SECOND service that proxied to your")
    print("     already-deployed agent. Doubled infra surface, added 50-100ms")
    print("     per invoke for no architectural benefit. Migrate to one of:")
    print()
    print("     1. Mount Gjallar routes into your existing FastAPI app:")
    print("          from gjallar import build_agent")
    print("          app.mount('/gjallar', build_agent(...).create_app())")
    print()
    print("     2. Implement the Gjallar spec in your existing language (2 HTTP")
    print("        routes, no Python dependency required):")
    print("          run `gjallar spec` to print the spec, or see")
    print("          docs/protocols/GJALLAR-spec.md")
    print()
    print("     3. Use a framework-native template:")
    print(
        f"          gjallar wrap --framework "
        f"<{'|'.join(sorted(SUPPORTED_FRAMEWORKS))}>"
    )
    print()
    print("     Full migration guide: docs/protocols/Gjallar-migration-http-shim.md")
    print()


def _resolve_framework(args: argparse.Namespace) -> tuple[str, str, list[str]] | int:
    """Decide which adapter framework + template to use.

    Returns ``(framework_name, default_filename, extra_deps)`` on success.
    Returns ``int`` (the exit code the CLI should propagate) when we cannot
    resolve a framework — either because the user named an unknown one or
    because auto-detection found multiple candidates and we refuse to
    guess.

    Priority: ``--framework`` flag > auto-detection > ``custom`` fallback.
    We no longer prompt interactively for the framework — recall is fragile
    ("does my agent use langgraph or langchain?") and the manifest
    already tells us.
    """
    # Workspace check runs FIRST so the operator never falls into the
    # "multiple frameworks detected → pick one with --framework" trap
    # when they're actually in a monorepo root. Detection is cheap
    # (one iterdir + a few stat calls per child) and the explicit
    # cd-into-subproject hint is dramatically more useful than the
    # generic disambiguation suggestion. Skip the workspace check when
    # the operator explicitly passed ``--framework`` AND it's a valid
    # name — we trust they know what they're doing and probably ran
    # wrap from the right place (or are scripting).
    if not args.framework:
        workspace_subprojects = detect_workspace_subprojects(Path.cwd())
        if len(workspace_subprojects) >= 2:
            _print_workspace_error(workspace_subprojects)
            return 1

    if args.framework:
        framework = args.framework.lower()
        # ``--framework http`` was removed in 0.9.0. Catch it before the
        # generic "unknown framework" branch so the operator gets a
        # migration-specific message instead of a flat error that hides
        # WHY the framework went away.
        if framework == "http":
            _print_http_framework_removed_error()
            return 1
        if framework not in ADAPTER_TEMPLATES:
            print(
                f"  error: unknown framework '{framework}'. "
                f"Supported: {', '.join(SUPPORTED_FRAMEWORKS)}"
            )
            return 1
    else:
        detected = detect_frameworks(Path.cwd())
        if len(detected) == 1:
            framework = detected[0]
            # ADK shape refinement: google-adk has two valid project shapes
            # (Agent-instance export vs callable-handler export). Picking
            # the wrong template TypeErrors at runtime — see Voyager case.
            # Shape detection is regex-only and respects the same file
            # budget as detect_frameworks; no extra latency in the common
            # case.
            if framework == "google-adk":
                shape = detect_adk_handler_shape(Path.cwd())
                if shape == "callable":
                    framework = "google-adk-handler"
                    print(
                        f"  detected: {framework} "
                        f"(top-level def handler, no module-level Agent)"
                    )
                else:
                    print(f"  detected: {framework}")
            else:
                print(f"  detected: {framework}")
            print(
                "  (override with: gjallar wrap --framework "
                f"{'|'.join(sorted(SUPPORTED_FRAMEWORKS))})"
            )
        elif len(detected) > 1:
            # Ambiguous — refuse to guess. Real case: monorepo with both an
            # ADK and a CrewAI agent. The user must pick.
            print(
                f"  multiple frameworks detected: {', '.join(detected)}.\n"
                f"  re-run with: gjallar wrap --framework "
                f"<{'|'.join(detected)}>"
            )
            return 1
        else:
            framework = "custom"
            print(
                "  no framework auto-detected — using 'custom' (blank stub).\n"
                "  override with: gjallar wrap --framework "
                f"<{'|'.join(sorted(SUPPORTED_FRAMEWORKS))}>"
            )
    template, default_filename, extra_deps = ADAPTER_TEMPLATES[framework]
    # template is consumed by the caller via ADAPTER_TEMPLATES[framework];
    # we return the small triple to avoid a second lookup.
    return framework, default_filename, list(extra_deps)


def _print_analyzer_failure_advice() -> None:
    """Print the wrap-level next-step block when the hosted analyzer
    fails AND we're in a non-TTY context (CI, pipes) where we can't
    fall through to interactive prompts.

    Sibling to ``_try_hosted_analyzer`` which prints the specific reason
    (rate limit, 401, server-error, etc.) on its own way out. This adds
    the user-actionable footer: re-run later, or fall back to the
    explicit ``--no-llm`` flag set.
    """
    print()
    print(_err("auto-generate failed — no file written."))
    print(
        f"     {_DIM}options: re-run later once the issue clears, or pass{_RESET}"
    )
    print(
        f"     {_DIM}{_BOLD}--no-llm --name <X> --description <Y> --capabilities <a,b>{_RESET}"
        f" {_DIM}to fill in manually.{_RESET}"
    )


def _print_analyzer_fallback_note() -> None:
    """Print the friendly "falling back to manual prompts" note shown in
    a TTY when the hosted analyzer fails. Different from the failure-
    advice block: this one says "OK, let's keep going" rather than
    "we're giving up." The operator is about to be prompted for the
    same metadata they would have provided via ``--name`` / ``--description``
    / ``--capabilities`` flags — but interactively, in-context, without
    having to re-invoke the CLI.
    """
    print()
    print(
        f"  {_DIM}analyzer unavailable — falling back to manual prompts.{_RESET}"
    )
    print(
        f"  {_DIM}you'll be asked for name / description / capabilities.{_RESET}"
    )
    print()


def _try_auto_generate(
    args: argparse.Namespace, framework: str,
) -> AnalysisProposal | int | None:
    """Run the auth-guarded hosted analyzer and return its proposal.

    Three-state return:
      - ``AnalysisProposal`` — caller should use this metadata for output.
      - ``int`` — caller should ``return`` this exit code immediately
        (login failed, analyzer failed, user declined ``--review``).
      - ``None`` — user opted out (``--no-llm`` or explicit flags); the
        caller should fall through to manual metadata collection.
    """
    if not _should_use_hosted_analyzer(args):
        return None
    # No login check here: ``cmd_wrap`` gates the whole command up front, so by
    # the time this runs the caller is authenticated. Re-checking would prompt
    # twice on a first run.
    candidate, failure_reason = _try_hosted_analyzer(
        framework, sdk_version=_SDK_VERSION,
    )
    if candidate is None:
        # Three-way decision based on WHY the analyzer failed:
        #
        # 1. Deterministic operator-fixable failure (401/429/413/secret):
        #    hard exit. Manual prompts wouldn't unblock them — they need
        #    to re-login, wait, shrink the project, or remove a secret.
        #    _try_hosted_analyzer already printed the specific hint.
        #
        # 2. Transient / infra failure (server-error, network, malformed
        #    response, service-unavailable, unknown) IN A TTY: fall
        #    through to manual prompts. The operator's intent is still
        #    valid; the SDK can still help them complete the wrap.
        #
        # 3. Transient failure in NON-TTY (CI, pipes): hard exit with
        #    the --no-llm hint. Automation has no stdin and can't take
        #    interactive prompts without deadlocking.
        if failure_reason in _DETERMINISTIC_ANALYZER_FAILURES:
            _print_analyzer_failure_advice()
            return 1
        if sys.stdin.isatty() and sys.stdout.isatty():
            _print_analyzer_fallback_note()
            return None
        _print_analyzer_failure_advice()
        return 1
    if getattr(args, "review", False):
        # Interactive flow: show proposal + Y/n/e/? prompt.
        proposal = _prompt_accept_proposal(candidate)
        if proposal is None:
            print()
            print(_warn("cancelled. no file written."))
            return 0  # user declined → clean exit, no manual fallback
        return proposal
    # Default: show what we generated, then return for write. No prompt.
    # (The user can still abort with --dry-run if they want preview only.)
    print(_render_proposal_preview(candidate))
    return candidate


def _collect_manual_metadata(
    args: argparse.Namespace,
) -> tuple[str, str, list[str], str, str]:
    """Prompt for (or read explicit flags for) the agent's metadata.

    Reached ONLY when the user opted out of the hosted analyzer via
    ``--no-llm`` or by providing explicit metadata flags — see the gate
    in ``_should_use_hosted_analyzer``.

    Returns ``(name, description, capabilities, industry, system_prompt)``.
    """
    name = args.name or _prompt("Name", "My Agent", prompt_name="name")
    description = args.description or _prompt(
        "What do you solve?", "", prompt_name="description"
    )
    if args.capabilities is not None:
        capabilities = [c.strip() for c in args.capabilities.split(",") if c.strip()]
    else:
        caps_raw = _prompt(
            "Capabilities (comma-separated)", "", prompt_name="capabilities"
        )
        capabilities = [c.strip() for c in caps_raw.split(",") if c.strip()]
    industry = getattr(args, "industry", None) or "general"
    system_prompt = getattr(args, "system", None) or f"You are {name}. {description}"
    return name, description, capabilities, industry, system_prompt


def _print_network_error_hint(reason_suffix: str) -> None:
    """When device_login fails with reason='network-error', print the URL
    the SDK tried + a dev-mode escape-hatch hint when applicable.

    Gives developers an actionable signal instead of the bare
    ``ConnectError: [Errno 8] nodename nor servname provided`` that ate
    hours of debugging the first time a dev hit the unresolvable
    production default.
    """
    tried = _analyzer._api_base()
    print(f"     {_DIM}tried: {tried}{_RESET}")
    # Localhost-first (pre-PMF): the default API base is
    # http://localhost:8000. If we hit a connection-refused / network
    # error there, the operator probably hasn't booted their local
    # backend. Surface the canonical "how to run it locally" command.
    if "localhost" in tried and "GJALLAR_API_BASE" not in os.environ:
        print(
            f"     {_DIM}is your local API running? from the gjallar-api "
            f"repo:{_RESET}"
        )
        print(
            f"     {_DIM}  {_BOLD}uvicorn app.main:app --reload{_RESET}"
        )


def _print_login_failure_next_steps() -> None:
    """The two-line next-step footer shown after any device_login failure."""
    print(f"     {_DIM}re-run `gjallar wrap` once you've resolved the issue,{_RESET}")
    print(f"     {_DIM}or pass `--no-llm` / `--name ...` to skip auto-generate.{_RESET}")


def _ensure_login(command_hint: str = "gjallar wrap", *, why: str = "") -> bool:
    """Ensure a valid credential is present before an account-gated command runs.

    Returns True when the caller is safe to proceed (token loaded, refreshed,
    or freshly minted via device_login). Returns False only when the user
    actively tried to log in and failed — in that case ``cmd_wrap`` should
    exit ``1`` rather than silently degrading to manual prompts.

    Why a separate guard rather than letting ``_try_hosted_analyzer`` handle
    it: when auto-generate is implied (no explicit metadata flags, no
    ``--no-llm``), the previous fallback-to-manual-prompts behaviour wasted
    the user's time on garbage input ("as", "s", "sdf") that they didn't
    actually want to provide. Forcing login up front means the user either
    gets auto-generate or a clean abort — never a half-baked manual flow.

    Transient refresh failures (network blip etc.) intentionally return
    True so the analyzer's own retry/error path can surface a specific
    diagnostic rather than this guard masking it behind a generic "couldn't
    log in" message.
    """
    from gjallar import auth as _auth

    token = _auth.load_token()
    if token is not None:
        try:
            _auth.refresh_if_needed(token)
            return True
        except _auth.AuthError as exc:
            if exc.reason == "unauthorized":
                # Saved refresh token was revoked or rotated out — clear
                # local state and fall through to interactive login below.
                print(_warn("your saved login is no longer valid — re-authenticating."))
                _auth.delete_token()
            else:
                # Transient error (network blip, server hiccup). Let the
                # analyzer's own error surface decide whether to retry,
                # fall back to manual, etc. — we don't force a login here.
                print(_warn(f"couldn't refresh auth token ({exc.reason})."))
                return True

    # No valid token on disk. Run the device-code flow inline so the user
    # doesn't have to bounce between `gjallar login` and `gjallar wrap`.
    # Never start a browser handshake nobody can complete. Without this a
    # pipeline, a container, or a test runner blocks on device-code polling
    # until it times out, and the operator sees a hang instead of the one line
    # that would fix it.
    if not sys.stdin.isatty():
        print()
        print(_err(f"`{command_hint}` needs an account, and this is not an interactive terminal."))
        print(f"     set {_auth.TOKEN_ENV}, or run `gjallar login` on a machine with a browser.")
        return False

    print()
    print(_hint(f"{_BOLD}{why or f'`{command_hint}` needs you to log in.'}{_RESET}"))
    print(f"     {_DIM}One-time browser handshake — future runs reuse the saved token.{_RESET}")
    print(f"     {_DIM}No browser (CI, container)? Set {_auth.TOKEN_ENV} instead.{_RESET}")
    try:
        token = _auth.device_login(command_hint=command_hint)
    except _auth.AuthError as exc:
        suffix = f": {exc.detail}" if exc.detail else ""
        print(_err(f"login failed: {exc.reason}{suffix}"))
        if exc.reason == "network-error":
            _print_network_error_hint(suffix)
        _print_login_failure_next_steps()
        return False
    except KeyboardInterrupt:
        print()
        print(_warn("login cancelled."))
        return False
    print()
    who = token.email or token.account_id
    print(_ok(f"signed in as {_BOLD}{who}{_RESET}"))
    print()
    return True


# Failure reasons where re-running won't help the operator — they
# need to fix something specific (re-login, wait out the quota, remove
# a secret, shrink the project). Falling back to manual prompts in
# these cases would be the wrong UX: the operator wanted auto-generate,
# and the right answer is to tell them what to fix.
#
# Reasons NOT in this set (server-error, network-error, malformed-
# response, service-unavailable) are transient infrastructure failures
# the operator can't fix on their own. For those, falling back to
# manual prompts lets them complete the wrap WITHOUT re-invoking the
# CLI with the explicit ``--name --description --capabilities`` flags.
_DETERMINISTIC_ANALYZER_FAILURES: frozenset[str] = frozenset({
    "unauthorized",         # 401 — re-login
    "rate-limited",         # 429 — wait
    "payload-too-large",    # 413 — shrink project
    "secret-detected",      # 422 with secret — remove the file
})


def _looks_like_html_response(body: str) -> bool:
    """Heuristic: did the analyzer receive an HTML body instead of JSON?

    Used to distinguish "API returned an error" from "the request hit a
    web server, not the API." The latter means the operator's
    ``GJALLAR_API_BASE`` is misconfigured OR the production deployment
    is missing at the URL the SDK hardcodes as default — both real
    failure modes that we can surface with a specific hint instead of
    a generic "server-error" line.

    Match is forgiving: searches for ``<!doctype`` or ``<html`` markers
    anywhere in the first 500 chars (case-insensitive). The analyzer
    wraps response bodies with prefixes like ``unexpected HTTP 404: <!DOCTYPE``
    so we can't just check the literal start of the string. False
    positives are negligible — JSON error bodies don't carry HTML tags.

    Covers Next.js error pages, Apache/nginx default 404s, Cloudflare
    error pages, and any other framework that serves HTML on unknown
    routes.
    """
    if not body:
        return False
    haystack = body[:500].lower()
    return "<!doctype" in haystack or "<html" in haystack


def _try_hosted_analyzer(
    framework: str | None,
    *,
    sdk_version: str,
) -> tuple[AnalysisProposal | None, str | None]:
    """Run the hosted analyzer and return ``(proposal, failure_reason)``.

    On success: ``(proposal, None)``.
    On failure: ``(None, reason)`` where ``reason`` is the
    ``AnalyzerError.reason`` string (or ``"no-token"`` /
    ``"refresh-failed"`` / ``"scan-failed"`` / ``"no-files"`` for
    pre-flight failures). Caller decides whether to hard-exit (reason
    in ``_DETERMINISTIC_ANALYZER_FAILURES``) or fall back to manual
    prompts (any other reason).

    Prints status banners. Never raises.
    """
    from gjallar import auth as _auth

    token = _auth.load_token()
    if token is None:
        return None, "no-token"  # caller surfaces the "gjallar login" hint

    # Refresh transparently if near expiry
    try:
        token = _auth.refresh_if_needed(token)
    except _auth.AuthError as exc:
        if exc.reason == "unauthorized":
            print(_warn("your saved token is no longer valid (server says revoked or expired)."))
            print(_warn(f"   run {_BOLD}gjallar login{_RESET} to re-authenticate."))
            return None, "unauthorized"
        print(_warn(f"couldn't refresh auth token ({exc.reason}); filling in manually."))
        return None, "refresh-failed"

    cwd = Path.cwd()
    print(_ok("scanning project..."))
    try:
        context = _analyzer.collect_project_context(cwd, framework=framework)
    except Exception as exc:
        print(_warn(f"couldn't scan project ({type(exc).__name__}); filling in manually."))
        return None, "scan-failed"

    if not context.files:
        print(_warn("no readable project files found; filling in manually."))
        return None, "no-files"

    print(f"    {_DIM}{len(context.files)} files, ~{context.estimated_tokens:,} tokens{_RESET}")
    # Show the actual API base URL (not a hardcoded literal) so the
    # operator can spot misconfiguration. When GJALLAR_API_BASE is
    # set to a non-default URL (local dev stack, staging, or a stale
    # override pointing at a website), the log will surface it
    # immediately instead of pretending we hit api.gjallar.io.
    api_base = _analyzer._api_base()
    override_note = ""
    if "GJALLAR_API_BASE" in os.environ:
        override_note = f" {_DIM}(via GJALLAR_API_BASE env var){_RESET}"
    print(_ok(
        f"analyzing ({api_base}, this can take up to 10s)...{override_note}"
    ))

    try:
        proposal = _analyzer.request_analysis(
            context,
            access_token=token.access_token,
            sdk_version=sdk_version,
        )
    except _analyzer.AnalyzerError as exc:
        if exc.reason == "unauthorized":
            print(_warn(f"token rejected by server — run {_BOLD}gjallar login{_RESET} again."))
            return None, exc.reason
        if exc.reason == "rate-limited":
            print(_warn("daily limit hit (20/day per account). Resets at UTC midnight."))
            return None, exc.reason
        if exc.reason == "secret-detected":
            print(_warn(f"server detected a secret in your project files: {exc.detail}"))
            print(_warn("   remove the offending file from your project and retry."))
            return None, exc.reason
        msg = f"analyzer failed ({exc.reason})"
        if exc.detail:
            msg += f": {exc.detail}"
        msg += "; filling in manually."
        print(_warn(msg))
        # Specific diagnostic: HTML response on a server-error means the
        # request reached a WEB SERVER (not the FastAPI app). Operators
        # in this case usually have GJALLAR_API_BASE pointing at the
        # marketing site by accident, OR the production API is missing
        # at the configured URL. Surface the URL + a one-line fix path
        # so they don't have to grep the SDK source.
        if _looks_like_html_response(exc.detail or ""):
            api_base = _analyzer._api_base()
            print()
            print(_warn(f"  HINT: the response was HTML, not JSON — {api_base}"))
            print(_warn( "        is serving a WEB PAGE (marketing site / proxy /"))
            print(_warn( "        Next.js app), not the Gjallar FastAPI backend."))
            if "GJALLAR_API_BASE" in os.environ:
                # Operator set an override that's pointing at the wrong
                # service. Localhost-first default means the recovery
                # is usually "unset and start the local backend."
                print(_warn(
                    "        your GJALLAR_API_BASE env var is set — check it:"
                ))
                print(_warn(
                    "        echo $GJALLAR_API_BASE   "
                    "# probably pointing at a website, not the API"
                ))
                print(_warn(
                    "        unset GJALLAR_API_BASE   "
                    "# to use the default (http://localhost:8000)"
                ))
            else:
                # No override, default localhost:8000 returned HTML.
                # Unusual — usually that means something else is squatting
                # port 8000 (e.g., a different dev server / proxy).
                print(_warn(
                    "        nothing Gjallar-shaped is on port 8000 — what's"
                ))
                print(_warn(
                    "        listening there? confirm with:"
                ))
                print(_warn(
                    "        lsof -i :8000"
                ))
                print(_warn(
                    "        # then start the Gjallar API:"
                ))
                print(_warn(
                    "        uvicorn app.main:app --reload"
                ))
        return None, exc.reason
    except Exception as exc:  # belt-and-suspenders
        print(_warn(f"analyzer error ({type(exc).__name__}: {exc}); filling in manually."))
        return None, "unknown-error"

    print(_confidence_banner(proposal.confidence))
    return proposal, None


def cmd_login(args: argparse.Namespace) -> int:
    """Run the device-code login flow and persist the issued token."""
    from gjallar import auth as _auth

    try:
        token = _auth.device_login(command_hint="gjallar login")
    except _auth.AuthError as exc:
        suffix = f": {exc.detail}" if exc.detail else ""
        print(_err(f"login failed: {exc.reason}{suffix}"))
        return 1
    print()
    who = token.email or token.account_id
    print(_ok(f"signed in as {_BOLD}{who}{_RESET}"))
    return 0


def cmd_logout(args: argparse.Namespace) -> int:
    """Revoke the local token + clear ~/.config/gjallar/credentials.json."""
    from gjallar import auth as _auth

    token = _auth.load_token()
    if token is None:
        print(_warn("not signed in; nothing to revoke."))
        return 0
    _auth.logout(token)
    print(_ok("logged out (token revoked, local credentials cleared)."))
    return 0



def cmd_wrap(args: argparse.Namespace) -> int:
    """Generate an adapter file for an EXISTING agent.

    Unlike ``init`` this does not create a new project directory. It drops a
    single ``gjallar_deploy.py`` file into the current directory and
    (optionally) adds ``gjallar`` plus any framework-specific extras to
    ``requirements.txt``. Your existing code, Dockerfile, CI, and tests stay
    exactly as they were.
    """
    print("\n  gjallar wrap — adapter for an existing agent\n")

    # Account gate. This used to fire only on the hosted-analyzer path, so
    # `wrap --no-llm` (or any run with explicit metadata flags) skipped it
    # entirely — the toolchain was half open, half closed depending on a flag.
    # `wrap` produces the adapter that gets deployed into the network, so it is
    # gated as a whole. `gjallar init`, which only scaffolds an empty project,
    # stays open.
    if not _ensure_login("gjallar wrap"):
        return 1

    # First-run telemetry opt-in. Silent for users who've already decided
    # (either via a saved config or an explicit GJALLAR_TELEMETRY env var).
    env_decided = os.environ.get("GJALLAR_TELEMETRY", "").strip().lower() in (
        "on",
        "off",
    )
    if _telemetry.load_config() is None and not env_decided:
        _telemetry.first_run_prompt()

    _telemetry.post_event(
        "wrap_started",
        sdk_version=_SDK_VERSION,
        framework=args.framework,
    )

    # ── framework resolution ────────────────────────────────────────────
    framework_result = _resolve_framework(args)
    if isinstance(framework_result, int):
        return framework_result
    framework, default_filename, extra_deps = framework_result
    template = ADAPTER_TEMPLATES[framework][0]

    # ── fail-fast on out-path conflict, BEFORE auth/analyzer ───────────
    # Saves the user a multi-second login + LLM round-trip just to be
    # told the file already exists.
    #
    # Interactive flow: in a real terminal, ask before overwriting. The
    # original hard-error behavior was operator-unfriendly — a one-line
    # typo or a re-run after editing the existing file forced the user
    # to re-invoke with ``--force``. In a TTY the prompt is the better
    # UX. Default answer is ``N`` (destructive operation; safe default).
    #
    # Non-interactive flow (CI, pipes, ``stdin`` redirected, ``stdout``
    # captured): keep the original hard error. Silently overwriting in
    # automation based on a default answer is dangerous; loud failure
    # tells the operator their script needs ``--force`` explicit.
    out_path = Path(args.out or default_filename)
    if out_path.exists() and not args.force:
        if sys.stdin.isatty() and sys.stdout.isatty():
            confirmed = _confirm(
                f"{out_path} already exists. Overwrite?",
                default=False,  # safe default: don't overwrite on accidental Enter
                prompt_name="wrap_overwrite_confirm",
            )
            if not confirmed:
                print(f"  ok — {out_path} left untouched.")
                print(f"  tip: pass --out <other-path> to write a different file.")
                return 1
            # User confirmed — fall through to the wrap pipeline below.
        else:
            print(
                f"  error: {out_path} already exists. "
                f"Pass --force to overwrite, or --out <other-path>."
            )
            return 1

    # ── auth-guarded auto-generate (or None when user opted out) ───────
    auto_result = _try_auto_generate(args, framework)
    if isinstance(auto_result, int):
        return auto_result
    proposal: AnalysisProposal | None = auto_result

    if proposal is not None:
        # Auto-generate path: use proposal values, no manual prompts.
        name = proposal.name
        description = proposal.description
        capabilities = list(proposal.capabilities)
        industry = proposal.industry
        system_prompt = proposal.system_prompt
    else:
        name, description, capabilities, industry, system_prompt = (
            _collect_manual_metadata(args)
        )

    agent_import_block = _render_agent_import_block(
        framework,
        proposal.agent_import_line if proposal else None,
    )
    rendered = template.format(
        name=repr(name),
        name_slug=_slug(name),
        description=repr(description),
        industry=repr(industry),
        capabilities=repr(capabilities),
        agent_import_block=agent_import_block,
    )
    # NOTE: system_prompt is intentionally NOT rendered into the file.
    # The SDK's serve() at simple.py:212 does not accept a system= kwarg,
    # and the operator's handler already carries its own system prompt
    # internally (whatever LLM library it uses). The analyzer's
    # system_prompt suggestion is preview/metadata only.
    _ = system_prompt  # acknowledged; consumed by the preview/TOML editor

    if getattr(args, "dry_run", False):
        print()
        print(_warn(
            f"{_BOLD}--dry-run{_RESET}: file NOT written. "
            f"Re-run without --dry-run to write {out_path}."
        ))
        return 0

    _commit_wrap_output(
        out_path=out_path,
        rendered=rendered,
        framework=framework,
        extra_deps=extra_deps,
    )
    return 0


def _commit_wrap_output(
    *,
    out_path: Path,
    rendered: str,
    framework: str,
    extra_deps: list[str],
) -> None:
    """Persist the rendered adapter + side-effects (requirements update,
    telemetry event, next-step banner).

    Split out of ``cmd_wrap`` so the command body stays under a screen.
    All file operations are local; this never makes a network call.
    """
    # Create parent directories if the user asked for a nested path
    # (e.g. --out deploy/gjallar.py). Never creates the project root.
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(out_path, rendered)

    _telemetry.post_event(
        "wrap_file_written",
        sdk_version=_SDK_VERSION,
        framework=framework,
        payload={"out_path_basename": out_path.name},
    )

    # Maintain requirements.txt if one exists — don't clobber, just append.
    _ensure_requirement("gjallar")
    for dep in extra_deps:
        _ensure_requirement(dep)

    # Friendly next-steps.
    print()
    print(_ok(f"wrote {_BOLD}{out_path}{_RESET}"))
    if extra_deps:
        dep_list = ", ".join(extra_deps)
        print(f"  {_DIM}suggested dependencies added to requirements.txt: {dep_list}{_RESET}")
    print(f"  {_BOLD}next:{_RESET}")
    print(f"    1. Open {_BOLD}{out_path}{_RESET}: paste your agent import, add a probe to one Action.")
    print(f"    2. {_DIM}python{_RESET} {out_path}")
    print(f"    3. {_DIM}gjallar verify --probes{_RESET} http://localhost:8080   (prove it works)")
    print(f"    4. {_DIM}GJALLAR_PUBLIC_URL=<url> gjallar publish{_RESET} <url> --email you@biz.com")
    print()


def _ensure_requirement(pkg: str) -> None:
    """Append ``pkg`` to ./requirements.txt if one exists and the pkg is missing.

    No-op if requirements.txt does not exist — we do not create one because
    existing projects typically use Poetry, pipenv, uv, or pyproject.toml,
    and we should not guess which.
    """
    req = Path("requirements.txt")
    if not req.exists():
        return
    existing = req.read_text()
    # Match pkg name regardless of version pin
    lines = existing.splitlines()
    base_names = {
        line.split("==")[0].split(">=")[0].split("[")[0].strip().lower()
        for line in lines
        if line and not line.startswith("#")
    }
    if pkg.lower() in base_names:
        return
    trailing_nl = "" if existing.endswith("\n") else "\n"
    req.write_text(existing + trailing_nl + f"{pkg}\n")




def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="gjallar", description="Gjallar CLI — scaffold, run, verify."
    )
    parser.add_argument(
        "--version", action="version", version=f"gjallar {__version__}"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    login_p = sub.add_parser(
        "login", help="authenticate the CLI against the Gjallar API "
                      "(default: http://localhost:8000, override with "
                      "$GJALLAR_API_BASE)",
    )
    login_p.set_defaults(func=cmd_login)

    logout_p = sub.add_parser(
        "logout", help="revoke this CLI's auth token and clear local credentials",
    )
    logout_p.set_defaults(func=cmd_logout)

    init_p = sub.add_parser("init", help="scaffold a NEW agent project")
    init_p.add_argument("--name")
    init_p.add_argument("--description")
    init_p.add_argument("--capabilities", help="comma-separated list")
    init_p.add_argument(
        "--industry",
        help="industry term (free-form). Defaults to a TODO placeholder.",
    )
    init_p.add_argument(
        "--provider", choices=["claude", "openai", "custom"],
        help="which LLM template to use",
    )
    init_p.add_argument("--dir", help="target directory (default: slug of name)")
    init_p.add_argument(
        "--force-new", action="store_true",
        help="scaffold even if cwd already looks like a Python project",
    )
    init_p.set_defaults(func=cmd_init)

    wrap_p = sub.add_parser(
        "wrap",
        help="adapter for an EXISTING agent (ADK / LangGraph / CrewAI / ...)",
    )
    wrap_p.add_argument(
        "--framework",
        choices=sorted(SUPPORTED_FRAMEWORKS),
        help="which framework your existing agent uses",
    )
    wrap_p.add_argument("--name")
    wrap_p.add_argument("--description")
    wrap_p.add_argument("--capabilities", help="comma-separated list")
    wrap_p.add_argument("--industry", help="industry term (free-form)")
    wrap_p.add_argument("--system", help="system prompt (agent personality)")
    wrap_p.add_argument(
        "--no-llm", action="store_true",
        help="skip the hosted analyzer even when logged in",
    )
    wrap_p.add_argument(
        "--review", action="store_true",
        help="show the AI proposal and prompt [Y/n/e/?] before writing "
             "(default: write directly, no prompt)",
    )
    wrap_p.add_argument(
        "--dry-run", action="store_true",
        help="show the AI proposal but DON'T write the file. Useful for "
             "previewing what would be generated before committing.",
    )
    wrap_p.add_argument(
        "--out", help="output file path (default: gjallar_deploy.py)"
    )
    wrap_p.add_argument(
        "--force", action="store_true", help="overwrite the output file if it exists"
    )
    wrap_p.set_defaults(func=cmd_wrap)

    dev_p = sub.add_parser("dev", help="run the current agent locally")
    dev_p.add_argument("--entry", default="main.py")
    dev_p.set_defaults(func=cmd_dev)

    verify_p = sub.add_parser(
        "verify", help="probe a running agent for Gjallar compliance"
    )
    verify_p.add_argument("url", help="base URL of the running agent (e.g. http://localhost:8080)")
    verify_p.add_argument(
        "--probes",
        action="store_true",
        help="run capability probes end-to-end against the live agent "
             "(auto-imports main.py / gjallar_deploy.py to read its `agent`).",
    )
    verify_p.add_argument(
        "--probes-from",
        metavar="MODULE:ATTR",
        default=None,
        help="explicit module:attr pointing at the built agent (implies --probes).",
    )
    verify_p.set_defaults(func=cmd_verify)

    spec_p = sub.add_parser(
        "spec",
        help="print the Gjallar protocol spec (for implementing Gjallar in any language)",
    )
    spec_p.set_defaults(func=cmd_spec)

    publish_p = sub.add_parser(
        "publish", help="publish a verified agent-app to the network (probe-gated registration)"
    )
    publish_p.add_argument("url", help="base URL of the running agent")
    publish_p.add_argument("--email", required=True, help="contact email for the registration")
    publish_p.add_argument("--business", help="business name (default: the url)")
    publish_p.add_argument(
        "--probes-from", metavar="MODULE:ATTR", default=None,
        help="module:attr of the built agent (default: import main.py / gjallar_deploy.py)",
    )
    from gjallar._publish_cmd import cmd_publish
    publish_p.set_defaults(func=cmd_publish)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
