"""The version must agree everywhere it is written down.

Bumping pyproject.toml alone shipped a 0.21.0 wheel whose `gjallar.__version__`
still reported 0.20.0 — caught only by installing the built artifact. Four
places carry the number and nothing compared them.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import gjallar

_ROOT = Path(__file__).resolve().parents[1]


def _pyproject_version() -> str:
    return tomllib.loads((_ROOT / "pyproject.toml").read_text())["project"]["version"]


def test_dunder_version_matches_pyproject():
    assert gjallar.__version__ == _pyproject_version()


def test_npm_package_version_matches_pyproject():
    pkg = json.loads((_ROOT / "typescript" / "package.json").read_text())
    assert pkg["version"] == _pyproject_version()


def test_typescript_version_constant_matches_pyproject():
    src = (_ROOT / "typescript" / "src" / "index.ts").read_text()
    match = re.search(r'export const VERSION = "([^"]+)"', src)
    assert match is not None, "VERSION constant not found in typescript/src/index.ts"
    assert match.group(1) == _pyproject_version()


def test_changelog_leads_with_the_current_version():
    """The newest released heading names the packaged version.

    An ``## Unreleased`` section above it is work not yet given a number, so it
    is skipped; a bump that forgets to rename it still fails here, because the
    first numbered heading then names the previous version.
    """
    head = (_ROOT / "CHANGELOG.md").read_text().splitlines()
    heading = next(
        line for line in head if line.startswith("## ") and line.rstrip() != "## Unreleased"
    )
    assert heading.split()[1] == _pyproject_version()
