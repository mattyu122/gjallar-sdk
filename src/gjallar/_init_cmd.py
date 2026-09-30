"""``gjallar init`` subcommand + its narrow helpers.

Extracted from ``cli.py`` so the file stays under the project's
800-line cohesion budget. ``init`` is the most self-contained subcommand
(no auth, no network, no LLM) so it's the natural first thing to split
out.

``init`` is the ONLY scaffolding command. There was a second one, ``wrap``,
which existed because it uploaded the operator's source to a hosted analyzer
to draft the agent's capabilities. That upload was removed in 0.19.0 and the
prompt moved into the published docs for the operator's own coding agent,
which left ``wrap`` as ``init`` minus the project files. 0.22.0 made it an
alias; 0.23.0 removed the name.

Around the entry file ``init`` adds whichever of Dockerfile /
requirements.txt / .env.example / .gitignore are missing. It is additive and
idempotent: it never overwrites a file that exists (without ``--force``), so
running it in a directory that already has code is safe and re-running it is
a no-op. The one existing file it edits is requirements.txt, which gains any
dependency it lacks; its line then says ``updated``.

The module imports ``cli``'s prompt / detection / write helpers at
function-call time to avoid a circular import (cli imports ``cmd_init``
from this module at top level). Lazy imports cost microseconds and CLI
commands run once per process — the tradeoff is favorable.

Public surface (re-exported from ``cli``):

- ``PROVIDER_ALIASES`` / ``DEFAULT_INIT_FRAMEWORK`` — the deprecated
  ``--provider`` mapping and the default it preserves
- ``_detect_existing_project(path)`` — heuristic for "this is already a Python project"
- ``cmd_init(args)`` — main entry point
"""

from __future__ import annotations

import argparse
from pathlib import Path

from gjallar import __version__
from gjallar._atomic_write import _atomic_write
from gjallar._init_templates import (
    FRAMEWORK_ENV_KEYS,
    GITIGNORE,
    TODO_DESCRIPTION,
    TODO_INDUSTRY,
    dockerfile,
    env_example,
)
from gjallar._skill_cmd import SKILL_DIRS, SKILL_NAME, describe, install_skill
from gjallar._term import _warn
from gjallar._write_failure import WriteFailed, report_write_failure, writing
from gjallar.adapters import (
    ADAPTER_TEMPLATES,
    CHOOSE_ONLY_FRAMEWORKS,
    render_adapter_source,
    slugify,
)

# ``--provider`` predates the unified template table. It stays for one release
# as an alias onto ``--framework`` so scripts keep working, and prints one
# deprecation line per run. ``claude`` was its default; ``DEFAULT_INIT_FRAMEWORK``
# preserves that default through the same mapping.
PROVIDER_ALIASES: dict[str, str] = {
    "claude": "anthropic",
    "openai": "openai",
    "custom": "custom",
}
DEFAULT_INIT_FRAMEWORK = PROVIDER_ALIASES["claude"]


def _detect_existing_project(path: Path) -> str | None:
    """Return a short human-readable reason if ``path`` already looks like
    a Python project, else ``None``.

    ``gjallar init`` uses it to say out loud that it noticed existing code
    and is adding files alongside it rather than starting a project. The
    detection is intentionally conservative — we only flag obvious
    signals, not anything that could be a stray file.

    Signals (any one suffices):
      - ``pyproject.toml`` with a ``[project]`` table or ``dependencies``
      - a top-level ``.py`` file (outside dotted/pycache dirs)
      - a non-empty ``requirements.txt``

    Both files are read as UTF-8, replacing what does not decode: that is
    pyproject.toml's encoding by the TOML spec, and neither answer depends on
    the bytes that might not decode. The locale's encoding crashed init here,
    before it wrote anything, on a file it could not decode.
    """
    if not path.exists():
        # A --force-new or new --dir target that does not exist yet: ``init``
        # creates it only when it writes the first file.
        return None
    pyproject = path / "pyproject.toml"
    if pyproject.exists():
        try:
            content = pyproject.read_text(encoding="utf-8", errors="replace")
        except OSError:
            content = ""
        if "[project]" in content or "dependencies" in content:
            return "pyproject.toml with dependencies"

    for entry in path.iterdir():
        if entry.is_file() and entry.suffix == ".py" and not entry.name.startswith("."):
            return f"Python source ({entry.name})"

    reqs = path / "requirements.txt"
    if reqs.exists():
        try:
            if reqs.read_text(encoding="utf-8", errors="replace").strip():
                return "non-empty requirements.txt"
        except OSError:
            pass

    return None


def _resolve_explicit_framework(args: argparse.Namespace) -> str | int | None:
    """``--framework`` or the deprecated ``--provider``, checked before
    ``init`` touches the filesystem, so that a refused key (a typo, or a
    retired key such as ``openai-assistants``) leaves nothing behind.

    Returns the key, an exit code, or ``None`` when neither flag was given.
    """
    from gjallar.cli import _validate_framework_flag

    framework_flag = getattr(args, "framework", None)
    provider = getattr(args, "provider", None)
    if framework_flag and provider:
        print("  error: pass --framework only; --provider is a deprecated alias for it.")
        return 1
    if framework_flag:
        return _validate_framework_flag(framework_flag)
    if provider:
        alias = PROVIDER_ALIASES.get(provider.lower())
        if alias is None:
            print(
                f"  error: unknown provider '{provider}'. use "
                f"{', '.join(sorted(PROVIDER_ALIASES))} — or, better, "
                f"--framework <{'|'.join(sorted(ADAPTER_TEMPLATES))}>."
            )
            return 1
        print(
            f"  warning: --provider is deprecated and will be removed in the next "
            f"release; use --framework {alias} instead."
        )
        return alias
    return None


def _print_no_input_hint(framework: str) -> None:
    """What to pass instead, once a prompt has no answer to read: stdin at
    its end (a script, CI) or ^C. ``framework`` is the one the operator
    already chose, else the default.

    Mirrors TypeScript's ``printNoInputHint``.
    """
    print()
    print("  could not read an answer — pass the values as flags:")
    print(f'    gjallar init --name "My Agent" --framework {framework}')
    print()


def _resolve_init_framework(args: argparse.Namespace, root: Path) -> str | int:
    """Pick the template ``init`` writes, or return an exit code.

    Priority: ``--framework`` > deprecated ``--provider`` alias >
    auto-detection of ``root`` (including its workspace and ambiguity
    refusals) > a prompt whose default is the
    old ``--provider`` default mapped through the alias table. The prompt
    lists only the choose-only keys because anything detectable would have
    been detected; any table key is still accepted.
    """
    from gjallar.cli import _auto_detect_framework, _prompt, _validate_framework_flag

    explicit = _resolve_explicit_framework(args)
    if explicit is not None:
        return explicit

    detected = _auto_detect_framework(root, command="gjallar init")
    if detected is not None:
        return detected
    choice = _prompt(
        f"Framework ({'/'.join(sorted(CHOOSE_ONLY_FRAMEWORKS))})",
        DEFAULT_INIT_FRAMEWORK,
        on_no_input=lambda: _print_no_input_hint(DEFAULT_INIT_FRAMEWORK),
    )
    return _validate_framework_flag(choice)


def _resolve_target(args: argparse.Namespace, name: str) -> Path:
    """Where the files land.

    ``--dir`` wins. ``--force-new`` scaffolds into a fresh subdirectory named
    after the agent — the way to start a second project next to the current
    one. Otherwise the current directory, whatever it already contains:
    ``init`` is additive, so hidden files, existing code and a previous run
    are all fine.
    """
    explicit = getattr(args, "dir", None)
    if explicit:
        return Path(explicit)
    if getattr(args, "force_new", False):
        return Path(slugify(name))
    return Path(".")


def _write_if_absent(path: Path, content: str) -> bool:
    """Write ``content`` to ``path`` unless it exists. True if written.

    With one swap, like every write here: a file cut short would exist, so
    every later run would keep it and none would repair it.
    UTF-8, which is what Docker, python-dotenv, git and pip read these files
    as first, whatever the machine's locale.
    """
    if path.exists():
        print(f"  kept   {path}  (already present, left untouched)")
        return False
    with writing(path):
        _atomic_write(path, content, encoding="utf-8")
    print(f"  wrote  {path}")
    return True


def _resolve_metadata(
    args: argparse.Namespace,
) -> tuple[str, list[str], str, str | None]:
    """The four metadata values, defaulting to TODO placeholders.

    Scaffolding usually runs before there is code to ground real values in,
    so asking the operator to invent them here produces rushed guesswork that
    is then published as their own claim. The scaffold ships ``TODO:`` instead,
    for them or their coding agent to fill in once the handler is real. An
    explicit flag (scripted or CI use) always wins.

    ``system_prompt`` stays ``None`` when ``--system`` was not passed, so the
    renderer can tell "not given" from "given empty".

    Mirrors TypeScript's ``resolveMetadata``.
    """
    return (
        args.description if args.description else TODO_DESCRIPTION,
        [c.strip() for c in (args.capabilities or "").split(",") if c.strip()],
        getattr(args, "industry", None) or TODO_INDUSTRY,
        getattr(args, "system", None),
    )


def _write_entry_file(entry_path: Path, rendered: str, *, force: bool) -> None:
    """Write the entry file, or keep the one that is already there.

    Never clobbers by default: this command runs inside repositories that
    already have an agent, and the entry file is the piece the operator edits.
    ``--force`` is the explicit override.

    Always UTF-8, which is how Python reads source (PEP 3120): the templates
    and the operator's metadata are not all ASCII, and a Windows code page
    would write them as bytes Python rejects, or fail to write them at all.
    """
    if entry_path.exists() and not force:
        print(f"  kept   {entry_path}  (already present, left untouched)")
        print("         pass --force to overwrite it, or --out to write elsewhere.")
        return
    existed = entry_path.exists()
    with writing(entry_path):
        # Honour a nested --out (e.g. --out deploy/gjallar_deploy.py).
        entry_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(entry_path, rendered, encoding="utf-8")
    print(f"  {'wrote ' if not existed else 'replaced'} {entry_path}")


def _print_dry_run(target: Path, entry_path: Path, rendered: str, *, force: bool) -> None:
    """What a real run would write, without writing it.

    The entry file is kept when it is there and ``--force`` is not, as
    ``_write_entry_file`` keeps it. Its size is in bytes, as it is written:
    UTF-8, and the templates are not all ASCII, so a count of characters
    falls short of the file.

    Mirrors TypeScript's ``printDryRun``.
    """
    if entry_path.exists() and not force:
        print(
            f"  --dry-run: would keep {entry_path} (already present; pass --force to overwrite it)"
        )
    else:
        verb = "overwrite" if entry_path.exists() else "write"
        size = len(rendered.encode("utf-8"))
        print(f"  --dry-run: would {verb} {entry_path} ({size} bytes)")
    print(
        f"  --dry-run: would write the {SKILL_NAME} skill under "
        f"{target / SKILL_DIRS['claude']} and {target / SKILL_DIRS['codex']}"
    )
    print("  --dry-run: nothing written. Re-run without --dry-run.\n")


def _write_requirements(target: Path, extra_deps: list[str]) -> None:
    """requirements.txt, the one project file edited rather than kept when
    present: ``gjallar`` and the framework's extra deps are appended if
    absent. Its line says ``updated`` when that changed the operator's file,
    as npm's does for the package.json and .gitignore it adds to. One that is
    not UTF-8 is left as it is, and the operator is told what to add.
    """
    from gjallar.cli import _ensure_requirement

    requirements = target / "requirements.txt"
    existed = requirements.exists()
    packages = ["gjallar", *extra_deps]
    changed = False
    not_utf8 = False
    with writing(requirements):
        if not existed:
            _atomic_write(requirements, f"gjallar>={__version__}\n", encoding="utf-8")
        try:
            for dep in packages:
                changed = _ensure_requirement(dep, root=target) or changed
        except UnicodeDecodeError:
            # Raised by the first read, before anything was written.
            not_utf8 = True
    if not existed:
        print(f"  wrote  {requirements}")
    elif changed:
        print(f"  updated {requirements}")
    else:
        print(f"  kept   {requirements}  (already present, left untouched)")
    if not_utf8:
        print(
            _warn(
                f"{requirements} is not UTF-8, so init left it as it is. "
                f"Add any of these it lacks: {', '.join(packages)}"
            )
        )


def _write_project_files(
    target: Path,
    *,
    framework: str,
    entry_file: str,
    extra_deps: list[str],
) -> None:
    """Add the files around the entry file, each only if missing — except
    requirements.txt, which ``_write_requirements`` adds to. The Dockerfile
    names ``entry_file`` — the name comes from the adapter registry, never a
    literal — so it always runs the file that was actually written.

    No README is written. What one would have said (what the file is, how
    to run it, which key to export) is already in the entry file's own
    header and in ``next:`` below, and a generated README in someone's
    repository is one more thing to notice and delete.
    """
    _write_requirements(target, extra_deps)

    # Ship a Dockerfile (universal HTTPS-host artifact — works on Render,
    # Railway, Fly, Cloud Run, App Runner, Heroku, k8s, your own VPS).
    # Don't ship provider-specific configs (fly.toml, render.yaml,
    # railway.json) — they bias the operator into one host and clutter
    # the project for everyone else.
    _write_if_absent(target / "Dockerfile", dockerfile(entry_file))
    _write_if_absent(target / ".env.example", env_example(framework))
    _write_if_absent(target / ".gitignore", GITIGNORE)


def _write_skill(target: Path) -> None:
    """The gjallar-agent skill, for Claude Code (``.claude/skills``) and
    Codex (``.agents/skills``): the prompt the docs hand a coding agent, so
    "publish this on Gjallar" is enough from then on. The one file here that
    is refreshed rather than kept — it is the SDK's own text, versioned with
    it — and only when the file on disk is ours; anything else at that path
    is left alone. Each line prints as its file lands, so a failed second
    write does not hide a first that succeeded.
    """
    install_skill(target, on_write=lambda write: print(describe(write, target)))


def _print_next_steps(target: Path, framework: str, entry_file: str) -> None:
    """The whole path from here to a listed agent, in order.

    Deliberately goes past "it runs": the steps that actually get an agent
    onto the network are the ones operators skipped, so ``verify`` and
    ``publish`` are named here rather than left for the docs. ``verify`` and
    ``publish`` are also where an account is required — scaffolding is not.
    """
    if target == Path("."):
        print("\n  scaffolded into current directory")
    else:
        print(f"\n  scaffolded {target}/")
    print("  next:")
    step = 1
    if target != Path("."):
        print(f"    {step}. cd {target}")
        step += 1
    print(f"    {step}. open {entry_file}: point the brain at your agent and replace every TODO")
    step += 1
    print(f"    {step}. pip install -r requirements.txt")
    step += 1
    for key in FRAMEWORK_ENV_KEYS.get(framework, ()):
        print(f"    {step}. export {key}=...")
        step += 1
    print(f"    {step}. python {entry_file}   (leave it running)")
    step += 1
    print(f"    {step}. gjallar verify http://localhost:8080   (check it answers)")
    step += 1
    print(
        f"    {step}. deploy with GJALLAR_PUBLIC_URL=<your https url> set in "
        f"the agent's environment"
    )
    step += 1
    print(f"    {step}. gjallar publish <your https url> --email you@biz.com\n")


def cmd_init(args: argparse.Namespace) -> int:
    """Scaffold an agent: the entry file, plus the files around it.

    The one scaffolding command. ``gjallar wrap`` was a second name for it
    until 0.23.0 — a separate command only because it used to upload the
    operator's source to a hosted analyzer, and that is gone.

    Writes ``gjallar_deploy.py`` and adds Dockerfile / requirements.txt /
    .env.example / .gitignore where they are missing. Nothing that exists is
    overwritten unless ``--force`` says so, including the entry file — so
    running this inside a repository that already has an agent adds files
    next to it, and re-running is a no-op. ``--force-new`` scaffolds into a
    subdirectory named after the agent instead; ``--out`` renames the entry
    file; ``--dry-run`` reports without writing.

    No login. Scaffolding is local, makes no request, and produces a file
    full of TODOs the operator (or their own coding agent) fills in.
    ``verify`` and ``publish`` are where an account is required.

    A file that cannot be written is named under the lines of the files
    already written, and the exit code is 1 (see ``_write_failure``).
    """
    try:
        return _init(args)
    except WriteFailed as failure:
        return report_write_failure(failure)


def _init(args: argparse.Namespace) -> int:
    # Lazy imports break the circular dependency with cli.py — cli imports
    # cmd_init at module load, this function uses cli's helpers at call
    # time when both modules are fully initialized.
    from gjallar.cli import _prompt, _warn_if_system_prompt_is_unused

    print("\n  gjallar init — scaffold an agent\n")
    # An explicit --framework / --provider is checked before anything is
    # created, so a refused key leaves no directory behind.
    explicit = _resolve_explicit_framework(args)
    if isinstance(explicit, int):
        return explicit
    name = args.name or _prompt(
        "Name",
        "My Agent",
        on_no_input=lambda: _print_no_input_hint(explicit or DEFAULT_INIT_FRAMEWORK),
    )

    target = _resolve_target(args, name)
    # Refused before detection looks inside it and before the framework prompt:
    # no run can scaffold into a file, so a dry run must not report that one
    # would. Only the name is asked first, as --force-new names the target.
    if target.exists() and not target.is_dir():
        print(f"  error: {target} exists and is not a directory.")
        return 1
    existing = _detect_existing_project(target)
    if existing:
        print(f"  existing Python project detected: {existing} — adding the")
        print("  Gjallar files next to it. Each line below says what happened to one file.")

    framework = explicit if explicit is not None else _resolve_init_framework(args, target)
    if isinstance(framework, int):
        return framework
    _template, default_entry, extra_deps = ADAPTER_TEMPLATES[framework]
    # ``--out`` renames the entry file (and may nest it). The Dockerfile CMD
    # and the next-steps line both read this name, so they follow it.
    out_flag = getattr(args, "out", None)
    entry_file = out_flag or default_entry

    description, capabilities, industry, system_prompt = _resolve_metadata(args)
    _warn_if_system_prompt_is_unused(framework, system_prompt, entry_file)

    entry_path = target / entry_file
    rendered = render_adapter_source(
        framework,
        name=name,
        description=description,
        capabilities=capabilities,
        industry=industry,
        system_prompt=system_prompt,
    )

    if getattr(args, "dry_run", False):
        _print_dry_run(target, entry_path, rendered, force=getattr(args, "force", False))
        return 0

    # Created at the first write, not when the target is resolved: a dry run,
    # or a run that stops at a prompt, must leave no directory behind.
    with writing(target):
        target.mkdir(parents=True, exist_ok=True)
    _write_entry_file(entry_path, rendered, force=getattr(args, "force", False))

    _write_project_files(
        target,
        framework=framework,
        entry_file=entry_file,
        extra_deps=list(extra_deps),
    )
    _write_skill(target)
    _print_next_steps(target, framework, entry_file)
    return 0
