"""`gjallar` command-line interface.

Six subcommands. These two are the zero-to-live path:

    gjallar init    scaffold an agent project (entry file + project files)
    gjallar verify  check a running agent for Gjallar compliance

and these four surround it:

    gjallar login   device-code handshake against the Gjallar API
    gjallar logout  revoke this CLI's token and clear local credentials
    gjallar spec    print the Gjallar protocol spec to stdout
    gjallar publish register the agent on the network

Design principles:

- Zero external deps beyond what the library already ships (stdlib argparse,
  httpx, stdlib pathlib).
- Every prompt has a non-interactive equivalent flag, so the CLI can be
  scripted.
- ONE scaffolding command. There were two — `init` for a new project and
  `wrap` for an existing one — writing the same entry file through
  `adapters.render_adapter_source` from two implementations that drifted.
  0.22.0 collapsed them; 0.23.0 removed the second name. `init` writes the
  entry file and adds whichever of Dockerfile / requirements.txt /
  .env.example / .gitignore are missing, never overwriting one that exists,
  which is what makes it safe to run inside a repository that already has an
  agent. The Dockerfile is host-agnostic; we intentionally do NOT ship
  host-specific configs (fly.toml, render.yaml, railway.json) — they bias the
  operator into one host. Operators run the host's own init against the
  container.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

from gjallar import __version__
from gjallar import telemetry as _telemetry
from gjallar._api_base import _api_base as _resolve_api_base

# ---------------------------------------------------------------------------
# Terminal color helpers — re-exported from ``_term`` so tests that
# import ``gjallar.cli._ok``, ``cli._BOLD`` etc. keep working.
# Lives in its own module so any CLI submodule can share the ANSI codes
# without depending on ``cli`` itself. The F401 suppressions are the point:
# those names are re-exports this file does not use itself, not leftovers.
# ---------------------------------------------------------------------------
from gjallar._term import (
    _BLUE,  # noqa: F401
    _BOLD,
    _CYAN,  # noqa: F401
    _DIM,
    _GREEN,  # noqa: F401
    _MAGENTA,  # noqa: F401
    _RED,  # noqa: F401
    _RESET,
    _USE_COLOR,  # noqa: F401
    _YELLOW,  # noqa: F401
    _err,
    _hint,
    _ok,
    _strip_ansi,  # noqa: F401
    _warn,
)
from gjallar.adapters import (
    ADAPTER_TEMPLATES,
    SUPPORTED_FRAMEWORKS,
    SYSTEM_PROMPT_FRAMEWORKS,
    slugify,
)
from gjallar.project_detection import (
    detect_adk_handler_shape,
    detect_frameworks,
    detect_workspace_subprojects,
)

# Telemetry events use ``_SDK_VERSION`` to make the call site self-documenting
# (the value carried in events is the SDK version, not "the version of gjallar").
_SDK_VERSION = __version__

# Slugging lives next to the templates that consume it; the underscore name
# is kept because tests and ``_init_cmd`` import it from here.
_slug = slugify


# ``init`` subcommand + its directory-detection helpers live in their
# own module. Re-export so tests + main() can keep importing from
# ``gjallar.cli`` unchanged.
from gjallar._init_cmd import (  # noqa: E402  (cluster import — see header)
    DEFAULT_INIT_FRAMEWORK,
    PROVIDER_ALIASES,
    _detect_existing_project,  # noqa: F401
    cmd_init,
)
from gjallar._skill_cmd import cmd_skill  # noqa: E402

# ``spec`` subcommand — prints the Gjallar protocol spec to stdout.
from gjallar._spec_cmd import cmd_spec  # noqa: E402

# ``dev`` subcommand.
# ``verify`` subcommand + its url helpers (re-exported for the same reason).
from gjallar._verify_cmd import (  # noqa: E402
    _is_localhost,  # noqa: F401
    _origin,  # noqa: F401
    cmd_verify,
)


def _prompt(msg: str, default: str = "", *, prompt_name: str | None = None) -> str:
    """Interactive prompt with optional telemetry instrumentation.

    When ``prompt_name`` is provided, fires the three scaffolding-prompt
    events the API's allowlist declares (app/models/sdk_telemetry.py). Their
    names are wire identifiers and keep the old spelling.

    NOTHING PASSES IT TODAY. The events belonged to the login-gated second
    scaffolder that 0.23.0 removed; ``cmd_init`` is open and deliberately
    silent — an unauthenticated front door should not phone home. The
    machinery is kept, not deleted: wiring it to ``publish`` (which is gated,
    and is the real conversion event) is the obvious next home for it.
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
    _AGENT_IMPORT_FALLBACK_BLOCKS,  # noqa: F401
    _render_agent_import_block,  # noqa: F401
)


def _print_workspace_error(
    subprojects: list[tuple[str, list[str]]],
) -> None:
    """Print the actionable error when the operator runs ``gjallar init``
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
    print("  gjallar init needs to run INSIDE the specific agent's")
    print("  directory (so the generated gjallar_deploy.py lands next to")
    print("  the code it serves). Pick one and cd into it first:")
    print()
    example = subprojects[0][0]
    print(f"    cd {example}")
    print("    gjallar init")
    print()


def _print_http_framework_removed_error() -> None:
    """Print the helpful error shown when someone invokes
    ``gjallar init --framework http`` post-0.9.0.

    The HTTP shim template was removed in 0.9.0 — see CHANGELOG and
    ``docs/protocols/Gjallar-migration-http-shim.md`` for rationale. This
    helper centralizes the "what to do instead" message so the scaffolding
    command surfaces three concrete migration paths instead of just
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
    print(f"          gjallar init --framework <{'|'.join(sorted(SUPPORTED_FRAMEWORKS))}>")
    print()
    print("     Full migration guide: docs/protocols/Gjallar-migration-http-shim.md")
    print()


def _print_openai_assistants_retired_error() -> None:
    """Print why ``openai-assistants`` is gone and what replaces it (0.31.0).

    OpenAI shut the Assistants API down on 2026-08-26 (/v1/threads answers
    404), so the template scaffolded an agent whose every task failed. Shown
    for the flag and for a project that still calls ``beta.threads``, which
    would otherwise fall through to the blank ``custom`` template.
    """
    print()
    print("  error: --framework openai-assistants was retired in 0.31.0.")
    print()
    print("     OpenAI shut the Assistants API down on 2026-08-26, so an agent")
    print("     built on it fails every task. Migrate to one of:")
    print()
    print("     1. The OpenAI Agents SDK (openai-agents), OpenAI's successor:")
    print("          gjallar init --framework openai-agents")
    print()
    print("     2. A plain model call, with no agent of your own:")
    print("          gjallar init --framework openai")
    print()


def _validate_framework_flag(raw: str) -> str | int:
    """Normalise an explicit ``--framework`` value, or return an exit code.

    ``http`` (removed in 0.9.0) and ``openai-assistants`` (retired in 0.31.0)
    get their migration-specific messages rather than the flat "unknown
    framework" line that would hide WHY they went away.
    """
    framework = raw.lower()
    if framework == "http":
        _print_http_framework_removed_error()
        return 1
    if framework == "openai-assistants":
        _print_openai_assistants_retired_error()
        return 1
    if framework not in ADAPTER_TEMPLATES:
        print(
            f"  error: unknown framework '{framework}'. "
            f"Supported: {', '.join(SUPPORTED_FRAMEWORKS)}"
        )
        return 1
    return framework


def _auto_detect_framework(root: Path, *, command: str) -> str | None | int:
    """Detect the framework of the project at ``root`` and announce it.

    Returns the detected key, ``None`` when nothing matched (the caller picks
    its own fallback), or an ``int`` exit code when we refuse to proceed —
    a monorepo workspace root, or several frameworks matched and we will
    not guess. ``command`` names the caller in the override hint, so the
    hint always spells a command the operator can paste.

    The workspace check runs FIRST so the operator never falls into the
    "multiple frameworks detected -> pick one with --framework" trap when
    they are actually in a monorepo root. Detection is cheap (one iterdir +
    a few stat calls per child) and the explicit cd-into-subproject hint is
    dramatically more useful than the generic disambiguation suggestion.
    """
    workspace_subprojects = detect_workspace_subprojects(root)
    if len(workspace_subprojects) >= 2:
        _print_workspace_error(workspace_subprojects)
        return 1

    detected = detect_frameworks(root)
    if len(detected) > 1:
        # Ambiguous — refuse to guess. Real case: monorepo with both an
        # ADK and a CrewAI agent. The user must pick.
        print(
            f"  multiple frameworks detected: {', '.join(detected)}.\n"
            f"  re-run with: {command} --framework "
            f"<{'|'.join(detected)}>"
        )
        return 1
    if not detected:
        return None

    framework = detected[0]
    if framework == "openai-assistants":
        print("  detected: openai-assistants (the OpenAI Assistants API)")
        _print_openai_assistants_retired_error()
        return 1
    # ADK shape refinement: google-adk has two valid project shapes
    # (Agent-instance export vs callable-handler export). Picking the
    # wrong template TypeErrors at runtime — see Voyager case. Shape
    # detection is regex-only and respects the same file budget as
    # detect_frameworks; no extra latency in the common case.
    if framework == "google-adk" and detect_adk_handler_shape(root) == "callable":
        framework = "google-adk-handler"
        print(f"  detected: {framework} (top-level def handler, no module-level Agent)")
    else:
        print(f"  detected: {framework}")
    print(f"  (override with: {command} --framework {'|'.join(sorted(SUPPORTED_FRAMEWORKS))})")
    return framework


def _print_network_error_hint(reason_suffix: str) -> None:
    """When device_login fails with reason='network-error', print the URL
    the SDK tried + a dev-mode escape-hatch hint when applicable.

    Gives developers an actionable signal instead of the bare
    ``ConnectError: [Errno 8] nodename nor servname provided`` that ate
    hours of debugging the first time a dev hit the unresolvable
    production default.
    """
    tried = _resolve_api_base()
    print(f"     {_DIM}tried: {tried}{_RESET}")
    # Two different failures wear the same ConnectError, and the fix for each
    # is the opposite of the other:
    #
    #   * localhost, chosen by GJALLAR_ENV=development — the operator meant to
    #     run the backend themselves and it is not up. Tell them how to boot it.
    #   * production, the shipped default — nothing local to boot. Either the
    #     service is down or they are offline, and the only local knob worth
    #     mentioning is the one that would point them somewhere else.
    if "localhost" in tried and "GJALLAR_API_BASE" not in os.environ:
        print(f"     {_DIM}is your local API running? from the gjallar-api repo:{_RESET}")
        print(f"     {_DIM}  {_BOLD}uvicorn app.main:app --reload{_RESET}")
    elif "GJALLAR_API_BASE" not in os.environ:
        print(
            f"     {_DIM}check your connection, or retry shortly — this is the hosted API.{_RESET}"
        )
        print(
            f"     {_DIM}running the backend yourself? "
            f"{_BOLD}GJALLAR_ENV=development{_RESET}{_DIM} points here at "
            f"localhost:8000.{_RESET}"
        )


def _print_login_failure_next_steps(command_hint: str) -> None:
    """The next-step footer shown after any device_login failure.

    It names the command the operator actually ran. It used to name a fixed
    one, so a failed `gjallar verify` told them to re-run something else.
    """
    print(f"     {_DIM}re-run `{command_hint}` once you've resolved the issue.{_RESET}")


def _ensure_login(command_hint: str, *, why: str = "") -> bool:
    """Ensure a valid credential is present before an account-gated command runs.

    Returns True when the caller is safe to proceed (token loaded, refreshed,
    or freshly minted via device_login). Returns False only when the user
    actively tried to log in and failed — in that case the caller should
    exit ``1`` rather than silently degrading to manual prompts.

    ``command_hint`` is required rather than defaulted: every message this
    function prints names it, and a default would silently name the wrong
    command in whichever caller forgot to pass one.

    Transient refresh failures (network blip etc.) intentionally return True.
    A stale-but-present credential is not a reason to block local file
    generation, and the device-code flow will re-mint on the next command
    that actually needs the token.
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
                # caller's own error surface decide whether to retry,
                # fall back to manual, etc. — we don't force a login here.
                print(_warn(f"couldn't refresh auth token ({exc.reason})."))
                return True

    # No valid token on disk. Run the device-code flow inline so the user
    # doesn't have to bounce between `gjallar login` and the command they ran.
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
        _print_login_failure_next_steps(command_hint)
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
    result = _auth.logout(token)
    if result.from_env:
        # The env var supplied the token, so the saved file is a different
        # credential and was left alone rather than destroyed unrevoked.
        state = "revoked" if result.revoked else f"NOT revoked — {result.detail}"
        print(
            _warn(
                f"{_auth.TOKEN_ENV} is set, so that token was used: {state}. "
                "Your saved credentials file was left untouched — unset the "
                "variable and run logout again to clear it."
            )
        )
        return 0 if result.revoked else 1
    if not result.revoked:
        print(
            _warn(
                "local credentials cleared, but the server token was NOT revoked "
                f"— {result.detail}. It stays valid until it expires; revoke it "
                "from the dashboard if this machine is not yours."
            )
        )
        return 1
    print(_ok("logged out (token revoked, local credentials cleared)."))
    return 0


def _warn_if_system_prompt_is_unused(
    framework: str,
    system_prompt: str | None,
    entry_name: str,
) -> None:
    """Say so when ``--system`` was given for a template that ignores it.

    ``--system`` is meaningful for exactly the provider-backed templates.
    Everywhere else the adapter forwards to an agent the operator already
    configured, so the live system prompt lives in that agent — writing one
    here would either be ignored or silently override their configuration.
    Exit code is unaffected: the file the operator asked for is still correct.
    """
    if system_prompt is None or framework in SYSTEM_PROMPT_FRAMEWORKS:
        return
    print(
        _warn(
            f"--system is not used for {framework}: this adapter calls the "
            f"agent you already configured, so its system prompt lives in "
            f"that agent's own configuration, not in {entry_name}."
        )
    )


_REQUIREMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _requirement_name(line: str) -> str | None:
    """The project a requirements line names, normalised as pip compares names
    (PEP 503), or ``None`` for a line naming none: blank, comment, ``-r``/option."""
    match = _REQUIREMENT_NAME.match(line.strip())
    return re.sub(r"[-_.]+", "-", match.group()).lower() if match else None


def _ensure_requirement(pkg: str, *, root: Path = Path(".")) -> None:
    """Append ``pkg`` to ``root/requirements.txt`` if one exists and the pkg is missing.

    No-op if requirements.txt does not exist, because a project without one
    typically uses Poetry, pipenv, uv, or pyproject.toml and we should not
    guess which. (``init`` creates the file first and then calls this, so the
    append logic lives in one place.)
    """
    req = root / "requirements.txt"
    if not req.exists():
        return
    existing = req.read_text()
    # Match by project name, whatever the pin or spelling: pip reads
    # "claude_agent_sdk==0.2.160" and "claude-agent-sdk>=0.2.158" as one package.
    if _requirement_name(pkg) in {_requirement_name(line) for line in existing.splitlines()}:
        return
    trailing_nl = "" if existing.endswith("\n") else "\n"
    req.write_text(existing + trailing_nl + f"{pkg}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="gjallar", description="Gjallar CLI — scaffold, verify, publish."
    )
    parser.add_argument("--version", action="version", version=f"gjallar {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # `wrap` was removed in 0.23.0. argparse would answer a script that still
    # uses it with "invalid choice: 'wrap'", which says the command is wrong
    # but not what replaced it. Intercepted before parsing so the operator gets
    # the one line they need; exit code 2 matches argparse's own usage error.
    if (argv if argv is not None else sys.argv[1:])[:1] == ["wrap"]:
        print(
            "gjallar wrap was removed in 0.23.0. Use gjallar init — it writes "
            "the same entry file, and adds any missing project files without "
            "overwriting what you already have.",
            file=sys.stderr,
        )
        return 2

    login_p = sub.add_parser(
        "login",
        help="authenticate the CLI against the Gjallar API "
        "(default: https://api.gjallarai.com; set "
        "GJALLAR_ENV=development for http://localhost:8000, "
        "or override with $GJALLAR_API_BASE)",
    )
    login_p.set_defaults(func=cmd_login)

    logout_p = sub.add_parser(
        "logout",
        help="revoke this CLI's auth token and clear local credentials",
    )
    logout_p.set_defaults(func=cmd_logout)

    # ONE scaffolding command. `wrap` was a second name for it until 0.23.0 —
    # separate originally because it uploaded the operator's source to a hosted
    # analyzer, and once that was gone what remained was `init` minus the
    # project files. It is intercepted below rather than simply absent, so a
    # script that still says `gjallar wrap` gets told what to run instead of
    # argparse's "invalid choice".
    for verb in ("init",):
        p = sub.add_parser(
            verb,
            help=(
                "scaffold an agent: gjallar_deploy.py, plus Dockerfile / "
                "requirements.txt / .env.example if missing"
            ),
        )
        p.add_argument("--name")
        p.add_argument("--description")
        p.add_argument("--capabilities", help="comma-separated list")
        p.add_argument(
            "--industry",
            help="industry term (free-form). Defaults to a TODO placeholder.",
        )
        p.add_argument(
            "--framework",
            choices=sorted(SUPPORTED_FRAMEWORKS),
            help=f"which template to write (default: auto-detect, else '{DEFAULT_INIT_FRAMEWORK}')",
        )
        p.add_argument(
            "--provider",
            choices=sorted(PROVIDER_ALIASES),
            help="deprecated alias for --framework (claude -> anthropic); "
            "removed in the next release",
        )
        p.add_argument(
            "--system",
            help="system prompt for the generated agent "
            f"({' / '.join(sorted(SYSTEM_PROMPT_FRAMEWORKS))} only — every "
            "other framework takes its system prompt from the agent it "
            "forwards to)",
        )
        p.add_argument("--dir", help="target directory (default: current directory)")
        p.add_argument(
            "--force-new",
            action="store_true",
            help="scaffold into a new subdirectory named after the agent instead "
            "of the current directory",
        )
        p.add_argument("--out", help="entry file path (default: gjallar_deploy.py)")
        p.add_argument(
            "--force",
            action="store_true",
            help="overwrite the entry file if it already exists",
        )
        p.add_argument(
            "--dry-run",
            action="store_true",
            help="report what would be written, without writing it",
        )
        # Accepted and ignored. It used to mean "don't call the hosted
        # analyzer"; nothing calls one any more, so the flag's intent is
        # already satisfied. Kept (and hidden) so the scripts and READMEs
        # that were told to pass it do not start hard-failing.
        p.add_argument("--no-llm", action="store_true", help=argparse.SUPPRESS)
        p.set_defaults(func=cmd_init)

    verify_p = sub.add_parser("verify", help="check a running agent for Gjallar compliance")
    verify_p.add_argument("url", help="base URL of the running agent (e.g. http://localhost:8080)")
    verify_p.set_defaults(func=cmd_verify)

    spec_p = sub.add_parser(
        "spec",
        help="print the Gjallar protocol spec (for implementing Gjallar in any language)",
    )
    spec_p.set_defaults(func=cmd_spec)

    skill_p = sub.add_parser(
        "skill",
        help="the Gjallar skill for coding agents: install it where Claude Code "
        "and Codex look, or print it",
    )
    skill_sub = skill_p.add_subparsers(dest="skill_cmd", required=True)
    install_p = skill_sub.add_parser(
        "install",
        help="write SKILL.md into .claude/skills/ and .agents/skills/ of the "
        "project — or, with --global, of your home directory",
    )
    install_p.add_argument(
        "--global",
        dest="global_",
        action="store_true",
        help="install for every project: ~/.claude/skills and ~/.agents/skills",
    )
    install_p.add_argument("--dir", help="project root (default: current directory)")
    install_p.add_argument(
        "--only",
        choices=("claude", "codex"),
        help="one coding agent instead of both",
    )
    install_p.set_defaults(func=cmd_skill)
    show_p = skill_sub.add_parser(
        "show",
        help="print the skill, for a tool that takes a pasted prompt",
    )
    show_p.set_defaults(func=cmd_skill)

    publish_p = sub.add_parser(
        "publish", help="register the agent on the network with the capabilities it declares"
    )
    publish_p.add_argument("url", help="base URL of the running agent")
    publish_p.add_argument("--email", required=True, help="contact email for the registration")
    publish_p.add_argument(
        "--business", help="listing name (default: the name on the agent's card)"
    )
    publish_p.add_argument(
        "--republish",
        action="store_true",
        help=(
            "submit even though this agent already has a listing "
            "(the registry still refuses a second listing at the same URL)"
        ),
    )
    from gjallar._publish_cmd import cmd_publish

    publish_p.set_defaults(func=cmd_publish)

    args = parser.parse_args(argv)
    code = args.func(args)
    # AFTER the command, never before: the thing the operator asked for is the
    # thing they should read first, and a version check must never delay it.
    # Silent on every failure — see _update_check.
    try:
        from gjallar._update_check import update_notice

        notice = update_notice()
        if notice:
            print(notice, file=sys.stderr)
    except Exception:  # noqa: BLE001 — a broken notice must not fail a command
        pass
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
