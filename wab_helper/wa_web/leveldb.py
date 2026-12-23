"""Pure-Python LevelDB snapshot reader, Snappy decompressor, and IDB key primitives."""

from __future__ import annotations

import struct
from pathlib import Path

from .models import LEVELDB_FOOTER_MAGIC, LevelDBParseError


def _read_uvarint(data: bytes, pos: int) -> tuple[int, int]:
    """Decode unsigned LEB128 varint from buffer at pos."""
    result = 0
    shift = 0
    while pos < len(data):
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if (byte & 0x80) == 0:
            return result, pos
        shift += 7
        if shift > 63:
            raise LevelDBParseError("Varint exceeds 64 bits")
    raise LevelDBParseError("Unexpected EOF while reading varint")


def _read_slice(data: bytes, pos: int) -> tuple[bytes, int]:
    """Read length-prefixed LevelDB slice (varint32 len + bytes)."""
    length, pos = _read_uvarint(data, pos)
    end = pos + length
    if end > len(data):
        raise LevelDBParseError(f"Truncated slice: needed {length} bytes at offset {pos}")
    return data[pos:end], end


def decompress_snappy(data: bytes) -> bytes:
    """Decompress a raw Snappy block including overlapping RLE copy offsets."""
    uncompressed_len, pos = _read_uvarint(data, 0)
    out = bytearray()
    total = len(data)
    while pos < total:
        tag = data[pos]
        pos += 1
        kind = tag & 0x03
        if kind == 0:
            n = tag >> 2
            if n < 60:
                lit_len = n + 1
            else:
                len_bytes = n - 59
                if pos + len_bytes > total:
                    raise LevelDBParseError("Truncated Snappy literal length")
                lit_len = int.from_bytes(data[pos : pos + len_bytes], "little") + 1
                pos += len_bytes
            if pos + lit_len > total:
                raise LevelDBParseError("Truncated Snappy literal bytes")
            out.extend(data[pos : pos + lit_len])
            pos += lit_len
            continue

        if kind == 1:
            if pos >= total:
                raise LevelDBParseError("Truncated Snappy 1-byte copy offset")
            copy_len = ((tag >> 2) & 0x07) + 4
            offset = ((tag & 0xE0) << 3) | data[pos]
            pos += 1
        elif kind == 2:
            if pos + 2 > total:
                raise LevelDBParseError("Truncated Snappy 2-byte copy offset")
            copy_len = (tag >> 2) + 1
            offset = int.from_bytes(data[pos : pos + 2], "little")
            pos += 2
        else:
            if pos + 4 > total:
                raise LevelDBParseError("Truncated Snappy 4-byte copy offset")
            copy_len = (tag >> 2) + 1
            offset = int.from_bytes(data[pos : pos + 4], "little")
            pos += 4

        if offset <= 0 or offset > len(out):
            raise LevelDBParseError(
                f"Invalid Snappy copy offset {offset} at output size {len(out)}"
            )

        if offset >= copy_len:
            start = len(out) - offset
            out.extend(out[start : start + copy_len])
        else:
            # Overlapping copy acts as run-length repetition over existing output tail.
            for _ in range(copy_len):
                out.append(out[-offset])

    if len(out) != uncompressed_len:
        raise LevelDBParseError(
            f"Snappy length mismatch: expected {uncompressed_len}, got {len(out)}"
        )
    return bytes(out)


def _read_log_records(log_bytes: bytes) -> list[bytes]:
    """Decode LevelDB 32 KB block-framed physical records into logical payloads."""
    block_size = 32768
    records: list[bytes] = []
    fragment: bytearray | None = None
    total = len(log_bytes)
    offset = 0

    while offset < total:
        block_end = min(total, ((offset // block_size) + 1) * block_size)
        if block_end - offset < 7:
            offset = block_end
            continue

        _, length, rec_type = struct.unpack("<IHB", log_bytes[offset : offset + 7])
        payload_start = offset + 7
        payload_end = payload_start + length
        if rec_type == 0 and length == 0:
            offset = block_end
            continue
        if payload_end > block_end:
            raise LevelDBParseError(
                f"WAL record at {offset} overflows block ({payload_end} > {block_end})"
            )

        chunk = log_bytes[payload_start:payload_end]
        offset = payload_end

        if rec_type == 1:  # FULL
            fragment = None
            records.append(chunk)
        elif rec_type == 2:  # FIRST
            fragment = bytearray(chunk)
        elif rec_type == 3:  # MIDDLE
            if fragment is None:
                raise LevelDBParseError("Orphan MIDDLE record in LevelDB log")
            fragment.extend(chunk)
        elif rec_type == 4:  # LAST
            if fragment is None:
                raise LevelDBParseError("Orphan LAST record in LevelDB log")
            fragment.extend(chunk)
            records.append(bytes(fragment))
            fragment = None
        else:
            raise LevelDBParseError(f"Unknown LevelDB log record type: {rec_type}")

    return records


def _parse_manifest(manifest_path: Path) -> tuple[set[int], int, int]:
    """Replay LevelDB MANIFEST VersionEdits to determine active SSTable and WAL numbers."""
    raw = manifest_path.read_bytes()
    edits = _read_log_records(raw)
    active_tables: set[tuple[int, int]] = set()
    log_num = 0
    prev_log_num = 0

    for edit in edits:
        pos = 0
        total = len(edit)
        while pos < total:
            tag, pos = _read_uvarint(edit, pos)
            if tag == 1:  # kComparator
                _, pos = _read_slice(edit, pos)
            elif tag == 2:  # kLogNumber
                log_num, pos = _read_uvarint(edit, pos)
            elif tag == 3:  # kNextFileNumber
                _, pos = _read_uvarint(edit, pos)
            elif tag == 4:  # kLastSequence
                _, pos = _read_uvarint(edit, pos)
            elif tag == 5:  # kCompactPointer
                _, pos = _read_uvarint(edit, pos)
                _, pos = _read_slice(edit, pos)
            elif tag == 6:  # kDeletedFile
                level, pos = _read_uvarint(edit, pos)
                file_num, pos = _read_uvarint(edit, pos)
                active_tables.discard((level, file_num))
            elif tag == 7:  # kNewFile
                level, pos = _read_uvarint(edit, pos)
                file_num, pos = _read_uvarint(edit, pos)
                _, pos = _read_uvarint(edit, pos)  # file_size
                _, pos = _read_slice(edit, pos)  # smallest key
                _, pos = _read_slice(edit, pos)  # largest key
                active_tables.add((level, file_num))
            elif tag == 9:  # kPrevLogNumber
                prev_log_num, pos = _read_uvarint(edit, pos)
            else:
                raise LevelDBParseError(
                    f"Unsupported VersionEdit tag {tag} in {manifest_path.name}"
                )

    table_nums = {file_num for (_, file_num) in active_tables}
    return table_nums, log_num, prev_log_num


def _decode_table_block(sst_bytes: bytes, offset: int, size: int) -> list[tuple[bytes, bytes]]:
    """Decode one LevelDB SSTable block (raw or Snappy) into key/value pairs."""
    if offset + size + 5 > len(sst_bytes):
        raise LevelDBParseError(f"SSTable block [{offset}:{offset + size}] out of bounds")
    payload = sst_bytes[offset : offset + size]
    compression_type = sst_bytes[offset + size]
    if compression_type == 0x00:
        block = payload
    elif compression_type == 0x01:
        block = decompress_snappy(payload)
    else:
        raise LevelDBParseError(f"Unsupported LevelDB block compression type: {compression_type}")

    if len(block) < 4:
        raise LevelDBParseError("SSTable block shorter than 4-byte restart count")
    num_restarts = struct.unpack("<I", block[-4:])[0]
    entries_end = len(block) - 4 - (num_restarts * 4)
    if entries_end < 0:
        raise LevelDBParseError("Invalid SSTable restart count")

    entries: list[tuple[bytes, bytes]] = []
    pos = 0
    prev_key = b""
    while pos < entries_end:
        shared, pos = _read_uvarint(block, pos)
        non_shared, pos = _read_uvarint(block, pos)
        val_len, pos = _read_uvarint(block, pos)
        if shared > len(prev_key) or pos + non_shared + val_len > entries_end:
            raise LevelDBParseError("Corrupt prefix-compressed entry inside SSTable block")
        delta = block[pos : pos + non_shared]
        pos += non_shared
        val = block[pos : pos + val_len]
        pos += val_len
        full_key = prev_key[:shared] + delta
        prev_key = full_key
        entries.append((full_key, val))
    return entries


def _read_sstable_records(sst_path: Path) -> list[tuple[bytes, int, int, bytes]]:
    """Read all InternalKey entries from an SSTable (.ldb/.sst) file."""
    data = sst_path.read_bytes()
    if len(data) < 48 or data[-8:] != LEVELDB_FOOTER_MAGIC:
        raise LevelDBParseError(f"Invalid SSTable footer magic in {sst_path.name}")

    footer = data[-48:-8]
    pos = 0
    _, pos = _read_uvarint(footer, pos)  # metaindex offset
    _, pos = _read_uvarint(footer, pos)  # metaindex size
    idx_offset, pos = _read_uvarint(footer, pos)
    idx_size, _ = _read_uvarint(footer, pos)

    index_entries = _decode_table_block(data, idx_offset, idx_size)
    records: list[tuple[bytes, int, int, bytes]] = []
    for _, handle_bytes in index_entries:
        b_offset, h_pos = _read_uvarint(handle_bytes, 0)
        b_size, _ = _read_uvarint(handle_bytes, h_pos)
        for full_key, val in _decode_table_block(data, b_offset, b_size):
            if len(full_key) < 8:
                raise LevelDBParseError(f"InternalKey shorter than 8 bytes in {sst_path.name}")
            user_key = full_key[:-8]
            trailer = struct.unpack("<Q", full_key[-8:])[0]
            seq = trailer >> 8
            val_type = trailer & 0xFF
            records.append((user_key, seq, val_type, val))
    return records


def _read_wal_records(wal_path: Path) -> list[tuple[bytes, int, int, bytes]]:
    """Read WriteBatch operations from a LevelDB .log WAL file."""
    batches = _read_log_records(wal_path.read_bytes())
    records: list[tuple[bytes, int, int, bytes]] = []
    for batch in batches:
        if len(batch) < 12:
            raise LevelDBParseError(f"Truncated WriteBatch header in {wal_path.name}")
        seq_start, count = struct.unpack("<QI", batch[:12])
        pos = 12
        for idx in range(count):
            if pos >= len(batch):
                raise LevelDBParseError(f"Truncated WriteBatch entries in {wal_path.name}")
            val_type = batch[pos]
            pos += 1
            user_key, pos = _read_slice(batch, pos)
            if val_type == 1:
                val, pos = _read_slice(batch, pos)
            elif val_type == 0:
                val = b""
            else:
                raise LevelDBParseError(f"Unknown WAL entry type {val_type} in {wal_path.name}")
            records.append((user_key, seq_start + idx, val_type, val))
    return records


def read_leveldb_snapshot(leveldb_dir: Path) -> dict[bytes, bytes]:
    """Read live key/value state from a LevelDB directory via MANIFEST + SSTables + WAL."""
    current_path = leveldb_dir / "CURRENT"
    if not current_path.is_file():
        raise LevelDBParseError(f"Missing LevelDB CURRENT file in {leveldb_dir}")

    manifest_name = current_path.read_text(encoding="utf-8").strip()
    if (
        not manifest_name
        or "/" in manifest_name
        or "\\" in manifest_name
        or ".." in manifest_name
        or Path(manifest_name).name != manifest_name
    ):
        raise LevelDBParseError(f"Invalid MANIFEST filename in CURRENT: {manifest_name!r}")
    manifest_path = leveldb_dir / manifest_name
    if not manifest_path.is_file():
        raise LevelDBParseError(f"Referenced MANIFEST not found: {manifest_path}")

    table_nums, log_num, prev_log_num = _parse_manifest(manifest_path)

    best_by_key: dict[bytes, tuple[int, int, bytes]] = {}

    def _merge(entries: list[tuple[bytes, int, int, bytes]]) -> None:
        for user_key, seq, val_type, val in entries:
            existing = best_by_key.get(user_key)
            if existing is None or (seq, val_type) > (existing[0], existing[1]):
                best_by_key[user_key] = (seq, val_type, val)

    for num in sorted(table_nums):
        ldb_path = leveldb_dir / f"{num:06d}.ldb"
        if not ldb_path.is_file():
            ldb_path = leveldb_dir / f"{num:06d}.sst"
        if not ldb_path.is_file():
            raise LevelDBParseError(f"Active SSTable missing from disk: {num:06d}.ldb")
        _merge(_read_sstable_records(ldb_path))

    wal_candidates: set[int] = set()
    if log_num > 0:
        wal_candidates.add(log_num)
    if prev_log_num > 0:
        wal_candidates.add(prev_log_num)
    for entry in leveldb_dir.iterdir():
        if (
            entry.is_file()
            and entry.suffix == ".log"
            and entry.stem.isascii()
            and entry.stem.isdigit()
        ):
            num = int(entry.stem)
            if (log_num > 0 and num >= log_num) or (prev_log_num > 0 and num == prev_log_num):
                wal_candidates.add(num)

    for num in sorted(wal_candidates):
        wal_path = leveldb_dir / f"{num:06d}.log"
        if wal_path.is_file():
            _merge(_read_wal_records(wal_path))

    return {k: val for k, (_, val_type, val) in best_by_key.items() if val_type == 1}


def _decode_idb_key_prefix(key: bytes) -> tuple[int, int, int, int]:
    """Decode Chromium IndexedDB KeyPrefix (db_id, store_id, index_id, next_pos)."""
    if len(key) < 4:
        raise LevelDBParseError("IndexedDB key shorter than minimum KeyPrefix")
    meta = key[0]
    db_len = ((meta >> 5) & 0x07) + 1
    store_len = ((meta >> 2) & 0x07) + 1
    idx_len = (meta & 0x03) + 1
    needed = 1 + db_len + store_len + idx_len
    if needed > len(key):
        raise LevelDBParseError("Truncated IndexedDB KeyPrefix integers")
    pos = 1
    db_id = int.from_bytes(key[pos : pos + db_len], "little")
    pos += db_len
    store_id = int.from_bytes(key[pos : pos + store_len], "little")
    pos += store_len
    idx_id = int.from_bytes(key[pos : pos + idx_len], "little")
    pos += idx_len
    return db_id, store_id, idx_id, pos


def _read_idb_string_with_length(key: bytes, pos: int) -> tuple[str, int]:
    """Decode Chromium EncodeStringWithLength (UTF-16 code unit varint + UTF-16BE bytes)."""
    code_units, pos = _read_uvarint(key, pos)
    byte_len = code_units * 2
    if pos + byte_len > len(key):
        raise LevelDBParseError("Truncated IndexedDB UTF-16BE string")
    text = key[pos : pos + byte_len].decode("utf-16-be", errors="replace")
    return text, pos + byte_len


def _try_decode_idb_key_prefix(key: bytes) -> tuple[int, int, int, int] | None:
    """Decode Chromium IndexedDB KeyPrefix when present, or return None for short/other keys."""
    if len(key) < 4:
        return None
    meta = key[0]
    db_len = ((meta >> 5) & 0x07) + 1
    store_len = ((meta >> 2) & 0x07) + 1
    idx_len = (meta & 0x03) + 1
    needed = 1 + db_len + store_len + idx_len
    if needed > len(key):
        return None
    pos = 1
    db_id = int.from_bytes(key[pos : pos + db_len], "little")
    pos += db_len
    store_id = int.from_bytes(key[pos : pos + store_len], "little")
    pos += store_len
    idx_id = int.from_bytes(key[pos : pos + idx_len], "little")
    pos += idx_len
    return db_id, store_id, idx_id, pos
