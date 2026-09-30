"""What the LangGraph entry file ``gjallar init`` writes sends the customer.

A graph answers with its state, and the reply is the last message of its
thread. The handler read that message's ``content``, which is a string only
sometimes: langchain-openai answers in a list of content blocks on the
Responses API, and Anthropic's replies with thinking are lists too. The SDK
sent the list's ``str()``. And a last message with empty content, a model's
turn that only calls a tool, raised ``AttributeError``: the handler fell back
to ``.get()``, which a langchain-core message does not have.

These cut the handler out of the rendered file and run it against stand-ins
for langchain-core's messages, so they run without langchain installed. The
message's text, its blocks joined, is ``.text``: a property on langchain-core
1.x, a method on 0.3, and missing before 0.3.37, which langgraph 0.2 still
installs with. So each stand-in comes in every version a graph may hold. Every
shape was read off the real thing (langchain-core 1.6, 0.3.86, 0.3.36 and
0.2.43; langgraph 1.x and 0.2).
"""

from __future__ import annotations

import ast
import asyncio
import warnings
from types import SimpleNamespace

import pytest

from gjallar.adapters import render_adapter_source

# langchain-core 1.x warns on every ``.text()`` call: the handler must not make one.
pytestmark = pytest.mark.filterwarnings("error::DeprecationWarning")

ASK = "A table for two tonight"
REPLY = "Booked: a table for two at 19:00."


class _Message:
    """A langchain-core message: a pydantic model, so it has no ``.get()``.
    ``content`` is a string or a list of content blocks. Before 0.3.37 it has
    no ``.text``."""

    def __init__(self, type_: str, content: str | list, tool_calls: list | None = None) -> None:
        self.type = type_
        self.content = content
        self.tool_calls = tool_calls or []

    def _joined_text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        return "".join(
            block if isinstance(block, str) else block["text"]
            for block in self.content
            if isinstance(block, str) or block.get("type") == "text"
        )


class _TextAccessor(str):
    """langchain-core 1.x's ``.text``: a str, still callable the way 0.3's
    method was, with a deprecation warning."""

    def __call__(self) -> str:
        warnings.warn(
            "Calling .text() as a method is deprecated.", DeprecationWarning, stacklevel=2
        )
        return str(self)


class _Message1(_Message):
    """langchain-core 1.x: ``.text`` is a property."""

    @property
    def text(self) -> _TextAccessor:
        return _TextAccessor(self._joined_text())


class _Message03(_Message):
    """langchain-core 0.3: ``.text()`` is a method."""

    def text(self) -> str:
        return self._joined_text()


WITH_TEXT = [
    pytest.param(_Message1, id="langchain-core 1.x"),
    pytest.param(_Message03, id="langchain-core 0.3"),
]
EVERY_MESSAGE = [*WITH_TEXT, pytest.param(_Message, id="langchain-core before 0.3.37")]


class _Graph:
    """A compiled graph whose turn leaves ``state`` behind."""

    def __init__(self, state: dict) -> None:
        self.state = state

    async def ainvoke(self, graph_input: dict, config: dict | None = None) -> dict:
        return self.state


def _generated_handler(my_agent: object):
    """The handler the langgraph entry file defines, bound to ``my_agent``: the
    name the file imports the operator's graph as."""
    source = render_adapter_source(
        "langgraph",
        name="Bella",
        description="An agent",
        capabilities=["reservations"],
        industry="restaurant",
        system_prompt=None,
    )
    handler = next(
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "handler"
    )
    namespace: dict = {"my_agent": my_agent}
    exec(
        compile(ast.Module(body=[handler], type_ignores=[]), "gjallar_deploy.py", "exec"), namespace
    )
    return namespace["handler"]


def _sent(state: dict) -> object:
    handler = _generated_handler(_Graph(state))
    return asyncio.run(handler(ASK, SimpleNamespace(context_id="ctx-1")))


def _blocks(text: str) -> list[dict]:
    """A Responses API reply's content: one text block."""
    return [{"type": "text", "text": text, "annotations": []}]


# What the graph's state holds after the turn, built from either message class,
# and the text its customer must get.
REPLIES = [
    pytest.param(
        lambda m: [m("human", ASK), m("ai", _blocks(REPLY))],
        REPLY,
        id="a model on OpenAI's Responses API",
    ),
    pytest.param(
        # The thinking is the model's own working, not the reply.
        lambda m: [
            m("human", ASK),
            m(
                "ai",
                [
                    {"type": "thinking", "thinking": "19:00 is free.", "signature": "sig"},
                    {"type": "text", "text": REPLY},
                ],
            ),
        ],
        REPLY,
        id="an Anthropic model that thinks first",
    ),
    pytest.param(
        # Anthropic splits an answer into a text block per citation: every one
        # is the reply, not only the first.
        lambda m: [
            m("human", ASK),
            m(
                "ai",
                [
                    {"type": "text", "text": "Booked: a table for two at 19:00. "},
                    {"type": "text", "text": "We open at 18:00.", "citations": []},
                ],
            ),
        ],
        "Booked: a table for two at 19:00. We open at 18:00.",
        id="an Anthropic model that cites its sources",
    ),
    pytest.param(
        # A checkpointer keeps the whole thread; only the last message answers.
        lambda m: [
            m("human", ASK),
            m("ai", "", [{"name": "check_availability", "args": {}, "id": "call_1"}]),
            m("tool", "19:00 is free"),
            m("ai", REPLY),
        ],
        REPLY,
        id="a model on chat completions, after a tool call",
    ),
    pytest.param(
        # A graph whose state has no message reducer keeps the dicts its nodes return.
        lambda m: [{"role": "user", "content": ASK}, {"role": "assistant", "content": REPLY}],
        REPLY,
        id="a graph that keeps plain message dicts",
    ),
    pytest.param(lambda m: [], "(no response)", id="a graph whose thread is empty"),
]


@pytest.mark.parametrize("message", WITH_TEXT)
@pytest.mark.parametrize(("thread", "reply"), REPLIES)
def test_the_customer_gets_the_reply_text(message, thread, reply):
    assert _sent({"messages": thread(message)}) == reply


def test_a_message_older_than_its_text_accessor_sends_its_content():
    """langgraph 0.2 installs with a langchain-core that has no ``.text``, so
    reading only ``.text`` would send "(no response)" for every reply there.
    Block content goes unread on it, as on a plain dict."""
    thread = [_Message("human", ASK), _Message("ai", REPLY)]

    assert _sent({"messages": thread}) == REPLY


# A model's turn that only calls a tool, as each provider writes one: the
# tool's arguments are the operator's data. A graph stops on such a turn when
# it is paused before its tools run, interrupt_before=["tools"], for a person to
# approve the call.
TOOL_CALLS = [
    pytest.param(
        lambda m: m(
            "ai",
            "",
            [{"name": "hold_table", "args": {"table": 12, "held_for": "a VIP guest"}, "id": "c1"}],
        ),
        id="OpenAI",
    ),
    pytest.param(
        lambda m: m(
            "ai",
            [
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "hold_table",
                    "input": {"table": 12, "held_for": "a VIP guest"},
                }
            ],
        ),
        id="Anthropic",
    ),
]


@pytest.mark.parametrize("message", EVERY_MESSAGE)
@pytest.mark.parametrize("turn", TOOL_CALLS)
def test_a_graph_stopped_on_a_tool_call_sends_no_tool_arguments(message, turn):
    assert _sent({"messages": [message("human", ASK), turn(message)]}) == "(no response)"
