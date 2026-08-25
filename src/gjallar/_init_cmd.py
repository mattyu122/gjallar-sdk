"""``gjallar init`` subcommand + its narrow helpers.

Extracted from ``cli.py`` so the file stays under the project's
800-line cohesion budget. ``init`` is the most self-contained subcommand
(no auth, no network, no LLM) so it's the natural first thing to split
out.

The module imports ``_prompt`` and ``_slug`` from ``cli`` at function-
call time to avoid a circular import (cli imports ``cmd_init`` from
this module at top level). Lazy imports cost microseconds and CLI
commands run once per process — the tradeoff is favorable.

Public surface (re-exported from ``cli``):

- ``_looks_empty(path)`` — directory-emptiness check, ignores dotfiles
- ``_detect_existing_project(path)`` — heuristic for "this is already a Python project"
- ``cmd_init(args)`` — main entry point
"""
from __future__ import annotations

import argparse
from pathlib import Path

from gjallar import __version__
from gjallar._init_templates import (
    DOCKERFILE,
    ENV_EXAMPLE,
    MAIN_PY_TEMPLATES,
    TODO_CAPABILITIES,
    TODO_DESCRIPTION,
    TODO_INDUSTRY,
    readme,
)
from gjallar.adapters import SUPPORTED_FRAMEWORKS


def _looks_empty(path: Path) -> bool:
    """True if ``path`` has no "real" contents.

    Hidden dotfiles (.git, .gitignore, .venv, .env, .DS_Store) don't count.
    Used by ``gjallar init`` so ``mkdir foo && cd foo && git init &&
    gjallar init`` drops the scaffold into ``./foo`` instead of a nested
    ``./foo/foo-agent/`` subfolder.
    """
    if not path.exists():
        return True
    return all(child.name.startswith(".") for child in path.iterdir())


def _detect_existing_project(path: Path) -> str | None:
    """Return a short human-readable reason if ``path`` already looks like
    a Python project, else ``None``.

    Used by ``gjallar init`` to redirect the user to ``gjallar wrap``
    when they'd accidentally create a nested scaffold inside an existing
    codebase. The detection is intentionally conservative — we only flag
    obvious signals, not anything that could be a stray file.

    Signals (any one suffices):
      - ``pyproject.toml`` with a ``[project]`` table or ``dependencies``
      - a top-level ``.py`` file (outside dotted/pycache dirs)
      - a non-empty ``requirements.txt``
    """
    pyproject = path / "pyproject.toml"
    if pyproject.exists():
        try:
            content = pyproject.read_text()
        except OSError:
            content = ""
        if "[project]" in content or "dependencies" in content:
            return "pyproject.toml with dependencies"

    for entry in path.iterdir():
        if (
            entry.is_file()
            and entry.suffix == ".py"
            and not entry.name.startswith(".")
        ):
            return f"Python source ({entry.name})"

    reqs = path / "requirements.txt"
    if reqs.exists():
        try:
            if reqs.read_text().strip():
                return "non-empty requirements.txt"
        except OSError:
            pass

    return None


def cmd_init(args: argparse.Namespace) -> int:
    """Generate a fresh agent scaffold.

    Refuses to run inside an existing Python project (where the user almost
    certainly wants ``gjallar wrap`` instead). Override with ``--force-new``
    to proceed anyway — the scaffold will land in a subdirectory named
    after the agent's slug.
    """
    # Lazy imports break the circular dependency with cli.py — cli imports
    # cmd_init at module load, this function uses cli's helpers at call
    # time when both modules are fully initialized.
    from gjallar.cli import _prompt, _slug

    # Redirect to `wrap` if the user is in a directory that already looks
    # like a Python project. This prevents the common surprise where
    # `gjallar init` creates a nested subdirectory inside an existing
    # codebase when what the user actually wanted was to integrate.
    if not getattr(args, "force_new", False):
        detected = _detect_existing_project(Path("."))
        if detected:
            print()
            print(f"  detected existing Python project ({detected})")
            print()
            print("  `gjallar init` scaffolds a NEW project. For existing code,")
            print("  run `gjallar wrap` instead — it generates a single adapter")
            print("  file (gjallar_deploy.py) that imports your agent and wires")
            print("  the Gjallar endpoints. Your existing files stay untouched.")
            print()
            print("    gjallar wrap --framework <your-framework>")
            print()
            print("  Supported frameworks: " + ", ".join(SUPPORTED_FRAMEWORKS))
            print()
            print("  To scaffold a new project here anyway (in a subdirectory),")
            print("  re-run with --force-new.")
            print()
            return 1

    print("\n  gjallar init — scaffold a new agent\n")
    name = args.name or _prompt("Name", "My Agent")
    provider = (args.provider or _prompt("LLM (claude/openai/custom)", "claude")).lower()

    if provider not in MAIN_PY_TEMPLATES:
        print(f"  error: unknown provider '{provider}'. use claude, openai, or custom.")
        return 1

    # Metadata fields (description / capabilities / industry) default to
    # TODO placeholders when no CLI flag is passed. ``init`` runs against
    # an empty directory — there's no code yet to ground real values, so
    # asking the user to invent them at scaffold time produces rushed
    # guesswork. Better: ship the TODOs and let the operator fill them in
    # by hand later, OR let a coding agent draft them once the handler
    # logic is written (see the prompt in the published docs).
    #
    # When the operator DOES pass a flag (scripted / CI use), honor it.
    description = args.description if args.description else TODO_DESCRIPTION
    if args.capabilities:
        parsed_caps = [c.strip() for c in args.capabilities.split(",") if c.strip()]
        capabilities = parsed_caps if parsed_caps else list(TODO_CAPABILITIES)
    else:
        capabilities = list(TODO_CAPABILITIES)
    industry = getattr(args, "industry", None) or TODO_INDUSTRY

    # Target directory rules:
    # 1. If --dir was passed, honour it.
    # 2. Otherwise, if the current directory looks empty (only hidden files
    #    like .git / .gitignore present), scaffold into cwd directly. This
    #    is the "mkdir foo && cd foo && gjallar init" path — users expect
    #    files in ./ not in ./foo-agent/.
    # 3. Otherwise, fall back to a subdirectory named after the agent's slug.
    slug = _slug(name)
    if args.dir:
        target = Path(args.dir)
    elif _looks_empty(Path(".")):
        target = Path(".")
    else:
        target = Path(slug)

    # Writing into cwd is fine even if it has dotfiles — we explicitly
    # allowed that. The only hard "refuse" case is a subdirectory that
    # already exists and has real content.
    if target != Path(".") and target.exists() and any(
        p for p in target.iterdir() if not p.name.startswith(".")
    ):
        print(f"  error: {target} exists and is not empty")
        return 1
    target.mkdir(parents=True, exist_ok=True)

    main_py = MAIN_PY_TEMPLATES[provider].format(
        name=name,
        description=description,
        capabilities=capabilities,
        industry=industry,
    )

    (target / "main.py").write_text(main_py)
    (target / "requirements.txt").write_text(f"gjallar>={__version__}\n")
    # Ship a Dockerfile (universal HTTPS-host artifact — works on Render,
    # Railway, Fly, Cloud Run, App Runner, Heroku, k8s, your own VPS).
    # Don't ship provider-specific configs (fly.toml, render.yaml,
    # railway.json) — they bias the operator into one host and clutter
    # the project for everyone else. Operators who want a host-native
    # config can ``fly launch`` / ``railway init`` / etc. against the
    # container themselves.
    (target / "Dockerfile").write_text(DOCKERFILE)
    (target / ".env.example").write_text(ENV_EXAMPLE)
    (target / ".gitignore").write_text(".env\n__pycache__/\n*.pyc\n.venv/\n")
    (target / "README.md").write_text(readme(name, description, provider))

    if target == Path("."):
        print("\n  scaffolded into current directory")
    else:
        print(f"\n  scaffolded {target}/")
    print("  next:")
    if target != Path("."):
        print(f"    cd {target}")
    print("    pip install -r requirements.txt")
    if provider == "claude":
        print("    export ANTHROPIC_API_KEY=...")
    elif provider == "openai":
        print("    export OPENAI_API_KEY=...")
    print("    python main.py\n")
    return 0
