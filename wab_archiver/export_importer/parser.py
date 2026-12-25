"""Line-based parser for Android and iOS WhatsApp exported chat transcripts."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .attachments import normalize_export_text
from .dates import RawDateParts

# iOS format: [DD/MM/YYYY, HH:MM:SS] Sender: Message  (also supports dots/dashes, optional seconds, AM/PM)
_IOS_HEADER_RE = re.compile(
    r"^\s*\[(?P<p1>\d{1,4})[/.\-](?P<p2>\d{1,2})[/.\-](?P<p3>\d{1,4})"
    r"(?:,|\s)+\s*"
    r"(?P<hour>\d{1,2})[:.](?P<minute>\d{2})(?:[:.](?P<second>\d{2}))?"
    r"(?:\s*(?P<ampm>[AaPp]\.?\s?[Mm]\.?|vorm\.?|nachm\.?|matt\.?|pom\.?))?\]\s*"
    r"(?P<rest>.*)$"
)

# Android format: DD/MM/YYYY, HH:MM - Sender: Message  (supports en-dash, optional comma/seconds, AM/PM)
_ANDROID_HEADER_RE = re.compile(
    r"^\s*(?P<p1>\d{1,4})[/.\-](?P<p2>\d{1,2})[/.\-](?P<p3>\d{1,4})"
    r"(?:,|\s)+\s*"
    r"(?P<hour>\d{1,2})[:.](?P<minute>\d{2})(?:[:.](?P<second>\d{2}))?"
    r"(?:\s*(?P<ampm>[AaPp]\.?\s?[Mm]\.?|vorm\.?|nachm\.?|matt\.?|pom\.?))?"
    r"\s+[\-\u2013]\s+"
    r"(?P<rest>.*)$"
)


@dataclass(frozen=True)
class ParsedMessage:
    """One parsed message or system event from an exported chat transcript."""

    line_no: int
    raw_date: RawDateParts
    sender: str | None
    body: str
    is_service: bool


@dataclass(frozen=True)
class ParsedTranscript:
    """Full parsed result of a WhatsApp export chat transcript."""

    platform: str  # 'android' or 'ios'
    messages: list[ParsedMessage]


def _split_sender_and_body(rest: str) -> tuple[str | None, str, bool]:
    """Split '<Sender>: <Body>' into (sender, body, is_service)."""
    colon_idx = rest.find(": ")
    if colon_idx > 0:
        sender = normalize_export_text(rest[:colon_idx]).strip()
        body = rest[colon_idx + 2 :]
        if sender:
            return sender, body, False
    # Handle empty message body where line ends directly with 'Sender:'
    if rest.endswith(":") and len(rest) > 1:
        sender = normalize_export_text(rest[:-1]).strip()
        if sender:
            return sender, "", False
    # Otherwise this is a system/service event (e.g. encryption notice, group rename)
    return None, normalize_export_text(rest).strip(), True


def has_transcript_headers(text: str) -> bool:
    """Return True if text contains recognizable Android or iOS WhatsApp message headers."""
    normalized_text = text.replace("\r\n", "\n").replace("\r", "\n")
    for raw_line in normalized_text.split("\n")[:50]:
        line = normalize_export_text(raw_line)
        if _IOS_HEADER_RE.match(line) or _ANDROID_HEADER_RE.match(line):
            return True
    return False


def _detect_platform(lines: list[str]) -> str:
    """Detect whether a transcript uses iOS '[date, time]' or Android 'date, time -' headers."""
    ios_hits = 0
    android_hits = 0
    for raw_line in lines[:50]:
        line = normalize_export_text(raw_line)
        if _IOS_HEADER_RE.match(line):
            ios_hits += 1
        elif _ANDROID_HEADER_RE.match(line):
            android_hits += 1
    if ios_hits == 0 and android_hits == 0:
        # Scan entire file if first 50 lines had no header match
        for raw_line in lines[50:]:
            line = normalize_export_text(raw_line)
            if _IOS_HEADER_RE.match(line):
                ios_hits += 1
                break
            if _ANDROID_HEADER_RE.match(line):
                android_hits += 1
                break
    if ios_hits == 0 and android_hits == 0:
        raise ValueError(
            "Could not recognize any WhatsApp message timestamps in transcript. "
            "Expected Android ('DD/MM/YYYY, HH:MM - ...') or iOS ('[DD/MM/YYYY, HH:MM:SS] ...') format."
        )
    return "ios" if ios_hits >= android_hits else "android"


def _extract_raw_rest(raw_line: str, norm_rest_start: int) -> str:
    """Slice raw_line at the position corresponding to norm_rest_start in normalized text."""
    norm_pos = 0
    raw_idx = 0
    while raw_idx < len(raw_line) and norm_pos < norm_rest_start:
        ch = raw_line[raw_idx]
        raw_idx += 1
        norm_ch = normalize_export_text(ch)
        norm_pos += len(norm_ch)
    return raw_line[raw_idx:]


def parse_transcript(text: str) -> ParsedTranscript:
    """Parse an exported WhatsApp .txt transcript into structured messages."""
    normalized_text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized_text.split("\n")
    platform = _detect_platform(lines)
    header_re = _IOS_HEADER_RE if platform == "ios" else _ANDROID_HEADER_RE

    messages: list[ParsedMessage] = []
    cur_line_no = 0
    cur_date: RawDateParts | None = None
    cur_sender: str | None = None
    cur_is_service = False
    cur_body_lines: list[str] = []

    def _flush() -> None:
        if cur_date is not None:
            messages.append(
                ParsedMessage(
                    line_no=cur_line_no,
                    raw_date=cur_date,
                    sender=cur_sender,
                    body="\n".join(cur_body_lines),
                    is_service=cur_is_service,
                )
            )

    for idx, raw_line in enumerate(lines, 1):
        match_line = normalize_export_text(raw_line)
        m = header_re.match(match_line)
        if m:
            _flush()
            p1, p2, p3 = int(m.group("p1")), int(m.group("p2")), int(m.group("p3"))
            hour, minute = int(m.group("hour")), int(m.group("minute"))
            sec_str = m.group("second")
            second = int(sec_str) if sec_str is not None else 0
            ampm = m.group("ampm")
            raw_stamp = f"{p1}/{p2}/{p3} {hour}:{minute:02d}"
            if sec_str is not None:
                raw_stamp += f":{second:02d}"
            if ampm:
                raw_stamp += f" {ampm}"

            cur_line_no = idx
            cur_date = RawDateParts(
                p1=p1,
                p2=p2,
                p3=p3,
                hour=hour,
                minute=minute,
                second=second,
                ampm=ampm,
                raw=raw_stamp,
            )
            raw_rest = _extract_raw_rest(raw_line, m.start("rest"))
            cur_sender, first_body, cur_is_service = _split_sender_and_body(raw_rest)
            cur_body_lines = [first_body]
        elif cur_date is not None:
            cur_body_lines.append(raw_line)

    _flush()

    # Drop trailing empty line artifact appended to the final message
    if messages and messages[-1].body.endswith("\n"):
        last = messages[-1]
        trimmed = last.body[:-1] if last.body.endswith("\n") else last.body
        messages[-1] = ParsedMessage(
            line_no=last.line_no,
            raw_date=last.raw_date,
            sender=last.sender,
            body=trimmed,
            is_service=last.is_service,
        )

    return ParsedTranscript(platform=platform, messages=messages)
