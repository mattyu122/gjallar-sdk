"""Replace a file's contents in one step.

A plain write truncates the file and then fills it, so a kill or a full disk
in between leaves it cut short. ``_atomic_write`` writes a sibling ``.tmp``
and swaps it in with ``os.replace()`` instead: afterwards the file holds all
of the new text or all of the old.

Its own module so ``cli``, ``_init_cmd`` and ``_skill_cmd`` share one copy
without an import cycle (``cli`` imports the other two at load time).
Mirrors TypeScript's ``atomic-write.ts``.
"""

from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path


def _atomic_write(path: Path, content: str, *, encoding: str | None = None) -> None:
    """Write ``content`` to ``path`` atomically via .tmp + ``os.replace()``.

    On POSIX, ``os.replace()`` is atomic. On Windows it's atomic on the same
    volume. If the write or the swap fails, the ``.tmp`` goes with it and the
    error propagates; a kill can still leave one behind, and the next write
    of that file replaces it. The real target is never partially overwritten.

    It keeps what a plain write keeps. A symlink is written through: the swap
    lands on the file it points at, even one not created yet, and the link
    stays a link. An existing file's permission bits carry over, where the
    new file would otherwise get the umask's. And a file a plain write would
    be refused is refused, with the same error: the swap needs only the
    directory's permission, so an existing file is first opened for writing
    (not truncated) and closed — EACCES for a read-only file, EPERM for an
    immutable one, as the OS says.

    The text lands as given, as npm's does: ``newline="\\n"`` stops text mode
    writing each ``\\n`` as ``\\r\\n`` on Windows.
    """
    target = _real_path(path)
    existed = target.exists()
    if existed:
        os.close(os.open(path, os.O_WRONLY))
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        tmp.write_text(content, encoding=encoding, newline="\n")
        if existed:
            shutil.copymode(target, tmp)
        os.replace(tmp, target)
    except BaseException:
        # Already gone, or cannot go: the error that stopped the write is the
        # one to report.
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _real_path(path: Path) -> Path:
    """The file ``path`` names, through any symlinks, found the way
    TypeScript's ``realPath`` finds it. A link to a file that is not there yet
    is followed one hop at a time, so the write creates that file and the link
    stays. ``os.stat`` raises ELOOP for a link loop, or a chain longer than the
    system follows, as a plain write's open does — ``Path.resolve()`` would
    raise RuntimeError instead on 3.11/3.12 and nothing at all on 3.13.
    """
    if not path.is_symlink():
        return path
    try:
        os.stat(path)
    except FileNotFoundError:
        return _real_path(path.parent / os.readlink(path))
    return path.resolve(strict=True)
