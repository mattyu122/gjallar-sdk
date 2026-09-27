"""What ``gjallar init`` writes, driven through the real CLI parser.

There were two scaffolders once. ``init`` wrote a ``main.py`` built on
``serve()``; ``wrap`` wrote a ``gjallar_deploy.py`` built on
``define_agent()``. Every fix to one drifted from the other — the ``$PORT``
read, the ``TODO:`` conventions, the system prompt placeholder. 0.22.0
collapsed them into one implementation with two names, and 0.23.0 removed the
second name.

These drive ``cli.main`` with real argv rather than calling ``cmd_init``
directly, because what an operator depends on is the wiring, not the function.
"""

from __future__ import annotations

import ast
import re

import pytest

from gjallar import cli
from gjallar.adapters import (
    ADAPTER_TEMPLATES,
    SUPPORTED_FRAMEWORKS,
    SYSTEM_PROMPT_FRAMEWORKS,
    render_adapter_source,
)

_PROJECT_FILES = ("Dockerfile", "requirements.txt", ".env.example", ".gitignore")

# Every flag the scaffolder takes. ``system`` only lands in the
# provider-backed templates; the others ignore it with a warning.
_METADATA = dict(
    name="Bella Italia",
    description="Books tables and answers menu questions.",
    capabilities="reservations,menu",
    industry="restaurant",
    system="You book tables. Never quote prices.",
)

# The default path: only the flags an operator is likely to type. No
# ``--capabilities`` means init falls to its empty list and the placeholder
# Action; no ``--system`` means it falls to the template's TODO prompt.
_MINIMAL_METADATA = dict(
    name="Bella Italia",
    description="Books tables and answers menu questions.",
    capabilities=None,
    industry="restaurant",
    system=None,
)


def _argv(verb: str, framework: str, metadata: dict) -> list[str]:
    argv = [verb, "--framework", framework]
    for flag, value in metadata.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return argv


def _run_init(tmp_path, monkeypatch, framework: str, metadata: dict = _METADATA):
    """Run `gjallar init` through the real CLI parser, in a fresh directory."""
    target = tmp_path / "project"
    target.mkdir()
    monkeypatch.chdir(target)
    assert cli.main(_argv("init", framework, metadata)) == 0
    return target


def test_there_is_no_second_scaffolder():
    """One implementation, one name.

    A second scaffolder is how the two drifted apart the first time, so its
    absence is pinned rather than assumed.
    """
    assert not hasattr(cli, "cmd_wrap"), "cmd_wrap is back"
    assert callable(cli.cmd_init)


def test_wrap_is_gone_and_says_what_replaced_it(capsys):
    """A script that still says `gjallar wrap` deserves a usable answer.

    argparse would say "invalid choice: 'wrap'", which is true and useless.
    Exit code 2 matches argparse's own usage error, so a CI step that checks
    the code still fails the way it would have.
    """
    assert cli.main(["wrap", "--name", "x"]) == 2
    assert "gjallar init" in capsys.readouterr().err


@pytest.mark.parametrize("framework", ["custom", "openrouter", "anthropic", "openai"])
def test_the_entry_file_is_valid_python(tmp_path, monkeypatch, framework):
    target = _run_init(tmp_path, monkeypatch, framework)
    entry = ADAPTER_TEMPLATES[framework][1]

    ast.parse((target / entry).read_text())


@pytest.mark.parametrize("framework", ["custom", "openrouter", "anthropic", "openai"])
def test_the_default_path_writes_the_placeholder_action(
    tmp_path,
    monkeypatch,
    framework,
):
    """The path operators actually take: no --capabilities, no --system.

    With no capabilities the scaffolder must still promote one placeholder
    Action rather than leaving an empty list, so the generated file has
    something to fill in rather than something to invent.
    """
    monkeypatch.setattr(cli, "_prompt", lambda *a, **kw: "")
    target = _run_init(tmp_path, monkeypatch, framework, _MINIMAL_METADATA)
    entry = ADAPTER_TEMPLATES[framework][1]

    body = (target / entry).read_bytes()
    assert b"id='your_capability_id'" in body
    ast.parse(body.decode())


@pytest.mark.parametrize("framework", ["custom", "openrouter"])
def test_it_adds_the_project_files(tmp_path, monkeypatch, framework):
    init_dir = _run_init(tmp_path, monkeypatch, framework)
    entry = ADAPTER_TEMPLATES[framework][1]

    # What protects an existing repository is the write-if-absent rule:
    # anything already on disk is left alone (see test_cli.py).
    for name in _PROJECT_FILES:
        assert (init_dir / name).exists(), f"init did not write {name}"
    assert (init_dir / entry).exists()
    # No README is generated.
    assert not (init_dir / "README.md").exists()


@pytest.mark.parametrize("framework", ["custom", "openrouter"])
def test_dockerfile_names_the_entry_file_actually_written(
    tmp_path,
    monkeypatch,
    framework,
):
    init_dir = _run_init(tmp_path, monkeypatch, framework)
    entry = ADAPTER_TEMPLATES[framework][1]

    dockerfile = (init_dir / "Dockerfile").read_text()
    cmd = re.search(r"^CMD\s+\[(.*)\]\s*$", dockerfile, re.MULTILINE)
    assert cmd is not None, "Dockerfile has no CMD line"
    assert f'"{entry}"' in cmd.group(1), f"Dockerfile CMD does not run {entry}: {cmd.group(0)}"
    assert "main.py" not in dockerfile


def test_init_env_example_names_the_public_url(tmp_path, monkeypatch):
    init_dir = _run_init(tmp_path, monkeypatch, "custom")
    env = (init_dir / ".env.example").read_text()
    assert re.search(r"^GJALLAR_PUBLIC_URL=\s*$", env, re.MULTILINE), env
    # The line above it says what the variable is for.
    before = env.split("GJALLAR_PUBLIC_URL=")[0].rstrip().splitlines()[-1]
    assert before.startswith("#")


@pytest.mark.parametrize("framework", SUPPORTED_FRAMEWORKS)
def test_every_wrapped_template_asks_and_the_provider_backed_ones_do_not(framework):
    """``auto_needs=True`` on every template whose brain is someone else's model.

    A wrapped framework has no ``ask_for_detail`` tool wired, so the text
    protocol is the only way its model can say what it needs. The
    provider-backed templates run the SDK's own ``claude()`` / ``openai()``
    brain, which sends the tool on every call and needs no instruction in
    the message. ``google-adk-handler`` shipped 0.29.0 without the switch,
    the one wrapped template that did.
    """
    source = render_adapter_source(
        framework,
        name="Bella Italia",
        description="Books tables.",
        capabilities=[],
        industry="restaurant",
        system_prompt=None,
    )
    define = next(
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "define_agent"
    )
    keywords = {kw.arg: kw.value for kw in define.keywords}

    assert "brain" in keywords
    if framework in SYSTEM_PROMPT_FRAMEWORKS:
        assert "auto_needs" not in keywords, "the SDK's own brains carry the tool"
    else:
        assert isinstance(keywords["auto_needs"], ast.Constant)
        assert keywords["auto_needs"].value is True
