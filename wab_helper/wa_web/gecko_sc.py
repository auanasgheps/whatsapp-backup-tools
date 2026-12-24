"""SpiderMonkey StructuredClone deserializer and Firefox IndexedDB SQLite reader."""

from __future__ import annotations

import logging
import shutil
import sqlite3
import struct
import tempfile
from pathlib import Path
from typing import Any

from .leveldb import decompress_snappy
from .models import (
    _SENTINEL_UNDEFINED,
    MAX_SSV_DEPTH,
    SCTAG_ARRAY_BUFFER_OBJECT,
    SCTAG_ARRAY_OBJECT,
    SCTAG_BACK_REFERENCE_OBJECT,
    SCTAG_BOOLEAN,
    SCTAG_BOOLEAN_OBJECT,
    SCTAG_DATE_OBJECT,
    SCTAG_END_OF_KEYS,
    SCTAG_FLOAT_MAX,
    SCTAG_HEADER,
    SCTAG_INT32,
    SCTAG_NULL,
    SCTAG_NUMBER_OBJECT,
    SCTAG_OBJECT_OBJECT,
    SCTAG_REGEXP_OBJECT,
    SCTAG_STRING,
    SCTAG_STRING_OBJECT,
    SCTAG_UNDEFINED,
    TARGET_DB_NAME,
    TARGET_STORE_NAMES,
    GeckoParseError,
    LevelDBParseError,
)

_logger = logging.getLogger(__name__)


class StructuredCloneReader:
    """Structural SpiderMonkey StructuredClone reader for 64-bit aligned tag/data pairs."""

    def __init__(self, payload: bytes) -> None:
        self._data = payload
        self._pos = 0
        self._objects: list[Any] = []
        self._depth = 0

    def parse(self) -> Any:
        """Parse a StructuredClone buffer and return the deserialized root value."""
        return self._read_value()

    def _read_pair(self) -> tuple[int, int]:
        if self._pos + 8 > len(self._data):
            raise ValueError("Unexpected EOF in SpiderMonkey StructuredClone stream")
        data, tag = struct.unpack_from("<II", self._data, self._pos)
        self._pos += 8
        return tag, data

    def _read_bytes_aligned(self, length: int) -> bytes:
        if length < 0 or self._pos + length > len(self._data):
            raise ValueError("Truncated bytes in SpiderMonkey StructuredClone stream")
        raw = self._data[self._pos : self._pos + length]
        pad = (8 - (length % 8)) % 8
        if self._pos + length + pad > len(self._data):
            raise ValueError("Truncated alignment padding in StructuredClone stream")
        self._pos += length + pad
        return raw

    def _read_string(self, data: int) -> str:
        is_latin1 = bool(data & 0x80000000)
        length = data & 0x7FFFFFFF
        if is_latin1:
            return self._read_bytes_aligned(length).decode("latin-1", errors="replace")
        return self._read_bytes_aligned(length * 2).decode("utf-16-le", errors="replace")

    def _read_double(self) -> float:
        if self._pos + 8 > len(self._data):
            raise ValueError("Unexpected EOF reading double in StructuredClone stream")
        val = struct.unpack_from("<d", self._data, self._pos)[0]
        self._pos += 8
        return val

    def _read_value(self) -> Any:
        self._depth += 1
        if self._depth > MAX_SSV_DEPTH:
            raise ValueError("StructuredClone nesting depth exceeded")
        try:
            return self._read_value_inner()
        finally:
            self._depth -= 1

    def _read_value_inner(self) -> Any:
        tag, data = self._read_pair()
        while tag == SCTAG_HEADER:
            tag, data = self._read_pair()

        if tag <= SCTAG_FLOAT_MAX:
            return struct.unpack("<d", struct.pack("<II", data, tag))[0]
        if tag == SCTAG_NULL:
            return None
        if tag == SCTAG_UNDEFINED:
            return _SENTINEL_UNDEFINED
        if tag == SCTAG_BOOLEAN:
            return bool(data)
        if tag == SCTAG_INT32:
            return struct.unpack("<i", struct.pack("<I", data))[0]
        if tag == SCTAG_STRING:
            return self._read_string(data)
        if tag == SCTAG_STRING_OBJECT:
            str_val = self._read_string(data)
            self._objects.append(str_val)
            return str_val
        if tag == SCTAG_BOOLEAN_OBJECT:
            val = bool(data)
            self._objects.append(val)
            return val
        if tag == SCTAG_NUMBER_OBJECT:
            val = self._read_double()
            self._objects.append(val)
            return val
        if tag == SCTAG_DATE_OBJECT:
            val = self._read_double()
            self._objects.append(val)
            return val
        if tag == SCTAG_REGEXP_OBJECT:
            src_tag, src_data = self._read_pair()
            src = self._read_string(src_data) if src_tag == SCTAG_STRING else ""
            self._objects.append(src)
            return src
        if tag == SCTAG_ARRAY_BUFFER_OBJECT:
            raw = self._read_bytes_aligned(data)
            self._objects.append(raw)
            return raw
        if tag == SCTAG_BACK_REFERENCE_OBJECT:
            if 0 <= data < len(self._objects):
                return self._objects[data]
            return None
        if tag == SCTAG_OBJECT_OBJECT:
            obj: dict[str, Any] = {}
            self._objects.append(obj)
            while True:
                k_tag, k_data = self._read_pair()
                if k_tag == SCTAG_END_OF_KEYS:
                    break
                if k_tag == SCTAG_STRING:
                    key = self._read_string(k_data)
                elif k_tag == SCTAG_INT32:
                    key = str(struct.unpack("<i", struct.pack("<I", k_data))[0])
                else:
                    raise ValueError(f"Unsupported object key tag: {k_tag:#x}")
                val = self._read_value()
                if val is not _SENTINEL_UNDEFINED:
                    obj[key] = val
            return obj
        if tag == SCTAG_ARRAY_OBJECT:
            arr: dict[int, Any] = {}
            self._objects.append(arr)
            while True:
                k_tag, k_data = self._read_pair()
                if k_tag == SCTAG_END_OF_KEYS:
                    break
                if k_tag == SCTAG_INT32:
                    idx = struct.unpack("<i", struct.pack("<I", k_data))[0]
                elif k_tag == SCTAG_STRING:
                    idx_text = self._read_string(k_data)
                    idx = int(idx_text) if idx_text.isdigit() else len(arr)
                else:
                    raise ValueError(f"Unsupported array key tag: {k_tag:#x}")
                val = self._read_value()
                if val is not _SENTINEL_UNDEFINED:
                    arr[idx] = val
            if not arr:
                return []
            max_idx = max(arr.keys())
            if max_idx < 10_000:
                return [arr.get(i) for i in range(max_idx + 1)]
            return list(arr.values())

        raise ValueError(f"Unsupported SpiderMonkey StructuredClone tag: {tag:#x}")


def parse_structured_clone(payload: bytes) -> Any:
    """Deserialize one decompressed SpiderMonkey StructuredClone record."""
    return StructuredCloneReader(payload).parse()


def _decompress_gecko_blob(blob: bytes) -> bytes:
    """Decompress a Firefox IndexedDB object_data BLOB (raw Snappy)."""
    try:
        return decompress_snappy(blob)
    except LevelDBParseError as exc:
        raise GeckoParseError(f"Failed to decompress Firefox IndexedDB Snappy blob: {exc}") from exc


def _copy_sqlite_to_temp(db_path: Path, temp_dir: Path) -> Path:
    """Copy a SQLite database and any WAL/SHM sidecars into an isolated directory."""
    dest = temp_dir / db_path.name
    shutil.copy2(db_path, dest)
    for suffix in ("-wal", "-shm"):
        sidecar = db_path.with_name(db_path.name + suffix)
        if sidecar.is_file():
            shutil.copy2(sidecar, temp_dir / sidecar.name)
    return dest


def _find_model_storage_sqlite(idb_dir: Path) -> Path | None:
    """Locate the SQLite file inside idb/ whose database.name matches 'model-storage'."""
    if not idb_dir.is_dir():
        return None
    for candidate in sorted(idb_dir.glob("*.sqlite"), key=lambda p: p.name.lower()):
        try:
            conn = sqlite3.connect(f"file:{candidate.as_posix()}?mode=ro&immutable=1", uri=True)
            try:
                row = conn.execute("SELECT name FROM database LIMIT 1").fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            continue
        if row is not None and row[0] == TARGET_DB_NAME:
            return candidate
    return None


def read_gecko_model_storage_stores(idb_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Read target model-storage object stores from a Firefox IndexedDB directory."""
    model_sqlite = _find_model_storage_sqlite(idb_dir)
    if model_sqlite is None:
        raise GeckoParseError(f"Could not locate '{TARGET_DB_NAME}' SQLite database in {idb_dir}.")

    result: dict[str, list[dict[str, Any]]] = {}
    with tempfile.TemporaryDirectory(prefix="wa_web_gecko_") as tmp:
        working_db = _copy_sqlite_to_temp(model_sqlite, Path(tmp))
        try:
            conn = sqlite3.connect(str(working_db))
        except sqlite3.Error as exc:
            raise GeckoParseError(
                f"Failed to open Firefox IndexedDB {model_sqlite}: {exc}"
            ) from exc

        try:
            try:
                store_rows = conn.execute("SELECT id, name FROM object_store").fetchall()
            except sqlite3.Error as exc:
                raise GeckoParseError(
                    f"Missing object_store table in {model_sqlite}: {exc}"
                ) from exc

            store_map: dict[str, int] = {
                str(name): int(store_id)
                for store_id, name in store_rows
                if isinstance(name, str) and name in TARGET_STORE_NAMES
            }

            for store_name, store_id in store_map.items():
                objs: list[dict[str, Any]] = []
                failed = 0
                cursor = conn.execute(
                    "SELECT data FROM object_data WHERE object_store_id = ?",
                    (store_id,),
                )
                for (blob,) in cursor:
                    if not isinstance(blob, (bytes, bytearray)) or not blob:
                        continue
                    try:
                        decompressed = _decompress_gecko_blob(bytes(blob))
                        parsed = parse_structured_clone(decompressed)
                    except (GeckoParseError, ValueError, struct.error):
                        failed += 1
                        continue
                    if isinstance(parsed, dict):
                        objs.append(parsed)
                if failed:
                    _logger.warning(
                        "Skipped %d unreadable record(s) in Firefox store '%s'.",
                        failed,
                        store_name,
                    )
                result[store_name] = objs
        finally:
            conn.close()

    return result
