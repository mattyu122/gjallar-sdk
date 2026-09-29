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
from gjallar._init_templates import FRAMEWORK_ENV_KEYS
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


def _render(framework: str) -> str:
    return render_adapter_source(
        framework,
        name="Bella Italia",
        description="Books tables.",
        capabilities=[],
        industry="restaurant",
        system_prompt=None,
    )


def _define_agent_keywords(source: str) -> dict[str | None, ast.expr]:
    define = next(
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "define_agent"
    )
    return {kw.arg: kw.value for kw in define.keywords}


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
    keywords = _define_agent_keywords(_render(framework))

    assert "brain" in keywords
    if framework in SYSTEM_PROMPT_FRAMEWORKS:
        assert "auto_needs" not in keywords, "the SDK's own brains carry the tool"
    else:
        assert isinstance(keywords["auto_needs"], ast.Constant)
        assert keywords["auto_needs"].value is True


# The templates whose handler hands the message to something that runs tools:
# an agent, a crew, a graph, an assistant, a runner. Without ``eval_llm``
# Gjallar's "can you do this?" question reaches that handler, and the tools run
# on the question's own words — five of six production agents did, which is
# why 0.30.0 made ``eval_llm_from``. Named here rather than derived, so a new
# template has to be put on one side on purpose.
_TOOL_RUNNING_FRAMEWORKS = frozenset(
    {
        "google-adk",
        "google-adk-handler",
        "langgraph",
        "crewai",
        "openai-agents",
        "claude-agent-sdk",
        "bedrock",
    }
)

# What can run the operator's tools from inside the generated file.
_WRAPPED_AGENT_NAMES = frozenset({"my_agent", "handler", "_runner"})


def _ask(source: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    asks = [
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == "ask"
    ]
    assert len(asks) == 1, f"expected one module-level ask(), found {len(asks)}"
    return asks[0]


def test_every_template_is_classified_for_self_evaluation():
    """Tool-running, provider-backed, or the blank slate — each on one side."""
    others = SYSTEM_PROMPT_FRAMEWORKS | {"custom"}
    assert _TOOL_RUNNING_FRAMEWORKS | others == set(SUPPORTED_FRAMEWORKS)
    assert not _TOOL_RUNNING_FRAMEWORKS & others


@pytest.mark.parametrize("framework", SUPPORTED_FRAMEWORKS)
def test_a_tool_running_template_answers_self_evaluation_with_ask(framework):
    """``eval_llm=eval_llm_from(ask, actions)`` exactly where the handler runs tools.

    ``actions`` rather than a copy of its ids: the verdict may name only
    capabilities on the card, and the card is built from that same list. A
    provider-backed brain is one model call that follows the question's
    instructions, and ``custom`` echoes, so the default path is right for both.
    """
    keywords = _define_agent_keywords(_render(framework))

    if framework not in _TOOL_RUNNING_FRAMEWORKS:
        assert "eval_llm" not in keywords
        return
    value = keywords["eval_llm"]
    assert isinstance(value, ast.Call), ast.unparse(value)
    assert isinstance(value.func, ast.Name) and value.func.id == "eval_llm_from"
    assert [ast.unparse(arg) for arg in value.args] == ["ask", "actions"]
    assert not value.keywords


@pytest.mark.parametrize("framework", sorted(_TOOL_RUNNING_FRAMEWORKS))
def test_one_comment_line_above_eval_llm_says_why(framework):
    lines = _render(framework).splitlines()
    at = next((i for i, line in enumerate(lines) if line.lstrip().startswith("eval_llm=")), None)
    assert at is not None, "no eval_llm= line"

    above = lines[at - 1].strip()
    assert above.startswith("# ") and "tools" in above, above
    assert not lines[at - 2].lstrip().startswith("#"), "the reason fits on one line"


@pytest.mark.parametrize("framework", sorted(_TOOL_RUNNING_FRAMEWORKS))
def test_ask_takes_the_system_prompt_and_the_question(framework):
    source = _render(framework)
    ask = _ask(source)

    assert [arg.arg for arg in ask.args.args] == ["system", "prompt"]
    assert not (ask.args.vararg or ask.args.kwarg or ask.args.kwonlyargs)
    imported = {
        alias.name
        for node in ast.parse(source).body
        if isinstance(node, ast.ImportFrom) and node.module == "gjallar"
        for alias in node.names
    }
    assert "eval_llm_from" in imported


# Templates whose framework hands ask() a synchronous client. Their ask stays a
# plain def, which the SDK runs on the request's own thread, clear of the task
# handlers. The client's timeout ends a slow model's call, because a reply that
# is not streamed arrives whole. As an async def the same client would need
# asyncio.to_thread, and wait_for can stop waiting for that thread but not stop
# it: a stalled model would keep a thread of the evaluator's pool busy past
# the deadline.
_SYNC_ASK_FRAMEWORKS = frozenset({"google-adk", "google-adk-handler", "bedrock"})


@pytest.mark.parametrize("framework", sorted(_TOOL_RUNNING_FRAMEWORKS))
def test_ask_is_bounded_without_waiting_behind_task_handlers(framework):
    """Gjallar allows about 20 s for the round, whatever else the agent is doing.

    A plain ``ask`` runs on the request's own thread and its client's timeout
    bounds it. An async one carries a deadline on the whole call: a client's
    own timeout bounds each read, and a reply trickled a few bytes at a time
    ran 24 s on CrewAI's. Either way it runs clear of the task handlers
    (tests/test_evaluation_concurrency.py). npm asks carry the same deadline
    as an abort signal.
    """
    ask = _ask(_render(framework))

    if framework in _SYNC_ASK_FRAMEWORKS:
        assert isinstance(ask, ast.FunctionDef), "a synchronous client belongs in a plain def ask"
        return
    assert isinstance(ask, ast.AsyncFunctionDef), framework
    deadlines = [
        node
        for node in ast.walk(ask)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) in {"asyncio.wait_for", "asyncio.timeout"}
    ]
    assert deadlines, "no asyncio.wait_for or asyncio.timeout in ask()"
    for call in deadlines:
        timeout = {kw.arg: kw.value for kw in call.keywords}.get("timeout", call.args[-1])
        assert isinstance(timeout, ast.Constant) and timeout.value == 10, ast.unparse(call)


def _reached(function: str, tree: ast.Module) -> set[str]:
    """Every name ``function`` reads, following calls into the file's own functions."""
    functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    names: set[str] = set()
    todo, done = [function], set()
    while todo:
        current = todo.pop()
        if current in done:
            continue
        done.add(current)
        for node in ast.walk(functions[current]):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                names.add(node.id)
                if node.id in functions:
                    todo.append(node.id)
    return names


def _built_at_import(tree: ast.Module) -> set[str]:
    """Module-level names bound to what a call returned: a client, a model, a session."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            names |= {target.id for target in node.targets if isinstance(target, ast.Name)}
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.value, ast.Call)
            and isinstance(node.target, ast.Name)
        ):
            names.add(node.target.id)
    return names


@pytest.mark.parametrize("framework", sorted(_TOOL_RUNNING_FRAMEWORKS - _SYNC_ASK_FRAMEWORKS))
def test_an_async_ask_shares_no_object_with_the_handler(framework):
    """An async ``ask`` runs on the evaluator's own event loop, the handler on the tasks'.

    An async client keeps its connections on the loop that first used it, so a
    client both of them use fails intermittently — the OpenAI SDK retries,
    then raises ``APIConnectionError``. Clients a library shares behind the
    scenes are pinned per framework in _CONFIRMED_ASK_CALLS.
    """
    tree = ast.parse(_render(framework))

    shared = _reached("ask", tree) & _reached("handler", tree) & _built_at_import(tree)

    assert not shared, f"ask and the handler both use {sorted(shared)}"


@pytest.mark.parametrize("framework", sorted(_TOOL_RUNNING_FRAMEWORKS))
def test_ask_never_drives_the_wrapped_agent_and_passes_no_tools(framework):
    """The question must not reach anything that can run a tool.

    ``ask`` may read a setting off the operator's agent — its model — but
    never calls it or a method on it, and never hands it to a runner. A
    ``tools=`` it passes is the empty list some clients take to mean none.
    """
    for node in ast.walk(_ask(_render(framework))):
        if not isinstance(node, ast.Call):
            continue
        callee = node.func.value if isinstance(node.func, ast.Attribute) else node.func
        assert not (isinstance(callee, ast.Name) and callee.id in _WRAPPED_AGENT_NAMES), (
            ast.unparse(node)
        )
        for value in [*node.args, *(kw.value for kw in node.keywords)]:
            assert not (isinstance(value, ast.Name) and value.id in _WRAPPED_AGENT_NAMES), (
                ast.unparse(node)
            )
        for kw in node.keywords:
            if kw.arg in {"tools", "toolConfig", "functions", "handoffs", "mcp_servers"}:
                assert isinstance(kw.value, ast.List) and not kw.value.elts, ast.unparse(node)


# The model call each ``ask`` makes, confirmed against the vendor's current
# release: every one was run against a local mock of the provider, which saw
# one request, no tools, and the timeout fire.
_CONFIRMED_ASK_CALLS: dict[str, tuple[str, ...]] = {
    # google-genai 2.25 (google-adk 2.10). The client is built on first use:
    # ``genai.Client()`` raises without GOOGLE_API_KEY, which at import would
    # stop an ADK agent whose own model needs no Google key from starting.
    # gemini-3.5-flash is ADK's own default; Google has limited 2.5 Flash to
    # projects that already used it. With function calling disabled the SDK
    # skips its AFC wrapper and the warning that wrapper logs. The synchronous
    # client, so ask stays a plain def clear of the task loop
    # (_SYNC_ASK_FRAMEWORKS).
    "google-adk": (
        'EVAL_MODEL = "gemini-3.5-flash"',
        "@functools.cache\ndef _gemini() -> genai.Client:",
        "reply = _gemini().models.generate_content(",
        "system_instruction=system,",
        "http_options=HttpOptions(timeout=10_000),",
        "automatic_function_calling=AutomaticFunctionCallingConfig(disable=True),",
        'return reply.text or ""',
    ),
    # boto3 1.43 Converse. botocore's ``max_attempts`` counts RETRIES — 1 meant
    # two tries and 20 s on a stalled model — where ``total_max_attempts``
    # counts tries. Nova 2 Lite's global profile needs no console step and
    # answers from about 26 regions; Nova v1 is past its end-of-life floor.
    # boto3 is synchronous, so ask stays a plain def clear of the task loop
    # and its thread pool (_SYNC_ASK_FRAMEWORKS).
    "bedrock": (
        'EVAL_MODEL_ID = os.environ.get("BEDROCK_EVAL_MODEL_ID") or "global.amazon.nova-2-lite-v1:0"',
        '_models = boto3.client(\n    "bedrock-runtime",',
        'config=Config(connect_timeout=5, read_timeout=10, retries={"total_max_attempts": 1}),',
        "reply = _models.converse(",
        "modelId=EVAL_MODEL_ID,",
        'system=[{"text": system}],',
        'messages=[{"role": "user", "content": [{"text": prompt}]}],',
    ),
    # crewai 1.15, whose own OpenAI client answers gpt-4o-mini. ``timeout=``
    # bounds each read, not the call — a trickled body ran 24 s and succeeded
    # — so ``asyncio.wait_for`` holds the whole call to 10 s, for any provider.
    # A fresh LLM, not the crew's: that one reads for up to 600 s, twice over.
    # Built on first use like its siblings: crewai 1.15 checks the key only
    # when called, but a crew that runs on another provider must not stop
    # starting if a later crewai checks it at construction.
    "crewai": (
        'EVAL_MODEL = "gpt-4o-mini"',
        "@functools.cache\ndef _eval_llm() -> LLM:",
        "return LLM(model=EVAL_MODEL, timeout=10, max_retries=0)",
        '{"role": "system", "content": system},',
        '{"role": "user", "content": prompt},',
        "return await asyncio.wait_for(_eval_llm().acall(messages), timeout=10)",
    ),
    # openai-agents 0.22.3 and 0.20.0. A fresh Agent on the operator's model:
    # ``clone()`` sent their tools, a required tool_choice and their output
    # schema. On a client of its own: every agent without one shares a
    # module-global connection pool (``shared_http_client``), and a model
    # object carries its client — on a mock, ask read that pool from another
    # loop and failed 30 of 30 times, and tasks running beside it failed too.
    # Built once and kept, like the other templates' clients: every evaluation
    # runs on the SDK's one evaluator loop, so its connections are reused. A
    # model object is rebuilt on the same API: passing only its name moved
    # Chat Completions onto Responses. One turn; Runner.run takes no timeout,
    # so wait_for; no trace per evaluation in the operator's OpenAI dashboard.
    "openai-agents": (
        "@functools.cache\ndef _eval_client() -> AsyncOpenAI:",
        "return AsyncOpenAI(max_retries=0)",
        "return OpenAIChatCompletionsModel(model=model.model, openai_client=_eval_client())",
        "return OpenAIResponsesModel(model=model.model, openai_client=_eval_client())",
        'evaluator = Agent(name="self-evaluation", instructions=system, model=_eval_model())',
        "model_provider=MultiProvider(openai_client=_eval_client()),",
        "tracing_disabled=True,",
        "run = Runner.run(evaluator, prompt, max_turns=1, run_config=config)",
        "result = await asyncio.wait_for(run, timeout=10)",
        'return str(result.final_output or "")',
    ),
    # langchain 1.4 / langchain-core 1.6. A compiled graph exposes no model of
    # its own, so init_chat_model builds one — on first use, since without its
    # key it raises. StrOutputParser, not ``reply.text``: on langchain-core 0.3
    # that is a method, and every evaluation would come back unavailable. The
    # client's timeout bounds each read (a trickled body ran 19.7 s); wait_for
    # bounds the call. On a connection pool of its own: langchain-openai (0.3.35
    # and 1.6.6) caches one pool per base URL and timeout for every ChatOpenAI,
    # the graph's included, and on a mock the evaluator read it from its own
    # loop and failed 30 of 30 times while bursts of tasks beside it failed or
    # hung. ``http_async_client`` only where the model has the field: another
    # provider takes the unknown kwarg and fails every call with a TypeError.
    # Not with OPENAI_PROXY set, which refuses it — langchain then gives each
    # model its own proxied pool already.
    "langgraph": (
        "import httpx",
        "from langchain.chat_models import init_chat_model",
        "from langchain_core.output_parsers import StrOutputParser",
        'EVAL_MODEL = "openai:gpt-4o-mini"',
        "model = init_chat_model(EVAL_MODEL, max_retries=0)",
        'if "http_async_client" in type(model).model_fields and not getattr(\n'
        '        model, "openai_proxy", None\n'
        "    ):",
        "model = init_chat_model(EVAL_MODEL, max_retries=0, http_async_client=httpx.AsyncClient())",
        "return model | StrOutputParser()",
        'call = _evaluator().ainvoke([("system", system), ("user", prompt)])',
        "return await asyncio.wait_for(call, timeout=10)",
    ),
    # claude-agent-sdk 0.2.161 (CLI 2.1.284). The SDK runs Claude Code, so a
    # plain call means turning each part of it off — every option below was
    # seen doing harm on a mock: allowed_tools=[] still sent 22 tools; without
    # setting_sources=[] the operator's hooks fired; without verbatim_prompts
    # an "@/path" in the task read that file into the prompt; without
    # max_turns=1 a refused tool looped 655 requests in 10 s; without the
    # traffic switch a background call repeated the prompt. A failed API call
    # arrives as assistant text, so errors are read, not parsed as a reply.
    "claude-agent-sdk": (
        "system_prompt=system,",
        'model="haiku",',
        'thinking={"type": "disabled"},',
        "tools=[],",
        "max_turns=1,",
        "setting_sources=[],",
        "strict_mcp_config=True,",
        "verbatim_prompts=True,",
        'extra_args={"no-session-persistence": None},',
        '"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",',
        '"CLAUDE_CODE_MAX_RETRIES": "0",',
        '"API_TIMEOUT_MS": "8000",',
        # Closed on the way out: raising inside `async for` otherwise leaves the
        # SDK's generators to the garbage collector ("aclose(): asynchronous
        # generator is already running" at a script's shutdown).
        "stream = query(prompt=prompt, options=options)",
        "async with asyncio.timeout(10), contextlib.aclosing(stream):",
        "async for msg in stream:",
        "if msg.error:",
        "elif isinstance(msg, ResultMessage) and msg.is_error:",
    ),
}
_CONFIRMED_ASK_CALLS["google-adk-handler"] = _CONFIRMED_ASK_CALLS["google-adk"]

# Packages an ``ask`` imports that its framework does not already bring.
_ASK_REQUIREMENTS = {"langgraph": ("langchain", "langchain-openai")}


@pytest.mark.parametrize("framework", sorted(_ASK_REQUIREMENTS))
def test_the_packages_ask_imports_reach_requirements(tmp_path, monkeypatch, framework):
    assert set(_ASK_REQUIREMENTS[framework]) <= set(ADAPTER_TEMPLATES[framework][2])
    target = _run_init(tmp_path, monkeypatch, framework, _MINIMAL_METADATA)

    requirements = (target / "requirements.txt").read_text().split()
    for package in _ASK_REQUIREMENTS[framework]:
        assert package in requirements


_ENV_READ = re.compile(r'os\.environ(?:\.get\(|\[)\s*"([A-Z0-9_]+)"')


@pytest.mark.parametrize("framework", SUPPORTED_FRAMEWORKS)
def test_every_variable_the_entry_file_names_reaches_env_example(framework):
    """``.env.example`` and the next steps list what the entry file reads.

    One direction only: a client that finds its own key (``AsyncOpenAI()``
    reading OPENAI_API_KEY) cannot be seen here. What the file names can.
    """
    named = set(_ENV_READ.findall(_render(framework))) - {"GJALLAR_PUBLIC_URL", "PORT"}

    assert named <= set(FRAMEWORK_ENV_KEYS.get(framework, ())), framework


def test_every_tool_running_template_has_a_confirmed_call():
    assert set(_CONFIRMED_ASK_CALLS) == _TOOL_RUNNING_FRAMEWORKS


@pytest.mark.parametrize("framework", sorted(_CONFIRMED_ASK_CALLS))
def test_ask_makes_the_confirmed_model_call(framework):
    source = _render(framework)

    for fragment in _CONFIRMED_ASK_CALLS[framework]:
        assert fragment in source, fragment


@pytest.mark.parametrize("framework", sorted(_TOOL_RUNNING_FRAMEWORKS))
def test_init_writes_the_evaluator_into_the_entry_file(tmp_path, monkeypatch, framework):
    """Through the real CLI, not only the renderer."""
    target = _run_init(tmp_path, monkeypatch, framework, _MINIMAL_METADATA)
    source = (target / ADAPTER_TEMPLATES[framework][1]).read_text()

    ast.parse(source)
    assert "    eval_llm=eval_llm_from(ask, actions),\n" in source
