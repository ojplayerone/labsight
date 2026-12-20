"""Remove network addresses from free text before it leaves Labsight's machine API.

Task logs and network events are written by other systems and can contain IP addresses, MAC
addresses and URLs. The machine API promises "no addresses", so every free-text line passes
through redact() first. Names (nodes, guests, devices, SSIDs) are kept: they are what makes a
log line useful, and the summary already shows them.
"""
from __future__ import annotations

import re

_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\"<>]+", re.I)
_MAC = re.compile(r"\b[0-9a-f]{2}(?:[:-][0-9a-f]{2}){5}\b", re.I)
_IPV4 = re.compile(r"\b(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}(?:/\d{1,2})?\b")
# IPv6: hex groups separated by colons (with or without :: compression). Clock times such as 12:34:56
# also look like that, so _ipv6() keeps anything with fewer than 3 colons and no "::".
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![\w:])", re.I)
_TIME = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")


def _ipv6(m: re.Match) -> str:
    s = m.group(0)
    if _TIME.match(s):
        return s
    if "::" not in s and s.count(":") < 3:
        return s
    return "<ipv6>"


def redact(text: object, limit: int = 400) -> str:
    """Addresses replaced by placeholders, length capped."""
    s = str(text or "")
    s = _URL.sub("<url>", s)
    s = _MAC.sub("<mac>", s)
    s = _IPV4.sub("<ip>", s)
    s = _IPV6.sub(_ipv6, s)
    return s if len(s) <= limit else s[:limit] + "…"
