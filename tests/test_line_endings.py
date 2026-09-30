"""Line endings of the files ``gjallar init`` and ``gjallar skill install``
write, and of the operator's files they add to.

Text mode writes every ``\\n`` as ``\\r\\n`` on Windows; Node never
translates. Both SDKs write the text as given, so the same files land byte
for byte on every platform — typescript/tests/lineEndings.test.ts pins npm's
side. Reading is the other half: git checks files out with CRLF on Windows
(``core.autocrlf``, Git for Windows' default), whichever SDK wrote them.

CI runs on Linux, so Windows is simulated: ``_pyio``, the pure-Python io,
reads ``os.linesep`` when a file is opened, where the C io fixes it when
CPython is compiled.
"""

from __future__ import annotations

import _pyio
import io
import os
import pathlib

import pytest

from gjallar import cli
from gjallar._atomic_write import _atomic_write
from gjallar._skill_cmd import install_skill, skill_path, skill_text
from gjallar.adapters import ADAPTER_TEMPLATES

_OLDER_COPY = "---\nname: gjallar-agent\ndescription: an older copy\n---\n"


@pytest.fixture
def windows_text_mode(monkeypatch, tmp_path_factory):
    """Text files open as they do on Windows: each ``\\n`` written as ``\\r\\n``."""
    monkeypatch.setattr(os, "linesep", "\r\n")
    monkeypatch.setattr(io, "open", _pyio.open)
    probe = tmp_path_factory.mktemp("probe") / "probe.txt"
    probe.write_text("a\n", encoding="utf-8")
    # Otherwise every test here passes on Linux and proves nothing: pathlib
    # opens files through io.open, and a Python where it stops would not see
    # the patch.
    assert probe.read_bytes() == b"a\r\n", "Windows text mode is not simulated on this Python"


def _init(root: pathlib.Path) -> int:
    return cli.main(
        [
            "init",
            "--name",
            "Eol Agent",
            "--description",
            "d",
            "--capabilities",
            "a",
            "--industry",
            "i",
            "--framework",
            sorted(ADAPTER_TEMPLATES)[0],
            "--dir",
            str(root),
        ]
    )


def _plant_skill(root: pathlib.Path, content: bytes) -> pathlib.Path:
    path = skill_path(root, "claude")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    return path


def test_atomic_write_writes_the_text_as_given_on_windows(tmp_path, windows_text_mode):
    """As Node's writeFileSync does: no ``\\n`` becomes ``\\r\\n``."""
    path = tmp_path / "f.txt"
    _atomic_write(path, "a\nb\r\nc", encoding="utf-8")
    assert path.read_bytes() == b"a\nb\r\nc"


def test_init_writes_every_file_with_lf_on_windows(tmp_path, windows_text_mode):
    """The entry file, requirements.txt, Dockerfile, .env.example, .gitignore
    and both copies of the skill: what npm writes, and pip on Linux."""
    assert _init(tmp_path) == 0
    written = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert skill_path(tmp_path, "claude") in written
    assert [p.relative_to(tmp_path) for p in written if b"\r\n" in p.read_bytes()] == []


@pytest.mark.parametrize("eol", ["\r\n", "\r"], ids=["crlf", "cr"])
def test_a_copy_of_the_skill_in_other_line_endings_is_ours_and_unchanged(tmp_path, eol):
    """Read as text, it is the same skill: not disowned, and not rewritten on
    every run of a checkout that will turn it back into CRLF. npm reads it
    the same way."""
    content = skill_text().replace("\n", eol).encode("utf-8")
    planted = _plant_skill(tmp_path, content)
    outcomes = {w.path: w.outcome for w in install_skill(tmp_path)}
    assert outcomes[planted] == "unchanged"
    assert planted.read_bytes() == content


def test_an_older_copy_of_the_skill_in_crlf_is_refreshed_in_lf(tmp_path, windows_text_mode):
    planted = _plant_skill(tmp_path, _OLDER_COPY.replace("\n", "\r\n").encode("utf-8"))
    outcomes = {w.path: w.outcome for w in install_skill(tmp_path)}
    assert outcomes[planted] == "updated"
    assert planted.read_bytes() == skill_text().encode("utf-8")


@pytest.mark.parametrize(
    "operators", [b"requests\r\nflask\r\n", b"requests\r\nflask"], ids=["ended", "unended"]
)
def test_init_adds_to_a_crlf_requirements_txt_in_crlf(tmp_path, operators):
    """The operator's lines stay as they were and the added ones end as
    theirs do, so a diff shows only the added lines. npm adds to a
    .gitignore the same way."""
    (tmp_path / "requirements.txt").write_bytes(operators)
    assert _init(tmp_path) == 0
    raw = (tmp_path / "requirements.txt").read_bytes()
    assert raw.startswith(operators)
    assert b"\ngjallar\r\n" in raw
    assert raw.count(b"\n") == raw.count(b"\r\n")


def test_init_adds_to_an_lf_requirements_txt_in_lf_on_windows(tmp_path, windows_text_mode):
    (tmp_path / "requirements.txt").write_bytes(b"requests\nflask\n")
    assert _init(tmp_path) == 0
    raw = (tmp_path / "requirements.txt").read_bytes()
    assert raw.startswith(b"requests\nflask\ngjallar\n")
    assert b"\r" not in raw
