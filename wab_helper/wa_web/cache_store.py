"""Chromium Blockfile and SimpleCache HTTP disk cache parsers for cached avatars."""

from __future__ import annotations

import atexit
import math
import os
import struct
import sys
import time
import zlib
from pathlib import Path
from typing import BinaryIO, TextIO

from .models import (
    _T61_PATH_RE,
    BLOCKFILE_BLOCK_SIZES,
    BLOCKFILE_DATA_HEADER_SIZE,
    BLOCKFILE_ENTRY_SIZE,
    BLOCKFILE_INDEX_MAGIC,
    CACHE2_CHUNK_SIZE,
    CACHE2_MAX_FILE_BYTES,
    CACHE2_MAX_KEY_BYTES,
    MAX_AVATAR_BYTES,
    MAX_SIMPLE_CACHE_KEY_BYTES,
    SIMPLECACHE_FINAL_MAGIC,
    SIMPLECACHE_FLAG_HAS_KEY_SHA256,
    SIMPLECACHE_INITIAL_MAGIC,
    BrowserLockedError,
)

_MAX_SIMPLE_CACHE_FILE_BYTES = MAX_AVATAR_BYTES + MAX_SIMPLE_CACHE_KEY_BYTES + 4096


def _detect_image_extension(raw: bytes) -> str | None:
    """Detect supported avatar image extension strictly from magic bytes."""
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    return None


def _decode_and_validate_image(raw: bytes) -> tuple[bytes, str] | None:
    """Decompress gzip/deflate HTTP bodies if needed and validate image magic bytes."""
    if not raw or len(raw) > MAX_AVATAR_BYTES:
        return None
    ext = _detect_image_extension(raw)
    if ext is not None:
        return raw, ext

    decoded: bytes | None = None
    if raw.startswith(b"\x1f\x8b"):
        try:
            decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
            decoded = decomp.decompress(raw, MAX_AVATAR_BYTES + 1)
            if len(decoded) > MAX_AVATAR_BYTES or decomp.unconsumed_tail:
                return None
        except (OSError, EOFError, zlib.error):
            return None
    elif len(raw) >= 2 and raw[0] == 0x78:
        try:
            decomp = zlib.decompressobj()
            decoded = decomp.decompress(raw, MAX_AVATAR_BYTES + 1)
            if len(decoded) > MAX_AVATAR_BYTES or decomp.unconsumed_tail:
                return None
        except zlib.error:
            return None

    if decoded is None or not decoded or len(decoded) > MAX_AVATAR_BYTES:
        return None
    ext = _detect_image_extension(decoded)
    if ext is None:
        return None
    return decoded, ext


def _extract_t61_from_cache_key(key_text: str) -> str | None:
    """Extract canonical /v/t61 CDN relative path regardless of Chromium NIK key prefix."""
    match = _T61_PATH_RE.search(key_text)
    if match is None:
        return None
    return match.group(1).strip()


def _read_blockfile_addr(
    cache_dir: Path,
    data_files: dict[int, bytes],
    addr: int,
    expected_max: int,
) -> bytes | None:
    """Resolve one Chromium Blockfile CacheAddr into raw bytes from data_N or f_xxxxxx."""
    if addr == 0 or ((addr >> 31) & 1) == 0:
        return None
    file_type = (addr >> 28) & 0x7
    if file_type == 0:
        f_num = addr & 0x0FFFFFFF
        ext_path = cache_dir / f"f_{f_num:06x}"
        if not ext_path.is_file():
            return None
        try:
            raw = ext_path.read_bytes()
        except OSError:
            return None
        return raw[:expected_max] if expected_max > 0 else raw

    block_size = BLOCKFILE_BLOCK_SIZES.get(file_type)
    if block_size is None:
        return None
    num_blocks = ((addr >> 24) & 0x3) + 1
    file_num = (addr >> 16) & 0xFF
    start_block = addr & 0xFFFF

    blob = data_files.get(file_num)
    if blob is None:
        data_path = cache_dir / f"data_{file_num}"
        if not data_path.is_file():
            return None
        try:
            blob = data_path.read_bytes()
        except OSError:
            return None
        data_files[file_num] = blob

    offset = BLOCKFILE_DATA_HEADER_SIZE + (start_block * block_size)
    length = num_blocks * block_size
    if offset + length > len(blob):
        return None
    slice_bytes = blob[offset : offset + length]
    return slice_bytes[:expected_max] if expected_max > 0 else slice_bytes


def _scan_blockfile_cache(cache_dir: Path, wanted_paths: set[str]) -> dict[str, tuple[bytes, str]]:
    """Scan Chromium Windows Blockfile Cache (index + data_0..data_3 + f_*) for avatar payloads."""
    index_path = cache_dir / "index"
    if not index_path.is_file():
        return {}
    try:
        index_bytes = index_path.read_bytes()
    except PermissionError as exc:
        raise BrowserLockedError(
            f"Disk cache index is locked ({exc}). Close the browser completely and retry."
        ) from exc
    except OSError:
        return {}

    if len(index_bytes) < 368:
        return {}
    magic = struct.unpack("<I", index_bytes[:4])[0]
    if magic != BLOCKFILE_INDEX_MAGIC:
        return {}
    table_len = struct.unpack("<i", index_bytes[28:32])[0]
    if table_len == 0:
        table_len = 65536
    table_end = min(len(index_bytes), 368 + (table_len * 4))
    slot_count = (table_end - 368) // 4
    if slot_count <= 0:
        return {}

    slots = struct.unpack(f"<{slot_count}I", index_bytes[368 : 368 + slot_count * 4])
    data_files: dict[int, bytes] = {}
    results: dict[str, tuple[bytes, str]] = {}
    visited: set[int] = set()

    for root_addr in slots:
        addr = root_addr
        while addr != 0 and addr not in visited:
            visited.add(addr)
            entry_buf = _read_blockfile_addr(cache_dir, data_files, addr, 0)
            if entry_buf is None or len(entry_buf) < BLOCKFILE_ENTRY_SIZE:
                break

            unpacked = struct.unpack("<IIIiiiQiI4i4II4iI", entry_buf[:96])
            next_addr = unpacked[1]
            key_len = unpacked[7]
            long_key = unpacked[8]
            stream1_size = unpacked[10]
            stream1_addr = unpacked[14]

            if key_len > 0 and stream1_size > 0 and stream1_addr != 0:
                key_bytes: bytes | None
                if long_key != 0:
                    key_bytes = _read_blockfile_addr(cache_dir, data_files, long_key, key_len)
                elif 96 + key_len <= len(entry_buf):
                    key_bytes = entry_buf[96 : 96 + key_len]
                else:
                    key_bytes = None

                if key_bytes is not None:
                    key_text = key_bytes.decode("utf-8", errors="replace").rstrip("\x00")
                    t61 = _extract_t61_from_cache_key(key_text)
                    if t61 is not None and t61 in wanted_paths and t61 not in results:
                        body = _read_blockfile_addr(
                            cache_dir, data_files, stream1_addr, stream1_size
                        )
                        if body is not None:
                            validated = _decode_and_validate_image(body)
                            if validated is not None:
                                results[t61] = validated

            addr = next_addr

    return results


def _read_simple_cache_stream1(file_0_path: Path, data: bytes, key_len: int) -> bytes | None:
    """Parse SimpleCache <hash>_0 reverse-stream EOF records (or companion _1) for Stream 1."""
    if len(data) < 24 + key_len + 20:
        return None
    stream1_start = 24 + key_len
    eof0_pos = len(data) - 20
    final_magic, s0_flags, _, s0_size = struct.unpack("<QIII", data[eof0_pos:])
    if final_magic != SIMPLECACHE_FINAL_MAGIC:
        return None

    sha_len = 32 if (s0_flags & SIMPLECACHE_FLAG_HAS_KEY_SHA256) else 0
    eof1_pos = eof0_pos - sha_len - s0_size - 20
    if eof1_pos >= stream1_start:
        s1_magic, _, _, s1_size = struct.unpack("<QIII", data[eof1_pos : eof1_pos + 20])
        if s1_magic == SIMPLECACHE_FINAL_MAGIC:
            if 0 < s1_size <= eof1_pos - stream1_start:
                return data[stream1_start : stream1_start + s1_size]
            return data[stream1_start:eof1_pos]

    # Fallback check for separate Stream 1 companion file (<hash>_1).
    stem = file_0_path.name[:-2]
    companion = file_0_path.with_name(f"{stem}_1")
    if companion.is_file():
        try:
            if companion.stat().st_size > _MAX_SIMPLE_CACHE_FILE_BYTES:
                return None
            comp_bytes = companion.read_bytes()
        except OSError:
            return None
        if len(comp_bytes) >= 24 + key_len + 20:
            c_magic, _, c_key_len, _, _ = struct.unpack("<QIIII", comp_bytes[:24])
            if c_magic == SIMPLECACHE_INITIAL_MAGIC:
                end_magic, _, _, c_s1_size = struct.unpack("<QIII", comp_bytes[-20:])
                if end_magic == SIMPLECACHE_FINAL_MAGIC and 24 + c_key_len <= len(comp_bytes) - 20:
                    c_start = 24 + c_key_len
                    c_end = len(comp_bytes) - 20
                    if 0 < c_s1_size <= c_end - c_start:
                        return comp_bytes[c_start : c_start + c_s1_size]
                    return comp_bytes[c_start:c_end]
    return None


def _scan_simple_cache(cache_dir: Path, wanted_paths: set[str]) -> dict[str, tuple[bytes, str]]:
    """Scan Chromium macOS/Linux SimpleCache *_0 files for avatar payloads."""
    results: dict[str, tuple[bytes, str]] = {}
    try:
        entries = sorted(cache_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return results

    for entry in entries:
        if not entry.is_file() or not entry.name.endswith("_0"):
            continue
        try:
            with entry.open("rb") as handle:
                header = handle.read(24)
                if len(header) < 24:
                    continue
                initial_magic, _, key_len, _, _ = struct.unpack("<QIIII", header)
                if (
                    initial_magic != SIMPLECACHE_INITIAL_MAGIC
                    or key_len <= 0
                    or key_len > MAX_SIMPLE_CACHE_KEY_BYTES
                ):
                    continue
                key_bytes = handle.read(key_len)
                if len(key_bytes) < key_len:
                    continue
                key_text = key_bytes.decode("utf-8", errors="replace")
                t61 = _extract_t61_from_cache_key(key_text)
                if t61 is None or t61 not in wanted_paths or t61 in results:
                    continue
                if entry.stat().st_size > _MAX_SIMPLE_CACHE_FILE_BYTES:
                    continue
                rest = handle.read()
        except OSError:
            continue
        data = header + key_bytes + rest
        if len(data) < 44:
            continue
        stream1 = _read_simple_cache_stream1(entry, data, key_len)
        if stream1 is None:
            continue
        validated = _decode_and_validate_image(stream1)
        if validated is not None:
            results[t61] = validated
    return results


_CACHE2_TAIL_READ_BYTES = 4096
_PROGRESS_MILESTONE_STEP = 1000
_PROGRESS_MIN_INTERVAL_SECONDS = 0.25


def _enable_windows_vt() -> None:
    """Enable Virtual Terminal Processing on Windows console handles if available."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        for handle_id in (-11, -12):
            handle = kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


class _ScanProgress:
    """Lightweight indeterminate progress reporter matching wab_archiver.progress."""

    def __init__(self, description: str, stream: TextIO) -> None:
        self._description = description
        self._stream = stream
        self._is_tty = hasattr(stream, "isatty") and stream.isatty()
        self._last_update_time = 0.0
        self._last_len = 0
        self._last_rendered_line = ""
        self._last_milestone = -1
        self._last_current = 0
        self._cursor_hidden = False
        self._finished = False

        if self._is_tty:
            _enable_windows_vt()
            atexit.register(self._show_cursor)

    def _hide_cursor(self) -> None:
        if self._is_tty and not self._cursor_hidden:
            self._stream.write("\033[?25l")
            self._stream.flush()
            self._cursor_hidden = True

    def _show_cursor(self) -> None:
        if self._cursor_hidden:
            self._stream.write("\033[?25h")
            self._stream.flush()
            self._cursor_hidden = False

    def _format_line(self, current: int, matched: int) -> str:
        return f"{self._description}: {current:,} | matched: {matched:,}"

    def update(self, current: int, matched: int) -> None:
        if self._finished:
            return
        self._last_current = current
        now = time.monotonic()
        is_first = current == 1

        if self._is_tty:
            if not is_first and (now - self._last_update_time) < _PROGRESS_MIN_INTERVAL_SECONDS:
                return
            line = self._format_line(current, matched)
            if line != self._last_rendered_line or is_first:
                self._hide_cursor()
                self._last_update_time = now
                self._last_rendered_line = line
                padding = max(0, self._last_len - len(line))
                self._stream.write("\r" + line + (" " * padding))
                self._stream.flush()
                self._last_len = len(line)
        elif (
            current > 0
            and current % _PROGRESS_MILESTONE_STEP == 0
            and current != self._last_milestone
        ):
            self._last_milestone = current
            self._stream.write(self._format_line(current, matched) + "\n")
            self._stream.flush()

    def finish(self, current: int, matched: int) -> None:
        if self._finished:
            return
        self._finished = True
        final_count = current if current > 0 else self._last_current
        try:
            if self._is_tty:
                self._show_cursor()
                if final_count > 0 or self._last_len > 0:
                    line = self._format_line(final_count, matched)
                    padding = max(0, self._last_len - len(line))
                    self._stream.write("\r" + line + (" " * padding) + "\n")
                    self._stream.flush()
                    self._last_len = 0
            elif final_count > 0 and self._last_milestone != final_count:
                self._last_milestone = final_count
                self._stream.write(self._format_line(final_count, matched) + "\n")
                self._stream.flush()
        finally:
            try:
                atexit.unregister(self._show_cursor)
            except Exception:
                pass


def _read_cache2_meta_and_key(handle: BinaryIO, file_size: int) -> tuple[int, str] | None:
    """Read (meta_offset, key_text) from a cache2 entry using one tail read when possible."""
    tail_len = min(file_size, _CACHE2_TAIL_READ_BYTES)
    tail_start = file_size - tail_len
    handle.seek(tail_start)
    tail = handle.read(tail_len)
    if len(tail) < 4:
        return None

    meta_offset = struct.unpack_from(">I", tail, len(tail) - 4)[0]
    if meta_offset == 0 or meta_offset >= file_size - 4:
        return None

    hash_size = 4 + math.ceil(meta_offset / CACHE2_CHUNK_SIZE) * 2
    hdr_pos = meta_offset + hash_size
    if hdr_pos + 28 > file_size - 4:
        return None

    rel_hdr = hdr_pos - tail_start
    if rel_hdr >= 0 and rel_hdr + 28 <= len(tail) - 4:
        raw_hdr = tail[rel_hdr : min(rel_hdr + 32, len(tail) - 4)]
    else:
        handle.seek(hdr_pos)
        raw_hdr = handle.read(32)
    if len(raw_hdr) < 28:
        return None

    version = struct.unpack_from(">I", raw_hdr, 0)[0]
    if version >= 2:
        if len(raw_hdr) < 32:
            return None
        key_size = struct.unpack_from(">I", raw_hdr, 24)[0]
        key_pos = hdr_pos + 32
    else:
        key_size = struct.unpack_from(">I", raw_hdr, 20)[0]
        key_pos = hdr_pos + 28

    if key_size <= 0 or key_size > CACHE2_MAX_KEY_BYTES:
        return None
    if key_pos + key_size > file_size - 4:
        return None

    rel_key = key_pos - tail_start
    if rel_key >= 0 and rel_key + key_size <= len(tail) - 4:
        raw_key = tail[rel_key : rel_key + key_size]
    else:
        handle.seek(key_pos)
        raw_key = handle.read(key_size)

    key_text = raw_key.decode("utf-8", errors="replace").rstrip("\x00")
    return meta_offset, key_text


def _scan_firefox_cache2(cache_dir: Path, wanted_paths: set[str]) -> dict[str, tuple[bytes, str]]:
    """Scan Firefox cache2/entries files for cached /v/t61 avatar payloads."""
    results: dict[str, tuple[bytes, str]] = {}
    try:
        scanner = os.scandir(cache_dir)
    except OSError:
        return results

    progress = _ScanProgress("Scanning Firefox cache", sys.stdout)
    scanned = 0
    try:
        with scanner:
            for entry in scanner:
                if len(results) >= len(wanted_paths):
                    break
                try:
                    if not entry.is_file():
                        continue
                    file_size = entry.stat().st_size
                except OSError:
                    continue
                scanned += 1
                progress.update(scanned, len(results))
                if file_size < 40 or file_size > CACHE2_MAX_FILE_BYTES:
                    continue

                try:
                    with open(entry.path, "rb") as handle:
                        parsed = _read_cache2_meta_and_key(handle, file_size)
                        if parsed is None:
                            continue
                        meta_offset, key_text = parsed
                        t61 = _extract_t61_from_cache_key(key_text)
                        if t61 is None or t61 not in wanted_paths or t61 in results:
                            continue
                        if meta_offset > MAX_AVATAR_BYTES:
                            continue
                        handle.seek(0)
                        payload = handle.read(meta_offset)
                except OSError:
                    continue

                validated = _decode_and_validate_image(payload)
                if validated is not None:
                    results[t61] = validated
    finally:
        progress.finish(scanned, len(results))

    return results


def extract_cached_avatars(
    cache_dirs: tuple[Path, ...], wanted_paths: set[str]
) -> dict[str, tuple[bytes, str]]:
    """Extract validated avatar payloads from Blockfile, SimpleCache, or Firefox cache2 dirs."""
    if not wanted_paths:
        return {}
    collected: dict[str, tuple[bytes, str]] = {}
    for cache_dir in cache_dirs:
        if not cache_dir.is_dir():
            continue
        remaining = wanted_paths - set(collected.keys())
        if not remaining:
            break
        if cache_dir.name == "entries" and cache_dir.parent.name == "cache2":
            collected.update(_scan_firefox_cache2(cache_dir, remaining))
        elif (cache_dir / "data_0").is_file() or (cache_dir / "data_1").is_file():
            collected.update(_scan_blockfile_cache(cache_dir, remaining))
        else:
            collected.update(_scan_simple_cache(cache_dir, remaining))
    return collected
