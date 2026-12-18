"""Recognise WhatsApp attachment markers and classify files by extension."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

Kind = Literal["image", "video", "audio", "document", "sticker", "other"]

# Matched (with ``search``) against the FIRST line of a body only; later lines are the
# caption. Android forms must be the whole line. iOS ``<...: name>`` markers must end the
# line but may follow a descriptive prefix (documents: ``Report.pdf • 3 pages <attached: x>``).
_OK_PATTERNS = [
    re.compile(r"^(?P<n>.+?) \(file attached\)$"),
    re.compile(r"(?:^|\s)<attached: (?P<n>[^<>]+)>$"),
    re.compile(r"^(?P<n>.+?) <angehängt>$"),
    re.compile(r"(?:^|\s)<Anhang: (?P<n>[^<>]+)>$"),
]
_OMITTED = {
    "<media omitted>",
    "<medien ausgeschlossen>",
    "<medien weggelassen>",
    # iOS English exports without media
    "image omitted",
    "video omitted",
    "audio omitted",
    "sticker omitted",
    "gif omitted",
    "document omitted",
    "contact card omitted",
    # iOS German exports without media
    "bild weggelassen",
    "video weggelassen",
    "audio weggelassen",
    "sticker weggelassen",
    "gif weggelassen",
    "dokument weggelassen",
}
# iOS documents keep a descriptive prefix: "Report.pdf • 3 pages document omitted".
_OMITTED_PREFIXED = re.compile(r"^.+ • \d+ pages? document omitted$", re.IGNORECASE)

_KINDS: dict[str, Kind] = {}
for _kind, _exts in {
    "image": "jpg jpeg png gif bmp heic",
    "sticker": "webp",
    "video": "mp4 mov 3gp mkv avi webm",
    "audio": "opus m4a aac mp3 wav ogg amr",
    "document": "pdf doc docx xls xlsx ppt pptx txt csv vcf zip",
}.items():
    for _e in _exts.split():
        _KINDS[_e] = _kind  # type: ignore[assignment]


@dataclass(frozen=True)
class AttachmentRef:
    filename: str | None
    status: Literal["ok", "omitted"]


def _compile_template(template: str) -> re.Pattern[str]:
    if "{name}" not in template:
        raise ValueError(f"Attachment template lacks a {{name}} placeholder: {template!r}")
    head, _, tail = template.partition("{name}")
    if not head.strip() and not tail.strip():
        raise ValueError(f"Attachment template needs text around {{name}}: {template!r}")
    pattern = f"^{re.escape(head.strip())}\\s*(?P<n>.+?)\\s*{re.escape(tail.strip())}$"
    return re.compile(pattern, re.IGNORECASE)


def classify_body(
    body: str, extra_markers: Sequence[str] = (), extra_attached: Sequence[str] = ()
) -> AttachmentRef | None:
    """Classify the first line of ``body``; the caller keeps the other lines as caption."""
    first = body.strip().partition("\n")[0].strip()
    extra = [_compile_template(t) for t in extra_attached]
    for pat in [*_OK_PATTERNS, *extra]:
        m = pat.search(first)
        if m:
            return AttachmentRef(m.group("n").strip(), "ok")
    low = first.lower()
    if (
        low in _OMITTED
        or _OMITTED_PREFIXED.match(first)
        or low in {x.strip().lower() for x in extra_markers}
    ):
        return AttachmentRef(None, "omitted")
    return None


def kind_for(filename: str | None) -> Kind:
    if not filename:
        return "other"
    return _KINDS.get(PurePosixPath(filename).suffix.lstrip(".").lower(), "other")
