"""Tests for adapter templates (Phase 2 Day 1: industry + system placeholders).

The adapter templates in ``adapters.py`` are rendered with ``str.format()``
to produce ``gjallar_deploy.py`` files for users wrapping an existing
agent. Phase 2 adds two more placeholders (``industry`` and ``system``)
on top of the existing ``name``/``description``/``capabilities`` slots,
and switches the rendering convention so the caller passes Python source
literals (via ``repr()``) rather than raw values — that way an LLM-produced
string can never break the rendered file with stray quotes or newlines.

These tests pin both invariants:
  1. Every template accepts the 6 placeholders the renderer supplies.
  2. After rendering, the output is syntactically valid Python — even for
     adversarial values containing quotes, newlines, and backslashes.
"""

from __future__ import annotations

import ast

import pytest

from gjallar.adapters import ADAPTER_TEMPLATES, SUPPORTED_FRAMEWORKS


@pytest.mark.parametrize("framework", sorted(SUPPORTED_FRAMEWORKS))
def test_template_has_required_placeholders(framework):
    """Every template must accept the placeholders the renderer provides."""
    template, _, _ = ADAPTER_TEMPLATES[framework]
    required = [
        "{name}",
        "{description}",
        "{industry}",
        "{capabilities}",
        "{agent_import_block}",
    ]
    for placeholder in required:
        assert placeholder in template, (
            f"Template for {framework} missing {placeholder}"
        )


@pytest.mark.parametrize("framework", sorted(SUPPORTED_FRAMEWORKS))
def test_template_omits_system_placeholder(framework):
    """Regression: ``serve()`` at simple.py:212 does NOT accept a ``system=``
    kwarg. Templates that emit one render to a file that crashes at import
    with ``TypeError: serve() got an unexpected keyword argument 'system'``.

    Before 0.7.0a2 every framework template emitted ``system={system},`` —
    every wrap user hit the TypeError on first ``python gjallar_deploy.py``.
    Pin the fix.
    """
    template, _, _ = ADAPTER_TEMPLATES[framework]
    assert "{system}" not in template, (
        f"Template for {framework} still has the {{system}} placeholder. "
        f"serve() does not accept system=; rendering with system= will "
        f"crash the generated file."
    )
    assert "system=" not in template, (
        f"Template for {framework} still emits a system= kwarg literal. "
        f"serve() does not accept system=."
    )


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
        capabilities=repr(
            [
                "takes reservations",
                "looks up menu and pricing",
            ]
        ),
        agent_import_block="from agent import root_agent as my_agent  # noqa",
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
        capabilities=repr(["a", "b"]),
        agent_import_block="from agent import root_agent as my_agent  # noqa",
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
    provider, version, eval_llm) is collected at REGISTRATION time via
    the Gjallar console, not at deploy time in Python. Embedding hints
    or TODOs for those fields in the template defeats the App Store-
    style "submit binary, fill listing later" UX and forces operators
    to make metadata decisions before they've even registered.

    Anti-regression: do NOT add an optional-kwargs hint block to the
    wrap templates without a strong product reason (e.g., a kwarg that
    MUST be set at deploy time, not registration time). See the design
    note at the top of ``adapters.py``.
    """
    template, _, _ = ADAPTER_TEMPLATES[framework]
    rendered = template.format(
        name=repr("Agent"),
        name_slug="agent",
        description=repr("desc"),
        industry=repr("general"),
        capabilities=repr(["a"]),
        agent_import_block="from agent import root_agent as my_agent  # noqa",
    )
    # None of the optional kwargs should appear (commented OR uncommented)
    # in the rendered template body. We check both forms to catch a
    # future "let's just comment them out" regression.
    optional_kwargs = (
        "tags=", "location=", "languages=",
        "pricing_model=", "provider=", "version=", "eval_llm=",
    )
    # Strip the docstring (it legitimately mentions these names in prose).
    # Templates start with a ``"""docstring"""`` block; anything after
    # the closing triple-quote is code we care about.
    body = rendered.split('"""', 2)[-1]
    for kw in optional_kwargs:
        assert kw not in body, (
            f"Wrap template for {framework} leaked optional kwarg {kw!r} "
            f"into the rendered body. Rich metadata belongs in the "
            f"console UI at registration time, not in the deploy file. "
            f"See design note in adapters.py."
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
        capabilities=repr(["benign cap"]),
        agent_import_block="from agent import root_agent as my_agent  # noqa",
    )
    # Should parse cleanly without executing any injected code.
    parsed = ast.parse(rendered)
    assert parsed is not None
