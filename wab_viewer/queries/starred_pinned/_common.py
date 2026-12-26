"""Shared stanza-ID and unreadable-token predicates for starred/pinned queries."""

from __future__ import annotations

import re

_STANZA_ID_RE = re.compile(r"^(?:3EB0[0-9A-Za-z_-]{4,60}|[0-9A-Fa-f]{16,64}|[0-9]{15,20}-[0-9]+)$")
_BASE64_TOKEN_RE = re.compile(
    r"^(?:[A-Za-z0-9+/]{6,}={1,2}|[A-Za-z0-9+/]{16,}={0,2}|C[A-Za-z0-9+/]{6,}={0,2})$"
)
_LID_RE = re.compile(r"^[0-9]+@lid$")


def _is_stanza_id(val: str | None) -> bool:
    """Return True if the text matches a raw WhatsApp stanza / message key ID."""
    if not val:
        return False
    return bool(_STANZA_ID_RE.match(val.strip()))


def _is_unreadable_token(val: str | None) -> bool:
    """Return True if the text is a raw stanza ID, base64 payload, or internal LID."""
    if not val or not isinstance(val, str):
        return False
    v = val.strip()
    return bool(_STANZA_ID_RE.match(v) or _BASE64_TOKEN_RE.match(v) or _LID_RE.match(v))
