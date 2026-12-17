"""
Pure-Python RFC 3533 / RFC 7845 Ogg Opus metadata parser and Vorbis comment injector.

Provides Ogg page parsing, non-reflected CRC-32 calculation, lacing encoding,
and non-destructive DATE Vorbis comment injection into OpusTags headers.
"""

from __future__ import annotations

import struct

# Vorbis Comment date tag names checked case-insensitively to avoid overriding existing dates
_OGG_DATE_TAG_NAMES = frozenset({"DATE", "CREATION_TIME", "ORIGINALDATE", "YEAR"})


def _build_ogg_crc_table() -> tuple[int, ...]:
    """Build the 256-entry lookup table for Ogg non-reflected CRC-32 (poly 0x04C11DB7)."""
    table: list[int] = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            if r & 0x80000000:
                r = ((r << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
            else:
                r = (r << 1) & 0xFFFFFFFF
        table.append(r)
    return tuple(table)


_OGG_CRC_TABLE = _build_ogg_crc_table()


def ogg_crc32(data: bytes) -> int:
    """Compute RFC 3533 Ogg page CRC-32 checksum (direct/non-reflected, poly 0x04C11DB7)."""
    crc = 0
    for b in data:
        crc = ((crc << 8) ^ _OGG_CRC_TABLE[((crc >> 24) ^ b) & 0xFF]) & 0xFFFFFFFF
    return crc


def _parse_ogg_page(data: bytes, offset: int) -> tuple[dict, int] | None:
    """Parse a single RFC 3533 Ogg page starting at offset. Returns (page_dict, next_offset) or None."""
    data_len = len(data)
    if offset + 27 > data_len or data[offset : offset + 4] != b"OggS":
        return None
    version = data[offset + 4]
    if version != 0:
        return None

    header_type = data[offset + 5]
    granule_pos, serial, seq_num, crc = struct.unpack("<QIII", data[offset + 6 : offset + 26])
    page_segments = data[offset + 26]

    seg_start = offset + 27
    seg_end = seg_start + page_segments
    if seg_end > data_len:
        return None

    segment_table = data[seg_start:seg_end]
    payload_len = sum(segment_table)
    payload_end = seg_end + payload_len
    if payload_end > data_len:
        return None

    page = {
        "header_type": header_type,
        "granule_pos": granule_pos,
        "serial": serial,
        "seq_num": seq_num,
        "crc": crc,
        "segment_table": segment_table,
        "payload": data[seg_end:payload_end],
    }
    return page, payload_end


def _encode_ogg_lacing(payload_len: int) -> bytes | None:
    """Encode a single-packet Ogg segment lacing table, or None if it exceeds one page (65,025 bytes)."""
    full_segments = payload_len // 255
    remainder = payload_len % 255
    if full_segments + 1 > 255:
        return None
    return b"\xff" * full_segments + bytes([remainder])


def _build_ogg_page(
    header_type: int,
    granule_pos: int,
    serial: int,
    seq_num: int,
    payload: bytes,
) -> bytes | None:
    """Build a complete RFC 3533 Ogg page with valid lacing table and CRC-32 checksum."""
    lacing = _encode_ogg_lacing(len(payload))
    if lacing is None:
        return None

    header_prefix = b"OggS\x00" + struct.pack(
        "<BQIII", header_type, granule_pos, serial, seq_num, 0
    )
    page_zero_crc = header_prefix + bytes([len(lacing)]) + lacing + payload
    crc = ogg_crc32(page_zero_crc)
    return page_zero_crc[:22] + struct.pack("<I", crc) + page_zero_crc[26:]


def has_existing_ogg_date_tag(comments: list[bytes]) -> bool:
    """Return True if any Vorbis comment already defines a non-empty date/timestamp field."""
    for raw in comments:
        decoded = raw.decode("utf-8", errors="replace")
        if "=" not in decoded:
            continue
        key, value = decoded.split("=", 1)
        if key.strip().upper() in _OGG_DATE_TAG_NAMES and value.strip():
            return True
    return False


def inject_ogg_opus_timestamp(data: bytes, iso_dt: str) -> bytes | None:
    """
    Inject a DATE=<iso_dt> Vorbis comment into an Ogg Opus (.opus/.ogg) OpusTags header.

    - Validates Page 0 (BOS OpusHead) and Page 1 (single-page OpusTags).
    - Preserves original vendor string, all existing comments (e.g. ENCODER), and trailing bytes.
    - Skips if a date tag already exists, if OpusTags spans multiple pages, or if malformed.
    - Rebuilds only Page 1 (lacing table + RFC 3533 CRC-32); leaves all audio pages untouched.

    Returns:
        Modified Ogg Opus bytes, or None if skipped or invalid.
    """
    parsed0 = _parse_ogg_page(data, 0)
    if parsed0 is None:
        return None
    page0, page0_end = parsed0

    # Page 0 must be Beginning-of-Stream (0x02) carrying OpusHead
    if not (page0["header_type"] & 0x02) or not page0["payload"].startswith(b"OpusHead"):
        return None

    parsed1 = _parse_ogg_page(data, page0_end)
    if parsed1 is None:
        return None
    page1, page1_end = parsed1

    # Page 1 must belong to the same logical bitstream, not be a continuation, and carry OpusTags
    if (
        page1["serial"] != page0["serial"]
        or (page1["header_type"] & 0x01) != 0
        or not page1["payload"].startswith(b"OpusTags")
    ):
        return None

    # Ensure Page 1 contains exactly one complete packet (single-page OpusTags, no muxed audio)
    seg_table = page1["segment_table"]
    if not seg_table or seg_table[-1] == 255 or any(b < 255 for b in seg_table[:-1]):
        return None

    payload = page1["payload"]
    payload_len = len(payload)
    if payload_len < 16:  # 8 ("OpusTags") + 4 (vendor_len) + 4 (comment_count)
        return None

    vendor_len = struct.unpack("<I", payload[8:12])[0]
    pos = 12 + vendor_len
    if pos + 4 > payload_len:
        return None
    vendor_bytes = payload[12:pos]

    comment_count = struct.unpack("<I", payload[pos : pos + 4])[0]
    pos += 4

    comments: list[bytes] = []
    for _ in range(comment_count):
        if pos + 4 > payload_len:
            return None
        c_len = struct.unpack("<I", payload[pos : pos + 4])[0]
        pos += 4
        if pos + c_len > payload_len:
            return None
        comments.append(payload[pos : pos + c_len])
        pos += c_len

    trailing = payload[pos:]

    if has_existing_ogg_date_tag(comments):
        return None

    new_comment = f"DATE={iso_dt}".encode()
    updated_comments = comments + [new_comment]

    parts = [
        b"OpusTags",
        struct.pack("<I", len(vendor_bytes)),
        vendor_bytes,
        struct.pack("<I", len(updated_comments)),
    ]
    for c in updated_comments:
        parts.append(struct.pack("<I", len(c)))
        parts.append(c)
    if trailing:
        parts.append(trailing)
    new_payload = b"".join(parts)

    new_page1 = _build_ogg_page(
        page1["header_type"],
        page1["granule_pos"],
        page1["serial"],
        page1["seq_num"],
        new_payload,
    )
    if new_page1 is None:
        return None

    return data[:page0_end] + new_page1 + data[page1_end:]
