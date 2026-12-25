"""Strict 'Me' sender identity matching for WhatsApp export imports."""

from __future__ import annotations

import re

from .attachments import normalize_export_text
from .parser import ParsedMessage

_WS_RE = re.compile(r"\s+")
_DIGIT_RE = re.compile(r"\D+")


def normalize_name(value: str) -> str:
    """Normalize a display name for case-insensitive, whitespace-collapsed matching."""
    cleaned = normalize_export_text(value).strip()
    return _WS_RE.sub(" ", cleaned).casefold()


def normalize_phone_digits(value: str) -> str:
    """Extract normalized digits from a phone-like string, stripping leading '00'."""
    digits = _DIGIT_RE.sub("", normalize_export_text(value))
    if digits.startswith("00"):
        digits = digits[2:]
    return digits


class MeMatcher:
    """Matches outgoing messages against explicitly configured --me names or phones."""

    def __init__(self, me_values: list[str]) -> None:
        cleaned = [v.strip() for v in me_values if v and v.strip()]
        if not cleaned:
            raise ValueError(
                "At least one --me <name_or_phone> value is required for --import-zip."
            )
        self.raw_values: tuple[str, ...] = tuple(cleaned)
        self._names: set[str] = {normalize_name(v) for v in cleaned}
        self._phones: set[str] = set()
        for v in cleaned:
            digits = normalize_phone_digits(v)
            # Only treat as a phone identifier when it has enough digits (>= 7)
            if len(digits) >= 7:
                self._phones.add(digits)

    def is_me(self, sender: str | None) -> bool:
        """Return True when sender matches one of the configured --me identifiers."""
        if not sender:
            return False
        if normalize_name(sender) in self._names:
            return True
        if self._phones:
            sender_digits = normalize_phone_digits(sender)
            if len(sender_digits) >= 7 and sender_digits in self._phones:
                return True
        return False

    def validate_against_messages(self, messages: list[ParsedMessage], zip_path: str) -> None:
        """Fail loudly if none of the chat's speakers match the configured --me values."""
        speakers = sorted({m.sender for m in messages if not m.is_service and m.sender})
        if not speakers:
            raise ValueError(f"No sender messages found in export ZIP: {zip_path}")
        if not any(self.is_me(s) for s in speakers):
            speaker_list = ", ".join(repr(s) for s in speakers[:10])
            raise ValueError(
                f"Configured --me values ({', '.join(repr(v) for v in self.raw_values)}) "
                f"did not match any speaker in {zip_path}. "
                f"Speakers found: {speaker_list}"
            )
