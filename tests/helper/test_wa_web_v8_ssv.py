"""Unit tests for V8 SerializedScriptValue (SSV) deserializer and IDB store reader."""

from __future__ import annotations

import struct

import pytest
from wab_helper.wa_web import models, v8_ssv

pytestmark = pytest.mark.helper


def _uvarint(value: int) -> bytes:
    out = bytearray()
    n = value
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _ssv_str(text: str) -> bytes:
    raw = text.encode("latin-1")
    return b"\x22" + _uvarint(len(raw)) + raw


def _encode_idb_int(value: int) -> bytes:
    out = bytearray()
    n = value
    while True:
        out.append(n & 0xFF)
        n >>= 8
        if not n:
            return bytes(out)


def _encode_idb_prefix(db_id: int, store_id: int, index_id: int) -> bytes:
    b_db = _encode_idb_int(db_id)
    b_st = _encode_idb_int(store_id)
    b_ix = _encode_idb_int(index_id)
    meta = ((len(b_db) - 1) << 5) | ((len(b_st) - 1) << 2) | (len(b_ix) - 1)
    return bytes([meta]) + b_db + b_st + b_ix


def _encode_idb_str(text: str) -> bytes:
    raw = text.encode("utf-16-be")
    return _uvarint(len(raw) // 2) + raw


def test_v8_ssv_envelope_padding_verify_count_and_errors() -> None:
    """Validate Blink trailer truncation, EOF, padding, kVerifyObjectCount, depth, and bad tags."""
    # Truncated Blink TrailerOffsetTag
    with pytest.raises(ValueError, match="Truncated Blink TrailerOffsetTag"):
        v8_ssv.parse_v8_ssv(b"\xff\x15\xfe\x00\x00\x00")

    # Empty stream / unexpected EOF
    with pytest.raises(ValueError, match="Unexpected EOF"):
        v8_ssv.parse_v8_ssv(b"\xff\x0f\x00\x00")

    # Padding + kVerifyObjectCount(3) + True
    assert v8_ssv.parse_v8_ssv(b"\xff\x0f\x00\x3f\x03\x00\x54") is True

    # Unsupported tag
    with pytest.raises(ValueError, match="Unsupported V8 SSV tag 0x99"):
        v8_ssv.parse_v8_ssv(b"\xff\x0f\x99")

    # Exceeding MAX_SSV_DEPTH via nested string objects ('s' wraps a value)
    too_deep = b"\xff\x0f" + (b"\x73" * (models.MAX_SSV_DEPTH + 2)) + b"\x54"
    with pytest.raises(ValueError, match="nesting depth exceeded"):
        v8_ssv.parse_v8_ssv(too_deep)

    # Invalid ObjectReference ID
    with pytest.raises(ValueError, match="Invalid V8 ObjectReference ID 7"):
        v8_ssv.parse_v8_ssv(b"\xff\x0f\x5e\x07")


def test_v8_ssv_scalar_and_boxed_tags_with_object_references() -> None:
    """Decode holes, uint32, BigInt, Date, boxed primitives, and RegExp with ref tracking."""
    body = bytearray()
    body.append(0x6F)  # root obj (id=0)

    body.extend(_ssv_str("hole"))
    body.append(0x2D)  # kTheHole -> normalized to None on object

    body.extend(_ssv_str("u32"))
    body.extend(b"\x55" + _uvarint(300_000_000))

    body.extend(_ssv_str("bi_pos"))
    pos_bytes = (123456789).to_bytes(4, "little")
    body.extend(b"\x5a" + _uvarint(len(pos_bytes) << 1) + pos_bytes)

    body.extend(_ssv_str("bi_neg"))
    neg_bytes = (987654321).to_bytes(4, "little")
    body.extend(b"\x5a" + _uvarint((len(neg_bytes) << 1) | 1) + neg_bytes)

    body.extend(_ssv_str("dt"))  # id=1
    body.extend(b"\x44" + struct.pack("<d", 1700000000000.0))

    body.extend(_ssv_str("t_obj"))  # id=2
    body.append(0x79)
    body.extend(_ssv_str("f_obj"))  # id=3
    body.append(0x78)

    body.extend(_ssv_str("n_obj"))  # id=4
    body.extend(b"\x6e" + struct.pack("<d", 3.5))

    body.extend(_ssv_str("s_obj"))  # id=5
    body.extend(b"\x73" + _ssv_str("boxed"))

    body.extend(_ssv_str("bi_obj"))  # id=6
    bo_bytes = (42).to_bytes(1, "little")
    body.extend(b"\x7a" + _uvarint(len(bo_bytes) << 1) + bo_bytes)

    body.extend(_ssv_str("re"))  # id=7
    body.extend(b"\x52" + _ssv_str("^abc$") + _uvarint(2))

    body.extend(_ssv_str("dt_ref"))
    body.extend(b"\x5e\x01")
    body.extend(_ssv_str("s_ref"))
    body.extend(b"\x5e\x05")

    body.extend(b"\x7b" + _uvarint(13))

    parsed = v8_ssv.parse_v8_ssv(b"\xff\x0f" + bytes(body))
    assert parsed["hole"] is None
    assert parsed["u32"] == 300_000_000
    assert parsed["bi_pos"] == 123456789
    assert parsed["bi_neg"] == -987654321
    assert parsed["dt"] == 1700000000000.0
    assert parsed["t_obj"] is True
    assert parsed["f_obj"] is False
    assert parsed["n_obj"] == 3.5
    assert parsed["s_obj"] == "boxed"
    assert parsed["bi_obj"] == 42
    assert parsed["re"] == "^abc$"
    assert parsed["dt_ref"] == 1700000000000.0
    assert parsed["s_ref"] == "boxed"


def test_v8_ssv_collections_and_array_buffers() -> None:
    """Decode dense/sparse arrays, Maps, Sets, and ArrayBuffers with trailing ArrayBufferViews."""
    body = bytearray()
    body.append(0x6F)  # root (id=0)

    # Dense array with trailing property pair
    body.extend(_ssv_str("dense"))  # id=1
    body.extend(b"\x41" + _uvarint(2))
    body.extend(b"\x55\x01")
    body.extend(b"\x55\x02")
    body.extend(_ssv_str("extraProp"))
    body.extend(b"\x54")
    body.extend(b"\x24" + _uvarint(1) + _uvarint(2))

    # Sparse array skipping undefined/hole
    body.extend(_ssv_str("sparse"))  # id=2
    body.extend(b"\x61" + _uvarint(10))
    body.extend(_ssv_str("0"))
    body.extend(b"\x55\x09")
    body.extend(_ssv_str("1"))
    body.append(0x5F)  # undefined -> skipped
    body.extend(_ssv_str("2"))
    body.append(0x2D)  # hole -> skipped
    body.extend(b"\x40" + _uvarint(3) + _uvarint(10))

    # Map
    body.extend(_ssv_str("map"))  # id=3
    body.append(0x3B)
    body.extend(_ssv_str("k1"))
    body.extend(b"\x55\x07")
    body.extend(b"\x3a" + _uvarint(2))

    # Set
    body.extend(_ssv_str("set"))  # id=4
    body.append(0x27)
    body.extend(_ssv_str("alpha"))
    body.extend(_ssv_str("beta"))
    body.extend(b"\x2c" + _uvarint(2))

    # ArrayBuffer + immediate ArrayBufferView (view id=6)
    body.extend(_ssv_str("buf"))  # buf id=5
    raw_bytes = b"\xde\xad\xbe\xef"
    body.extend(b"\x42" + _uvarint(len(raw_bytes)) + raw_bytes)
    body.extend(b"\x56\x01\x00\x04\x00")  # Uint8Array offset=0 len=4 flags=0

    # ObjectReference to ArrayBuffer + trailing ArrayBufferView
    body.extend(_ssv_str("buf_ref"))
    body.extend(b"\x5e\x05")
    body.extend(b"\x56\x01\x01\x02\x00")

    body.extend(b"\x7b" + _uvarint(6))

    parsed = v8_ssv.parse_v8_ssv(b"\xff\x0f" + bytes(body))
    assert parsed["dense"] == [1, 2]
    assert parsed["sparse"] == {"0": 9}
    assert parsed["map"] == [("k1", 7)]
    assert parsed["set"] == ["alpha", "beta"]
    assert parsed["buf"] == raw_bytes
    assert parsed["buf_ref"] == raw_bytes


def test_v8_ssv_truncated_primitives_raise() -> None:
    """Truncated double, string, BigInt, and ArrayBuffer payloads raise explicit ValueError."""
    with pytest.raises(ValueError, match="Truncated V8 double"):
        v8_ssv.parse_v8_ssv(b"\xff\x0f\x4e\x01\x02")

    with pytest.raises(ValueError, match="Truncated V8 string"):
        v8_ssv.parse_v8_ssv(b"\xff\x0f\x22\x10abc")

    with pytest.raises(ValueError, match="Truncated V8 BigInt"):
        v8_ssv.parse_v8_ssv(b"\xff\x0f\x5a\x10\x01")

    with pytest.raises(ValueError, match="Truncated V8 ArrayBuffer"):
        v8_ssv.parse_v8_ssv(b"\xff\x0f\x42\x08\x01\x02")


def test_find_model_storage_stores_and_extract_errors() -> None:
    """Verify missing DB/store errors and partial vs total deserialization failure handling."""
    with pytest.raises(models.LevelDBParseError, match="model-storage"):
        v8_ssv._find_model_storage_stores({b"short": b"\x01"})

    db_meta_key = (
        _encode_idb_prefix(0, 0, 0)
        + bytes([201])
        + _encode_idb_str("https_web.whatsapp.com_0")
        + _encode_idb_str("model-storage")
    )
    records = {db_meta_key: _encode_idb_int(3)}
    with pytest.raises(models.LevelDBParseError, match="no 'contact' object store"):
        v8_ssv._find_model_storage_stores(records)

    # Extract store with one corrupt record and one valid dict record -> returns valid dict
    k_bad = _encode_idb_prefix(3, 5, 1) + b"a"
    k_ok = _encode_idb_prefix(3, 5, 1) + b"b"
    valid_val = _uvarint(1) + b"\xff\x0f\x6f" + _ssv_str("id") + _ssv_str("15550101") + b"\x7b\x01"
    corrupt_val = _uvarint(1) + b"\xff\x0f\x99"

    items = v8_ssv._extract_store_objects({k_bad: corrupt_val, k_ok: valid_val}, 3, 5)
    assert items == [{"id": "15550101"}]

    # Store where every record fails to deserialize raises LevelDBParseError
    with pytest.raises(models.LevelDBParseError, match="none deserialized into objects"):
        v8_ssv._extract_store_objects({k_bad: corrupt_val}, 3, 5)


def test_v8_ssv_array_buffer_view_flags_varint_and_partial_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """v14+ ArrayBufferView skips the 4th flags varint; partial failures emit a warning."""
    # V8 v14: object { view: ArrayBuffer(2) + View(subtag=1, off=0, len=2, flags=0), id: "ok" }
    payload_v14 = (
        b"\xff\x0e"
        b"o"
        + _ssv_str("view")
        + b"B\x02hi"
        + b"V\x01\x00\x02\x00"
        + _ssv_str("id")
        + _ssv_str("ok")
        + b"{\x02"
    )
    parsed_v14 = v8_ssv.parse_v8_ssv(payload_v14)
    assert parsed_v14 == {"view": b"hi", "id": "ok"}

    # Partial store failure emits warning mentioning failed_count
    k_bad = _encode_idb_prefix(3, 5, 1) + b"a"
    k_ok = _encode_idb_prefix(3, 5, 1) + b"b"
    valid_val = _uvarint(1) + b"\xff\x0f\x6f" + _ssv_str("id") + _ssv_str("15550101") + b"\x7b\x01"
    corrupt_val = _uvarint(1) + b"\xff\x0f\x99"
    with caplog.at_level("WARNING", logger="wab_helper.wa_web.v8_ssv"):
        items = v8_ssv._extract_store_objects({k_bad: corrupt_val, k_ok: valid_val}, 3, 5)
    assert items == [{"id": "15550101"}]
    assert any("1 of 2 record(s) failed" in rec.message for rec in caplog.records)
