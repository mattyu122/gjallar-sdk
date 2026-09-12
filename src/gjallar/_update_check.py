"""Tell the operator when a newer gjallar is available.

An SDK has no way to reach the people using it. They learn about a release by
going to look, which nobody does on a schedule — so a fix ships and the people
it was written for keep running the version that has the bug.

This says so once, after the command they actually ran, and never gets in the
way of it. Every failure mode here is silent by design: a version check that
breaks `gjallar verify` is worse than no version check at all.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from gjallar import __version__

_PYPI_URL = "https://pypi.org/pypi/gjallar/json"
_CACHE = Path.home() / ".gjallar" / "update-check.json"
_INTERVAL_S = 24 * 60 * 60
_TIMEOUT_S = 2.0

# Anything an operator might set to mean "stop talking to the network".
_OPT_OUT = ("GJALLAR_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI")


def _opted_out() -> bool:
    return any(os.environ.get(v, "").strip() for v in _OPT_OUT)


def _as_tuple(v: str) -> tuple[int, ...]:
    """(1, 2, 3) from "1.2.3". Anything unparseable sorts lowest, so a
    pre-release or a local build never announces itself as an upgrade."""
    out: list[int] = []
    for part in (v or "").split(".")[:3]:
        digits = "".join(c for c in part if c.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


def _read_cache() -> dict:
    try:
        return json.loads(_CACHE.read_text())
    except Exception:  # noqa: BLE001 — a missing or corrupt cache is not news
        return {}


def _write_cache(latest: str) -> None:
    try:
        _CACHE.parent.mkdir(parents=True, exist_ok=True)
        _CACHE.write_text(json.dumps({"checked_at": time.time(), "latest": latest}))
    except OSError:
        pass  # a read-only home is not a reason to fail a command


def _fetch_latest() -> str:
    import urllib.request

    with urllib.request.urlopen(_PYPI_URL, timeout=_TIMEOUT_S) as r:
        return str(json.load(r)["info"]["version"])


def latest_version(*, now: float | None = None, fetch=None) -> str:
    """The newest published version, from cache when it is fresh.

    Returns "" when it cannot be determined — offline, slow, rate-limited, or
    simply not checked today. The caller treats "" as "say nothing".
    """
    now = time.time() if now is None else now
    cache = _read_cache()
    if now - float(cache.get("checked_at") or 0) < _INTERVAL_S:
        return str(cache.get("latest") or "")
    try:
        latest = (fetch or _fetch_latest)()
    except Exception:  # noqa: BLE001 — every network failure is silence
        return ""
    _write_cache(latest)
    return latest


def update_notice(*, current: str = __version__, latest: str | None = None) -> str:
    """One line, or "" when there is nothing worth saying."""
    if _opted_out():
        return ""
    newest = latest_version() if latest is None else latest
    if not newest or _as_tuple(newest) <= _as_tuple(current):
        return ""
    return (
        f"\n  gjallar {current} → {newest} is available.\n"
        f"    pip install -U gjallar\n"
        f"  (silence this with GJALLAR_NO_UPDATE_CHECK=1)\n"
    )
