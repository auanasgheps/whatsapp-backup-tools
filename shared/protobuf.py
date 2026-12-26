"""Shared pure-Python Protocol Buffers wire-format primitives.

Provides two complementary decoders:
- Strict stream/bytes decoders (`parse_varint`, `parse_wire_fields`, `wire_bytes`,
  `wire_str`, `wire_int`) that raise `ValueError` on truncated payloads or
  unsupported wire types (used by Android incremental backup replay).
- Lenient offset/bytes decoders (`read_varint`, `iter_wire_fields`) that stop
  cleanly on truncated payloads or unknown wire types (used for best-effort
  iOS CoreData metadata and receipt blobs).
"""

from __future__ import annotations

import io


def parse_varint(stream: io.BytesIO) -> int | None:
    """Decode a variable-length integer from a binary stream. Returns None on EOF."""
    res = 0
    shift = 0
    while True:
        b = stream.read(1)
        if not b:
            if shift == 0:
                return None
            raise ValueError("Truncated varint in stream")
        val = b[0]
        res |= (val & 0x7F) << shift
        if not (val & 0x80):
            break
        shift += 7
    return res


def parse_wire_fields(data: bytes) -> dict[int, list[tuple[int, bytes | int]]]:
    """Parse raw protobuf wire bytes into a mapping of field_number -> list of (wire_type, value)."""
    stream = io.BytesIO(data)
    fields: dict[int, list[tuple[int, bytes | int]]] = {}
    while True:
        tag = parse_varint(stream)
        if tag is None:
            break
        wire_type = tag & 0x07
        field_num = tag >> 3
        if wire_type == 0:
            val = parse_varint(stream)
            if val is None:
                raise ValueError(f"Truncated varint value for field {field_num}")
            fields.setdefault(field_num, []).append((wire_type, val))
        elif wire_type == 1:
            val_bytes = stream.read(8)
            if len(val_bytes) < 8:
                raise ValueError(f"Truncated 64-bit field {field_num}")
            fields.setdefault(field_num, []).append((wire_type, val_bytes))
        elif wire_type == 2:
            length = parse_varint(stream)
            if length is None:
                raise ValueError(f"Truncated length for field {field_num}")
            val_bytes = stream.read(length)
            if len(val_bytes) < length:
                raise ValueError(f"Truncated payload for field {field_num}")
            fields.setdefault(field_num, []).append((wire_type, val_bytes))
        elif wire_type == 5:
            val_bytes = stream.read(4)
            if len(val_bytes) < 4:
                raise ValueError(f"Truncated 32-bit field {field_num}")
            fields.setdefault(field_num, []).append((wire_type, val_bytes))
        else:
            raise ValueError(f"Unsupported wire type {wire_type} for field {field_num}")
    return fields


def wire_bytes(
    fields: dict[int, list[tuple[int, bytes | int]]],
    field_num: int,
) -> bytes | None:
    """Return the first bytes payload for field_num, or None if absent or not bytes."""
    entries = fields.get(field_num)
    if not entries:
        return None
    val = entries[0][1]
    return val if isinstance(val, bytes) else None


def wire_str(
    fields: dict[int, list[tuple[int, bytes | int]]],
    field_num: int,
    default: str = "",
) -> str:
    """Decode the first bytes payload for field_num as UTF-8, or return default."""
    raw = wire_bytes(fields, field_num)
    return raw.decode("utf-8", errors="replace") if raw is not None else default


def wire_int(
    fields: dict[int, list[tuple[int, bytes | int]]],
    field_num: int,
    default: int = 0,
) -> int:
    """Return the first varint integer for field_num, or default if absent or not int."""
    entries = fields.get(field_num)
    if not entries:
        return default
    val = entries[0][1]
    return val if isinstance(val, int) else default


def read_varint(data: bytes, offset: int) -> tuple[int, int]:
    """Read a base-128 varint from data starting at offset."""
    val = 0
    shift = 0
    n = len(data)
    while offset < n:
        if shift >= 70:
            raise ValueError("Varint overflow: exceeds 70-bit limit in protobuf payload")
        b = data[offset]
        offset += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, offset
        shift += 7
    raise ValueError("Truncated varint in protobuf payload")


def iter_wire_fields(data: bytes) -> list[tuple[int, int, bytes | int]]:
    """Decode top-level protobuf wire fields as (field_num, wire_type, value)."""
    fields: list[tuple[int, int, bytes | int]] = []
    offset = 0
    n = len(data)
    while offset < n:
        try:
            tag, offset = read_varint(data, offset)
        except ValueError:
            break
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            try:
                val, offset = read_varint(data, offset)
            except ValueError:
                break
            fields.append((field_num, wire_type, val))
        elif wire_type == 2:
            try:
                length, offset = read_varint(data, offset)
            except ValueError:
                break
            if length < 0 or offset + length > n:
                break
            fields.append((field_num, wire_type, data[offset : offset + length]))
            offset += length
        elif wire_type == 1:
            if offset + 8 > n:
                break
            fields.append((field_num, wire_type, data[offset : offset + 8]))
            offset += 8
        elif wire_type == 5:
            if offset + 4 > n:
                break
            fields.append((field_num, wire_type, data[offset : offset + 4]))
            offset += 4
        else:
            break
    return fields


def extract_ios_sticker_audio(metadata_bytes: bytes | None) -> dict[str, object] | None:
    """Extract sound-sticker audio metadata from iOS ZWAMEDIAITEM.ZMETADATA (Tag 32 -> Tag 14).

    Never returns CDN URLs, direct paths, or media keys so callers can safely
    serialize the resulting dict into API JSON or preserved service metadata.
    """
    if not metadata_bytes or not isinstance(metadata_bytes, (bytes, bytearray)):
        return None
    for field_num, wire_type, val in iter_wire_fields(bytes(metadata_bytes)):
        if field_num != 32 or wire_type != 2 or not isinstance(val, bytes):
            continue
        for sub_num, sub_wire, sub_val in iter_wire_fields(val):
            if sub_num != 14 or sub_wire != 2 or not isinstance(sub_val, bytes):
                continue
            mime = "audio/ogg; codecs=opus"
            duration = 0
            file_size = 0
            sha256: bytes | None = None
            for a_num, a_wire, a_val in iter_wire_fields(sub_val):
                if a_wire == 2 and isinstance(a_val, bytes):
                    if a_num == 2 and a_val:
                        mime = a_val.decode("utf-8", errors="replace").strip() or mime
                    elif a_num == 3 and len(a_val) == 32:
                        sha256 = a_val
                elif a_wire == 0 and isinstance(a_val, int):
                    if a_num == 4 and a_val > 0:
                        file_size = a_val
                    elif a_num == 5 and a_val > 0:
                        duration = a_val
            return {
                "mime": mime,
                "duration": duration,
                "file_size": file_size,
                "sha256": sha256,
            }
    return None
