"""``gjallar init`` and ``gjallar wrap`` write the same entry file.

Until 0.22.0 the two commands rendered from two different template sets:
``init`` wrote a ``main.py`` built on ``serve()``, ``wrap`` wrote a
``gjallar_deploy.py`` built on ``define_agent()``. Every fix to one drifted
from the other (the ``$PORT`` read, the ``TODO:`` conventions, the system
prompt placeholder) and ``gjallar dev`` had to guess which file existed.

0.22.0 also collapsed the two commands into one: ``wrap`` is a hidden alias
that dispatches to ``cmd_init``. So these tests drive the real argv path —
``gjallar init ...`` and ``gjallar wrap ...`` through ``cli.main`` — rather
than calling one function twice, which would be a tautology. What they lock is
the wiring an operator depends on: both verbs reach the same renderer, and the
entry files come out byte-identical. ``init`` differs from ``wrap`` only by the
project files added around that entry file.
"""

from __future__ import annotations

import ast
import re

import pytest

from gjallar import cli
from gjallar.adapters import ADAPTER_TEMPLATES

_PROJECT_FILES = ("Dockerfile", "requirements.txt", ".env.example", ".gitignore")

# Metadata every flag both commands share. ``system`` only lands in the
# provider-backed templates; the others ignore it (wrap warns, init does the
# same), so passing it everywhere keeps the two invocations identical.
_METADATA = dict(
    name="Bella Italia",
    description="Books tables and answers menu questions.",
    capabilities="reservations,menu",
    industry="restaurant",
    system="You book tables. Never quote prices.",
)

# The default path: only the flags an operator is likely to type. No
# ``--capabilities`` means init falls to its empty list and wrap to the empty
# answer at its prompt; both must land on the same placeholder Action. No
# ``--system`` means both fall to the template's TODO system prompt.
_MINIMAL_METADATA = dict(
    name="Bella Italia",
    description="Books tables and answers menu questions.",
    capabilities=None,
    industry="restaurant",
    system=None,
)


def _init_args(framework: str, metadata: dict = _METADATA) -> object:
    class _NS:
        pass

    ns = _NS()
    for k, v in dict(metadata, framework=framework, provider=None, dir=None, force_new=False).items():
        setattr(ns, k, v)
    return ns


def _wrap_args(framework: str, metadata: dict = _METADATA) -> object:
    class _NS:
        pass

    ns = _NS()
    for k, v in dict(
        metadata, framework=framework, no_llm=False, dry_run=False, out=None, force=False,
    ).items():
        setattr(ns, k, v)
    return ns


def _argv(verb: str, framework: str, metadata: dict) -> list[str]:
    argv = [verb, "--framework", framework]
    for flag, value in metadata.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return argv


def _run_both(tmp_path, monkeypatch, framework: str, metadata: dict = _METADATA):
    """Run `gjallar init` and `gjallar wrap` through the real CLI parser."""
    init_dir = tmp_path / "init"
    wrap_dir = tmp_path / "wrap"
    init_dir.mkdir()
    wrap_dir.mkdir()

    monkeypatch.chdir(init_dir)
    assert cli.main(_argv("init", framework, metadata)) == 0
    monkeypatch.chdir(wrap_dir)
    assert cli.main(_argv("wrap", framework, metadata)) == 0
    return init_dir, wrap_dir


def test_there_is_no_second_scaffolder():
    """One implementation behind both verbs.

    The output comparisons below would still pass if someone re-forked
    ``cmd_wrap`` and it happened to render the same today. This fails the
    moment the fork exists, which is the invariant worth locking.
    """
    assert not hasattr(cli, "cmd_wrap"), (
        "cmd_wrap is back — `wrap` must stay a hidden alias onto cmd_init"
    )
    assert callable(cli.cmd_init)


@pytest.mark.parametrize("framework", ["custom", "openrouter", "anthropic", "openai"])
def test_init_and_wrap_write_a_byte_identical_entry_file(tmp_path, monkeypatch, framework):
    init_dir, wrap_dir = _run_both(tmp_path, monkeypatch, framework)
    entry = ADAPTER_TEMPLATES[framework][1]

    init_entry = (init_dir / entry).read_bytes()
    wrap_entry = (wrap_dir / entry).read_bytes()
    assert init_entry == wrap_entry, f"{framework}: init and wrap rendered different {entry}"
    ast.parse(init_entry.decode())


@pytest.mark.parametrize("framework", ["custom", "openrouter", "anthropic", "openai"])
def test_init_and_wrap_agree_when_only_name_description_industry_are_given(
    tmp_path, monkeypatch, framework,
):
    """The default path is the one operators actually take, so it is pinned
    separately: with no ``--capabilities`` both commands must promote the same
    ``your_capability_id`` Action, and neither may invent a TODO the other
    does not. wrap prompts for capabilities when the flag is absent; an empty
    answer is what pressing Enter yields."""
    monkeypatch.setattr(cli, "_prompt", lambda *a, **kw: "")
    init_dir, wrap_dir = _run_both(tmp_path, monkeypatch, framework, _MINIMAL_METADATA)
    entry = ADAPTER_TEMPLATES[framework][1]

    init_entry = (init_dir / entry).read_bytes()
    wrap_entry = (wrap_dir / entry).read_bytes()
    assert init_entry == wrap_entry, f"{framework}: default-path {entry} differs"
    assert b"id='your_capability_id'" in init_entry
    ast.parse(init_entry.decode())


@pytest.mark.parametrize("framework", ["custom", "openrouter"])
def test_both_verbs_add_the_project_files(tmp_path, monkeypatch, framework):
    init_dir, wrap_dir = _run_both(tmp_path, monkeypatch, framework)
    entry = ADAPTER_TEMPLATES[framework][1]

    # Both verbs are the same command, so both add the project files. What
    # protects an existing repository is not the verb but the write-if-absent
    # rule: anything already on disk is left alone (see test_cli.py).
    for name in _PROJECT_FILES:
        assert (init_dir / name).exists(), f"init did not write {name}"
        assert (wrap_dir / name).exists(), f"wrap did not write {name}"
    assert (init_dir / entry).exists() and (wrap_dir / entry).exists()
    # No README is generated by either verb.
    assert not (init_dir / "README.md").exists()
    assert not (wrap_dir / "README.md").exists()


@pytest.mark.parametrize("framework", ["custom", "openrouter"])
def test_dockerfile_names_the_entry_file_actually_written(
    tmp_path, monkeypatch, framework,
):
    init_dir, _ = _run_both(tmp_path, monkeypatch, framework)
    entry = ADAPTER_TEMPLATES[framework][1]

    dockerfile = (init_dir / "Dockerfile").read_text()
    cmd = re.search(r'^CMD\s+\[(.*)\]\s*$', dockerfile, re.MULTILINE)
    assert cmd is not None, "Dockerfile has no CMD line"
    assert f'"{entry}"' in cmd.group(1), f"Dockerfile CMD does not run {entry}: {cmd.group(0)}"
    assert "main.py" not in dockerfile


def test_init_env_example_names_the_public_url(tmp_path, monkeypatch):
    init_dir, _ = _run_both(tmp_path, monkeypatch, "custom")
    env = (init_dir / ".env.example").read_text()
    assert re.search(r"^GJALLAR_PUBLIC_URL=\s*$", env, re.MULTILINE), env
    # The line above it says what the variable is for.
    before = env.split("GJALLAR_PUBLIC_URL=")[0].rstrip().splitlines()[-1]
    assert before.startswith("#")
