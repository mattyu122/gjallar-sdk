"""Tasks run side by side, and the Claude Agent SDK scaffold's options serve them all.

The SDK runs up to 64 tasks at once by default (GJALLAR_HANDLER_CONCURRENCY),
and the entry file hands every one of them the one options object the
operator imports. Measured on claude-agent-sdk 0.2.162 against a local mock of the
Messages API, with the operator's options passed:

- ``continue_conversation=True`` put customer 1's message in customer 2's model
  request, and ``resume`` without ``fork_session`` put every customer in one
  conversation;
- a fixed ``session_id`` failed every task after the first ("already in use");
- one in-process MCP server from ``create_sdk_mcp_server()`` served five
  overlapping tasks, all five using its tool, in four runs out of four: each
  query runs it on a session of its own. In ``@anthropic-ai/claude-agent-sdk``
  one serves one query at a time, so only the npm scaffold refuses one shared
  by every task; see typescript/DESIGN.md.

These tests load the rendered file against a stand-in ``claude_agent_sdk``
that records the options ``query()`` receives. Mirror, for the session
options: ``typescript/tests/claudeAgentSdkSharedOptions.test.ts``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import re
import sys
import types

import pytest

from gjallar.adapters import render_adapter_source

_SESSION = "5f0c6f3e-2b0e-4a57-9d3c-7c1e9f7b2a10"


@dataclasses.dataclass
class _Options:
    """``ClaudeAgentOptions``: the fields the scaffold reads, with its defaults."""

    system_prompt: str | None = None
    mcp_servers: dict = dataclasses.field(default_factory=dict)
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
    """Render the scaffold, point its import at ``operator_options`` and load
    it, which is when it checks them. Returns ``(handler, sent)``: each call to
    ``query()`` appends the options it got to ``sent``."""
    sent: list[_Options | None] = []

    async def query(*, prompt: str, options: _Options | None = None):
        sent.append(options)
        await asyncio.sleep(0)  # tasks started together are all in flight here
        yield _AssistantMessage([_TextBlock("Booked.")])

    # Every name the scaffold imports from claude_agent_sdk.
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
    return module.handler, sent


def test_continuing_the_last_conversation_stops_the_agent_at_startup(tmp_path, monkeypatch):
    """It is the previous customer's."""
    with pytest.raises(ValueError, match="continue_conversation"):
        _load_handler(tmp_path, monkeypatch, _Options(continue_conversation=True))


def test_resuming_one_session_for_every_customer_stops_the_agent_at_startup(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="resume"):
        _load_handler(tmp_path, monkeypatch, _Options(resume=_SESSION))


def test_each_task_starts_from_its_own_copy_of_the_session_you_resume(tmp_path, monkeypatch):
    handler, sent = _load_handler(
        tmp_path, monkeypatch, _Options(resume=_SESSION, fork_session=True)
    )
    assert asyncio.run(handler("Book a table.", None)) == "Booked."
    assert (sent[0].resume, sent[0].fork_session) == (_SESSION, True)


def test_one_session_id_for_every_task_stops_the_agent_at_startup(tmp_path, monkeypatch):
    """Every task after the first would fail: "already in use"."""
    with pytest.raises(ValueError, match="session_id"):
        _load_handler(tmp_path, monkeypatch, _Options(session_id=_SESSION))


def test_one_in_process_server_serves_overlapping_tasks(tmp_path, monkeypatch):
    """Not refused as npm's is: claude-agent-sdk runs it on a session per query."""
    server = {"type": "sdk", "name": "tools", "instance": object()}
    handler, sent = _load_handler(tmp_path, monkeypatch, _Options(mcp_servers={"tools": server}))

    async def five_at_once() -> list[str]:
        return await asyncio.gather(*(handler(f"Book table {n}.", None) for n in range(5)))

    assert asyncio.run(five_at_once()) == ["Booked."] * 5
    assert len(sent) == 5
    assert all(options.mcp_servers["tools"] is server for options in sent)
