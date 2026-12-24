"""Synthetic tests for SpiderMonkey StructuredClone decoding and Firefox IndexedDB reading."""

from __future__ import annotations

import sqlite3
import struct
from pathlib import Path
from typing import Any

import pytest
from wab_helper.wa_web.gecko_sc import (
    parse_structured_clone,
    read_gecko_model_storage_stores,
)
from wab_helper.wa_web.models import (
    SCTAG_ARRAY_OBJECT,
    SCTAG_BACK_REFERENCE_OBJECT,
    SCTAG_BOOLEAN,
    SCTAG_END_OF_KEYS,
    SCTAG_HEADER,
    SCTAG_INT32,
    SCTAG_NULL,
    SCTAG_OBJECT_OBJECT,
    SCTAG_STRING,
    SCTAG_UNDEFINED,
    GeckoParseError,
)

pytestmark = pytest.mark.helper


def _encode_snappy_uncompressed(data: bytes) -> bytes:
    """Encode arbitrary bytes as valid raw Snappy using literal chunks only."""
    n = len(data)
    out = bytearray()
    while True:
        chunk = n & 0x7F
        n >>= 7
        if n:
            out.append(chunk | 0x80)
        else:
            out.append(chunk)
            break

    pos = 0
    while pos < len(data):
        part = data[pos : pos + 60]
        out.append(((len(part) - 1) << 2) | 0x00)
        out.extend(part)
        pos += len(part)
    return bytes(out)


def _sc_pair(tag: int, data: int) -> bytes:
    return struct.pack("<II", data, tag)


def _sc_str(text: str) -> bytes:
    try:
        raw = text.encode("latin-1")
        data = 0x80000000 | len(raw)
    except UnicodeEncodeError:
        raw = text.encode("utf-16-le")
        data = len(text)
    pad = (8 - (len(raw) % 8)) % 8
    return _sc_pair(SCTAG_STRING, data) + raw + (b"\x00" * pad)


def _sc_val(value: Any) -> bytes:
    if value is None:
        return _sc_pair(SCTAG_NULL, 0)
    if isinstance(value, bool):
        return _sc_pair(SCTAG_BOOLEAN, 1 if value else 0)
    if isinstance(value, int):
        return _sc_pair(SCTAG_INT32, value & 0xFFFFFFFF)
    if isinstance(value, float):
        return struct.pack("<d", value)
    if isinstance(value, str):
        return _sc_str(value)
    if isinstance(value, dict):
        buf = bytearray(_sc_pair(SCTAG_OBJECT_OBJECT, 0))
        for k, v in value.items():
            buf.extend(_sc_str(k))
            buf.extend(_sc_val(v))
        buf.extend(_sc_pair(SCTAG_END_OF_KEYS, 0))
        return bytes(buf)
    if isinstance(value, list):
        buf = bytearray(_sc_pair(SCTAG_ARRAY_OBJECT, 0))
        for idx, item in enumerate(value):
            buf.extend(_sc_pair(SCTAG_INT32, idx))
            buf.extend(_sc_val(item))
        buf.extend(_sc_pair(SCTAG_END_OF_KEYS, 0))
        return bytes(buf)
    raise TypeError(f"Unsupported synthetic value: {type(value)}")


def _sc_doc(value: Any) -> bytes:
    return _sc_pair(SCTAG_HEADER, 0x00090003) + _sc_val(value)


def test_parse_structured_clone_primitives_and_objects() -> None:
    payload = _sc_doc(
        {
            "id": "15550100123@s.whatsapp.net",
            "pushname": "Alice \u2600",
            "textStatusString": "Hello from Firefox",
            "textStatusLastUpdateTime": 1700000000,
            "isAddressBookContact": True,
            "optional": None,
            "tags": ["a", "b"],
            "score": 3.5,
        }
    )
    parsed = parse_structured_clone(payload)
    assert parsed == {
        "id": "15550100123@s.whatsapp.net",
        "pushname": "Alice \u2600",
        "textStatusString": "Hello from Firefox",
        "textStatusLastUpdateTime": 1700000000,
        "isAddressBookContact": True,
        "optional": None,
        "tags": ["a", "b"],
        "score": 3.5,
    }


def test_parse_structured_clone_skips_undefined_properties() -> None:
    payload = (
        _sc_pair(SCTAG_HEADER, 0x00090003)
        + _sc_pair(SCTAG_OBJECT_OBJECT, 0)
        + _sc_str("id")
        + _sc_str("15550100123@c.us")
        + _sc_str("unset")
        + _sc_pair(SCTAG_UNDEFINED, 0)
        + _sc_pair(SCTAG_END_OF_KEYS, 0)
    )
    assert parse_structured_clone(payload) == {"id": "15550100123@c.us"}


def test_read_gecko_model_storage_stores_synthetic(tmp_path: Path) -> None:
    idb_dir = tmp_path / "idb"
    idb_dir.mkdir()
    db_path = idb_dir / "123456model-storage.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE database (name TEXT NOT NULL PRIMARY KEY, origin TEXT NOT NULL)")
    conn.execute(
        "CREATE TABLE object_store (id INTEGER PRIMARY KEY, auto_increment INTEGER NOT NULL, name TEXT NOT NULL, key_path TEXT)"
    )
    conn.execute(
        "CREATE TABLE object_data (object_store_id INTEGER NOT NULL, key BLOB NOT NULL, index_data_values BLOB, file_ids TEXT, data BLOB NOT NULL, PRIMARY KEY (object_store_id, key))"
    )
    conn.execute(
        "INSERT INTO database (name, origin) VALUES ('model-storage', 'https://web.whatsapp.com')"
    )
    conn.execute("INSERT INTO object_store (id, auto_increment, name) VALUES (1, 0, 'contact')")
    conn.execute(
        "INSERT INTO object_store (id, auto_increment, name) VALUES (2, 0, 'verified-business-name')"
    )
    conn.execute(
        "INSERT INTO object_store (id, auto_increment, name) VALUES (3, 0, 'profile-pic-thumb')"
    )

    contact_blob = _encode_snappy_uncompressed(
        _sc_doc(
            {
                "id": "999000111@lid",
                "phoneNumber": "15550100123@c.us",
                "pushname": "Alice",
                "textStatusString": "Available",
                "textStatusLastUpdateTime": "1700000000",
            }
        )
    )
    biz_blob = _encode_snappy_uncompressed(
        _sc_doc({"id": "15550100456", "name": "Example Bakery", "isSmb": True, "level": "high"})
    )
    thumb_blob = _encode_snappy_uncompressed(
        _sc_doc(
            {
                "id": "15550100123@c.us",
                "fullDirectPath": "/v/t61.24694-24/synthetic_avatar.jpg?ccb=11-4",
                "timestamp": 1700000100,
            }
        )
    )
    conn.execute(
        "INSERT INTO object_data (object_store_id, key, data) VALUES (1, X'01', ?)",
        (contact_blob,),
    )
    conn.execute(
        "INSERT INTO object_data (object_store_id, key, data) VALUES (2, X'02', ?)",
        (biz_blob,),
    )
    conn.execute(
        "INSERT INTO object_data (object_store_id, key, data) VALUES (3, X'03', ?)",
        (thumb_blob,),
    )
    conn.commit()
    conn.close()

    stores = read_gecko_model_storage_stores(idb_dir)
    assert set(stores.keys()) == {"contact", "verified-business-name", "profile-pic-thumb"}
    assert stores["contact"][0]["pushname"] == "Alice"
    assert stores["verified-business-name"][0]["name"] == "Example Bakery"
    assert "synthetic_avatar.jpg" in stores["profile-pic-thumb"][0]["fullDirectPath"]


def test_read_gecko_model_storage_missing_db_raises(tmp_path: Path) -> None:
    empty_dir = tmp_path / "idb"
    empty_dir.mkdir()
    with pytest.raises(GeckoParseError, match="model-storage"):
        read_gecko_model_storage_stores(empty_dir)


def test_parse_structured_clone_back_reference() -> None:
    payload = (
        _sc_pair(SCTAG_HEADER, 0x00090003)
        + _sc_pair(SCTAG_OBJECT_OBJECT, 0)
        + _sc_str("meta")
        + _sc_val({"flag": True})
        + _sc_str("meta_ref")
        + _sc_pair(SCTAG_BACK_REFERENCE_OBJECT, 1)
        + _sc_pair(SCTAG_END_OF_KEYS, 0)
    )
    parsed = parse_structured_clone(payload)
    assert parsed["meta"] == {"flag": True}
    assert parsed["meta_ref"] == {"flag": True}
