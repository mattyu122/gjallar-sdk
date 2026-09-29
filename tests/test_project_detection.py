"""Tests for ``gjallar init`` framework auto-detection.

Covers three layers:

1. ``project_detection.detect_frameworks`` — the pure function that inspects
   manifests + imports and returns a list of matched framework names.
2. ``project_detection.detect_adk_handler_shape`` — secondary discriminator
   that runs after a google-adk match to pick between the Agent-wrap
   template and the callable-passthrough template.
3. ``cli.cmd_init`` — the CLI integration that consumes both detection
   results, falls back to ``custom`` on no match, refuses to guess on
   ambiguity, and prints the override hint.
"""

from __future__ import annotations

from gjallar import cli
from gjallar.adapters import CHOOSE_ONLY_FRAMEWORKS, SUPPORTED_FRAMEWORKS
from gjallar.project_detection import (
    _DETECTORS,
    AssistantsApiScan,
    detect_adk_handler_shape,
    detect_frameworks,
    find_assistants_api_calls,
)

# ---------------------------------------------------------------------------
# detect_frameworks — pure function tests
# ---------------------------------------------------------------------------


def test_detect_google_adk_from_requirements(tmp_path):
    (tmp_path / "requirements.txt").write_text("google-adk>=0.2.0\nfastapi==0.110\n")
    assert detect_frameworks(tmp_path) == ["google-adk"]


def test_detect_google_adk_from_import(tmp_path):
    (tmp_path / "agent.py").write_text("from google.adk.agents import LlmAgent\n")
    assert detect_frameworks(tmp_path) == ["google-adk"]


def test_detect_langgraph_from_pyproject_pep621(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nversion = "0.1"\ndependencies = ["langgraph>=0.2", "httpx"]\n'
    )
    assert detect_frameworks(tmp_path) == ["langgraph"]


def test_detect_langgraph_from_pyproject_poetry(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.poetry]\nname = "x"\n'
        "[tool.poetry.dependencies]\n"
        'python = "^3.11"\nlanggraph = "^0.2"\n'
    )
    assert detect_frameworks(tmp_path) == ["langgraph"]


def test_detect_crewai_from_setup_py(tmp_path):
    (tmp_path / "setup.py").write_text(
        "from setuptools import setup\n"
        "setup(name='x', install_requires=['crewai>=0.30', 'requests'])\n"
    )
    assert detect_frameworks(tmp_path) == ["crewai"]


def test_detect_crewai_from_pipfile(tmp_path):
    (tmp_path / "Pipfile").write_text('[packages]\ncrewai = "*"\nrequests = "*"\n')
    assert detect_frameworks(tmp_path) == ["crewai"]


def test_assistants_api_usage_is_no_longer_a_framework(tmp_path):
    """OpenAI shut the Assistants API down on 2026-08-26, so ``beta.threads``
    usage marks code to report as dead, not a template to pick."""
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    (tmp_path / "assistant.py").write_text(
        "from openai import AsyncOpenAI\n"
        "client = AsyncOpenAI()\n"
        "thread = await client.beta.threads.create()\n"
    )
    assert detect_frameworks(tmp_path) == []
    assert find_assistants_api_calls(tmp_path) == AssistantsApiScan(sites=(("assistant.py", 3),))


def test_assistants_api_scan_needs_the_openai_dependency(tmp_path):
    (tmp_path / "notes.py").write_text("client.beta.threads.create()\n")
    assert find_assistants_api_calls(tmp_path) == AssistantsApiScan()


def test_assistants_api_scan_skips_comment_lines(tmp_path):
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    (tmp_path / "agent.py").write_text(
        "# we used to call client.beta.threads.create() here\n"
        "client.chat.completions.create(model='gpt-4o-mini', messages=[])\n"
    )
    assert find_assistants_api_calls(tmp_path).sites == ()


def test_assistants_api_scan_says_when_the_file_budget_ran_out(tmp_path, monkeypatch):
    monkeypatch.setattr("gjallar.project_detection._MAX_PY_FILES", 2)
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("x = 1\n")
    assert find_assistants_api_calls(tmp_path).truncated is True


def test_assistants_api_scan_counts_lines_like_an_editor(tmp_path):
    """A form feed is a line break to ``str.splitlines`` but not to an editor."""
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    (tmp_path / "a.py").write_text("x = 1\n\x0c\nclient.beta.threads.create()\n")
    assert find_assistants_api_calls(tmp_path).sites == (("a.py", 3),)


def test_assistants_api_scan_reports_nested_paths_and_beta_assistants(tmp_path):
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    nested = tmp_path / "app" / "agents"
    nested.mkdir(parents=True)
    (nested / "support.py").write_text("x = 1\nbot = client.beta.assistants.create(model='m')\n")
    assert find_assistants_api_calls(tmp_path).sites == (("app/agents/support.py", 2),)


def test_bedrock_requires_agent_runtime_usage(tmp_path):
    """``boto3`` alone is too broad — any AWS code would mis-template. Confirm
    the bedrock-agent-runtime client is used."""
    (tmp_path / "requirements.txt").write_text("boto3>=1.34\n")
    (tmp_path / "agent.py").write_text("import boto3\nclient = boto3.client('s3')\n")
    assert detect_frameworks(tmp_path) == []


def test_bedrock_detected_when_agent_runtime_client_used(tmp_path):
    (tmp_path / "requirements.txt").write_text("boto3>=1.34\n")
    (tmp_path / "agent.py").write_text(
        "import boto3\nclient = boto3.client('bedrock-agent-runtime', region_name='us-east-1')\n"
    )
    assert detect_frameworks(tmp_path) == ["bedrock"]


def test_returns_empty_for_unknown_framework_project(tmp_path):
    (tmp_path / "requirements.txt").write_text("flask==3.0\nredis==5.0\n")
    (tmp_path / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\n")
    assert detect_frameworks(tmp_path) == []


def test_returns_empty_for_truly_empty_project(tmp_path):
    assert detect_frameworks(tmp_path) == []


def test_ambiguous_project_returns_all_matches(tmp_path):
    """A monorepo with multiple frameworks should return all of them so
    the CLI can surface the ambiguity to the user."""
    (tmp_path / "requirements.txt").write_text("google-adk>=0.2\ncrewai>=0.30\n")
    assert set(detect_frameworks(tmp_path)) == {"google-adk", "crewai"}


# ---------------------------------------------------------------------------
# choose-only frameworks are never detected
# ---------------------------------------------------------------------------
#
# ``anthropic``, ``openai``, ``openrouter`` and ``custom`` are model providers
# or blank slates, not project shapes. A LangGraph agent that happens to call
# OpenAI would otherwise degrade from a clean single-framework match into a
# spurious "multiple frameworks detected" error the moment the table grew an
# ``openai`` key.


def test_no_detector_targets_a_choose_only_framework():
    detector_names = {name for name, _ in _DETECTORS}
    assert detector_names.isdisjoint(CHOOSE_ONLY_FRAMEWORKS), (
        f"detectors exist for choose-only keys: {sorted(detector_names & CHOOSE_ONLY_FRAMEWORKS)}"
    )
    assert set(SUPPORTED_FRAMEWORKS) >= CHOOSE_ONLY_FRAMEWORKS
    assert {"anthropic", "openai", "openrouter", "custom"} <= CHOOSE_ONLY_FRAMEWORKS


def test_every_detector_names_a_registry_key():
    """``cmd_init`` looks a detected key up in ADAPTER_TEMPLATES, so a detector
    whose key left the registry would crash ``gjallar init`` with KeyError."""
    assert {name for name, _ in _DETECTORS} <= set(SUPPORTED_FRAMEWORKS)


def test_openai_and_anthropic_deps_do_not_make_a_langgraph_project_ambiguous(tmp_path):
    """The ``openai`` table key must not turn a plain ``openai`` dependency
    into a second detected framework."""
    (tmp_path / "requirements.txt").write_text("langgraph>=0.2\nopenai>=1.50\nanthropic>=0.40\n")
    (tmp_path / "graph.py").write_text(
        "from langgraph.graph import StateGraph\nfrom openai import OpenAI\nimport anthropic\n"
    )
    assert detect_frameworks(tmp_path) == ["langgraph"]


def test_openai_and_anthropic_deps_alone_detect_nothing(tmp_path):
    (tmp_path / "requirements.txt").write_text("openai>=1.50\nanthropic>=0.40\n")
    (tmp_path / "bot.py").write_text("from openai import OpenAI\nimport anthropic\n")
    assert detect_frameworks(tmp_path) == []


def test_skips_vendored_directories(tmp_path):
    """Detection must NOT trip on imports living inside .venv, node_modules,
    __pycache__, etc. — otherwise every project with any venv would falsely
    detect every framework."""
    venv_pkg = tmp_path / ".venv" / "lib" / "site-packages" / "crewai"
    venv_pkg.mkdir(parents=True)
    (venv_pkg / "__init__.py").write_text("from crewai import Crew\n")
    # No real user code, no manifest mentioning crewai.
    assert detect_frameworks(tmp_path) == []


def test_handles_malformed_pyproject_gracefully(tmp_path):
    """A pyproject.toml with bad syntax must not raise — detection falls
    through to the next signal source."""
    (tmp_path / "pyproject.toml").write_text("this is not :: valid toml [[[\n")
    (tmp_path / "requirements.txt").write_text("langgraph>=0.2\n")
    assert detect_frameworks(tmp_path) == ["langgraph"]


def test_skip_dirs_are_pruned_not_just_filtered(tmp_path):
    """Detection must NEVER descend into _SKIP_DIRS — not just filter their
    contents after the fact. We verify this by creating an absurd number of
    .py files inside .venv and asserting detection completes near-instantly.

    Pre-fix, ``Path.rglob`` walked into .venv lazily but still enumerated
    every file there. The current implementation uses ``os.walk`` with
    in-place ``dirnames[:] =`` pruning so we never enter skip dirs at all.
    """
    import time

    fake_venv = tmp_path / ".venv" / "lib" / "site-packages"
    fake_venv.mkdir(parents=True)
    # 2000 fake site-packages files. If we recurse into .venv we walk all of
    # these. With pruning we visit zero. 2000 is small enough to keep CI
    # fast even on the slow path, large enough to expose the difference.
    for i in range(2000):
        (fake_venv / f"mod_{i}.py").write_text("from crewai import Crew\n")
    (tmp_path / "agent.py").write_text("import google.adk\n")

    t0 = time.monotonic()
    result = detect_frameworks(tmp_path)
    elapsed = time.monotonic() - t0

    assert result == ["google-adk"], (
        f"vendored .venv content must not influence detection (got {result})"
    )
    # Generous bound — even on a slow CI box the pruning path should finish
    # in tens of ms. 2s catches a regression to rglob-style full traversal.
    assert elapsed < 2.0, f"detection took {elapsed:.2f}s — skip-dir pruning regressed?"


def test_handles_comments_and_pip_directives_in_requirements(tmp_path):
    (tmp_path / "requirements.txt").write_text(
        "# pinned for prod\n"
        "-r base.txt\n"
        "--extra-index-url https://pypi.example.com/\n"
        "\n"
        "google-adk>=0.2.0  # ADK pin\n"
    )
    assert detect_frameworks(tmp_path) == ["google-adk"]


# ---------------------------------------------------------------------------
# M1 — monorepo / nested-manifest discovery
# ---------------------------------------------------------------------------


def test_detect_from_nested_manifest_one_level_deep(tmp_path):
    """A monorepo with apps/voyager/requirements.txt invoked from the root
    should still find the dep — depth-1 manifest scanning."""
    (tmp_path / "apps" / "voyager").mkdir(parents=True)
    (tmp_path / "apps" / "voyager" / "requirements.txt").write_text("google-adk>=0.2.0\n")
    assert detect_frameworks(tmp_path) == ["google-adk"]


def test_detect_from_nested_manifest_two_levels_deep(tmp_path):
    (tmp_path / "services" / "agents" / "voyager").mkdir(parents=True)
    (tmp_path / "services" / "agents" / "voyager" / "pyproject.toml").write_text(
        '[project]\nname = "voyager"\nversion = "0.1"\ndependencies = ["langgraph>=0.2"]\n'
    )
    assert detect_frameworks(tmp_path) == ["langgraph"]


def test_does_not_descend_into_skip_dirs_for_manifests(tmp_path):
    """A pyproject.toml inside .venv (typical site-packages layout) must
    NOT contribute to detection — otherwise every project with a venv
    would detect every framework that happens to be installed."""
    vendored = tmp_path / ".venv" / "lib" / "site-packages" / "some_pkg"
    vendored.mkdir(parents=True)
    (vendored / "pyproject.toml").write_text(
        '[project]\nname = "spurious"\ndependencies = ["crewai>=0.30", "langgraph>=0.2"]\n'
    )
    # No user-level manifest mentions any framework.
    assert detect_frameworks(tmp_path) == []


# ---------------------------------------------------------------------------
# M2 — requirements*.txt variants
# ---------------------------------------------------------------------------


def test_detect_from_requirements_dev(tmp_path):
    (tmp_path / "requirements-dev.txt").write_text("crewai>=0.30\n")
    assert detect_frameworks(tmp_path) == ["crewai"]


def test_detect_from_requirements_prod_underscore(tmp_path):
    (tmp_path / "requirements_prod.txt").write_text("langgraph>=0.2\n")
    assert detect_frameworks(tmp_path) == ["langgraph"]


def test_multiple_requirements_files_union(tmp_path):
    """A project with split requirements (base + dev + prod) should union
    them — the framework can live in any one of them."""
    (tmp_path / "requirements.txt").write_text("httpx\n")
    (tmp_path / "requirements-dev.txt").write_text("pytest\n")
    (tmp_path / "requirements-prod.txt").write_text("google-adk>=0.2.0\n")
    assert detect_frameworks(tmp_path) == ["google-adk"]


# ---------------------------------------------------------------------------
# M3 — lockfile parsing
# ---------------------------------------------------------------------------


def test_detect_from_poetry_lock(tmp_path):
    """poetry.lock is the most accurate dep source — should be parsed."""
    (tmp_path / "poetry.lock").write_text(
        "[[package]]\n"
        'name = "crewai"\n'
        'version = "0.30.0"\n'
        'description = "Multi-agent framework"\n'
        "\n"
        "[[package]]\n"
        'name = "httpx"\n'
        'version = "0.28.0"\n'
    )
    assert detect_frameworks(tmp_path) == ["crewai"]


def test_detect_from_uv_lock(tmp_path):
    """uv.lock uses the same [[package]] schema as poetry.lock."""
    (tmp_path / "uv.lock").write_text('[[package]]\nname = "langgraph"\nversion = "0.2.0"\n')
    assert detect_frameworks(tmp_path) == ["langgraph"]


# ---------------------------------------------------------------------------
# M4 — import-line regex (no false-positive on prose / commented imports)
# ---------------------------------------------------------------------------


def test_does_not_false_positive_on_commented_import(tmp_path):
    """A commented-out import must NOT trigger detection. Pre-fix the
    substring matcher matched on the text inside the comment."""
    (tmp_path / "agent.py").write_text(
        "# from google.adk.agents import LlmAgent  # disabled for now\n"
        "from anthropic import Anthropic\n"
    )
    assert detect_frameworks(tmp_path) == []


def test_does_not_false_positive_on_prose_in_docstring(tmp_path):
    """Module-level docstrings or comments mentioning a framework name
    must not detect it. Pre-fix this false-positived because substring
    matching ignored line context."""
    (tmp_path / "README_NOTES.py").write_text(
        '"""Notes on what we considered.\n'
        "\n"
        "We evaluated crewai but ultimately went with our own coordinator.\n"
        '"""\n'
        "x = 1\n"
    )
    assert detect_frameworks(tmp_path) == []


def test_does_not_false_positive_on_string_error_message(tmp_path):
    (tmp_path / "errors.py").write_text('ERROR_MSG = "import crewai not allowed in this layer"\n')
    assert detect_frameworks(tmp_path) == []


def test_detects_indented_import(tmp_path):
    """Imports inside functions / conditional blocks must still be detected."""
    (tmp_path / "agent.py").write_text(
        "def make_agent():\n    from google.adk.agents import LlmAgent\n    return LlmAgent()\n"
    )
    assert detect_frameworks(tmp_path) == ["google-adk"]


def test_bedrock_only_detected_when_agent_runtime_in_string_literal(tmp_path):
    """bedrock-agent-runtime should match when used as a boto3.client arg,
    not when it appears in prose."""
    (tmp_path / "notes.py").write_text(
        '"""We migrated off bedrock-agent-runtime last quarter."""\n'
    )
    (tmp_path / "requirements.txt").write_text("boto3>=1.34\n")
    assert detect_frameworks(tmp_path) == []


# ---------------------------------------------------------------------------
# L3 — streaming / early-exit
# ---------------------------------------------------------------------------


def test_deps_only_detection_skips_source_pass(tmp_path):
    """When every detector fires on deps alone, source files should not
    be read at all. Verified by putting a poison .py file that WOULD fire
    a detector if it were read — and asserting we get only the deps-based
    detections."""
    (tmp_path / "requirements.txt").write_text(
        "google-adk>=0.2\nlanggraph>=0.2\ncrewai>=0.30\nopenai>=1.50\nboto3>=1.34\n"
    )
    # Source has bedrock-agent-runtime usage, which the bedrock detector needs
    # on top of the boto3 dep. The beta.threads line fires no detector any
    # more: OpenAI shut the Assistants API down (find_assistants_api_calls).
    (tmp_path / "extra.py").write_text(
        "client.beta.threads.create()\nboto3.client('bedrock-agent-runtime')\n"
    )
    result = detect_frameworks(tmp_path)
    assert set(result) == {
        "google-adk",
        "langgraph",
        "crewai",
        "bedrock",
    }


def test_streaming_stops_early_once_all_detectors_fired(tmp_path):
    """Smoke test that the early-exit path doesn't break detection
    correctness. Create many .py files but put detectable imports in
    the first one — every later file is irrelevant."""
    (tmp_path / "first.py").write_text("from google.adk.agents import LlmAgent\n")
    for i in range(50):
        (tmp_path / f"filler_{i}.py").write_text(
            f"# placeholder file {i} with no framework imports\nx = 1\n"
        )
    assert detect_frameworks(tmp_path) == ["google-adk"]


# ---------------------------------------------------------------------------
# cli.cmd_init — auto-detect integration
# ---------------------------------------------------------------------------


def _args(**kw):
    """Build a fake argparse.Namespace for cmd_init."""
    defaults = dict(
        framework=None,  # ← auto-detect path
        name="Test Agent",
        description="Does things",
        capabilities="things",
        out=None,
        force=False,
        dir=None,
        force_new=False,
        provider=None,
    )
    defaults.update(kw)

    class _NS:
        pass

    ns = _NS()
    for k, v in defaults.items():
        setattr(ns, k, v)
    return ns


def test_cmd_init_auto_detects_google_adk(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("google-adk>=0.2.0\n")
    assert cli.cmd_init(_args()) == 0
    text = (tmp_path / "gjallar_deploy.py").read_text()
    assert "google.adk.runners" in text
    # The first capability ships as a full Action with description/tags TODOs
    # (TS parity) — those are what the registry embeds, so they are what
    # decides whether this agent is ever found.
    assert "TODO (2 of 2)" in text
    assert "description=" in text
    assert "tags=" in text
    out = capsys.readouterr().out
    assert "detected: google-adk" in out
    assert "override with:" in out


def test_cmd_init_auto_detects_crewai(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "agent.py").write_text("from crewai import Crew\n")
    assert cli.cmd_init(_args()) == 0
    assert "crewai" in (tmp_path / "gjallar_deploy.py").read_text().lower()
    assert "detected: crewai" in capsys.readouterr().out


def test_scaffold_asks_for_the_framework_when_nothing_is_detected(tmp_path, monkeypatch, capsys):
    """Behaviour change: the second scaffolder printed "no framework
    auto-detected, using 'custom'" and wrote the blank-slate template. The
    merged command asks,
    so an operator with no framework still picks their brain instead of
    silently getting a stub. `--framework` skips the prompt entirely, which
    is what CI and the parity tests use.
    """
    monkeypatch.chdir(tmp_path)
    # No deps, no source — pure empty project, so detection finds nothing.
    answers = iter(["MyAgent", "custom"])
    asked: list[str] = []

    def fake_input(prompt: str = "") -> str:
        asked.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

    assert cli.cmd_init(_args(name=None, framework=None)) == 0

    assert any("Framework" in q for q in asked), (
        f"the operator should be asked which framework, not guessed for: {asked}"
    )
    text = (tmp_path / "gjallar_deploy.py").read_text()
    # CUSTOM_TEMPLATE has this exact placeholder string.
    assert "TODO: replace with your agent invocation" in text


def test_cmd_init_refuses_to_guess_on_ambiguous_detection(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("google-adk>=0.2\nlanggraph>=0.2\n")
    assert cli.cmd_init(_args()) == 1
    # No file should have been written when we refuse to pick.
    assert not (tmp_path / "gjallar_deploy.py").exists()
    out = capsys.readouterr().out
    assert "multiple frameworks detected" in out
    assert "google-adk" in out and "langgraph" in out


def test_cmd_init_refuses_when_the_only_agent_is_the_assistants_api(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    (tmp_path / "assistant.py").write_text(
        "from openai import AsyncOpenAI\n"
        "client = AsyncOpenAI()\n"
        "thread = await client.beta.threads.create()\n"
    )
    assert cli.cmd_init(_args()) == 1
    assert not (tmp_path / "gjallar_deploy.py").exists()
    out = capsys.readouterr().out
    assert "assistant.py:3" in out
    assert "2026-08-26" in out
    assert "gjallar init --framework openai-agents" in out


def test_cmd_init_wraps_the_live_framework_and_warns_about_dead_calls(
    tmp_path, monkeypatch, capsys
):
    """Half-migrated: an Agents SDK agent beside leftover Assistants calls.
    Before this change both detectors fired, and the ambiguity error offered
    the dead key as a choice."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("openai>=1.50\nopenai-agents>=0.2\n")
    (tmp_path / "old_assistant.py").write_text("client.beta.threads.create()\n")
    assert cli.cmd_init(_args()) == 0
    assert "Runner.run" in (tmp_path / "gjallar_deploy.py").read_text()
    out = capsys.readouterr().out
    assert "detected: openai-agents" in out
    assert "old_assistant.py:1" in out
    assert "multiple frameworks detected" not in out


def test_cmd_init_explicit_framework_skips_the_assistants_scan(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    (tmp_path / "assistant.py").write_text("client.beta.threads.create()\n")
    assert cli.cmd_init(_args(framework="custom")) == 0
    assert (tmp_path / "gjallar_deploy.py").exists()
    assert "assistant.py:1" not in capsys.readouterr().out


def test_cmd_init_does_not_report_multiple_frameworks_for_an_openai_dependency(
    tmp_path, monkeypatch, capsys
):
    """Regression for the ``openai`` / ``anthropic`` table entries: a project
    whose only real framework is LangGraph and which also lists ``openai`` in
    its requirements must scaffold as langgraph, not stop on an ambiguity
    error."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("langgraph>=0.2\nopenai>=1.50\n")
    assert cli.cmd_init(_args()) == 0
    out = capsys.readouterr().out
    assert "multiple frameworks detected" not in out
    assert "detected: langgraph" in out
    assert "langgraph" in (tmp_path / "gjallar_deploy.py").read_text().lower()


def test_cmd_init_explicit_flag_overrides_detection(tmp_path, monkeypatch, capsys):
    """voyager's case — google.adk is installed, but the user wants 'custom'
    for cold-start control. --framework custom must win over detection."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("google-adk>=0.2.0\n")
    assert cli.cmd_init(_args(framework="custom")) == 0
    text = (tmp_path / "gjallar_deploy.py").read_text()
    # Custom template — should NOT contain ADK Runner code
    assert "google.adk.runners" not in text
    assert "TODO: replace with your agent invocation" in text
    # And we should NOT print a "detected" line when the flag was explicit
    out = capsys.readouterr().out
    framework_lines = [
        ln for ln in out.splitlines() if "detected:" in ln and "Python project detected" not in ln
    ]
    assert framework_lines == [], framework_lines


def test_cmd_init_explicit_flag_still_rejects_unknown_framework(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_init(_args(framework="bogus")) == 1
    assert "unknown framework" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# detect_adk_handler_shape — pure function tests
# ---------------------------------------------------------------------------
#
# Distinguishes between the two valid Google ADK project shapes:
#   - "agent": module-level Agent / LlmAgent / SequentialAgent instance
#              → use GOOGLE_ADK_TEMPLATE (Runner-wrap)
#   - "callable": top-level def handler(, no module-level Agent
#                 → use GOOGLE_ADK_HANDLER_TEMPLATE (passthrough)
#   - "unknown": neither shape detected → caller defaults to "agent"


def test_adk_shape_agent_when_module_level_llm_agent(tmp_path):
    """Standard ADK project: root_agent = LlmAgent(...) at module level."""
    (tmp_path / "agent.py").write_text(
        "from google.adk.agents import LlmAgent\n"
        "\n"
        "root_agent = LlmAgent(name='x', model='gemini-2.0-flash')\n"
    )
    assert detect_adk_handler_shape(tmp_path) == "agent"


def test_adk_shape_agent_when_module_level_sequential_agent(tmp_path):
    """ADK's other Agent classes (Sequential / Parallel / Loop) match too."""
    (tmp_path / "agent.py").write_text(
        "from google.adk.agents import SequentialAgent\n"
        "\n"
        "pipeline = SequentialAgent(sub_agents=[...])\n"
    )
    assert detect_adk_handler_shape(tmp_path) == "agent"


def test_adk_shape_callable_when_voyager_pattern(tmp_path):
    """Voyager pattern: top-level def handler, ADK wrapped inside a factory.

    The LlmAgent constructor is INDENTED (inside _ensure_runner), so it
    must not match the module-level Agent regex. Only the top-level
    `def handler(` should match — yielding "callable" shape.
    """
    (tmp_path / "agent.py").write_text(
        "from google.adk.agents import LlmAgent\n"
        "from google.adk.runners import Runner\n"
        "\n"
        "_runner = None\n"
        "\n"
        "def _ensure_runner():\n"
        "    global _runner\n"
        "    if _runner is None:\n"
        "        llm_agent = LlmAgent(name='x')\n"
        "        _runner = Runner(agent=llm_agent)\n"
        "    return _runner\n"
        "\n"
        "def handler(message: str) -> str:\n"
        "    return _ensure_runner().invoke(message)\n"
    )
    assert detect_adk_handler_shape(tmp_path) == "callable"


def test_adk_shape_callable_when_async_handler(tmp_path):
    """async def handler also matches the callable shape."""
    (tmp_path / "agent.py").write_text(
        "from google.adk.agents import LlmAgent\n"
        "\n"
        "async def handler(message: str) -> str:\n"
        "    return 'ok'\n"
    )
    assert detect_adk_handler_shape(tmp_path) == "callable"


def test_adk_shape_agent_wins_when_both_present(tmp_path):
    """If both signals fire, prefer "agent" — the Runner-wrap template
    handles intermixed projects correctly; the passthrough template
    would skip the Agent setup."""
    (tmp_path / "agent.py").write_text(
        "from google.adk.agents import LlmAgent\n"
        "\n"
        "root_agent = LlmAgent(name='x')\n"
        "\n"
        "def handler(message: str) -> str:\n"
        "    return 'ok'\n"
    )
    assert detect_adk_handler_shape(tmp_path) == "agent"


def test_adk_shape_unknown_on_empty_project(tmp_path):
    assert detect_adk_handler_shape(tmp_path) == "unknown"


def test_adk_shape_unknown_when_indented_def_handler(tmp_path):
    """Indented def handler (inside a class or function) must not match —
    the regex anchors to start-of-line."""
    (tmp_path / "agent.py").write_text(
        "from google.adk.agents import LlmAgent\n"
        "\n"
        "class MyClass:\n"
        "    def handler(self, message: str) -> str:\n"
        "        return 'ok'\n"
    )
    # No module-level Agent, no module-level def handler → unknown.
    assert detect_adk_handler_shape(tmp_path) == "unknown"


def test_adk_shape_unknown_when_indented_agent_assignment(tmp_path):
    """An Agent instance inside a function (factory pattern) must not
    match the module-level regex."""
    (tmp_path / "agent.py").write_text(
        "from google.adk.agents import LlmAgent\n"
        "\n"
        "def make_agent():\n"
        "    agent = LlmAgent(name='x')\n"
        "    return agent\n"
    )
    # No module-level Agent, no module-level def handler → unknown.
    assert detect_adk_handler_shape(tmp_path) == "unknown"


def test_detect_workspace_subprojects_on_real_monorepo_shape(tmp_path):
    """Workspace detection: a parent dir with two agent subprojects (each
    using a different framework) must be detected as a workspace, with
    each subproject labeled with its framework.

    This is the exact scenario the operator hit in `deploy_agents/` —
    multiple agent subdirs each using different frameworks, leading to
    a misleading "multiple frameworks detected: X, Y" error from the
    top-level scan.

    Anti-regression: do NOT remove ``detect_workspace_subprojects`` or
    the call site in ``_resolve_framework`` without a replacement
    "you're in a workspace" disambiguation path.
    """
    from gjallar.project_detection import detect_workspace_subprojects

    # Build a fake workspace: two agent subdirs each with a different
    # framework's manifest at its top.
    (tmp_path / "voyager").mkdir()
    (tmp_path / "voyager" / "pyproject.toml").write_text(
        '[project]\nname = "voyager"\ndependencies = ["google-adk>=1.0"]\n'
    )
    (tmp_path / "hermes").mkdir()
    (tmp_path / "hermes" / "requirements.txt").write_text("langgraph>=0.2\n")

    subprojects = detect_workspace_subprojects(tmp_path)
    names = {name for name, _ in subprojects}
    assert names == {"voyager", "hermes"}

    by_name = dict(subprojects)
    assert "google-adk" in by_name["voyager"]
    assert "langgraph" in by_name["hermes"]


def test_detect_workspace_subprojects_returns_empty_for_single_project(tmp_path):
    """A single agent project (no agent-shaped subdirs) returns []. The
    workspace error must NOT fire in this case — the operator IS in the
    right place.
    """
    from gjallar.project_detection import detect_workspace_subprojects

    # Single project: pyproject + main.py at the top level.
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "single"\ndependencies = ["google-adk>=1.0"]\n'
    )
    (tmp_path / "main.py").write_text("# agent code")

    subprojects = detect_workspace_subprojects(tmp_path)
    # No agent-shaped subdirectories → empty list → CLI won't trigger
    # the workspace error.
    assert subprojects == []


def test_detect_workspace_subprojects_skips_hidden_and_vendored_dirs(tmp_path):
    """Hidden dirs (``.venv``, ``.git``) and vendored dirs
    (``node_modules``, ``__pycache__``) must never appear as candidate
    agent subprojects. A workspace with two real agent dirs PLUS a
    ``.venv`` must still report exactly 2 subprojects.
    """
    from gjallar.project_detection import detect_workspace_subprojects

    (tmp_path / "voyager").mkdir()
    (tmp_path / "voyager" / "pyproject.toml").write_text(
        '[project]\nname = "voyager"\ndependencies = ["google-adk>=1.0"]\n'
    )
    (tmp_path / "hermes").mkdir()
    (tmp_path / "hermes" / "requirements.txt").write_text("langgraph>=0.2\n")
    # Distractors that must be filtered out.
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "pyproject.toml").write_text("# vendored")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "pyproject.toml").write_text("# vendored")
    (tmp_path / "__pycache__").mkdir()

    subprojects = detect_workspace_subprojects(tmp_path)
    names = {name for name, _ in subprojects}
    assert names == {"voyager", "hermes"}


def test_detect_workspace_subprojects_skips_non_agent_subdirs(tmp_path):
    """Subdirs without any agent marker file (``scripts/``, ``docs/``,
    ``tests/`` without code) must NOT be counted as subprojects.
    """
    from gjallar.project_detection import detect_workspace_subprojects

    (tmp_path / "voyager").mkdir()
    (tmp_path / "voyager" / "pyproject.toml").write_text(
        '[project]\nname = "voyager"\ndependencies = ["google-adk>=1.0"]\n'
    )
    # Looks like a workspace child but has no agent markers — should
    # be skipped.
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "deploy.sh").write_text("#!/bin/bash\n")

    subprojects = detect_workspace_subprojects(tmp_path)
    # Only voyager qualifies; only 1 subproject → CLI won't trigger
    # the workspace error (threshold is ≥ 2).
    assert [name for name, _ in subprojects] == ["voyager"]


def test_adk_shape_unknown_when_non_adk_class_ends_in_agent(tmp_path):
    """M2 regression: ``foo = MyServiceAgent(...)`` is NOT an ADK class
    just because the identifier ends in ``Agent``. The narrowed regex
    must NOT match arbitrary "...Agent" class names — only the explicit
    ADK allowlist (Agent, LlmAgent, SequentialAgent, ParallelAgent,
    LoopAgent).

    Anti-regression: do NOT widen the regex back to ``[A-Za-z_]\\w*Agent``
    without a replacement disambiguation mechanism. Mis-detecting an
    unrelated class causes a wrong-template scaffold that crashes at
    import time.
    """
    (tmp_path / "agent.py").write_text(
        "from my_company.services import ServiceAgent\n"
        "from my_company.users import UserAgent\n"
        "\n"
        "service = ServiceAgent(api_key='x')\n"
        "user = UserAgent(id='u1')\n"
        "\n"
        "def handler(message: str) -> str:\n"
        "    return service.handle(message)\n"
    )
    # Neither ServiceAgent nor UserAgent is in the ADK allowlist.
    # The top-level def handler IS module-level → "callable" shape.
    assert detect_adk_handler_shape(tmp_path) == "callable"


# ---------------------------------------------------------------------------
# Auto-detection end-to-end: shape feeds template choice
# ---------------------------------------------------------------------------


def test_cmd_init_auto_detects_google_adk_handler_for_voyager_shape(tmp_path, monkeypatch, capsys):
    """End-to-end Voyager regression: auto-detection picks
    google-adk-handler when the project exports a callable but no
    module-level Agent. The generated file should NOT contain
    `Runner(agent=...)` (which would crash) — it should just pass
    the imported callable to serve(handler=...)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("google-adk>=0.2.0\n")
    (tmp_path / "agent.py").write_text(
        "from google.adk.agents import LlmAgent\n"
        "\n"
        "def _ensure_runner():\n"
        "    llm_agent = LlmAgent(name='x')\n"
        "    return llm_agent\n"
        "\n"
        "def handler(message: str) -> str:\n"
        "    return 'ok'\n"
    )
    assert cli.cmd_init(_args()) == 0
    text = (tmp_path / "gjallar_deploy.py").read_text()
    # The Voyager-breaking line: should NOT be present.
    assert "Runner(" not in text, "google-adk-handler template must not build a second Runner"
    # The passthrough should be there.
    assert "brain=my_agent" in text
    out = capsys.readouterr().out
    assert "detected: google-adk-handler" in out


def test_cmd_init_auto_detects_google_adk_for_standard_shape(tmp_path, monkeypatch, capsys):
    """When the project HAS a module-level Agent, auto-detection picks
    plain google-adk (Runner-wrap template), not the handler variant."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("google-adk>=0.2.0\n")
    (tmp_path / "agent.py").write_text(
        "from google.adk.agents import LlmAgent\n"
        "\n"
        "root_agent = LlmAgent(name='x', model='gemini-2.0-flash')\n"
    )
    assert cli.cmd_init(_args()) == 0
    text = (tmp_path / "gjallar_deploy.py").read_text()
    assert "google.adk.runners" in text  # Runner-wrap template
    assert "_runner = Runner(" in text
    out = capsys.readouterr().out
    # Look at the specific "detected:" line, not the override-hint
    # line (which always lists every supported framework).
    detection_line = next(
        (
            line
            for line in out.splitlines()
            if "detected:" in line and "Python project detected" not in line
        ),
        "",
    )
    assert "detected: google-adk" in detection_line
    assert "google-adk-handler" not in detection_line


def test_cmd_init_explicit_google_adk_handler_flag_works(tmp_path, monkeypatch):
    """Explicit --framework google-adk-handler works even with no source code."""
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_init(_args(framework="google-adk-handler")) == 0
    text = (tmp_path / "gjallar_deploy.py").read_text()
    assert "Runner(" not in text
    assert "brain=my_agent" in text
