"""URLs read as ``urllib.parse`` reads them, including the ones it refuses.

``gjallar verify`` and ``gjallar publish`` print and compare URLs a developer
typed or an agent's card declared. ``urlsplit`` raises ``ValueError`` on a
netloc whose brackets do not balance or do not hold an IP address, and
``.port`` raises on a port that is not a number from 0 to 65535. For these
commands such a URL is a finding to report, not a reason to stop, so the
helpers here fall back to the parts ``urlsplit`` takes before it validates
them. The npm CLI reads every URL that way (``typescript/src/cli-shared.ts``),
so the two report the same text for the same URL.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

# urlsplit drops leading C0 controls and spaces, and every tab, CR and LF.
_LEADING = "".join(chr(code) for code in range(0x21))
_DROPPED = str.maketrans("", "", "\t\r\n")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*")
_NETLOC = re.compile(r"//([^/?#]*)")


def scheme_and_netloc(url: str) -> tuple[str, str]:
    """``urlsplit(url)``'s scheme and netloc, also where urlsplit raises."""
    try:
        parts = urlsplit(url)
    except ValueError:
        pass
    else:
        return parts.scheme, parts.netloc
    rest = url.lstrip(_LEADING).translate(_DROPPED)
    scheme, colon, after = rest.partition(":")
    if colon and _SCHEME.fullmatch(scheme):
        scheme, rest = scheme.lower(), after
    else:
        scheme = ""
    netloc = _NETLOC.match(rest)
    return scheme, netloc.group(1) if netloc else ""


def host_and_port(url: str) -> tuple[str, str]:
    """The netloc's host and port text, split as ``urlsplit`` splits them."""
    info = scheme_and_netloc(url)[1].rpartition("@")[2]
    _, bracket, bracketed = info.partition("[")
    if bracket:
        host, _, after = bracketed.partition("]")
        return host, after.partition(":")[2]
    host, _, port_text = info.partition(":")
    return host, port_text


def port(url: str) -> int | None:
    """``urlsplit(url).port``, or ``None`` where that raises."""
    text = host_and_port(url)[1]
    if not (text.isascii() and text.isdigit()):
        return None
    number = int(text)
    return number if number <= 65535 else None
