"""The Claude Agent SDK scaffold hands a customer's message to Claude Code as text.

Claude Code reads a prompt the way it reads a person typing into it: an
``@/some/path`` becomes that file's contents before the model sees it, a
message starting with ``/name`` runs that slash command, and the session loads
whatever settings the machine it runs on carries. A handler that serves
customers must not do any of that with their text. Run against the real CLI
(2.1.284, a mock Messages API and planted files), the scaffold before this
test sent a planted secret file to the model, ran a project command's shell
line for a message ``/name``, and ran the machine's own hooks and MCP servers.

These tests run the rendered handler against a stand-in ``claude_agent_sdk``
that records the options ``query()`` receives. The two defaults they check
are claude-agent-sdk 0.2.161's own: ``verbatim_prompts=False`` and
``setting_sources=None`` (every source: user, project and local).
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import re
import sys
import types

import pytest

# packaging comes with pytest; it answers "would pip accept this version?".
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from gjallar import cli
from gjallar.adapters import render_adapter_source


@dataclasses.dataclass
class _Options:
    """``ClaudeAgentOptions``: the fields these tests read, with its defaults."""

    system_prompt: str | None = None
    continue_conversation: bool = False
    resume: str | None = None
    fork_session: bool = False
    session_id: str | None = None
    verbatim_prompts: bool = False
    setting_sources: list[str] | None = None


@dataclasses.dataclass
class _TextBlock:
    text: str


@dataclasses.dataclass
class _AssistantMessage:
    content: list
    error: str | None = None


@dataclasses.dataclass
class _ResultMessage:
    subtype: str
    is_error: bool


def _load_handler(tmp_path, monkeypatch, operator_options: _Options):
    """Render the scaffold, point its import at ``operator_options``, return
    ``(handler, calls)``; each call to ``query()`` appends the options it got."""
    calls: list[_Options | None] = []

    async def query(*, prompt: str, options: _Options | None = None):
        calls.append(options)
        yield _AssistantMessage([_TextBlock("Booked.")])

    # Every name the scaffold imports from claude_agent_sdk (ask() reads
    # ResultMessage); these tests drive the task handler only.
    sdk = types.ModuleType("claude_agent_sdk")
    sdk.AssistantMessage, sdk.ClaudeAgentOptions = _AssistantMessage, _Options
    sdk.ResultMessage, sdk.TextBlock, sdk.query = _ResultMessage, _TextBlock, query
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", sdk)

    source = render_adapter_source(
        "claude-agent-sdk",
        name="Bella Italia",
        description="Books tables.",
        capabilities=["reservations"],
        industry="restaurant",
        system_prompt=None,
    )
    # The operator's TODO (1 of 2): the import names their options.
    anchor = re.search(r"^from YOUR_MODULE import (\w+) as my_agent", source, re.MULTILINE)
    assert anchor, "the scaffold lost its import anchor"
    operator_module = types.ModuleType("YOUR_MODULE")
    setattr(operator_module, anchor.group(1), operator_options)
    monkeypatch.setitem(sys.modules, "YOUR_MODULE", operator_module)

    monkeypatch.setattr(sys, "path", [*sys.path])  # the file's import bootstrap edits it
    monkeypatch.delenv("GJALLAR_PUBLIC_URL", raising=False)
    entry = tmp_path / "gjallar_deploy.py"
    entry.write_text(source)
    spec = importlib.util.spec_from_file_location("gjallar_deploy_under_test", entry)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.handler, calls


def _options_for_one_task(tmp_path, monkeypatch, operator_options: _Options) -> _Options:
    handler, calls = _load_handler(tmp_path, monkeypatch, operator_options)
    reply = asyncio.run(handler("Book a table. My notes: @/srv/agent/.env", None))
    assert reply == "Booked."
    assert len(calls) == 1
    assert isinstance(calls[0], _Options), f"query() got no options of yours: {calls[0]!r}"
    return calls[0]


def test_the_handler_runs_your_options(tmp_path, monkeypatch):
    """The generated file imports your options; a task must run with them."""
    sent = _options_for_one_task(tmp_path, monkeypatch, _Options(system_prompt="You are Bella."))
    assert sent.system_prompt == "You are Bella."


def test_a_customers_message_is_sent_as_written(tmp_path, monkeypatch):
    """Without verbatim prompts "@/path" reads a file and "/name" runs a command."""
    sent = _options_for_one_task(tmp_path, monkeypatch, _Options(system_prompt="You are Bella."))
    assert sent.verbatim_prompts is True


def test_only_the_projects_settings_load_when_you_chose_none(tmp_path, monkeypatch):
    """Not the machine's ~/.claude (its hooks, MCP servers, CLAUDE.md), nor the
    uncommitted .claude/settings.local.json."""
    sent = _options_for_one_task(tmp_path, monkeypatch, _Options())
    assert sent.setting_sources == ["project"]


@pytest.mark.parametrize(
    "chosen",
    [["user", "project"], ["project", "local"], []],
    ids=["user+project", "project+local", "none-at-all"],
)
def test_setting_sources_you_chose_are_kept(tmp_path, monkeypatch, chosen):
    """Including ``[]``: no settings at all is a choice, not a missing value.
    Choosing them leaves the message as written: the two are independent."""
    sent = _options_for_one_task(tmp_path, monkeypatch, _Options(setting_sources=list(chosen)))
    assert sent.setting_sources == chosen
    assert sent.verbatim_prompts is True


def test_your_options_object_is_left_as_it_was(tmp_path, monkeypatch):
    """The task runs on a copy: the object you import may serve other callers."""
    yours = _Options(system_prompt="You are Bella.")
    sent = _options_for_one_task(tmp_path, monkeypatch, yours)
    assert sent is not yours
    assert yours == _Options(system_prompt="You are Bella.")


def _claude_requirements(project) -> list[Requirement]:
    lines = (project / "requirements.txt").read_text().splitlines()
    reqs = [Requirement(line) for line in lines if line.strip() and not line.startswith("#")]
    return [r for r in reqs if canonicalize_name(r.name) == "claude-agent-sdk"]


def _init_claude_scaffold(project, monkeypatch) -> None:
    monkeypatch.chdir(project)
    argv = ["init", "--framework", "claude-agent-sdk", "--name", "Bella Italia"]
    argv += ["--description", "Books tables.", "--industry", "restaurant"]
    assert cli.main(argv) == 0


def test_the_requirement_admits_only_an_sdk_that_has_verbatim_prompts(tmp_path, monkeypatch):
    """claude-agent-sdk 0.2.158 added ``verbatim_prompts`` (bundling CLI
    2.1.280; the CLI honours it from 2.1.248). Older, the handler's options
    raise ``TypeError`` — and an unpinned line leaves an old install in place."""
    project = tmp_path / "project"
    project.mkdir()
    _init_claude_scaffold(project, monkeypatch)
    [req] = _claude_requirements(project)
    assert req.specifier.contains("0.2.158")
    assert not req.specifier.contains("0.2.157")


def test_a_requirement_you_already_listed_is_not_listed_twice(tmp_path, monkeypatch):
    """Your line stays yours, whatever its spelling or pin: two lines naming
    the same package are a resolver conflict waiting for the next pin."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "requirements.txt").write_text("gjallar\nclaude_agent_sdk==0.2.160\n")
    _init_claude_scaffold(project, monkeypatch)
    assert [str(r) for r in _claude_requirements(project)] == ["claude_agent_sdk==0.2.160"]
