"""File timestamp, path collision, and hardlink utility helpers for wab_archiver."""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime

from shared import db, hashing

sanitize_filename = db.sanitize_filename
file_md5 = hashing.file_md5


def _set_windows_creation_time(path: str, ts_sec: float) -> bool:
    """Set the creation time (ctime) on Windows via SetFileTime Win32 API."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        CreateFileW = kernel32.CreateFileW
        CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        CreateFileW.restype = wintypes.HANDLE

        SetFileTime = kernel32.SetFileTime
        SetFileTime.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        SetFileTime.restype = wintypes.BOOL

        CloseHandle = kernel32.CloseHandle
        CloseHandle.argtypes = [wintypes.HANDLE]
        CloseHandle.restype = wintypes.BOOL

        FILE_WRITE_ATTRIBUTES = 0x0100
        OPEN_EXISTING = 3
        FILE_FLAG_BACKUP_SEMANTICS = 0x02000000

        # Windows FILETIME is 100-nanosecond intervals since Jan 1, 1601 UTC
        ft = int((ts_sec + 11644473600) * 10_000_000)
        low = ft & 0xFFFFFFFF
        high = (ft >> 32) & 0xFFFFFFFF
        filetime = wintypes.FILETIME(low, high)

        lp_path = db.ensure_long_path(path)
        handle = CreateFileW(
            lp_path,
            FILE_WRITE_ATTRIBUTES,
            0,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        if handle == wintypes.HANDLE(-1).value:
            return False
        try:
            return bool(SetFileTime(handle, ctypes.byref(filetime), None, None))
        finally:
            CloseHandle(handle)
    except Exception:
        return False


def set_file_times(path: str, timestamp_ms: int):
    """
    Set file access, modification, and creation time from a WhatsApp timestamp (ms).
    Sets mtime and atime via os.utime, and on Windows also sets creation time via SetFileTime.
    """
    ts = timestamp_ms / 1000.0
    lp = db.ensure_long_path(path)
    os.utime(lp, (ts, ts))
    if sys.platform == "win32":
        _set_windows_creation_time(lp, ts)


def get_year(timestamp_ms: int, tz=None) -> str:
    """Extract year string from a WhatsApp timestamp (ms)."""
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=tz).strftime("%Y")


def human_datetime(timestamp_ms: int, tz=None) -> str:
    """Convert WhatsApp timestamp (ms) to a human-readable string."""
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=tz).strftime("%Y-%m-%d %H:%M:%S")


def append_sender_to_filename(filename: str, sender: str) -> str:
    """
    Append sender name to a filename before the extension.
    e.g. IMG-20260512-WA0003.jpg -> IMG-20260512-WA0003_JohnDoe.jpg
    """
    root, ext = os.path.splitext(filename)
    safe_sender = sanitize_filename(sender)
    if not safe_sender:
        return filename
    suffix = f"_{safe_sender}{ext}"
    suffix_bytes = len(suffix.encode("utf-8"))
    if len(root.encode("utf-8")) + suffix_bytes > db.MAX_FILENAME_BYTES:
        root_budget = db.MAX_FILENAME_BYTES - suffix_bytes
        if root_budget > 0:
            root = db.truncate_utf8_prefix(root, root_budget).rstrip(". ")
        else:
            return db.truncate_filename(f"{root}{suffix}", db.MAX_FILENAME_BYTES)
    return f"{root}{suffix}"


def find_identical_variant(dest_path: str, src_hash: bytes) -> str | None:
    """
    Return dest_path, or one of its existing collision variants (_1, _2, ...), if its
    content matches src_hash. A previous run may have written this content under a
    suffixed name: without this check every re-run would add one more suffixed copy.
    """
    base, ext = os.path.splitext(dest_path)
    candidate = dest_path
    counter = 0
    while os.path.exists(candidate):
        if file_md5(candidate) == src_hash:
            return candidate
        counter += 1
        candidate = f"{base}_{counter}{ext}"
    return None


def resolve_unique_dest(
    dest_path: str, src_path: str, logger: logging.Logger, src_hash: bytes | None = None
) -> str | None:
    """
    Determine whether to copy, skip, or rename.

    Returns:
        - dest_path       → file does not exist, safe to copy
        - modified path   → collision with different content, append counter suffix
        - None            → identical file already exists, skip silently
    """
    if not os.path.exists(dest_path):
        return dest_path

    if src_hash is None:
        src_hash = file_md5(src_path)
    dst_hash = file_md5(dest_path)

    if src_hash == dst_hash:
        logger.debug(f"SKIP (identical already exists): {dest_path}")
        return None

    logger.warning(f"COLLISION (same name, different content): {dest_path}")
    base, ext = os.path.splitext(dest_path)
    counter = 1
    while True:
        candidate = f"{base}_{counter}{ext}"
        if not os.path.exists(candidate):
            logger.warning(f"  -> Renamed to: {candidate}")
            return candidate
        counter += 1


def probe_hardlink_support(target_dir: str, logger: logging.Logger) -> bool:
    """
    Test whether the filesystem hosting target_dir supports creating hard links.
    Creates an ephemeral probe file, attempts os.link, and removes both files.
    Returns True if supported, or False if unsupported (e.g. FAT32, exFAT, unsupported SMB)
    with a warning logged.
    """
    os.makedirs(target_dir, exist_ok=True)
    probe_src = os.path.join(target_dir, f".wa_hardlink_probe_{os.getpid()}_{id(target_dir)}.tmp")
    probe_dst = probe_src + ".link"
    try:
        with open(probe_src, "wb") as f:
            f.write(b"probe")
        try:
            os.link(probe_src, probe_dst)
            return True
        except OSError as e:
            logger.warning(
                f"Target filesystem at '{target_dir}' does not support hard links ({e}). "
                "Hardlinking will be disabled and standard copy mode will be used."
            )
            return False
    except OSError as e:
        logger.warning(
            f"Failed to perform hardlink support probe at '{target_dir}' ({e}). "
            "Hardlinking will be disabled and standard copy mode will be used."
        )
        return False
    finally:
        for p in (probe_dst, probe_src):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass


def resolve_unique_vcard_dest(
    dest_path: str, vcard_hash: bytes, logger: logging.Logger
) -> str | None:
    """Determine whether to write, skip, or rename for an in-memory vCard payload."""
    if not os.path.exists(dest_path):
        return dest_path

    dst_hash = file_md5(dest_path)
    if vcard_hash == dst_hash:
        logger.debug(f"SKIP (identical already exists): {dest_path}")
        return None

    logger.warning(f"COLLISION (same name, different content): {dest_path}")
    base, ext = os.path.splitext(dest_path)
    counter = 1
    while True:
        candidate = f"{base}_{counter}{ext}"
        if not os.path.exists(candidate):
            logger.warning(f"  -> Renamed to: {candidate}")
            return candidate
        counter += 1
