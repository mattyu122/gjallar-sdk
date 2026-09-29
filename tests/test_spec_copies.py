"""The three copies of the Gjallar spec are one document.

``docs/protocols/GJALLAR-spec.md`` is the canonical copy. The wheel ships
``src/gjallar/GJALLAR-spec.md`` (what ``gjallar spec`` prints) and npm ships
``typescript/GJALLAR-spec.md``. Both are copied by hand, and in 0.29.0 they
missed a section the canonical copy gained.
"""

from __future__ import annotations

import pathlib

import pytest

_REPO = pathlib.Path(__file__).resolve().parent.parent
_CANONICAL = _REPO / "docs" / "protocols" / "GJALLAR-spec.md"


@pytest.mark.parametrize(
    "copy",
    [_REPO / "src" / "gjallar" / "GJALLAR-spec.md", _REPO / "typescript" / "GJALLAR-spec.md"],
    ids=["wheel", "npm"],
)
def test_the_packaged_copy_is_byte_identical_to_the_canonical_spec(copy):
    relative = copy.relative_to(_REPO)
    assert copy.read_bytes() == _CANONICAL.read_bytes(), (
        f"{relative} differs from docs/protocols/GJALLAR-spec.md, which is canonical: "
        f"cp docs/protocols/GJALLAR-spec.md {relative}"
    )
