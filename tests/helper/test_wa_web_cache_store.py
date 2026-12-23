"""Unit tests for Chromium Blockfile and SimpleCache avatar extraction edge cases."""

from __future__ import annotations

import gzip
import stat
import struct
import zlib
from pathlib import Path
from unittest.mock import patch

import pytest
from wab_helper.wa_web import cache_store, models

pytestmark = pytest.mark.helper

_VALID_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"
)
_VALID_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _make_addr(file_type: int, file_num: int, start_block: int, num_blocks: int) -> int:
    return (
        (1 << 31)
        | ((file_type & 0x7) << 28)
        | (((num_blocks - 1) & 0x3) << 24)
        | ((file_num & 0xFF) << 16)
        | (start_block & 0xFFFF)
    )


def test_decode_and_validate_image_compression_and_limits() -> None:
    """Handle empty, oversized, zlib-compressed, corrupt gzip/zlib, and non-image payloads."""
    assert cache_store._decode_and_validate_image(b"") is None
    assert (
        cache_store._decode_and_validate_image(b"\xff\xd8\xff" + b"\x00" * models.MAX_AVATAR_BYTES)
        is None
    )

    z_png = zlib.compress(_VALID_PNG)
    assert cache_store._decode_and_validate_image(z_png) == (_VALID_PNG, "png")

    assert cache_store._decode_and_validate_image(b"\x1f\x8bnot-a-gzip") is None
    assert cache_store._decode_and_validate_image(b"\x78\x9cnot-zlib") is None

    gz_html = gzip.compress(b"<html>404</html>")
    assert cache_store._decode_and_validate_image(gz_html) is None

    # Valid gzip decompressing to oversized payload
    with patch.object(cache_store, "MAX_AVATAR_BYTES", 10):
        assert cache_store._decode_and_validate_image(gzip.compress(_VALID_PNG)) is None

    assert cache_store._extract_t61_from_cache_key("https://example.com/no-avatar-here") is None


def test_read_blockfile_addr_bounds_and_missing_files(tmp_path: Path) -> None:
    """Return None for zero/uninitialized addresses, missing files, unknown types, and OOB."""
    assert cache_store._read_blockfile_addr(tmp_path, {}, 0, 0) is None
    assert cache_store._read_blockfile_addr(tmp_path, {}, 0x00000001, 0) is None

    missing_ext = _make_addr(0, 0, 5, 1)
    assert cache_store._read_blockfile_addr(tmp_path, {}, missing_ext, 0) is None

    ext_file = tmp_path / "f_000005"
    ext_file.write_bytes(_VALID_JPEG)
    assert cache_store._read_blockfile_addr(tmp_path, {}, missing_ext, 4) == _VALID_JPEG[:4]

    # Invalid file_type (7 is not in BLOCKFILE_BLOCK_SIZES)
    bad_type = _make_addr(7, 1, 0, 1)
    assert cache_store._read_blockfile_addr(tmp_path, {}, bad_type, 0) is None

    # Missing data_1
    missing_data = _make_addr(2, 1, 0, 1)
    assert cache_store._read_blockfile_addr(tmp_path, {}, missing_data, 0) is None

    # Truncated data_1 (offset + length > len(blob))
    (tmp_path / "data_1").write_bytes(b"\x00" * 100)
    assert cache_store._read_blockfile_addr(tmp_path, {}, missing_data, 0) is None


def test_scan_blockfile_cache_errors_and_short_records(tmp_path: Path) -> None:
    """Verify locked index error, malformed index headers, table_len=0, and truncated entries."""
    # Missing index returns empty dict
    assert cache_store._scan_blockfile_cache(tmp_path, {"/v/t61.24694-24/a.jpg"}) == {}

    index_path = tmp_path / "index"
    index_path.write_bytes(b"short")
    assert cache_store._scan_blockfile_cache(tmp_path, {"/v/t61.24694-24/a.jpg"}) == {}

    with patch.object(Path, "read_bytes", side_effect=PermissionError("locked")):
        with pytest.raises(models.BrowserLockedError, match="locked"):
            cache_store._scan_blockfile_cache(tmp_path, {"/v/t61.24694-24/a.jpg"})

    # Bad magic
    bad_magic = bytearray(372)
    struct.pack_into("<I", bad_magic, 0, 0xDEADBEEF)
    index_path.write_bytes(bytes(bad_magic))
    assert cache_store._scan_blockfile_cache(tmp_path, {"/v/t61.24694-24/a.jpg"}) == {}

    # table_len == 0 with no slots (exact 368-byte header)
    zero_slots = bytearray(368)
    struct.pack_into("<I", zero_slots, 0, models.BLOCKFILE_INDEX_MAGIC)
    struct.pack_into("<i", zero_slots, 28, 0)
    index_path.write_bytes(bytes(zero_slots))
    assert cache_store._scan_blockfile_cache(tmp_path, {"/v/t61.24694-24/a.jpg"}) == {}

    # Entry with inline key length exceeding entry buffer size
    data1 = bytearray(8192 + 256)
    entry_hdr = struct.pack(
        "<IIIiiiQiI4i4II4iI",
        0x1,
        0,
        0,
        1,
        0,
        0,
        0,
        500,  # key_len larger than 256-96
        0,  # inline
        0,
        10,  # stream1_size
        0,
        0,
        0,
        _make_addr(0, 0, 1, 1),
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
    )
    data1[8192 : 8192 + 96] = entry_hdr
    (tmp_path / "data_1").write_bytes(bytes(data1))

    idx = bytearray(368)
    struct.pack_into("<I", idx, 0, models.BLOCKFILE_INDEX_MAGIC)
    struct.pack_into("<i", idx, 28, 1)
    idx_table = struct.pack("<I", _make_addr(2, 1, 0, 1))
    index_path.write_bytes(bytes(idx) + idx_table)
    assert cache_store._scan_blockfile_cache(tmp_path, {"/v/t61.24694-24/a.jpg"}) == {}

    # Truncated entry buffer (block_size=36 < 96)
    data0 = bytearray(8192 + 36)
    (tmp_path / "data_0").write_bytes(bytes(data0))
    idx_trunc = struct.pack("<I", _make_addr(1, 0, 0, 1))
    index_path.write_bytes(bytes(idx) + idx_trunc)
    assert cache_store._scan_blockfile_cache(tmp_path, {"/v/t61.24694-24/a.jpg"}) == {}


def test_simple_cache_error_paths_and_companion_validation(tmp_path: Path) -> None:
    """SimpleCache skips malformed *_0 headers, bad magic, duplicate keys, and bad _1 files."""
    t61 = "/v/t61.24694-24/simple_ok.png"
    key = f"https://pps.whatsapp.net{t61}".encode()

    # Non-matching file name ignored
    (tmp_path / "readme.txt").write_text("ignore", encoding="utf-8")
    # Short header
    (tmp_path / "0001_0").write_bytes(b"tiny")
    # Bad initial magic
    (tmp_path / "0002_0").write_bytes(struct.pack("<QIIII", 0x1234, 5, len(key), 0, 0) + key)
    # Truncated key bytes
    (tmp_path / "0003_0").write_bytes(
        struct.pack("<QIIII", models.SIMPLECACHE_INITIAL_MAGIC, 5, 50, 0, 0) + b"abc"
    )
    # Non-t61 key
    other_key = b"https://example.com/other.js"
    (tmp_path / "0004_0").write_bytes(
        struct.pack("<QIIII", models.SIMPLECACHE_INITIAL_MAGIC, 5, len(other_key), 0, 0)
        + other_key
        + b"\x00" * 30
    )
    # Bad final magic in EOF0
    bad_eof0 = struct.pack("<QIII", 0x9999, 0, 0, 0)
    (tmp_path / "0005_0").write_bytes(
        struct.pack("<QIIII", models.SIMPLECACHE_INITIAL_MAGIC, 5, len(key), 0, 0) + key + bad_eof0
    )
    # Valid _0 referencing missing/corrupt companion _1
    eof_s0 = struct.pack("<QIII", models.SIMPLECACHE_FINAL_MAGIC, 0, 0, 0)
    hdr = struct.pack("<QIIII", models.SIMPLECACHE_INITIAL_MAGIC, 5, len(key), 0, 0)
    (tmp_path / "0006_0").write_bytes(hdr + key + eof_s0)
    (tmp_path / "0006_1").write_bytes(b"bad-companion")

    # _read_simple_cache_stream1 directly with too-short data
    assert cache_store._read_simple_cache_stream1(tmp_path / "0006_0", b"short", 10) is None

    # Valid entry with inline stream1
    eof1 = struct.pack("<QIII", models.SIMPLECACHE_FINAL_MAGIC, 0, 0, len(_VALID_PNG))
    (tmp_path / "0007_0").write_bytes(hdr + key + _VALID_PNG + eof1 + eof_s0)
    # Duplicate entry for same t61 path (must not overwrite or re-parse)
    (tmp_path / "0008_0").write_bytes(hdr + key + _VALID_JPEG + eof1 + eof_s0)

    found = cache_store._scan_simple_cache(tmp_path, {t61})
    assert found == {t61: (_VALID_PNG, "png")}


def test_extract_cached_avatars_early_returns_and_multi_dir(tmp_path: Path) -> None:
    """Short-circuit on empty wanted set, skip missing dirs, and stop once all paths are found."""
    assert cache_store.extract_cached_avatars((tmp_path,), set()) == {}

    missing_dir = tmp_path / "missing"
    cache_a = tmp_path / "cache_a"
    cache_b = tmp_path / "cache_b"
    cache_a.mkdir()
    cache_b.mkdir()

    t61 = "/v/t61.24694-24/found_in_a.png"
    key = f"https://pps.whatsapp.net{t61}".encode()
    hdr = struct.pack("<QIIII", models.SIMPLECACHE_INITIAL_MAGIC, 5, len(key), 0, 0)
    eof1 = struct.pack("<QIII", models.SIMPLECACHE_FINAL_MAGIC, 0, 0, len(_VALID_PNG))
    eof0 = struct.pack("<QIII", models.SIMPLECACHE_FINAL_MAGIC, 0, 0, 0)
    (cache_a / "aaaa0001_0").write_bytes(hdr + key + _VALID_PNG + eof1 + eof0)

    with patch.object(
        cache_store, "_scan_simple_cache", wraps=cache_store._scan_simple_cache
    ) as spy:
        res = cache_store.extract_cached_avatars((missing_dir, cache_a, cache_b), {t61})
    assert res == {t61: (_VALID_PNG, "png")}
    assert spy.call_count == 1


def test_decode_and_validate_image_bounds_gzip_and_zlib_bombs() -> None:
    """Decompression bombs exceeding MAX_AVATAR_BYTES are rejected without unbounded allocation."""
    import gzip
    import zlib

    oversized = _VALID_PNG + b"\x00" * (models.MAX_AVATAR_BYTES + 1024)
    assert cache_store._decode_and_validate_image(gzip.compress(oversized)) is None
    assert cache_store._decode_and_validate_image(zlib.compress(oversized)) is None


def test_simple_cache_skips_oversized_entries_via_stat(tmp_path: Path) -> None:
    """SimpleCache skips entries larger than _MAX_SIMPLE_CACHE_FILE_BYTES before reading body."""
    t61 = "/v/t61.24694-24/huge.png"
    key = f"https://pps.whatsapp.net{t61}".encode()
    hdr = struct.pack("<QIIII", models.SIMPLECACHE_INITIAL_MAGIC, 5, len(key), 0, 0)
    eof0 = struct.pack("<QIII", models.SIMPLECACHE_FINAL_MAGIC, 0, 0, 0)
    entry_path = tmp_path / "huge0001_0"
    entry_path.write_bytes(hdr + key + eof0)

    fake_stat = type(
        "S",
        (),
        {
            "st_mode": stat.S_IFREG | 0o644,
            "st_size": cache_store._MAX_SIMPLE_CACHE_FILE_BYTES + 1,
        },
    )()
    with patch.object(Path, "stat", return_value=fake_stat):
        assert cache_store._scan_simple_cache(tmp_path, {t61}) == {}
        assert (
            cache_store._read_simple_cache_stream1(entry_path, hdr + key + eof0, len(key)) is None
        )
