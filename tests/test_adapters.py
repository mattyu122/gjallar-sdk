"""Tests for the adapter templates behind ``gjallar init``.

The templates in ``adapters.py`` are rendered with ``str.format()`` to produce
the ``gjallar_deploy.py`` a developer receives. The caller passes Python source
literals (via ``repr()``) rather than raw values, so an operator-supplied name,
description or system prompt can never break out of its string literal.

These tests pin four invariants:
  1. Every template accepts the placeholders the renderer supplies.
  2. Rendered output is syntactically valid Python — even for adversarial
     values containing quotes, newlines, and backslashes.
  3. No template passes ``system=`` to ``serve()`` / ``define_agent()``, which
     do not accept it.
  4. The provider-backed targets (``SYSTEM_PROMPT_FRAMEWORKS``: anthropic,
     openai, openrouter) — whose generated file IS the agent — render a
     ``system=`` prompt onto their ``claude()`` / ``openai()`` brain, and no
     other target does.
  5. ``render_adapter_source`` — the one render path the CLI takes —
     produces exactly what the templates produce by hand.
"""

from __future__ import annotations

import ast
import re

import pytest

from gjallar.adapters import (
    ADAPTER_TEMPLATES,
    CHOOSE_ONLY_FRAMEWORKS,
    SUPPORTED_FRAMEWORKS,
    SYSTEM_PROMPT_FRAMEWORKS,
    render_actions_literal,
    render_adapter_source,
    render_system_kwarg,
    slugify,
)
from gjallar.cli import _render_agent_import_block

# The llm.py helper each provider-backed template calls to build its brain.
_BRAIN_OF = {"anthropic": "claude", "openai": "openai", "openrouter": "openai"}

# ``system_block`` is referenced only by the openrouter template, but the
# renderer supplies it to every template (``str.format`` ignores an unused
# kwarg), so the tests render the same way the CLI does.
_SYSTEM_BLOCK = render_system_kwarg(None, "Test Agent")


@pytest.mark.parametrize("framework", sorted(SUPPORTED_FRAMEWORKS))
def test_template_has_required_placeholders(framework):
    """Every template must accept the placeholders the renderer provides."""
    template, _, _ = ADAPTER_TEMPLATES[framework]
    required = [
        "{name}",
        "{description}",
        "{industry}",
        "{actions_block}",
        "{agent_import_block}",
    ]
    for placeholder in required:
        assert placeholder in template, f"Template for {framework} missing {placeholder}"


def _render(framework: str, *, system_block: str | None = None) -> str:
    """Render one template the way ``cmd_init`` renders it."""
    template, _, _ = ADAPTER_TEMPLATES[framework]
    return template.format(
        name=repr("Test Agent"),
        name_slug="test-agent",
        description=repr("Test."),
        industry=repr("general"),
        actions_block=render_actions_literal(["a", "b"]),
        agent_import_block="from agent import root_agent as my_agent  # noqa",
        system_block=_SYSTEM_BLOCK if system_block is None else system_block,
    )


@pytest.mark.parametrize("framework", sorted(SUPPORTED_FRAMEWORKS))
def test_template_never_passes_system_to_the_gjallar_builder(framework):
    """Regression: neither ``serve()`` nor ``define_agent()`` accepts a
    ``system=`` kwarg. A template that passes one renders to a file that
    crashes at import with ``TypeError: got an unexpected keyword argument
    'system'``.

    Before 0.7.0a2 every framework template emitted ``system={system},`` into
    the builder call and every operator hit that TypeError on their first
    ``python gjallar_deploy.py``. Pin the fix at the level that actually
    matters: parse the rendered file and check the builder call's keywords,
    rather than banning the substring ``system=`` file-wide.

    The substring ban was the original form of this test. It had to go once
    ``--system`` started rendering a real prompt, because ``system=`` is
    legitimate on the openrouter template's ``openai(...)`` brain — which is
    an LLM helper, not a Gjallar builder, and does accept it. The AST check
    below is strictly stronger: it would have caught the 0.7.0a1 bug too, and
    it also catches a ``system`` smuggled in via ``**{...}`` spelling that a
    substring search would miss.
    """
    template, _, _ = ADAPTER_TEMPLATES[framework]
    assert "{system}" not in template, (
        f"Template for {framework} still has the bare {{system}} placeholder. "
        f"The renderer supplies {{system_block}}, not {{system}}."
    )
    tree = ast.parse(_render(framework))
    builders = {"serve", "define_agent", "build_agent"}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        fname = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
        if fname not in builders:
            continue
        kwargs = {kw.arg for kw in node.keywords}
        assert "system" not in kwargs, (
            f"Template for {framework} passes system= to {fname}(), which "
            f"does not accept it. The system prompt belongs on the brain "
            f"helper (claude()/openai()), never on the builder."
        )
        assert None not in kwargs, (
            f"Template for {framework} splats **kwargs into {fname}(), which "
            f"defeats this check. Render explicit keywords."
        )


def _brain_call(source: str, fn_name: str) -> ast.Call:
    tree = ast.parse(source)
    return next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == fn_name
    )


def test_system_prompt_frameworks_are_exactly_the_provider_backed_choose_only_keys():
    assert {"anthropic", "openai", "openrouter"} == SYSTEM_PROMPT_FRAMEWORKS
    assert SYSTEM_PROMPT_FRAMEWORKS < CHOOSE_ONLY_FRAMEWORKS
    assert set(SUPPORTED_FRAMEWORKS) >= CHOOSE_ONLY_FRAMEWORKS


@pytest.mark.parametrize("framework", sorted(SYSTEM_PROMPT_FRAMEWORKS))
def test_provider_backed_template_renders_the_system_prompt_on_the_brain(framework):
    """These targets' generated file IS the agent, so they are the targets
    whose ``system=`` gjallar owns.

    Without this, an operator publishes the llm helper's stock default — "You
    are a helpful agent on the Gjallar network" — as the entire personality of
    a product they are claiming is theirs.
    """
    brain = _brain_call(_render(framework), _BRAIN_OF[framework])
    kwargs = {kw.arg: kw.value for kw in brain.keywords}
    assert "system" in kwargs, (
        f"{framework} must render system= onto its {_BRAIN_OF[framework]}() "
        f"brain; without it the published agent ships the SDK's stock persona."
    )
    value = kwargs["system"]
    assert isinstance(value, ast.Constant) and isinstance(value.value, str)
    assert value.value.startswith("TODO:"), (
        "With no --system given, the placeholder must announce itself as a "
        "TODO value the operator still owes — the same convention "
        "`gjallar init` uses."
    )


@pytest.mark.parametrize("framework", sorted(SYSTEM_PROMPT_FRAMEWORKS))
def test_provider_backed_system_prompt_carries_an_operator_supplied_value(framework):
    """A ``--system`` value reaches the file verbatim, as an inert literal."""
    block = render_system_kwarg("You book tables. Never quote prices.", "Bella")
    brain = _brain_call(_render(framework, system_block=block), _BRAIN_OF[framework])
    system = next(kw.value for kw in brain.keywords if kw.arg == "system")
    assert system.value == "You book tables. Never quote prices."


def _without_ask(source: str) -> str:
    """The file minus ``ask()``, whose ``system`` is Gjallar's evaluation prompt.

    ``eval_llm_from`` passes that prompt in; it is not a personality the file
    gives the agent, which is what the system-prompt guard looks for.
    """
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == "ask":
            return source.replace(ast.get_source_segment(source, node), "")
    return source


@pytest.mark.parametrize("framework", sorted(set(SUPPORTED_FRAMEWORKS) - SYSTEM_PROMPT_FRAMEWORKS))
def test_wrapping_templates_render_no_system_prompt(framework):
    """Every other template forwards to an agent the operator already configured.

    A system prompt written here would be dead text at best and a silent
    override of their own configuration at worst, so no template outside
    ``SYSTEM_PROMPT_FRAMEWORKS`` may render one — even though the renderer
    hands every template the same ``system_block``. ``ask()`` is exempt: the
    ``system`` it hands its model is Gjallar's evaluation prompt.
    """
    assert "system=" not in _without_ask(_render(framework)), (
        f"{framework} rendered a system= kwarg. Only the provider-backed "
        f"templates, whose generated file is the whole agent, may carry one."
    )


@pytest.mark.parametrize(
    ("framework", "env_key"),
    [
        ("anthropic", "ANTHROPIC_API_KEY"),
        ("openai", "OPENAI_API_KEY"),
        ("openrouter", "OPENROUTER_API_KEY"),
    ],
)
def test_provider_backed_template_reads_its_key_from_env_and_declares_no_pip_deps(
    framework,
    env_key,
):
    """The brain is gjallar's own httpx-based helper. The key comes from the
    environment, and a non-empty deps tuple would make init append a package
    the generated file never imports."""
    src = _render(framework)
    assert f'os.environ["{env_key}"]' in src
    brain = _brain_call(src, _BRAIN_OF[framework])
    assert brain.func.id == _BRAIN_OF[framework]
    assert "brain=handler" in src
    _template, filename, extra_deps = ADAPTER_TEMPLATES[framework]
    assert filename == "gjallar_deploy.py"
    assert extra_deps == ()


def test_render_adapter_source_is_the_manual_render():
    """The CLI calls this; it must be exactly the template rendered with
    repr()-ed values, the slug, the actions block, the real import block and
    the system block."""
    for framework in ("custom", "anthropic"):
        expected = ADAPTER_TEMPLATES[framework][0].format(
            name=repr("Bella Italia"),
            name_slug="bella-italia",
            description=repr("Books tables."),
            industry=repr("restaurant"),
            actions_block=render_actions_literal(["reservations", "menu"]),
            agent_import_block=_render_agent_import_block(framework),
            system_block=render_system_kwarg(None, "Bella Italia"),
        )
        rendered = render_adapter_source(
            framework,
            name="Bella Italia",
            description="Books tables.",
            capabilities=["reservations", "menu"],
            industry="restaurant",
            system_prompt=None,
        )
        assert rendered == expected, framework
        ast.parse(rendered)


def test_render_adapter_source_empty_capabilities_use_the_placeholder_action():
    src = render_adapter_source(
        "custom",
        name="X",
        description="d",
        capabilities=[],
        industry="general",
        system_prompt=None,
    )
    assert "id='your_capability_id'" in src
    ast.parse(src)


def test_slugify_normalizes_name():
    assert slugify("Bella Italia") == "bella-italia"
    assert slugify("Mario's Barbershop!") == "mario-s-barbershop"
    assert slugify("") == "agent"


@pytest.mark.parametrize("framework", sorted(SUPPORTED_FRAMEWORKS))
def test_template_renders_to_valid_python(framework):
    """Render each template with realistic LLM-style values and confirm valid Python."""
    template, _, _ = ADAPTER_TEMPLATES[framework]
    rendered = template.format(
        name=repr("Sakura Sushi Ginza"),
        name_slug="sakura-sushi-ginza",
        description=repr(
            "Japanese omakase restaurant.\nMulti-line. With \"quotes\" and 'apostrophes'."
        ),
        industry=repr("restaurant"),
        actions_block=render_actions_literal(
            [
                "takes reservations",
                "looks up menu and pricing",
            ]
        ),
        agent_import_block="from agent import root_agent as my_agent  # noqa",
        system_block=_SYSTEM_BLOCK,
    )
    # Crucial: rendered file must be syntactically valid Python.
    ast.parse(rendered)


@pytest.mark.parametrize("framework", sorted(SUPPORTED_FRAMEWORKS))
def test_template_serve_kwargs_match_runtime_signature(framework):
    """End-to-end regression: every kwarg the rendered ``serve()`` call uses
    must be in the live ``serve()`` signature. This catches template/runtime
    drift like the 0.7.0a1 ``system=`` bug (where templates emitted a kwarg
    serve() didn't accept).

    Parse the rendered file, find the top-level ``serve(...)`` call, collect
    its kwargs, and assert each one exists as a parameter on the imported
    ``serve`` function. Caught here, missed by the syntactic-validity test
    above (Python parses unknown kwargs fine; only runtime call rejects).
    """
    import inspect

    from gjallar import define_agent as live_define_agent

    template, _, _ = ADAPTER_TEMPLATES[framework]
    rendered = template.format(
        name=repr("Test Agent"),
        name_slug="test-agent",
        description=repr("Test."),
        industry=repr("general"),
        actions_block=render_actions_literal(["a", "b"]),
        agent_import_block="from agent import root_agent as my_agent  # noqa",
        system_block=_SYSTEM_BLOCK,
    )
    tree = ast.parse(rendered)

    # Walk for the top-level ``define_agent(...)`` call.
    call = None
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "define_agent"
        ):
            call = node
            break
    assert call is not None, f"No define_agent(...) call in {framework} template"

    rendered_kwargs = {kw.arg for kw in call.keywords if kw.arg}
    # Explicit params only (drop the VAR_KEYWORD **kwargs) so a typo'd kwarg is
    # still caught rather than silently swallowed by the forwarding **kwargs.
    live_params = {
        n
        for n, p in inspect.signature(live_define_agent).parameters.items()
        if p.kind is not inspect.Parameter.VAR_KEYWORD
    }

    unknown = rendered_kwargs - live_params
    assert not unknown, (
        f"Template for {framework} renders define_agent() with kwargs "
        f"{sorted(unknown)} that are not explicit params. "
        f"Live params: {sorted(live_params)}"
    )


@pytest.mark.parametrize("framework", sorted(SUPPORTED_FRAMEWORKS))
def test_template_stays_minimal_no_optional_kwargs_hint(framework):
    """Wrap templates must emit ONLY the 5 required serve() kwargs:
    ``name``, ``description``, ``industry``, ``capabilities``, ``handler``.

    Rich card metadata (tags, location, languages, pricing_model,
    provider, version) is collected at REGISTRATION time via
    the Gjallar console, not at deploy time in Python. Embedding hints
    or TODOs for those fields in the template defeats the App Store-
    style "submit binary, fill listing later" UX and forces operators
    to make metadata decisions before they've even registered.

    Anti-regression: do NOT add an optional-kwargs hint block to the
    adapter templates without a strong product reason (e.g., a kwarg that
    MUST be set at deploy time, not registration time). See the design
    note at the top of ``adapters.py``.

    ONE documented exception, and it is exactly the "strong product reason"
    the paragraph above anticipates: per-capability ``Action(tags=...)``.
    Agent-level ``tags`` are listing metadata an operator can fill in later
    in the console. Capability tags are not — the registry embeds each
    capability as "name. description. tags" and builds that string from the
    card the agent itself serves (``registration.py`` reads
    ``card_data["capabilities"]`` and nothing else), so a capability tag
    that is not in the deploy file does not exist anywhere. Deploy time is
    the only time. The check below therefore bans ``tags`` as a
    define_agent() keyword and bans commented tags= lines outright, while
    the promoted first Action carries its live ``tags=`` legally.

    A second exception (0.31.0), in exactly one form: every template whose
    handler runs tools passes ``eval_llm=eval_llm_from(ask, actions)``, so
    Gjallar's "can you do this?" question never reaches those tools. It is
    code, not listing metadata, and nothing but the deploy file can set it.
    test_scaffold.py pins which templates carry it; any other ``eval_llm=``
    here — a commented hint, a TODO value — is still a leak.
    """
    template, _, _ = ADAPTER_TEMPLATES[framework]
    rendered = template.format(
        name=repr("Agent"),
        name_slug="agent",
        description=repr("desc"),
        industry=repr("general"),
        actions_block=render_actions_literal(["a"]),
        agent_import_block="from agent import root_agent as my_agent  # noqa",
        system_block=_SYSTEM_BLOCK,
    )
    # None of the optional kwargs should appear (commented OR uncommented)
    # in the rendered template body. We check both forms to catch a
    # future "let's just comment them out" regression.
    agent_level_kwargs = (
        "location=",
        "languages=",
        "pricing_model=",
        "provider=",
        "version=",
        "eval_llm=",
    )
    # Strip the docstring (it legitimately mentions these names in prose).
    # Templates start with a ``"""docstring"""`` block; anything after
    # the closing triple-quote is code we care about.
    body = rendered.split('"""', 2)[-1].replace("    eval_llm=eval_llm_from(ask, actions),\n", "")
    for kw in agent_level_kwargs:
        # A whole keyword name only: openai-agents' ``model_provider=`` is not
        # the agent-level ``provider=``.
        assert not re.search(rf"(?<![\w.]){re.escape(kw)}", body), (
            f"Wrap template for {framework} leaked optional kwarg {kw!r} "
            f"into the rendered body. Rich metadata belongs in the "
            f"console UI at registration time, not in the deploy file. "
            f"See design note in adapters.py."
        )

    # ``tags=`` is banned as an agent-level kwarg but REQUIRED on the promoted
    # per-capability ``Action`` — the registry embeds "name. description. tags"
    # from the card the agent serves, so capability tags exist only if they are
    # in this file. The first capability renders as a LIVE Action (TS
    # parity), so a blanket "no tags= anywhere" scan is wrong. Two rules
    # replace it:
    #   1. the define_agent(...) call itself takes no ``tags`` keyword
    #      (agent-level tags are console-time metadata), and
    #   2. no COMMENTED tags= line may sit anywhere — the old guard existed
    #      to catch a "let's just comment them out" smuggle that a later
    #      contributor uncomments, and ast.parse cannot see comments, so
    #      that half stays a line scan.
    tree = ast.parse(rendered)
    define_agent_calls = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        kwargs = {kw.arg for kw in node.keywords if kw.arg}
        if node.func.id == "define_agent":
            define_agent_calls += 1
            assert "tags" not in kwargs, (
                f"Wrap template for {framework} put tags= in the live "
                f"define_agent() call. Agent-level tags are console-time "
                f"metadata."
            )
    # Fail closed: if the call shape ever changes (renamed import, attribute
    # call), this guard must break loudly rather than pass vacuously.
    assert define_agent_calls >= 1, (
        f"Wrap template for {framework} has no top-level define_agent(...) "
        f"Name call — the tags guard did not actually run."
    )
    for line in body.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#") and "tags=" in stripped:
            raise AssertionError(
                f"Wrap template for {framework} carries a commented tags= "
                f"line — a smuggle waiting to be uncommented: {line!r}"
            )


@pytest.mark.parametrize("framework", sorted(SUPPORTED_FRAMEWORKS))
def test_template_handles_adversarial_strings(framework):
    """repr() rendering should defend against quote/newline/backslash payloads.

    The adversarial values below try to break out of the string literal
    using stray quotes, parentheses, and backslashes. If rendering used
    naive escaping (e.g. ``str.replace('"', '\\"')``) instead of ``repr()``,
    these would produce invalid Python or — worse — change the module's
    runtime behavior. With ``repr()`` they are inert string literals.
    """
    template, _, _ = ADAPTER_TEMPLATES[framework]
    rendered = template.format(
        name=repr('Evil"); print("escaped"); name=("oops'),
        name_slug="adversarial",
        description=repr('triple-"""quoted\nstring\\\\with backslashes'),
        industry=repr("normal"),
        actions_block=render_actions_literal(["benign cap", 'evil"); import os; ("']),
        agent_import_block="from agent import root_agent as my_agent  # noqa",
        system_block=_SYSTEM_BLOCK,
    )
    # Should parse cleanly without executing any injected code.
    parsed = ast.parse(rendered)
    assert parsed is not None


# ---------------------------------------------------------------------------
# First-capability promotion — parity with the TypeScript build
# ---------------------------------------------------------------------------


def test_render_actions_literal_promotes_first_capability():
    """The first id becomes a full ``Action``; the rest stay strings.

    Parity with TS ``renderActions``. The promoted Action carries description
    and tags TODOs — those are what the registry embeds, so they decide
    whether this agent is ever matched to a customer's question. The
    ``probe=Probe(...)`` block that used to be emitted here went with
    ``Probe`` in 0.20.0.
    """
    block = render_actions_literal(["reservations", "menu"])
    assert "TODO (2 of 2)" in block
    assert "Action(" in block
    assert "id='reservations'" in block or 'id="reservations"' in block
    assert "description=" in block
    assert "tags=" in block
    # The un-promoted capability survives as a bare string with its own nudge.
    assert "'menu'" in block and "grow into an Action" in block
    # The block must be valid as a module-level statement.
    ast.parse(block)


def test_render_actions_literal_emits_no_probe_scaffold():
    """The generated file lands in the operator's own repo.

    Emitting a probe there wrote an unsatisfiable TODO into their source for
    the sole purpose of making ``publish`` refuse until they edited it — a
    gate that inconvenienced honest operators and stopped nobody, since the
    operator wrote the answer key too.
    """
    block = render_actions_literal(["reservations", "menu"])
    assert "Probe" not in block
    assert "probe=" not in block
    assert "expect=" not in block


def test_render_actions_literal_executes_to_a_live_action():
    """EXECUTE the block against the real Action — do not just parse it.

    String-presence checks pass even when the whole Action is commented back
    out (every marker string survives inside a comment), and ``ast.parse``
    cannot see a stale kwarg — the repo's own history has one: the old
    commented example carried ``behavior=``, dropped in 0.10, and nothing
    noticed because nothing executed it. This test is the guard for both:
    a regression to the commented form leaves ``actions`` without a live
    Action, and a kwarg rename on Action raises right here instead of at
    import time in every operator's generated file.
    """
    from gjallar import Action

    namespace: dict = {"Action": Action}
    exec(render_actions_literal(["reservations", "menu"]), namespace)

    actions = namespace["actions"]
    assert isinstance(actions[0], Action), (
        "first capability did not execute to a live Action — regressed to "
        "the commented-example form?"
    )
    assert actions[0].id == "reservations"
    assert actions[0].description, "promoted Action lost its description TODO"
    assert actions[0].tags, "promoted Action lost its tags TODO"
    assert actions[1] == "menu"


def test_render_actions_literal_empty_uses_placeholder():
    """No declared capabilities still yields one Action to edit."""
    block = render_actions_literal([])
    assert "your_capability_id" in block
    ast.parse(block)


def test_render_actions_literal_survives_adversarial_ids():
    """Ids are repr()-rendered, so hostile strings stay inert literals."""
    block = render_actions_literal(['evil"); import os; ("', "ok_id"])
    ast.parse(block)


@pytest.mark.parametrize("framework", sorted(SUPPORTED_FRAMEWORKS))
def test_template_imports_action(framework):
    """The live promoted Action needs its name imported in every template.

    Checked on the parsed import rather than a substring: the provider-backed
    templates also import ``claude`` / ``openai`` from gjallar, and isort
    puts those between ``Action`` and ``define_agent``.
    """
    imported = {
        alias.name
        for node in ast.walk(ast.parse(_render(framework)))
        if isinstance(node, ast.ImportFrom) and node.module == "gjallar"
        for alias in node.names
    }
    assert {"Action", "define_agent"} <= imported, (
        f"Template for {framework} does not import Action and define_agent "
        f"from gjallar for the promoted first capability; got {sorted(imported)}."
    )


@pytest.mark.parametrize("framework", sorted(SUPPORTED_FRAMEWORKS))
def test_template_does_not_import_probe(framework):
    """No template may import a name the package no longer exports — that is
    an ImportError in the operator's generated file, on their first run."""
    template, _, _ = ADAPTER_TEMPLATES[framework]
    assert "Probe" not in template, f"Template for {framework} still mentions Probe"
