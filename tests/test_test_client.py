"""``test_client.py`` ships a public probe helper, not a pytest test.

The helper is named ``test_agent`` and takes a required ``base_url``. That
combination is a trap: pytest's default ``python_files``/``python_functions``
patterns match both the module filename and the function name, so pytest
collects the helper as a test and then fails it with
``fixture 'base_url' not found`` — an error in the operator's suite, about a
test the operator never wrote.

Two separate collection paths reach it, and they need different fixes:

  * by filename — someone points pytest at ``src/`` (our own ``testpaths``
    in pyproject.toml already keeps our suite away from it);
  * by import — someone writes ``from gjallar import test_agent`` at the top
    of their own ``test_*.py``, and pytest sees a module-global by that name.

Only ``__test__ = False`` on the FUNCTION covers both; a module-level
``__test__`` covers the first and not the second. The subprocess tests below
lock the second path, because it is the one that reaches real operators.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import gjallar
from gjallar import test_client

_MISSING_FIXTURE = "fixture 'base_url' not found"


def _run_pytest(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """Run pytest in its own process so its collection is really exercised."""
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_probe_helper_is_not_collected_when_imported_into_a_test_module(tmp_path):
    """The path operators actually hit: importing the helper into their suite.

    Anti-regression for the missing ``__test__`` opt-out. Before the fix this
    run exited non-zero with ``fixture 'base_url' not found``.
    """
    (tmp_path / "test_downstream.py").write_text(
        "from gjallar import test_agent\n"
        "\n"
        "\n"
        "def test_my_own_thing():\n"
        "    assert callable(test_agent)\n",
        encoding="utf-8",
    )
    result = _run_pytest(tmp_path)
    output = result.stdout + result.stderr
    assert _MISSING_FIXTURE not in output, output
    assert result.returncode == 0, output


def test_probe_helper_is_not_collected_by_its_filename(tmp_path):
    """The other path: pytest pointed straight at the shipped module.

    ``src/gjallar/test_client.py`` matches the default ``test_*.py`` glob, so
    anything that walks the package (a stray ``pytest src/``, a downstream
    vendoring the source) collects it.
    """
    module_path = Path(test_client.__file__).resolve()
    # An empty ini pins the config so this asserts the module's own opt-out,
    # not the repo's ``testpaths`` setting.
    ini = tmp_path / "pytest.ini"
    ini.write_text("[pytest]\n", encoding="utf-8")
    result = _run_pytest(tmp_path, "-c", str(ini), str(module_path))
    output = result.stdout + result.stderr
    assert _MISSING_FIXTURE not in output, output
    assert "no tests ran" in output, output


def test_both_public_names_are_the_same_function():
    """``check_agent`` is the name to use; ``test_agent`` must keep working.

    They are deliberately the SAME object — that is what lets one
    ``__test__`` attribute cover both, and it means no operator script
    breaks on the rename.
    """
    assert test_client.test_agent is test_client.check_agent
    assert gjallar.test_agent is test_client.check_agent
    assert gjallar.check_agent is test_client.check_agent
    for name in ("check_agent", "test_agent"):
        assert name in gjallar.__all__


def test_opt_out_is_set_on_the_function_not_the_module():
    """Locks the fix in the one place that covers both collection paths.

    A module-level ``__test__`` would satisfy the filename case only, so
    assert the attribute lives on the function and that the module does not
    quietly rely on the weaker form.
    """
    assert test_client.check_agent.__test__ is False
    assert test_client.test_agent.__test__ is False
    assert not hasattr(test_client, "__test__"), (
        "module-level __test__ does not survive `from gjallar import test_agent`; "
        "keep the opt-out on the function"
    )
