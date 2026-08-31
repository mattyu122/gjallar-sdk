"""`gjallar` command-line interface.

Eight subcommands; these four are the zero-to-live path:

    gjallar init    scaffold a NEW agent project in a directory
    gjallar wrap    generate an adapter file for an EXISTING agent
    gjallar dev     run ./main.py locally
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
from gjallar import telemetry as _telemetry
from gjallar._api_base import _api_base as _resolve_api_base

# Telemetry events use ``_SDK_VERSION`` to make the call site self-documenting
# (the value carried in events is the SDK version, not "the version of gjallar").
_SDK_VERSION = __version__
from gjallar._init_templates import (
    DOCKERFILE,
    ENV_EXAMPLE,
    MAIN_PY_TEMPLATES,
    readme,
)
from gjallar.adapters import (
    ADAPTER_TEMPLATES,
    SUPPORTED_FRAMEWORKS,
    render_actions_literal,
    render_system_kwarg,
)

# The one wrap target whose generated file IS the agent, and therefore the one
# whose ``system=`` prompt gjallar owns. See ``adapters.render_system_kwarg``
# for why the other nine must not get one.
_SYSTEM_PROMPT_FRAMEWORK = "openrouter"
from gjallar.wrap_detection import (
    detect_adk_handler_shape,
    detect_frameworks,
    detect_workspace_subprojects,
)


# ---------------------------------------------------------------------------
# Terminal color helpers — re-exported from ``_term`` so tests that
# import ``gjallar.cli._ok``, ``cli._BOLD`` etc. keep working.
# Lives in its own module so any CLI submodule can share the ANSI codes
# without depending on ``cli`` itself.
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


def _collect_manual_metadata(
    args: argparse.Namespace,
) -> tuple[str, str, list[str], str, str | None]:
    """Prompt for (or read explicit flags for) the agent's metadata.

    The only metadata path. A flag wins; otherwise the operator is asked.
    Capabilities are deliberately allowed to come back empty: the adapter
    promotes the ``your_capability_id`` placeholder to a first ``Action``
    whose ``description`` and ``tags`` are ``TODO:`` values, so the operator
    who just hits Enter gets a file that says plainly what it still owes.
    (Until 0.20.0 that placeholder also carried a probe ``publish`` would
    fail on. Probes are gone, and nothing blocks a publish here now — the
    TODO text is the whole signal.)

    ``system_prompt`` is ``None`` when ``--system`` was not passed, so the
    render step can tell "not given" from "given". Do not default it here.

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
    system_prompt = getattr(args, "system", None)
    return name, description, capabilities, industry, system_prompt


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
        print(
            f"     {_DIM}is your local API running? from the gjallar-api "
            f"repo:{_RESET}"
        )
        print(
            f"     {_DIM}  {_BOLD}uvicorn app.main:app --reload{_RESET}"
        )
    elif "GJALLAR_API_BASE" not in os.environ:
        print(
            f"     {_DIM}check your connection, or retry shortly — this is "
            f"the hosted API.{_RESET}"
        )
        print(
            f"     {_DIM}running the backend yourself? "
            f"{_BOLD}GJALLAR_ENV=development{_RESET}{_DIM} points here at "
            f"localhost:8000.{_RESET}"
        )


def _print_login_failure_next_steps() -> None:
    """The two-line next-step footer shown after any device_login failure."""
    print(f"     {_DIM}re-run `gjallar wrap` once you've resolved the issue.{_RESET}")


def _ensure_login(command_hint: str = "gjallar wrap", *, why: str = "") -> bool:
    """Ensure a valid credential is present before an account-gated command runs.

    Returns True when the caller is safe to proceed (token loaded, refreshed,
    or freshly minted via device_login). Returns False only when the user
    actively tried to log in and failed — in that case ``cmd_wrap`` should
    exit ``1`` rather than silently degrading to manual prompts.

    The gate is about attribution, not about authorising a request: ``wrap``
    makes no network call of its own. It produces the adapter that gets
    deployed into the network, so the account that produced it is worth
    knowing before the file exists.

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

    # Account gate. `wrap` produces the adapter that gets deployed into the
    # network, so it is gated as a whole and the gate does not depend on any
    # flag. Note this is an ATTRIBUTION gate, not authorisation: since the
    # hosted analyzer was removed, `wrap` makes no request of its own and the
    # issued token authorises nothing here. `gjallar init`, which only
    # scaffolds an empty project, stays open.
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

    # ── fail-fast on out-path conflict, before anything else ───────────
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

    # ── metadata: flags, else ask ──────────────────────────────────────
    # `wrap` used to POST the operator's project to a hosted LLM here and
    # write its proposed name/description/capabilities straight into the
    # file. That is gone. Deciding what an agent claims is not a guess a
    # scaffolder should make: what an agent declares is the operator's own
    # claim, shown to people as their words. The generated file carries
    # TODOs instead, and the docs hand the reader a prompt for their own
    # coding agent — which reads the repo in place, can cite the code
    # behind each capability, and uploads nothing.
    name, description, capabilities, industry, system_prompt = (
        _collect_manual_metadata(args)
    )

    # `--system` is meaningful for exactly one template. Everywhere else the
    # adapter forwards to an agent the operator already configured, so the
    # live system prompt lives in that agent — writing one here would either
    # be ignored or silently override their configuration. Say so instead of
    # dropping the value on the floor: exit code is unchanged, because the
    # file the operator asked for is still correct.
    if system_prompt is not None and framework != _SYSTEM_PROMPT_FRAMEWORK:
        print(_warn(
            f"--system is not used for {framework}: this adapter calls the "
            f"agent you already configured, so its system prompt lives in "
            f"that agent's own configuration, not in {out_path.name}."
        ))

    # No import line to inject, so every framework takes its TODO block.
    agent_import_block = _render_agent_import_block(framework)
    rendered = template.format(
        name=repr(name),
        name_slug=_slug(name),
        description=repr(description),
        industry=repr(industry),
        actions_block=render_actions_literal(capabilities),
        agent_import_block=agent_import_block,
        # Only the openrouter template references this placeholder; str.format
        # ignores the unused kwarg for the other nine.
        system_block=render_system_kwarg(system_prompt, name),
    )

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
    print(f"    1. Open {_BOLD}{out_path}{_RESET}: point the import at your agent, describe what it does in the first Action.")
    print(f"    2. {_DIM}python{_RESET} {out_path}   (leave it running)")
    print(f"    3. {_DIM}gjallar verify{_RESET} http://localhost:8080   (check it answers)")
    # Steps 4 and 5 were one line until 0.20.0, and that line was wrong twice
    # over: it published a localhost URL the registry cannot fetch, and it put
    # GJALLAR_PUBLIC_URL on the publish command, which never reads it. The
    # variable belongs in the AGENT's environment — the adapter reads it at
    # start-up to turn on strict signature checking. Same arc the TypeScript
    # wrap prints.
    print(f"    4. deploy with {_DIM}GJALLAR_PUBLIC_URL=<your https url>{_RESET} set in the agent's environment")
    print(f"    5. {_DIM}gjallar publish{_RESET} <your https url> --email you@biz.com")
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
                      "(default: https://api.gjallarai.com; set "
                      "GJALLAR_ENV=development for http://localhost:8000, "
                      "or override with $GJALLAR_API_BASE)",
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
    wrap_p.add_argument(
        "--system",
        help="system prompt for the generated agent (openrouter only — every "
             "other framework takes its system prompt from the agent you are "
             "wrapping)",
    )
    # Accepted and ignored. It used to mean "don't call the hosted
    # analyzer"; nothing calls one any more, so the flag's intent is
    # already satisfied. Kept (and hidden) so the scripts and READMEs that
    # were told to pass it do not start hard-failing on an unknown flag.
    wrap_p.add_argument(
        "--no-llm", action="store_true", help=argparse.SUPPRESS,
    )
    wrap_p.add_argument(
        "--dry-run", action="store_true",
        help="render the adapter and print where it WOULD go, without "
             "writing the file.",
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
        "verify", help="check a running agent for Gjallar compliance"
    )
    verify_p.add_argument("url", help="base URL of the running agent (e.g. http://localhost:8080)")
    verify_p.set_defaults(func=cmd_verify)

    spec_p = sub.add_parser(
        "spec",
        help="print the Gjallar protocol spec (for implementing Gjallar in any language)",
    )
    spec_p.set_defaults(func=cmd_spec)

    publish_p = sub.add_parser(
        "publish", help="register the agent on the network with the capabilities it declares"
    )
    publish_p.add_argument("url", help="base URL of the running agent")
    publish_p.add_argument("--email", required=True, help="contact email for the registration")
    publish_p.add_argument("--business", help="business name (default: the url)")
    from gjallar._publish_cmd import cmd_publish
    publish_p.set_defaults(func=cmd_publish)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
