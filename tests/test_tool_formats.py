"""Tests for the multi-provider recall tool.

What actually matters here is not "the dicts look right" — it is the three
boundaries an envelope mistake silently crosses (anthropic / gemini / bedrock),
the single-source-of-truth property (one description, four envelopes, zero
drift), and the load-bearing sentences of the description itself, which are
what make a model call the tool at the right times.

The last class is the cross-build gate: it reads the TypeScript twin's SOURCE
and pins the tool name, description, parameter schema, and provider registry
equal across the two builds. Of those, only the registry had any cross-build
check at all before, and only in the TypeScript suite — the one CI skips when
the change is Python-only.
"""

import json
import pathlib
import re

from gjallar.tool_formats import (
    PARAMETERS_SCHEMA,
    PROVIDER_FORMATS,
    TOOL_DESCRIPTION,
    TOOL_NAME,
    Model,
    recall_tool,
    recall_tool_function,
    resolve_format,
)


class TestEnvelopeShapes:
    def test_openai_envelope(self):
        t = recall_tool("openai")
        assert t["type"] == "function"
        assert t["function"]["name"] == TOOL_NAME
        assert t["function"]["parameters"] is PARAMETERS_SCHEMA

    def test_anthropic_envelope(self):
        t = recall_tool("anthropic")
        assert t["input_schema"] is PARAMETERS_SCHEMA
        assert "type" not in t, "OpenAI's wrapper key would 400 at Anthropic"

    def test_gemini_envelope(self):
        t = recall_tool("gemini")
        decls = t["function_declarations"]
        assert len(decls) == 1 and decls[0]["parameters"] is PARAMETERS_SCHEMA

    def test_bedrock_envelope(self):
        t = recall_tool("bedrock")
        assert t["toolSpec"]["inputSchema"]["json"] is PARAMETERS_SCHEMA

    def test_openai_responses_envelope_is_flattened(self):
        """OpenAI's Responses API rejects the nested Chat Completions shape
        ("Missing required parameter: 'tools[0].name'") — the flattened family
        exists precisely so that 400 never happens."""
        t = recall_tool("responses")
        assert t["name"] == TOOL_NAME and t["parameters"] is PARAMETERS_SCHEMA
        assert "function" not in t

    def test_default_is_openai(self):
        """The default serves the majority: DeepSeek, Qwen, Groq ... all speak it."""
        assert recall_tool() == recall_tool("openai")


class TestSingleSourceOfTruth:
    """One tool, four envelopes — the content must be THE SAME OBJECT."""

    def test_every_envelope_shares_name_and_description(self):
        extracted = {
            "openai": lambda t: (t["function"]["name"], t["function"]["description"]),
            "anthropic": lambda t: (t["name"], t["description"]),
            "gemini": lambda t: (
                t["function_declarations"][0]["name"],
                t["function_declarations"][0]["description"],
            ),
            "bedrock": lambda t: (t["toolSpec"]["name"], t["toolSpec"]["description"]),
        }
        for family, get in extracted.items():
            name, desc = get(recall_tool(family))
            assert name == TOOL_NAME, family
            assert desc == TOOL_DESCRIPTION, family

    def test_description_keeps_its_load_bearing_sentences(self):
        """The negative guidance is what stops wasted calls; losing it in a
        rewrite would silently degrade every agent using the tool."""
        assert "Do NOT use it" in TOOL_DESCRIPTION
        assert "CURRENT conversation" in TOOL_DESCRIPTION
        # And the empty-result case, so models don't apologise for missing memory.
        assert "may be empty" in TOOL_DESCRIPTION


class TestProviderResolution:
    def test_every_registered_provider_resolves(self):
        for provider in PROVIDER_FORMATS:
            assert resolve_format(provider) in (
                "openai",
                "openai-responses",
                "anthropic",
                "gemini",
                "bedrock",
            )

    def test_user_named_providers_land_where_expected(self):
        """The providers from the original request, by name."""
        for p in ("deepseek", "openai", "qwen", "groq", "minimax", "kimi", "meta"):
            assert resolve_format(p) == "openai", p
        assert resolve_format("claude") == "anthropic"
        assert resolve_format("gemini") == "gemini"

    def test_model_names_resolve_too(self):
        cases = {
            "deepseek-chat": "openai",
            "gpt-4o": "openai",
            "qwen-max": "openai",
            "moonshot-v1-8k": "openai",
            "kimi-k2": "openai",
            "abab6.5s-chat": "openai",  # MiniMax's series name
            "llama-3.3-70b-versatile": "openai",
            "grok-2": "openai",
            "claude-opus-5": "anthropic",
            "gemini-2.0-flash": "gemini",
        }
        for model, family in cases.items():
            assert resolve_format(model) == family, model

    def test_case_insensitive(self):
        assert resolve_format("DeepSeek") == "openai"
        assert resolve_format("Claude") == "anthropic"

    def test_bedrock_model_ids_beat_vendor_prefix_sniffing(self):
        """THE trap: Bedrock ids embed the original vendor's name. Routing
        'anthropic.claude-...' to the Anthropic envelope would 400 at Bedrock."""
        for mid in (
            "anthropic.claude-3-5-sonnet-20240620-v1:0",
            "us.anthropic.claude-3-7-sonnet-20250219-v1:0",
            "meta.llama3-2-90b-instruct-v1:0",
            "us.deepseek.r1-v1:0",
            # Vendors AWS onboarded after the first roster — these previously
            # fell through to vendor-prefix sniffing (qwen. → openai envelope,
            # which Converse rejects) or raised outright.
            "qwen.qwen3-32b-v1:0",
            "minimax.m1-v1:0",
            "writer.palmyra-x5-v1:0",
            # GovCloud's hyphenated geo prefix.
            "us-gov.anthropic.claude-3-5-sonnet-20240620-v1:0",
        ):
            assert resolve_format(mid) == "bedrock", mid

    def test_unknown_target_fails_loudly_with_advice(self):
        """A wrong envelope fails LATER at the vendor as an opaque 400; an
        unknown name must fail HERE with the escape hatch spelled out."""
        try:
            resolve_format("totally-unknown-llm")
        except ValueError as e:
            assert "openai" in str(e).lower()
            assert "deepseek" in str(e)
        else:
            raise AssertionError("expected ValueError")


class TestExecutableFunction:
    def test_shape_frameworks_introspect(self):
        fn = recall_tool_function()
        assert fn.__name__ == TOOL_NAME
        assert fn.__doc__ and "current conversation" in fn.__doc__
        import inspect

        assert list(inspect.signature(fn).parameters) == ["query"]

    def test_degrades_to_a_sentence_outside_a_handler(self):
        """Frameworks call tools far from our error handling: outside an
        invocation the function must return model-actionable text, not raise."""
        out = recall_tool_function()("seating preference")
        assert isinstance(out, str) and "not available" in out

    def test_recall_failure_returns_text_not_exception(self, monkeypatch):
        from gjallar import history

        monkeypatch.setattr(history, "recall_available", lambda: True)

        def boom(q, **kw):
            raise RuntimeError("recall endpoint down")

        monkeypatch.setattr(history, "recall", boom)
        out = recall_tool_function()("anything")
        assert "failed" in out and "current conversation" in out


class TestHistoryNamespace:
    def test_reexported_where_developers_already_look(self):
        from gjallar import history

        assert history.recall_tool is recall_tool
        assert history.recall_tool_function is recall_tool_function


class TestModelEnum:
    """The importable face of the registry: gjallar.model.deepseek etc."""

    def test_enum_and_registry_can_never_drift(self):
        assert {m.value for m in Model} == set(PROVIDER_FORMATS)

    def test_enum_members_feed_recall_tool_directly(self):
        from gjallar.tool_formats import model

        assert recall_tool(model.deepseek)["type"] == "function"
        assert "input_schema" in recall_tool(model.claude)
        assert "functionDeclarations" not in recall_tool(model.gemini)  # py stays snake

    def test_hyphenated_keys_get_underscore_members(self):
        assert Model.azure_openai.value == "azure-openai"
        assert Model.openai_responses.value == "openai-responses"

    def test_top_level_import_surface(self):
        import gjallar

        assert gjallar.model is Model
        assert gjallar.model.kimi == "kimi"


# =============================================================================
# Cross-build parity — the tool content is ONE definition with two spellings
# =============================================================================

_TS_TWIN = pathlib.Path(__file__).resolve().parent.parent / "typescript" / "src" / "toolFormats.ts"


def _ts_source() -> str:
    assert _TS_TWIN.is_file(), f"TypeScript twin missing at {_TS_TWIN}"
    return _TS_TWIN.read_text(encoding="utf-8")


def _ts_joined_string(src: str, name: str) -> str:
    """Join a TypeScript ``"a" + "b"`` run into the string it evaluates to.

    Terminates on ``";`` rather than on a bare semicolon: the descriptions hold
    apostrophes and even an internal semicolon ("...memory; answer normally..."),
    but never a double quote, so quote-then-semicolon ends the run unambiguously.
    A miss raises instead of returning "" — a silent empty extraction is the one
    way this check could go green while proving nothing.
    """
    m = re.search(rf'\b{name} =([\s\S]*?";)', src)
    assert m, f"{name} not found in toolFormats.ts"
    parts = re.findall(r'"([^"]*)"', m.group(1))
    assert parts, f"{name} matched but held no string literals"
    return "".join(parts)


def _ts_schema_literal(src: str, name: str, substitutions: dict[str, str] | None = None) -> dict:
    """Normalise the TypeScript object literal ``name`` into the JSON it describes.

    ``substitutions`` maps an identifier the literal references to its string
    value; they go in AFTER the keys are quoted, so free prose is never rewritten.
    """
    m = re.search(rf"export const {name} = (\{{[\s\S]*?\n\}}) as const;", src)
    assert m, f"{name} not found in the TypeScript source"
    block = m.group(1)
    # TS permits the trailing comma JSON forbids.
    block = re.sub(r",(\s*[}\]])", r"\1", block)
    # Bare keys -> quoted. The lookbehind leaves an already-quoted key alone.
    block = re.sub(r'(?<!")\b(\w+):', r'"\1":', block)
    for identifier, value in (substitutions or {}).items():
        block = block.replace(identifier, json.dumps(value))
    # json.loads raising IS the guard: a mis-extraction fails loudly rather than
    # comparing two things that happen to both be empty.
    return json.loads(block)


def _ts_parameters_schema(src: str) -> dict:
    """The recall tool's schema as the TypeScript twin declares it."""
    return _ts_schema_literal(
        src,
        "PARAMETERS_SCHEMA",
        {"QUERY_DESCRIPTION": _ts_joined_string(src, "QUERY_DESCRIPTION")},
    )


def _ts_provider_formats(src: str) -> dict[str, str]:
    """Scan the TypeScript registry literal into the mapping it declares.

    Deliberately not a JSON round-trip like :func:`_ts_parameters_schema`: this
    literal is flat ``str -> str`` with no structure worth preserving, but it
    holds three things JSON rejects — bare keys (``openai:``) sitting beside
    quoted ones (``"azure-openai":``), several pairs to a line, and interleaved
    ``//`` comments. Normalising all that into JSON would take three rewrites
    to recover a mapping one pass of pair-matching reads directly.

    Comments are dropped before the scan so a future ``// note: "openai"`` can
    never be counted as an entry. Stripping to end-of-line is safe *here*
    precisely because every key and value in this registry is a bare provider
    slug — no ``//`` can occur inside one.
    """
    m = re.search(r"export const PROVIDER_FORMATS[^{]*\{([\s\S]*?)\n\};", src)
    assert m, "PROVIDER_FORMATS not found in toolFormats.ts"
    block = re.sub(r"//.*", "", m.group(1))
    return dict(re.findall(r'"?([\w.-]+)"?:\s*"([\w-]+)"', block))


class TestCrossBuildParity:
    """One tool, two languages — the model must see the SAME tool from both.

    This module's docstring promises the TypeScript twin stays in step and that
    "tests pin the invariants"; for the registry that was true, for the tool
    itself it was not. Each suite asserted only against its OWN constants, so a
    rename on either side left both suites green and shipped two different wire
    names to the two SDKs.

    Direction is deliberate. The mirror of this class lives in the TypeScript
    suite, but CI runs `npm test` only when `typescript/**` changes — a
    Python-only rename never triggers it. pytest runs on every push and PR with
    no path filter, so THIS side is what catches drift introduced from Python.
    """

    def test_tool_name_is_the_same_literal_in_both_builds(self):
        """The wire name developers branch on, and the name frameworks register
        when they ingest ``recall_tool_function()`` / ``recallToolFunction()``."""
        m = re.search(r'export const TOOL_NAME = "([^"]+)"', _ts_source())
        assert m, "TOOL_NAME not found in toolFormats.ts"
        assert m.group(1) == TOOL_NAME

    def test_tool_description_is_the_same_prose_in_both_builds(self):
        """The description is the load-bearing part — it decides when a model
        calls the tool. Each suite pins three phrases of its own copy; only this
        pins the two copies to each other, so a reword that keeps those phrases
        can no longer diverge silently."""
        assert _ts_joined_string(_ts_source(), "TOOL_DESCRIPTION") == TOOL_DESCRIPTION

    def test_parameter_schema_is_the_same_json_in_both_builds(self):
        """Envelopes legitimately differ (Python emits snake_case
        ``function_declarations`` for the Python google-genai SDK, TypeScript
        emits camelCase for the JS one), so whole-envelope equality would be the
        WRONG invariant. What both builds must hand the model identically is the
        schema embedded inside every envelope."""
        assert _ts_parameters_schema(_ts_source()) == PARAMETERS_SCHEMA

    def test_registry_maps_every_provider_the_same_way_in_both_builds(self):
        """Which envelope each provider gets — the lookup ``resolve_format()``
        consults before it ever falls back to sniffing a model name. A provider
        added, dropped, or remapped on one side alone ships an SDK that sends
        the wrong JSON shape, and the provider answers that with a 400.

        The class note above applies with full force here. The TypeScript suite
        has carried this same check for a while, but ``.gitlab-ci.yml`` gates
        ``npm:test`` on ``changes: [typescript/**/*, .gitlab-ci.yml]``, so the
        one commit shape it cannot see is exactly the one that touches only
        ``tool_formats.py``.
        """
        ts_registry = _ts_provider_formats(_ts_source())
        # Names the failure. A scan that silently matched nothing (or half the
        # block) would otherwise surface as a wall-of-keys diff indistinguishable
        # from real drift; this reports the scan itself as the broken thing.
        assert len(ts_registry) > 30, f"extraction found only {len(ts_registry)} entries"
        assert ts_registry == PROVIDER_FORMATS


class TestTheSecondToolIsPinnedAcrossBuildsToo:
    """``ask_for_detail`` (gjallar.needs) is the same tool from both SDKs."""

    def _ts_needs(self) -> str:
        from pathlib import Path

        return (Path(__file__).resolve().parents[1] / "typescript" / "src" / "needs.ts").read_text()

    def test_name(self):
        from gjallar.needs import NEED_INPUT_TOOL_NAME

        m = re.search(r'export const NEED_INPUT_TOOL_NAME = "([^"]+)"', self._ts_needs())
        assert m and m.group(1) == NEED_INPUT_TOOL_NAME

    def test_gemini_need_uses_json_schema_without_dropping_runtime_constraints(self):
        from gjallar.needs import NEED_INPUT_PARAMETERS_SCHEMA
        from gjallar.tool_formats import need_input_tool_spec

        declaration = need_input_tool_spec("gemini")["function_declarations"][0]
        assert declaration["parameters_json_schema"] is NEED_INPUT_PARAMETERS_SCHEMA
        assert "parameters" not in declaration
        # Recall's existing Schema envelope is unchanged.
        assert "parameters" in recall_tool("gemini")["function_declarations"][0]

    def test_description(self):
        from gjallar.needs import NEED_INPUT_TOOL_DESCRIPTION

        assert (
            _ts_joined_string(self._ts_needs(), "NEED_INPUT_TOOL_DESCRIPTION")
            == NEED_INPUT_TOOL_DESCRIPTION
        )

    def test_schema_fields_and_requirements(self):
        from gjallar.needs import NEED_INPUT_PARAMETERS_SCHEMA

        ts = self._ts_needs()
        for prop in NEED_INPUT_PARAMETERS_SCHEMA["properties"]:
            assert re.search(rf"^\s+{prop}: \{{", ts, re.M), prop
        for prop, spec in NEED_INPUT_PARAMETERS_SCHEMA["properties"].items():
            assert spec["description"] in ts, f"{prop} description differs"
        assert 'required: ["field", "question"]' in ts

    def test_schema_is_the_same_json_in_both_builds(self):
        """Names and descriptions alone would let a type or a bound drift: a
        ``multiple`` typed ``boolean`` on one side and ``string`` on the other."""
        from gjallar.needs import NEED_INPUT_PARAMETERS_SCHEMA

        ts = _ts_schema_literal(self._ts_needs(), "NEED_INPUT_PARAMETERS_SCHEMA")
        assert ts == NEED_INPUT_PARAMETERS_SCHEMA
        assert NEED_INPUT_PARAMETERS_SCHEMA["properties"]["multiple"]["type"] == "boolean"
