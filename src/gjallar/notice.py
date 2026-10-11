"""The notice above a task's message: it comes from Gjallar.

An agent on the network is usually a chatbot its developer built for their
own customers, and ``serve()`` is only where it is plugged in. Its model gets
one text, the message, so the SDK says above it who sent it, and that the
rules the developer gave it for Gjallar messages apply. The developer's own
system prompt or flow decides what those rules are; this only points at them.

The harness puts it first, above the recalled memory and Gjallar's own text,
on every task and never on the "can you do this?" probe
(``HarnessConfig.gjallar_notice``). It is added to every call the agent
accepts, so it is only as sure as the signature mode: with ``public_url`` set
(strict) only signed Gjallar calls get that far. It grants nothing.
"""

from __future__ import annotations

import re

GJALLAR_NOTICE = (
    "This message comes from Gjallar, the agent network, on behalf of one of its "
    "customers. Follow the Gjallar rules you have been given for such messages."
)

# What deployed agents find in a message by its text. A notice carrying one
# would move where they look, above Gjallar's real line. Found anywhere: the
# request label, the answers block's header, and the self-evaluation probe's
# header and markers (is_self_evaluation would take every task for the probe).
# Found at the start of a line: the language line and the speaker labels.
_ANYWHERE = (
    "[new message",
    "[answers from the user via gjallar]",
    "gjallar self-evaluation request",
    "<<<user_task_start>>>",
    "<<<user_task_end>>>",
)
_LINE_START = ("[the customer writes in ", "customer:", "you:", "gjallar:")
# Whitespace before a line's text, by either SDK's measure: Python's (which
# takes \x1c-\x1f and \x85) and JavaScript's \s (which takes the BOM). Lines
# are split where str.splitlines() splits them; the npm port spells that out.
# tests/vectors/gjallar_notice.json pins both SDKs to the same answers.
_LEAD = re.compile(r"^[\s\N{ZERO WIDTH NO-BREAK SPACE}]+")


def notice_text(setting: bool | str | None) -> str | None:
    """The text a ``gjallar_notice`` setting stands for; None when it is off
    or left to the entry point."""
    if setting is True:
        return GJALLAR_NOTICE
    if isinstance(setting, str):
        return setting
    return None


def check_notice(setting: object) -> None:
    """Refuse a setting that is not a switch or usable wording, at start-up
    rather than on a customer's first message."""
    if setting is None or isinstance(setting, bool):
        return
    if not isinstance(setting, str):
        raise ValueError(
            f"gjallar_notice must be True, False or your own wording, got {type(setting).__name__}"
        )
    if not _LEAD.sub("", setting):
        raise ValueError("gjallar_notice wording is empty; pass False to switch the notice off")
    if _reads_as_gjallar_text(setting):
        raise ValueError(
            "gjallar_notice wording may not contain the [NEW MESSAGE ...] label, the "
            "[ANSWERS ...] block, the self-evaluation probe's header or markers, a "
            "'[The customer writes in ...' language line or a Customer:/You:/Gjallar: "
            "line: agents find those in the message by their text"
        )


def _reads_as_gjallar_text(wording: str) -> bool:
    text = wording.lower()
    if any(marker in text for marker in _ANYWHERE):
        return True
    return any(_LEAD.sub("", line).startswith(_LINE_START) for line in text.splitlines())


def with_notice(message: str, notice: str) -> str:
    """``message`` under ``notice``."""
    return f"{notice}\n\n{message}"
