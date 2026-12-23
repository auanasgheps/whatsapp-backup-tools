"""
Pure-Python PNG eXIf metadata parser and injector.

Provides PNG chunk validation, non-destructive detection of existing eXIf/tIME/XMP
date metadata, and atomic eXIf chunk insertion using standard IEEE CRC-32.
"""

from __future__ import annotations

import struct
import zlib

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_XMP_KEYWORD = b"XML:com.adobe.xmp\x00"
_MAX_XMP_DECOMPRESS_BYTES = 1024 * 1024  # 1 MiB safety cap for compressed XMP
_XMP_DATE_MARKERS = (
    b"CreateDate",
    b"DateTimeOriginal",
    b"ModifyDate",
    b"DateCreated",
)


def _extract_itxt_text(chunk_data: bytes) -> bytes | None:
    """
    Parse a PNG iTXt chunk starting with _XMP_KEYWORD and return uncompressed text bytes.
    Returns None if the chunk is malformed, uses an unknown compression method, or cannot
    be safely decompressed.
    """
    pos = len(_XMP_KEYWORD)
    if pos + 2 > len(chunk_data):
        return None
    compression_flag = chunk_data[pos]
    compression_method = chunk_data[pos + 1]
    pos += 2

    # Skip null-terminated language tag and translated keyword
    lang_end = chunk_data.find(b"\x00", pos)
    if lang_end == -1:
        return None
    trans_end = chunk_data.find(b"\x00", lang_end + 1)
    if trans_end == -1:
        return None
    raw_text = chunk_data[trans_end + 1 :]

    if compression_flag == 0:
        return raw_text
    if compression_flag == 1 and compression_method == 0:
        try:
            decompressor = zlib.decompressobj()
            decompressed = decompressor.decompress(raw_text, _MAX_XMP_DECOMPRESS_BYTES)
            if not decompressor.eof or decompressor.unconsumed_tail:
                return None
            return decompressed
        except zlib.error:
            return None
    return None


def _has_xmp_date_tag(chunk_data: bytes) -> bool:
    """Return True if an iTXt XMP chunk already contains a date/time tag (or cannot be inspected)."""
    if not chunk_data.startswith(_XMP_KEYWORD):
        return False
    xmp_text = _extract_itxt_text(chunk_data)
    if xmp_text is None:
        # Conservatively treat uninspectable compressed/malformed XMP as present
        return True
    return any(marker in xmp_text for marker in _XMP_DATE_MARKERS)


def _build_png_chunk(chunk_type: bytes, chunk_data: bytes) -> bytes:
    """Build a PNG chunk with 4-byte length, 4-byte type, data, and IEEE CRC-32."""
    crc = zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF
    return struct.pack(">I", len(chunk_data)) + chunk_type + chunk_data + struct.pack(">I", crc)


def inject_png_exif(data: bytes, tiff_payload: bytes) -> bytes | None:
    """
    Inject an eXIf chunk containing raw TIFF bytes into a PNG image before IEND.

    Skips safely (returns None) if:
    - Data is not a valid PNG or has truncated/malformed chunks.
    - An eXIf or tIME chunk is already present.
    - An iTXt XMP chunk already contains a date/time tag.
    - No IEND chunk is found.
    """
    if len(data) < len(PNG_SIGNATURE) + 12 or not data.startswith(PNG_SIGNATURE):
        return None

    pos = len(PNG_SIGNATURE)
    data_len = len(data)
    iend_offset: int | None = None

    while pos < data_len:
        if pos + 8 > data_len:
            return None
        chunk_len = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        chunk_data_start = pos + 8
        chunk_data_end = chunk_data_start + chunk_len
        chunk_end = chunk_data_end + 4
        if chunk_end > data_len:
            return None

        if pos == len(PNG_SIGNATURE) and chunk_type != b"IHDR":
            return None

        if chunk_type in (b"eXIf", b"tIME"):
            return None

        if chunk_type == b"iTXt":
            chunk_data = data[chunk_data_start:chunk_data_end]
            if _has_xmp_date_tag(chunk_data):
                return None

        if chunk_type == b"IEND":
            if chunk_len != 0:
                return None
            iend_offset = pos
            break

        pos = chunk_end

    if iend_offset is None:
        return None

    exif_chunk = _build_png_chunk(b"eXIf", tiff_payload)
    return data[:iend_offset] + exif_chunk + data[iend_offset:]
