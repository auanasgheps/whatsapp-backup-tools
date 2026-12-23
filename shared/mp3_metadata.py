"""
Pure-Python MP3 ID3v2 timestamp parser and injector.

Provides non-destructive detection of existing ID3v1/ID3v2 date tags and safe
insertion of ID3v2.4 TDRC or ID3v2.3 TYER/TDAT/TIME frames without modifying
MPEG audio frames.
"""

from __future__ import annotations

import struct

_ID3_DATE_FRAMES = frozenset({b"TDRC", b"TYER", b"TDAT", b"TIME", b"TDRL", b"TDOR", b"TDEN"})
_ID3_YEAR_BEARING_FRAMES = frozenset({b"TDRC", b"TYER", b"TDRL", b"TDOR", b"TDEN"})
_ID3_UNSUPPORTED_FLAGS = 0x80 | 0x40 | 0x10  # unsync, extended header, footer


def _decode_syncsafe(raw: bytes) -> int | None:
    """Decode a 4-byte ID3v2 28-bit syncsafe integer, or None if invalid."""
    if len(raw) != 4 or any(b & 0x80 for b in raw):
        return None
    return (raw[0] << 21) | (raw[1] << 14) | (raw[2] << 7) | raw[3]


def _encode_syncsafe(value: int) -> bytes | None:
    """Encode a non-negative integer as a 4-byte ID3v2 28-bit syncsafe integer."""
    if value < 0 or value > 0x0FFFFFFF:
        return None
    return bytes(
        [
            (value >> 21) & 0x7F,
            (value >> 14) & 0x7F,
            (value >> 7) & 0x7F,
            value & 0x7F,
        ]
    )


def _is_valid_frame_id(frame_id: bytes) -> bool:
    """Return True if frame_id consists of 4 uppercase ASCII alphanumeric bytes."""
    if len(frame_id) != 4:
        return False
    return all((48 <= b <= 57) or (65 <= b <= 90) for b in frame_id)


def _has_id3v1_year(data: bytes) -> bool:
    """Return True if an ID3v1 footer contains a valid 4-digit year (>= 1970)."""
    if len(data) < 128 or data[-128:-125] != b"TAG":
        return False
    year_bytes = data[-35:-31]
    if len(year_bytes) == 4 and year_bytes.isdigit():
        return int(year_bytes.decode("ascii")) >= 1970
    return False


def _has_mpeg_frame_sync(data: bytes) -> bool:
    """Return True if data begins with a valid MPEG audio frame sync header."""
    if len(data) < 2:
        return False
    b0, b1 = data[0], data[1]
    if b0 != 0xFF or (b1 & 0xE0) != 0xE0:
        return False
    mpeg_version = (b1 >> 3) & 0x03
    layer = (b1 >> 1) & 0x03
    return mpeg_version != 0x01 and layer != 0x00


def _decode_id3_text(payload: bytes) -> str | None:
    """Decode an ID3v2 text frame payload according to its leading encoding byte."""
    if len(payload) <= 1:
        return ""
    encoding_byte = payload[0]
    raw = payload[1:]
    try:
        if encoding_byte == 0x00:
            text = raw.decode("latin-1", errors="replace")
        elif encoding_byte == 0x01:
            text = raw.decode("utf-16", errors="replace")
        elif encoding_byte == 0x02:
            text = raw.decode("utf-16-be", errors="replace")
        elif encoding_byte == 0x03:
            text = raw.decode("utf-8", errors="replace")
        else:
            return None
    except UnicodeError:
        return None
    return text.replace("\x00", "").replace("\ufeff", "").strip()


def _has_valid_date_payload(frame_id: bytes, payload: bytes) -> bool:
    """Return True if an ID3v2 date frame payload contains a non-empty, non-dummy date."""
    text_str = _decode_id3_text(payload)
    if text_str is None:
        # Conservatively treat unknown or unparseable encodings as present
        return True
    if not text_str:
        return False
    if frame_id in _ID3_YEAR_BEARING_FRAMES:
        # Treat dummy zero years (e.g. "0000" or "0000-00-00") as absent
        if len(text_str) >= 4 and text_str[:4] == "0000":
            return False
    return True


def _build_id3_text_frame(
    frame_id: bytes,
    text: str,
    major_version: int,
    encoding_byte: bytes,
) -> bytes | None:
    """Build a single ID3v2.3 or ID3v2.4 text frame."""
    encoded_text = text.encode("utf-8" if encoding_byte == b"\x03" else "latin-1")
    payload = encoding_byte + encoded_text
    if major_version == 4:
        size_bytes = _encode_syncsafe(len(payload))
        if size_bytes is None:
            return None
    else:
        size_bytes = struct.pack(">I", len(payload))
    return frame_id + size_bytes + b"\x00\x00" + payload


def _build_new_date_frames(iso_dt: str, major_version: int) -> bytes | None:
    """Build TDRC (ID3v2.4) or TYER/TDAT/TIME (ID3v2.3) frames from an ISO-8601 string."""
    # Validate YYYY-MM-DDTHH:MM:SS prefix (ID3v2.4.0 Section 4 omits timezone offsets)
    if (
        len(iso_dt) < 19
        or iso_dt[4] != "-"
        or iso_dt[7] != "-"
        or iso_dt[10] != "T"
        or iso_dt[13] != ":"
        or iso_dt[16] != ":"
    ):
        return None
    year = iso_dt[0:4]
    month = iso_dt[5:7]
    day = iso_dt[8:10]
    hour = iso_dt[11:13]
    minute = iso_dt[14:16]
    second = iso_dt[17:19]
    if not (
        year.isdigit()
        and month.isdigit()
        and day.isdigit()
        and hour.isdigit()
        and minute.isdigit()
        and second.isdigit()
    ):
        return None

    if major_version == 4:
        return _build_id3_text_frame(b"TDRC", iso_dt[:19], 4, b"\x03")

    tyer = _build_id3_text_frame(b"TYER", year, 3, b"\x00")
    tdat = _build_id3_text_frame(b"TDAT", f"{day}{month}", 3, b"\x00")
    time_frame = _build_id3_text_frame(b"TIME", f"{hour}{minute}", 3, b"\x00")
    if tyer is None or tdat is None or time_frame is None:
        return None
    return tyer + tdat + time_frame


def inject_mp3_timestamp(data: bytes, iso_dt: str) -> bytes | None:
    """
    Inject an ID3v2 timestamp into an MP3 file if no date metadata is present.

    - If no ID3v2 header exists, prepends a minimal ID3v2.4 tag containing TDRC.
    - If ID3v2.3 or ID3v2.4 exists without date frames or unsupported flags,
      appends TDRC (v2.4) or TYER/TDAT/TIME (v2.3) and updates the tag size.
    - Skips safely (returns None) on existing ID3v1 year (>= 1970), existing
      ID3v2 date frames, ID3v2.2, unsynchronised/extended/footer headers, or
      malformed tag structures.
    """
    if not data or _has_id3v1_year(data):
        return None

    if len(data) < 3 or data[:3] != b"ID3":
        if not _has_mpeg_frame_sync(data):
            return None
        frames = _build_new_date_frames(iso_dt, 4)
        if frames is None:
            return None
        tag_size_bytes = _encode_syncsafe(len(frames))
        if tag_size_bytes is None:
            return None
        return b"ID3\x04\x00\x00" + tag_size_bytes + frames + data

    if len(data) < 10:
        return None

    major = data[3]
    minor = data[4]
    flags = data[5]
    if major not in (3, 4) or (flags & _ID3_UNSUPPORTED_FLAGS) != 0:
        return None

    tag_size = _decode_syncsafe(data[6:10])
    if tag_size is None:
        return None

    tag_end = 10 + tag_size
    if tag_end > len(data):
        return None

    pos = 10
    insert_pos = tag_end
    dummy_spans: list[tuple[int, int]] = []

    while pos < tag_end:
        # Padding starts at the first zero byte in frame header position
        if data[pos] == 0:
            insert_pos = pos
            break

        if pos + 10 > tag_end:
            return None

        frame_id = data[pos : pos + 4]
        if not _is_valid_frame_id(frame_id):
            return None

        size_raw = data[pos + 4 : pos + 8]
        if major == 4:
            frame_size = _decode_syncsafe(size_raw)
            if frame_size is None:
                return None
        else:
            frame_size = struct.unpack(">I", size_raw)[0]

        payload_start = pos + 10
        payload_end = payload_start + frame_size
        if payload_end > tag_end:
            return None

        if frame_id in _ID3_DATE_FRAMES:
            if _has_valid_date_payload(frame_id, data[payload_start:payload_end]):
                return None
            dummy_spans.append((pos, payload_end))

        pos = payload_end

    new_frames = _build_new_date_frames(iso_dt, major)
    if new_frames is None:
        return None

    if dummy_spans:
        kept_parts: list[bytes] = []
        cursor = 10
        removed_bytes = 0
        for span_start, span_end in dummy_spans:
            if span_start > cursor:
                kept_parts.append(data[cursor:span_start])
            removed_bytes += span_end - span_start
            cursor = span_end
        if cursor < insert_pos:
            kept_parts.append(data[cursor:insert_pos])
        preserved_frames = b"".join(kept_parts)
    else:
        removed_bytes = 0
        preserved_frames = data[10:insert_pos]

    new_tag_size = tag_size - removed_bytes + len(new_frames)
    new_size_bytes = _encode_syncsafe(new_tag_size)
    if new_size_bytes is None:
        return None

    new_header = b"ID3" + bytes([major, minor, flags]) + new_size_bytes
    return new_header + preserved_frames + new_frames + data[insert_pos:]
