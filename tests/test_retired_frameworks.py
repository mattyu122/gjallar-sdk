"""Retired ``--framework`` keys answer with their own explanation.

``http`` went in 0.9.0; ``openai-assistants`` went because OpenAI shut the
Assistants API down on 2026-08-26. The messages live in
``gjallar._retired_frameworks``, and a retired key must reach its message
through the real argparse parser: the ``http`` message was unreachable while
``--framework`` carried argparse ``choices``, and a test that called the
validator directly could not see that.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from gjallar import cli
from gjallar._adapter_blocks import _AGENT_IMPORT_FALLBACK_BLOCKS
from gjallar._init_templates import FRAMEWORK_ENV_KEYS
from gjallar._retired_frameworks import (
    ASSISTANTS_API_SHUTDOWN,
    ASSISTANTS_MIGRATION_URL,
    RETIRED_FRAMEWORKS,
    assistants_api_error,
    assistants_api_warning,
    retired_framework_error,
)
from gjallar.adapters import ADAPTER_TEMPLATES, SUPPORTED_FRAMEWORKS
from gjallar.project_detection import AssistantsApiScan


def _stripped_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines()]


def _message(key: str, command: str = "gjallar init") -> list[str]:
    return _stripped_lines("\n".join(retired_framework_error(key, command=command)))


def _init(tmp_path: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    """Run ``gjallar init`` exactly as an operator would, argparse included."""
    return subprocess.run(
        [sys.executable, "-m", "gjallar", "init", "--name", "Probe", "--dry-run", *argv],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )


def test_table_names_both_retired_keys():
    assert frozenset({"http", "openai-assistants"}) == RETIRED_FRAMEWORKS


def test_http_message_points_at_the_real_guide():
    lines = _message("http")
    assert "error: --framework http was removed in 0.9.0." in lines
    assert "Full migration guide: docs/protocols/GJALLAR-migration-http-shim.md" in lines


def test_openai_assistants_message_gives_the_way_forward():
    lines = _message("openai-assistants")
    assert any(ASSISTANTS_API_SHUTDOWN in line for line in lines)
    assert 'my_agent = Agent(name="support", prompt={"id": "pmpt_..."})' in lines
    assert "gjallar init --framework openai-agents" in lines
    assert "gjallar init --framework openai" in lines
    assert "gjallar init --framework custom" in lines
    assert f"OpenAI's migration guide: {ASSISTANTS_MIGRATION_URL}" in lines


def test_retired_message_uses_the_callers_command():
    lines = _message("openai-assistants", command="python -m gjallar init")
    assert "python -m gjallar init --framework openai-agents" in lines


def test_assistants_error_lists_sites_then_summarises():
    scan = AssistantsApiScan(
        sites=tuple((f"app/m{i}.py", i) for i in range(1, 13)),
        truncated=True,
    )
    lines = _stripped_lines("\n".join(assistants_api_error(scan)))
    assert "app/m1.py:1" in lines
    assert "app/m10.py:10" in lines
    assert "app/m11.py:11" not in lines
    assert "... and 2 more" in lines
    assert any("stopped after" in line for line in lines)
    assert "gjallar init --framework openai-agents" in lines
    assert "--framework <key> to choose a template yourself." in lines


def test_assistants_warning_names_each_site():
    scan = AssistantsApiScan(sites=(("old.py", 3),))
    lines = _stripped_lines("\n".join(assistants_api_warning(scan)))
    assert "old.py:3" in lines
    assert any(ASSISTANTS_API_SHUTDOWN in line for line in lines)


def test_http_message_reaches_the_operator_through_argparse(tmp_path):
    result = _init(tmp_path, "--framework", "http")
    assert result.returncode == 1, result.stderr
    assert "invalid choice" not in result.stderr
    assert "removed in 0.9.0" in result.stdout
    assert "docs/protocols/GJALLAR-migration-http-shim.md" in result.stdout
    assert list(tmp_path.iterdir()) == []


def test_openai_assistants_flag_explains_the_shutdown(tmp_path):
    result = _init(tmp_path, "--framework", "openai-assistants")
    assert result.returncode == 1, result.stderr
    lines = _stripped_lines(result.stdout)
    assert any(ASSISTANTS_API_SHUTDOWN in line for line in lines)
    assert "gjallar init --framework openai-agents" in lines
    assert f"OpenAI's migration guide: {ASSISTANTS_MIGRATION_URL}" in lines
    assert list(tmp_path.iterdir()) == []


def test_retired_keys_are_matched_case_insensitively(capsys):
    assert cli._validate_framework_flag("OpenAI-Assistants") == 1
    assert ASSISTANTS_API_SHUTDOWN in capsys.readouterr().out


def test_unknown_key_still_gets_the_generic_line(capsys):
    assert cli._validate_framework_flag("nope") == 1
    assert "unknown framework 'nope'" in capsys.readouterr().out


@pytest.mark.parametrize("key", sorted(RETIRED_FRAMEWORKS))
def test_retired_key_is_offered_nowhere(key):
    assert key not in SUPPORTED_FRAMEWORKS
    assert key not in ADAPTER_TEMPLATES
    assert key not in _AGENT_IMPORT_FALLBACK_BLOCKS
    assert key not in FRAMEWORK_ENV_KEYS


@pytest.mark.parametrize("key", ["openai-assistants", "http", "not-a-framework"])
def test_a_refused_framework_leaves_no_directory_behind(tmp_path, key):
    result = _init(tmp_path, "--framework", key, "--force-new")
    assert result.returncode == 1, result.stderr
    assert list(tmp_path.iterdir()) == []
