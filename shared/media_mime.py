"""Extension-first MIME detection with magic-byte sniffing for extensionless media."""

from __future__ import annotations

import mimetypes


def sniff_mime_type(header: bytes, filename: str) -> str | None:
    """Return a MIME type using filename extension first, falling back to magic bytes."""
    mime_type, _ = mimetypes.guess_type(filename)
    if mime_type:
        return mime_type
    if not header:
        return None
    if header.startswith(b"%PDF-"):
        return "application/pdf"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    if header.startswith(b"OggS"):
        return "audio/ogg"
    if header.startswith(b"ID3") or (
        len(header) >= 2 and header[0] == 0xFF and header[1] in (0xFB, 0xF3, 0xF2)
    ):
        return "audio/mpeg"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        brand = header[8:12]
        if brand == b"M4A ":
            return "audio/mp4"
        if brand == b"qt  ":
            return "video/quicktime"
        return "video/mp4"
    if header.startswith(b"PK\x03\x04"):
        return "application/zip"
    if header.startswith(b"BEGIN:VCARD"):
        return "text/vcard"
    return None
