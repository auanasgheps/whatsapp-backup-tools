"""V8 SerializedScriptValue (SSV) deserializer and IndexedDB model-storage store reader."""

from __future__ import annotations

import logging
import struct
from typing import Any

from .leveldb import (
    _read_idb_string_with_length,
    _read_uvarint,
    _try_decode_idb_key_prefix,
)
from .models import (
    _SENTINEL_HOLE,
    _SENTINEL_UNDEFINED,
    MAX_SSV_DEPTH,
    TARGET_DB_NAME,
    TARGET_STORE_NAMES,
    LevelDBParseError,
)

_logger = logging.getLogger(__name__)


class V8Deserializer:
    """Structural V8 SerializedScriptValue parser tracking depth and ObjectReferences."""

    def __init__(self, payload: bytes) -> None:
        self._data = payload
        self._pos = 0
        self._objects: list[Any] = []
        self._trailer_offset: int | None = None
        self._v8_version = 0
        self._depth = 0

    def parse(self) -> Any:
        """Consume Blink/V8 envelope headers and return the deserialized root value."""
        self._consume_envelope()
        return self._read_value()

    def _consume_envelope(self) -> None:
        # Handle optional Blink envelope (0xFF <ver> [0xFE <8B><4B>]) before V8 (0xFF <ver>).
        for _ in range(2):
            if self._pos < len(self._data) and self._data[self._pos] == 0xFF:
                self._pos += 1
                version, self._pos = _read_uvarint(self._data, self._pos)
                if self._pos < len(self._data) and self._data[self._pos] == 0xFE:
                    if self._pos + 13 > len(self._data):
                        raise ValueError("Truncated Blink TrailerOffsetTag header")
                    t_offset, _ = struct.unpack(">QI", self._data[self._pos + 1 : self._pos + 13])
                    # Offset 0 means Blink wrote no trailer (zero offset and size).
                    self._trailer_offset = t_offset if t_offset > 0 else None
                    self._pos += 13
                else:
                    self._v8_version = version

    def _read_tag(self) -> int:
        limit = self._trailer_offset if self._trailer_offset is not None else len(self._data)
        limit = min(limit, len(self._data))
        while self._pos < limit:
            tag = self._data[self._pos]
            self._pos += 1
            if tag != 0x00:  # Skip kPadding alignment bytes
                return tag
        raise ValueError("Unexpected EOF in V8 SSV stream")

    def _peek_tag(self) -> int | None:
        idx = self._pos
        limit = self._trailer_offset if self._trailer_offset is not None else len(self._data)
        limit = min(limit, len(self._data))
        while idx < limit:
            tag = self._data[idx]
            if tag != 0x00:
                return tag
            idx += 1
        return None

    def _read_uvarint_local(self) -> int:
        val, next_pos = _read_uvarint(self._data, self._pos)
        self._pos = next_pos
        return val

    def _register_object(self, value: Any) -> int:
        obj_id = len(self._objects)
        self._objects.append(value)
        return obj_id

    def _read_value(self) -> Any:
        self._depth += 1
        if self._depth > MAX_SSV_DEPTH:
            raise ValueError("V8 SSV nesting depth exceeded")
        try:
            return self._read_value_inner()
        finally:
            self._depth -= 1

    def _read_value_inner(self) -> Any:
        tag = self._read_tag()
        while tag == 0x3F:  # '?' kVerifyObjectCount
            _ = self._read_uvarint_local()
            tag = self._read_tag()

        if tag == 0x30:  # '0' kNull
            return None
        if tag == 0x5F:  # '_' kUndefined
            return _SENTINEL_UNDEFINED
        if tag == 0x2D:  # '-' kTheHole
            return _SENTINEL_HOLE
        if tag == 0x54:  # 'T' kTrue
            return True
        if tag == 0x46:  # 'F' kFalse
            return False
        if tag == 0x49:  # 'I' kInt32 (ZigZag)
            raw = self._read_uvarint_local()
            return (raw >> 1) ^ -(raw & 1)
        if tag == 0x55:  # 'U' kUint32
            return self._read_uvarint_local()
        if tag == 0x4E:  # 'N' kDouble
            return self._read_double()
        if tag == 0x22:  # '"' kOneByteString (Latin-1)
            return self._read_string("latin-1")
        if tag == 0x53:  # 'S' kUtf8String
            return self._read_string("utf-8")
        if tag == 0x63:  # 'c' kTwoByteString (UTF-16LE)
            return self._read_string("utf-16-le")
        if tag == 0x5A:  # 'Z' kBigInt
            return self._read_bigint()
        if tag == 0x44:  # 'D' kDate
            self._register_object(None)
            dt_ms = self._read_double()
            self._objects[-1] = dt_ms
            return dt_ms
        if tag == 0x79:  # 'y' kTrueObject
            self._register_object(True)
            return True
        if tag == 0x78:  # 'x' kFalseObject
            self._register_object(False)
            return False
        if tag == 0x6E:  # 'n' kNumberObject
            self._register_object(None)
            num = self._read_double()
            self._objects[-1] = num
            return num
        if tag == 0x73:  # 's' kStringObject
            obj_id = self._register_object("")
            text = self._read_value()
            self._objects[obj_id] = text
            return text
        if tag == 0x7A:  # 'z' kBigIntObject
            obj_id = self._register_object(0)
            num = self._read_bigint()
            self._objects[obj_id] = num
            return num
        if tag == 0x52:  # 'R' kRegExp
            obj_id = self._register_object("")
            pattern = self._read_value()
            _flags = self._read_uvarint_local()
            self._objects[obj_id] = pattern
            return pattern
        if tag == 0x6F:  # 'o' kBeginJSObject
            obj: dict[str, Any] = {}
            self._register_object(obj)
            while True:
                if self._peek_tag() == 0x7B:  # '{' kEndJSObject
                    self._read_tag()
                    _num_props = self._read_uvarint_local()
                    return obj
                prop_key = self._read_value()
                prop_val = self._read_value()
                if prop_val is _SENTINEL_UNDEFINED or prop_val is _SENTINEL_HOLE:
                    prop_val = None
                if isinstance(prop_key, (str, int)):
                    obj[str(prop_key)] = prop_val
        if tag == 0x41:  # 'A' kBeginDenseJSArray
            arr: list[Any] = []
            self._register_object(arr)
            length = self._read_uvarint_local()
            for _ in range(length):
                elem = self._read_value()
                arr.append(None if elem in (_SENTINEL_UNDEFINED, _SENTINEL_HOLE) else elem)
            while self._peek_tag() != 0x24:  # '$' kEndDenseJSArray
                _ = self._read_value()
                _ = self._read_value()
            self._read_tag()
            _ = self._read_uvarint_local()  # num_properties
            _ = self._read_uvarint_local()  # length
            return arr
        if tag == 0x61:  # 'a' kBeginSparseJSArray
            sparse: dict[str, Any] = {}
            self._register_object(sparse)
            _length = self._read_uvarint_local()
            while self._peek_tag() != 0x40:  # '@' kEndSparseJSArray
                k = self._read_value()
                v = self._read_value()
                if v not in (_SENTINEL_UNDEFINED, _SENTINEL_HOLE):
                    sparse[str(k)] = v
            self._read_tag()
            _ = self._read_uvarint_local()  # num_properties
            _ = self._read_uvarint_local()  # length
            return sparse
        if tag == 0x3B:  # ';' kBeginJSMap
            entries: list[tuple[Any, Any]] = []
            self._register_object(entries)
            while self._peek_tag() != 0x3A:  # ':' kEndJSMap
                k = self._read_value()
                v = self._read_value()
                entries.append((k, v))
            self._read_tag()
            _ = self._read_uvarint_local()
            return entries
        if tag == 0x27:  # '\'' kBeginJSSet
            items: list[Any] = []
            self._register_object(items)
            while self._peek_tag() != 0x2C:  # ',' kEndJSSet
                items.append(self._read_value())
            self._read_tag()
            _ = self._read_uvarint_local()
            return items
        if tag == 0x42:  # 'B' kArrayBuffer
            byte_len = self._read_uvarint_local()
            if self._pos + byte_len > len(self._data):
                raise ValueError("Truncated V8 ArrayBuffer payload")
            raw = self._data[self._pos : self._pos + byte_len]
            self._pos += byte_len
            self._register_object(raw)
            if self._peek_tag() == 0x56:  # 'V' kArrayBufferView immediately following buffer
                self._skip_array_buffer_view()
            return raw
        if tag == 0x5E:  # '^' kObjectReference
            ref_id = self._read_uvarint_local()
            if ref_id >= len(self._objects):
                raise ValueError(f"Invalid V8 ObjectReference ID {ref_id}")
            val = self._objects[ref_id]
            if self._peek_tag() == 0x56:  # 'V' kArrayBufferView sharing a referenced ArrayBuffer
                self._skip_array_buffer_view()
            return val

        raise ValueError(f"Unsupported V8 SSV tag 0x{tag:02x} at offset {self._pos - 1}")

    def _read_double(self) -> float:
        if self._pos + 8 > len(self._data):
            raise ValueError("Truncated V8 double")
        val = struct.unpack("<d", self._data[self._pos : self._pos + 8])[0]
        self._pos += 8
        return float(val)

    def _read_string(self, encoding: str) -> str:
        byte_len = self._read_uvarint_local()
        if self._pos + byte_len > len(self._data):
            raise ValueError(f"Truncated V8 string ({encoding})")
        raw = self._data[self._pos : self._pos + byte_len]
        self._pos += byte_len
        return raw.decode(encoding, errors="replace")

    def _read_bigint(self) -> int:
        bitfield = self._read_uvarint_local()
        sign_negative = (bitfield & 1) == 1
        byte_len = bitfield >> 1
        if self._pos + byte_len > len(self._data):
            raise ValueError("Truncated V8 BigInt")
        mag = int.from_bytes(self._data[self._pos : self._pos + byte_len], "little")
        self._pos += byte_len
        return -mag if sign_negative else mag

    def _skip_array_buffer_view(self) -> None:
        self._read_tag()  # consume 0x56
        _ = self._read_uvarint_local()  # ArrayBufferViewSubTag
        _ = self._read_uvarint_local()  # byteOffset
        _ = self._read_uvarint_local()  # byteLength
        if self._v8_version >= 14:
            _ = self._read_uvarint_local()  # flags (added in V8 SSV v14)
        self._register_object(b"")


def parse_v8_ssv(ssv_bytes: bytes) -> Any:
    """Deserialize raw Blink/V8 SerializedScriptValue bytes into Python structures."""
    return V8Deserializer(ssv_bytes).parse()


def parse_idb_record_value(raw_val: bytes) -> Any:
    """Strip IndexedDB version varint prefix and deserialize the V8 SSV object."""
    _, pos = _read_uvarint(raw_val, 0)
    return parse_v8_ssv(raw_val[pos:])


def _find_model_storage_stores(records: dict[bytes, bytes]) -> tuple[int, dict[str, int]]:
    """Locate IndexedDB database_id for 'model-storage' and dynamic target store IDs."""
    model_db_id: int | None = None
    for key, val in records.items():
        if len(key) < 6:
            continue
        decoded = _try_decode_idb_key_prefix(key)
        if decoded is None:
            continue
        db_id, store_id, idx_id, pos = decoded
        if db_id == 0 and store_id == 0 and idx_id == 0 and pos < len(key) and key[pos] == 201:
            pos += 1
            origin, pos = _read_idb_string_with_length(key, pos)
            db_name, _ = _read_idb_string_with_length(key, pos)
            if "web.whatsapp.com" in origin and db_name == TARGET_DB_NAME:
                model_db_id = int.from_bytes(val, "little")
                break

    if model_db_id is None:
        raise LevelDBParseError("Could not find 'model-storage' database in IndexedDB")

    stores: dict[str, int] = {}
    for key, val in records.items():
        if len(key) < 7:
            continue
        decoded = _try_decode_idb_key_prefix(key)
        if decoded is None:
            continue
        db_id, store_id, idx_id, pos = decoded
        if (
            db_id == model_db_id
            and store_id == 0
            and idx_id == 0
            and pos < len(key)
            and key[pos] == 50
        ):
            target_store_id, next_pos = _read_uvarint(key, pos + 1)
            if next_pos < len(key) and key[next_pos] == 0:  # kObjectStoreMetaDataName
                store_name = val.decode("utf-16-be", errors="replace")
                if store_name in TARGET_STORE_NAMES:
                    stores[store_name] = target_store_id

    missing = [name for name in TARGET_STORE_NAMES if name not in stores]
    if "contact" in missing:
        raise LevelDBParseError(
            f"'model-storage' database (id {model_db_id}) has no 'contact' object store; "
            f"found stores: {sorted(stores)}"
        )
    return model_db_id, stores


def _extract_store_objects(
    records: dict[bytes, bytes], model_db_id: int, store_id: int
) -> list[dict[str, Any]]:
    """Extract and deserialize all dictionary objects in one IndexedDB ObjectStore."""
    items: list[dict[str, Any]] = []
    seen = 0
    failed_count = 0
    first_error: str | None = None
    for key, val in records.items():
        decoded = _try_decode_idb_key_prefix(key)
        if decoded is None:
            continue
        db_id, k_store_id, idx_id, _ = decoded
        if db_id == model_db_id and k_store_id == store_id and idx_id == 1:
            seen += 1
            try:
                parsed = parse_idb_record_value(val)
            except (ValueError, LevelDBParseError) as exc:
                failed_count += 1
                if first_error is None:
                    first_error = f"{exc} (value head: {val[:24].hex()})"
                continue
            if isinstance(parsed, dict):
                items.append(parsed)
    if seen > 0 and not items:
        raise LevelDBParseError(
            f"Store {store_id} holds {seen} record(s) but none deserialized into objects; "
            f"first error: {first_error}"
        )
    if failed_count > 0:
        _logger.warning(
            "Store %d: %d of %d record(s) failed V8 SSV deserialization; first error: %s",
            store_id,
            failed_count,
            seen,
            first_error,
        )
    return items
