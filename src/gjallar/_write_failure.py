"""What ``gjallar init`` and ``gjallar skill install`` say when a write fails.

Opening a file that cannot be written names it in the error; a write that
fails after the open — a full disk (``ENOSPC``), a file over the size limit
(``EFBIG``) — names nothing. ``init`` writes up to eight files, so an error
alone does not tell the operator which one it was. ``writing(shown)`` wraps
one file's write and ties any ``OSError`` to that file; the command catches
the resulting ``WriteFailed`` and reports it with ``report_write_failure``.

Every file written before the failure has already printed its line, so the
report points at those lines rather than repeating them. Re-running writes
the rest: both commands keep what is already there.

Its own module so ``_init_cmd`` and ``_skill_cmd`` share it without an import
cycle (``cli`` imports both at load time). Mirrors TypeScript's
``write-failure.ts``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class WriteFailed(Exception):
    """A file could not be written: ``shown`` as its line would name it, and
    the operating system's reason."""

    def __init__(self, shown: str, reason: str) -> None:
        super().__init__(f"could not write {shown}: {reason}")
        self.shown = shown
        self.reason = reason


@contextmanager
def writing(shown: str | Path) -> Iterator[None]:
    """Tie any ``OSError`` raised inside to the file ``shown`` names.

    Always ``shown``, never the error's own ``filename``: an atomic write
    fails on its sibling ``.tmp``, and that is not the file the operator
    asked for.
    """
    try:
        yield
    except OSError as exc:
        raise WriteFailed(str(shown), exc.strerror or str(exc)) from exc


def report_write_failure(failure: WriteFailed) -> int:
    """Print the failure and what is already in place; the exit code is 1."""
    print(f"  error: {failure}")
    print("  every file listed above is in place; running the same command again writes the rest.")
    return 1
