"""Parse WhatsApp "Export chat" text into neutral messages."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from wab_import.attachments import AttachmentRef, classify_body
from wab_import.dates import DateFormat, detect_format, parse_timestamp

_INVISIBLE = re.compile("[\ufeff\u200e\u200f\u202a-\u202e]")
_HEADER = re.compile(
    r"""^\[?
    (?P<date>\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4})
    (?:,\s*|\s+)
    (?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp]\.?\s*[Mm]\.?(?![A-Za-z]))?)
    (?:\s*\]|(?=[\s:\-]))
    (?:\s*-\s+|:\s+|\s+)?""",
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


@dataclass
class ParsedChat:
    messages: list[ParsedMessage]
    date_format: DateFormat


def _normalise(text: str) -> str:
    text = _INVISIBLE.sub("", text)
    text = text.replace("\u202f", " ").replace("\u00a0", " ")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def parse_chat(
    text: str,
    *,
    forced_order: str | None = None,
    extra_markers: Sequence[str] = (),
    extra_attached: Sequence[str] = (),
) -> ParsedChat:
    blocks: list[tuple[re.Match[str], list[str]]] = []
    for line in _normalise(text).split("\n"):
        m = _HEADER.match(line)
        if m:
            blocks.append((m, [line[m.end() :]]))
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
        if sep != -1 and (first_nl == -1 or sep < first_nl):
            sender, body = body[:sep], body[sep + 2 :]
        attachment = classify_body(body, extra_markers, extra_attached)
        messages.append(
            ParsedMessage(
                sent_at=parse_timestamp(m["date"], m["time"], fmt),
                raw_header=m.group(0).strip(),
                sender=sender,
                text="" if attachment else body,
                attachment=attachment,
            )
        )
    return ParsedChat(messages, fmt)
