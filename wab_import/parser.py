"""Parse WhatsApp "Export chat" text into neutral messages."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from wab_import.attachments import AttachmentRef, classify_body
from wab_import.dates import DateFormat, detect_format, parse_timestamp

_LRM = "\u200e"
# Removed everywhere. U+200E (LRM) is kept until a message body has been split from its
# sender, because iOS marks system lines (sent "by" the group or the other person) with it.
_INVISIBLE = re.compile("[\x00\ufeff\u200f\u202a-\u202e]")
_DATE = r"(?P<date>\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4})"
_TIME = r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp]\.?\s*[Mm]\.?(?![A-Za-z]))?)"
# Bracket form: "[date, time] " or "[date time] ". Otherwise "date, time" must be followed
# by " - " or ": ", so prose such as "16/03/2023 18:00 at the station" is a continuation.
_HEADER = re.compile(
    rf"""^(?P<br>\[)?
    {_DATE}
    (?(br)(?:,\s*|\s+)|,\s*)
    {_TIME}
    (?(br)\s*\]\s*|(?:\s*-\s+|:\s+))""",
    re.VERBOSE,
)


class NoMessagesFound(ValueError):
    """The text contains no recognisable message headers."""


@dataclass
class ParsedMessage:
    sent_at: datetime
    raw_header: str
    sender: str | None
    text: str
    attachment: AttachmentRef | None
    # Header line without a sender (Android), or an iOS line whose body starts with U+200E
    # and is not an attachment. iOS system lines keep their "sender" (often the chat name).
    is_system: bool = False


@dataclass
class ParsedChat:
    messages: list[ParsedMessage]
    date_format: DateFormat


def _normalise(text: str) -> str:
    text = _INVISIBLE.sub("", text)
    text = text.replace("\u202f", " ").replace("\u00a0", " ")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _match_header(line: str) -> tuple[re.Match[str], str] | None:
    """Match a header ignoring LRMs; return it and the raw rest of the line (LRMs kept)."""
    m = _HEADER.match(line.replace(_LRM, ""))
    if not m:
        return None
    need, i = m.end(), 0
    while need:
        if line[i] != _LRM:
            need -= 1
        i += 1
    return m, line[i:]


def parse_chat(
    text: str,
    *,
    forced_order: str | None = None,
    extra_markers: Sequence[str] = (),
    extra_attached: Sequence[str] = (),
) -> ParsedChat:
    blocks: list[tuple[re.Match[str], list[str]]] = []
    for line in _normalise(text).split("\n"):
        hit = _match_header(line)
        if hit:
            blocks.append((hit[0], [hit[1]]))
        elif blocks:
            blocks[-1][1].append(line)
    if not blocks:
        raise NoMessagesFound("No WhatsApp message headers found in this file")

    fmt = detect_format([(m["date"], m["time"]) for m, _ in blocks], forced_order)
    messages = []
    for m, lines in blocks:
        body = "\n".join(lines).rstrip("\n")
        sender: str | None = None
        sep = body.find(": ")
        first_nl = body.find("\n")
        ios_system = False
        if sep != -1 and (first_nl == -1 or sep < first_nl):
            sender, body = body[:sep].replace(_LRM, ""), body[sep + 2 :]
            ios_system = body.startswith(_LRM)
        body = body.replace(_LRM, "")
        first, _, caption = body.partition("\n")
        attachment = classify_body(first, extra_markers, extra_attached)
        is_system = (sender is None or ios_system) and attachment is None
        messages.append(
            ParsedMessage(
                sent_at=parse_timestamp(m["date"], m["time"], fmt),
                raw_header=m.group(0).strip(),
                sender=sender,
                text=caption if attachment else body,
                attachment=attachment,
                is_system=is_system,
            )
        )
    return ParsedChat(messages, fmt)
