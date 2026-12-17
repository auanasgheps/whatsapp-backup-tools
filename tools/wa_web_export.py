#!/usr/bin/env python3
"""Offline WhatsApp Web data exporter for Chromium-based desktop browsers.

Zero-dependency standalone Python 3.9+ utility that locates Chromium browser
profiles containing WhatsApp Web IndexedDB storage across Windows, macOS, and
Linux, verifies no active browser lock is held, parses LevelDB SSTables/WAL
logs and V8 SerializedScriptValue contact/business/profile metadata cleanly,
and bundles normalized records into a portable ``.zip`` archive for import
into ``wab_viewer``.
"""

from __future__ import annotations

import argparse
import glob
import gzip
import hashlib
import importlib
import json
import os
import re
import struct
import sys
import tempfile
import time
import zipfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LEVELDB_FOOTER_MAGIC = b"\x57\xfb\x80\x8b\x24\x75\x47\xdb"
IDB_ORIGIN_PREFIX = "https_web.whatsapp.com_0.indexeddb.leveldb"
TARGET_DB_NAME = "model-storage"
TARGET_STORE_NAMES = ("contact", "verified-business-name", "profile-pic-thumb")
SKIP_PROFILE_DIRS = frozenset({"System Profile", "Guest Profile", "Snapshot"})
MILLISECONDS_THRESHOLD = 10_000_000_000

BLOCKFILE_INDEX_MAGIC = 0xC103CAC3
BLOCKFILE_DATA_HEADER_SIZE = 8192
BLOCKFILE_ENTRY_SIZE = 256
BLOCKFILE_BLOCK_SIZES: dict[int, int] = {1: 36, 2: 256, 3: 1024, 4: 4096}
SIMPLECACHE_INITIAL_MAGIC = 0xFCFB6D1BA7725C30
SIMPLECACHE_FINAL_MAGIC = 0xF4FA6F45970D41D8
SIMPLECACHE_FLAG_HAS_KEY_SHA256 = 1 << 1
MAX_AVATAR_BYTES = 16 * 1024 * 1024
MAX_SSV_DEPTH = 256
MAX_SIMPLE_CACHE_KEY_BYTES = 65536

_T61_PATH_RE = re.compile(r"(/v/t61\.[^?\s\x00]+)")

_SENTINEL_UNDEFINED = object()
_SENTINEL_HOLE = object()


class ExporterError(RuntimeError):
    """Base exception for recoverable exporter failures."""


class BrowserLockedError(ExporterError):
    """Raised when the selected browser profile holds an active lock."""


class LevelDBParseError(ExporterError):
    """Raised when LevelDB files or manifests cannot be parsed cleanly."""


@dataclass(frozen=True)
class BrowserSpec:
    """Chromium browser definition across desktop operating systems."""

    name: str
    windows_paths: tuple[str, ...]
    macos_paths: tuple[str, ...]
    linux_paths: tuple[str, ...]
    flatpak_paths: tuple[str, ...]
    snap_paths: tuple[str, ...]
    macos_cache_subpath: str
    linux_cache_subpath: str


@dataclass(frozen=True)
class DiscoveredProfile:
    """Discovered Chromium profile containing WhatsApp Web IndexedDB data."""

    browser_name: str
    user_data_dir: Path
    profile_dir: Path
    profile_folder: str
    profile_display_name: str
    leveldb_dir: Path
    cache_dirs: tuple[Path, ...]
    is_locked: bool
    lock_reason: str
    wa_phone: str | None = None
    wa_pushname: str | None = None
    browser_account_email: str | None = None
    last_active_ts: float | None = None
    storage_size_bytes: int | None = None


BROWSER_SPECS: tuple[BrowserSpec, ...] = (
    BrowserSpec(
        name="Chrome",
        windows_paths=("AppData/Local/Google/Chrome/User Data",),
        macos_paths=("Library/Application Support/Google/Chrome",),
        linux_paths=(".config/google-chrome",),
        flatpak_paths=(".var/app/com.google.Chrome/config/google-chrome",),
        snap_paths=(),
        macos_cache_subpath="Google/Chrome",
        linux_cache_subpath="google-chrome",
    ),
    BrowserSpec(
        name="Chrome Beta",
        windows_paths=("AppData/Local/Google/Chrome Beta/User Data",),
        macos_paths=("Library/Application Support/Google/Chrome Beta",),
        linux_paths=(".config/google-chrome-beta",),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="Google/Chrome Beta",
        linux_cache_subpath="google-chrome-beta",
    ),
    BrowserSpec(
        name="Microsoft Edge",
        windows_paths=("AppData/Local/Microsoft/Edge/User Data",),
        macos_paths=("Library/Application Support/Microsoft Edge",),
        linux_paths=(".config/microsoft-edge",),
        flatpak_paths=(".var/app/com.microsoft.Edge/config/microsoft-edge",),
        snap_paths=(),
        macos_cache_subpath="Microsoft Edge",
        linux_cache_subpath="microsoft-edge",
    ),
    BrowserSpec(
        name="Chromium",
        windows_paths=("AppData/Local/Chromium/User Data",),
        macos_paths=("Library/Application Support/Chromium",),
        linux_paths=(".config/chromium",),
        flatpak_paths=(".var/app/org.chromium.Chromium/config/chromium",),
        snap_paths=("snap/chromium/common/chromium",),
        macos_cache_subpath="Chromium",
        linux_cache_subpath="chromium",
    ),
    BrowserSpec(
        name="Brave",
        windows_paths=("AppData/Local/BraveSoftware/Brave-Browser/User Data",),
        macos_paths=("Library/Application Support/BraveSoftware/Brave-Browser",),
        linux_paths=(".config/BraveSoftware/Brave-Browser",),
        flatpak_paths=(".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser",),
        snap_paths=("snap/brave/current/.config/BraveSoftware/Brave-Browser",),
        macos_cache_subpath="BraveSoftware/Brave-Browser",
        linux_cache_subpath="BraveSoftware/Brave-Browser",
    ),
    BrowserSpec(
        name="Vivaldi",
        windows_paths=("AppData/Local/Vivaldi/User Data",),
        macos_paths=("Library/Application Support/Vivaldi",),
        linux_paths=(".config/vivaldi",),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="Vivaldi",
        linux_cache_subpath="vivaldi",
    ),
    BrowserSpec(
        name="Opera",
        windows_paths=("AppData/Roaming/Opera Software/Opera Stable",),
        macos_paths=("Library/Application Support/com.operasoftware.Opera",),
        linux_paths=(".config/opera",),
        flatpak_paths=(),
        snap_paths=("snap/opera/current/.config/opera",),
        macos_cache_subpath="com.operasoftware.Opera",
        linux_cache_subpath="opera",
    ),
    BrowserSpec(
        name="Opera GX",
        windows_paths=("AppData/Roaming/Opera Software/Opera GX Stable",),
        macos_paths=("Library/Application Support/com.operasoftware.OperaGX",),
        linux_paths=(),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="com.operasoftware.OperaGX",
        linux_cache_subpath="",
    ),
    BrowserSpec(
        name="Arc",
        windows_paths=(
            "AppData/Local/Packages/TheBrowserCompany.Arc_*/LocalCache/Local/Arc/User Data",
        ),
        macos_paths=("Library/Application Support/Arc/User Data",),
        linux_paths=(),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="Arc/User Data",
        linux_cache_subpath="",
    ),
    BrowserSpec(
        name="Yandex",
        windows_paths=("AppData/Local/Yandex/YandexBrowser/User Data",),
        macos_paths=("Library/Application Support/Yandex/YandexBrowser",),
        linux_paths=(".config/yandex-browser",),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="Yandex/YandexBrowser",
        linux_cache_subpath="yandex-browser",
    ),
    BrowserSpec(
        name="CocCoc",
        windows_paths=("AppData/Local/CocCoc/Browser/User Data",),
        macos_paths=("Library/Application Support/Coccoc",),
        linux_paths=(),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="Coccoc",
        linux_cache_subpath="",
    ),
    BrowserSpec(
        name="DuckDuckGo",
        windows_paths=("AppData/Local/Packages/DuckDuckGo.DesktopBrowser_*/LocalState/EBWebView",),
        macos_paths=(),
        linux_paths=(),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="",
        linux_cache_subpath="",
    ),
)


def normalize_os_name(sys_platform: str) -> str:
    """Normalize sys.platform into 'windows', 'macos', or 'linux'."""
    low = sys_platform.lower()
    if low.startswith("win"):
        return "windows"
    if low == "darwin":
        return "macos"
    return "linux"


def _expand_browser_roots(home_dir: Path, spec: BrowserSpec, os_name: str) -> list[Path]:
    """Resolve concrete existing UserDataDir paths for one browser spec."""
    if os_name == "windows":
        patterns = spec.windows_paths
    elif os_name == "macos":
        patterns = spec.macos_paths
    else:
        patterns = spec.linux_paths + spec.flatpak_paths + spec.snap_paths

    roots: list[Path] = []
    seen: set[Path] = set()
    for rel_pattern in patterns:
        joined = str(home_dir / rel_pattern)
        candidates = glob.glob(joined) if "*" in rel_pattern else [joined]
        for cand_str in sorted(candidates):
            cand = Path(cand_str)
            if cand.is_dir() and cand not in seen:
                seen.add(cand)
                roots.append(cand)
    return roots


def _has_profile_marker(profile_dir: Path) -> bool:
    """Check Chromium profile marker files in a candidate directory."""
    return (profile_dir / "Preferences").is_file() or (profile_dir / "Preferences_02").is_file()


def _read_profile_metadata(profile_dir: Path, fallback_name: str) -> tuple[str, str | None]:
    """Extract friendly profile display name and signed-in email from Preferences."""
    prefs_path = profile_dir / "Preferences"
    if not prefs_path.is_file():
        prefs_path = profile_dir / "Preferences_02"
    if not prefs_path.is_file():
        return fallback_name, None
    try:
        data = json.loads(prefs_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return fallback_name, None
    if not isinstance(data, dict):
        return fallback_name, None

    display_name = fallback_name
    prof = data.get("profile")
    if isinstance(prof, dict):
        name = prof.get("name")
        if isinstance(name, str) and name.strip():
            display_name = name.strip()

    email: str | None = None
    account_info = data.get("account_info")
    if isinstance(account_info, list):
        for item in account_info:
            if isinstance(item, dict):
                raw_email = item.get("email")
                if isinstance(raw_email, str) and raw_email.strip():
                    email = raw_email.strip()
                    break
    if email is None and isinstance(prof, dict):
        raw_user = prof.get("user_name")
        if isinstance(raw_user, str) and raw_user.strip():
            email = raw_user.strip()
    if email is None:
        google = data.get("google")
        if isinstance(google, dict):
            services = google.get("services")
            if isinstance(services, dict):
                raw_user = services.get("username")
                if isinstance(raw_user, str) and raw_user.strip():
                    email = raw_user.strip()

    return display_name, email


_LS_WA_ORIGIN_PREFIX = b"_https://web.whatsapp.com\x00"


def _decode_local_storage_key(raw_key: bytes) -> str | None:
    """Decode a Chromium Local Storage LevelDB key for https://web.whatsapp.com."""
    if not raw_key.startswith(_LS_WA_ORIGIN_PREFIX):
        return None
    rest = raw_key[len(_LS_WA_ORIGIN_PREFIX) :]
    if len(rest) < 2:
        return None
    enc_flag = rest[0]
    payload = rest[1:]
    if enc_flag == 1:
        return payload.decode("latin-1", errors="replace")
    if enc_flag == 0:
        return payload.decode("utf-16-le", errors="replace")
    return None


def _decode_local_storage_value(raw_val: bytes) -> str | None:
    """Decode a Chromium Local Storage LevelDB value and unwrap JSON string quotes."""
    if not raw_val:
        return None
    enc_flag = raw_val[0]
    payload = raw_val[1:]
    if enc_flag == 1:
        text = payload.decode("latin-1", errors="replace")
    elif enc_flag == 0:
        text = payload.decode("utf-16-le", errors="replace")
    else:
        return None
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, str):
                text = parsed
        except json.JSONDecodeError:
            text = text[1:-1]
    return clean_text(text)


def _extract_phone_from_wid(raw_wid: str | None) -> str | None:
    """Extract formatted E.164 phone number from a WhatsApp Web WID string."""
    if not raw_wid:
        return None
    local_part = raw_wid.split("@", 1)[0]
    digits = local_part.split(":", 1)[0].strip()
    if digits.isdigit() and len(digits) >= 7:
        return f"+{digits}"
    return None


def _read_wa_local_storage_info(profile_dir: Path) -> tuple[str | None, str | None]:
    """Read WhatsApp Web phone number and pushname from Local Storage without failing discovery."""
    ls_dir = profile_dir / "Local Storage" / "leveldb"
    if not ls_dir.is_dir():
        return None, None
    try:
        records = read_leveldb_snapshot(ls_dir)
    except (OSError, LevelDBParseError, ValueError):
        return None, None

    wanted = {"last-wid-md", "last-wid", "pushname"}
    found: dict[str, str] = {}
    for raw_key, raw_val in records.items():
        key_name = _decode_local_storage_key(raw_key)
        if key_name in wanted:
            val = _decode_local_storage_value(raw_val)
            if val is not None:
                found[key_name] = val

    wa_phone = _extract_phone_from_wid(found.get("last-wid-md")) or _extract_phone_from_wid(
        found.get("last-wid")
    )
    return wa_phone, found.get("pushname")


def _read_leveldb_stats(leveldb_dir: Path) -> tuple[float | None, int | None]:
    """Compute last modified timestamp and total byte size for a LevelDB directory."""
    try:
        entries = list(leveldb_dir.iterdir())
    except OSError:
        return None, None

    total_bytes = 0
    latest_mtime: float | None = None
    has_files = False
    for entry in entries:
        try:
            if not entry.is_file():
                continue
            st = entry.stat()
        except OSError:
            continue
        has_files = True
        total_bytes += st.st_size
        if entry.name != "LOCK":
            if latest_mtime is None or st.st_mtime > latest_mtime:
                latest_mtime = st.st_mtime

    if not has_files:
        return None, None
    return latest_mtime, total_bytes


def _probe_windows_lock(leveldb_dir: Path) -> tuple[bool, str]:
    """Probe LevelDB LOCK file on Windows using exclusive sharing/msvcrt check."""
    lock_file = leveldb_dir / "LOCK"
    if not lock_file.is_file():
        return False, ""
    try:
        msvcrt = importlib.import_module("msvcrt")
    except ImportError:
        msvcrt = None
    try:
        with open(lock_file, "r+b") as handle:
            if msvcrt is not None:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError as exc:
                    return True, f"LOCK held by another process ({exc})"
    except PermissionError as exc:
        return True, f"LOCK file in use by running browser ({exc})"
    except OSError as exc:
        return True, f"LOCK file inaccessible ({exc})"
    return False, ""


def _pid_is_alive(pid: int, ignore_other_uid: bool) -> bool:
    """Check whether a POSIX PID currently exists."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # When user_data_dir is owned by the current user, a root-owned host PID
        # (such as Flatpak/Snap PID namespace collision on PID 2) is not our browser.
        return not ignore_other_uid
    except OSError:
        return True
    return True


def _probe_posix_lock(user_data_dir: Path, leveldb_dir: Path) -> tuple[bool, str]:
    """Probe SingletonLock symlink and LevelDB LOCK fcntl lock on macOS/Linux."""
    singleton_lock = user_data_dir / "SingletonLock"
    if singleton_lock.is_symlink():
        try:
            target = os.readlink(singleton_lock)
        except OSError:
            target = ""
        if "-" in target:
            pid_part = target.rsplit("-", 1)[-1]
            same_uid_owner = False
            getuid_fn = getattr(os, "getuid", None)
            if callable(getuid_owner := getuid_fn):
                try:
                    same_uid_owner = user_data_dir.stat().st_uid == getuid_owner()
                except OSError:
                    same_uid_owner = False
            if pid_part.isdigit() and _pid_is_alive(int(pid_part), same_uid_owner):
                return True, f"SingletonLock active (PID {pid_part})"

    lock_file = leveldb_dir / "LOCK"
    if not lock_file.is_file():
        return False, ""

    fcntl_mod: Any = importlib.import_module("fcntl")
    fd = -1
    try:
        fd = os.open(str(lock_file), os.O_RDWR)
        fcntl_mod.lockf(fd, fcntl_mod.LOCK_EX | fcntl_mod.LOCK_NB)
        fcntl_mod.lockf(fd, fcntl_mod.LOCK_UN)
    except BlockingIOError as exc:
        return True, f"LOCK fcntl write lock held by running browser ({exc})"
    except PermissionError:
        # Read-only directory permissions prevent O_RDWR probing cleanly.
        return False, ""
    except OSError as exc:
        if getattr(exc, "errno", None) in (11, 13, 35):
            return True, f"LOCK held by running browser ({exc})"
        return True, f"LOCK probe failed ({exc})"
    finally:
        if fd >= 0:
            os.close(fd)
    return False, ""


def probe_profile_lock(user_data_dir: Path, leveldb_dir: Path, os_name: str) -> tuple[bool, str]:
    """Check whether a browser process currently locks the target IndexedDB profile."""
    if os_name == "windows":
        return _probe_windows_lock(leveldb_dir)
    return _probe_posix_lock(user_data_dir, leveldb_dir)


def _iter_profile_dirs(user_data_dir: Path) -> list[Path]:
    """List Chromium profile subdirectories inside UserDataDir, or flat-root fallback."""
    subdirs: list[Path] = []
    try:
        children = sorted(user_data_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []

    for child in children:
        if not child.is_dir() or child.name in SKIP_PROFILE_DIRS:
            continue
        if _has_profile_marker(child):
            subdirs.append(child)

    if subdirs:
        return subdirs
    if (
        _has_profile_marker(user_data_dir)
        or (user_data_dir / "IndexedDB" / IDB_ORIGIN_PREFIX).is_dir()
    ):
        return [user_data_dir]
    return []


def _add_cache_candidate_pair(candidates: list[Path], base_prof: Path) -> None:
    """Append Cache/Cache_Data if present, otherwise legacy Cache/ fallback."""
    modern = base_prof / "Cache" / "Cache_Data"
    if modern.is_dir():
        candidates.append(modern)
    else:
        legacy = base_prof / "Cache"
        if legacy.is_dir():
            candidates.append(legacy)


def _resolve_profile_cache_dirs(
    home_dir: Path,
    spec: BrowserSpec,
    user_data_dir: Path,
    profile_dir: Path,
    profile_folder: str,
    os_name: str,
) -> tuple[Path, ...]:
    """Resolve existing Chromium HTTP disk cache directories for a discovered profile."""
    candidates: list[Path] = []
    if os_name == "windows":
        _add_cache_candidate_pair(candidates, profile_dir)
    elif os_name == "macos":
        if spec.macos_cache_subpath:
            base = home_dir / "Library" / "Caches" / spec.macos_cache_subpath
            target = base / profile_folder if profile_folder != "(root)" else base
            _add_cache_candidate_pair(candidates, target)
        _add_cache_candidate_pair(candidates, profile_dir)
    else:
        prof_sub = "" if profile_folder == "(root)" else profile_folder
        # Detect Flatpak or Snap sandbox cache roots from user_data_dir when applicable.
        ud_str = user_data_dir.as_posix()
        flatpak_marker = "/.var/app/"
        snap_marker = "/snap/"
        if flatpak_marker in ud_str and spec.linux_cache_subpath:
            after = ud_str.split(flatpak_marker, 1)[1]
            app_id = after.split("/", 1)[0]
            base = home_dir / ".var" / "app" / app_id / "cache" / spec.linux_cache_subpath
            _add_cache_candidate_pair(candidates, base / prof_sub if prof_sub else base)
        elif snap_marker in ud_str and spec.linux_cache_subpath:
            after = ud_str.split(snap_marker, 1)[1]
            pkg = after.split("/", 1)[0]
            for area in ("common", "current"):
                snap_cache = home_dir / "snap" / pkg / area / ".cache" / spec.linux_cache_subpath
                _add_cache_candidate_pair(
                    candidates, snap_cache / prof_sub if prof_sub else snap_cache
                )
        if spec.linux_cache_subpath:
            base = home_dir / ".cache" / spec.linux_cache_subpath
            _add_cache_candidate_pair(candidates, base / prof_sub if prof_sub else base)
        _add_cache_candidate_pair(candidates, profile_dir)

    out: list[Path] = []
    seen: set[Path] = set()
    for cand in candidates:
        if cand not in seen:
            seen.add(cand)
            out.append(cand)
    return tuple(out)


def discover_profiles(home_dir: Path, os_name: str) -> list[DiscoveredProfile]:
    """Scan all supported Chromium browser paths for WhatsApp Web IndexedDB profiles."""
    found: list[DiscoveredProfile] = []
    for spec in BROWSER_SPECS:
        for root in _expand_browser_roots(home_dir, spec, os_name):
            for profile_dir in _iter_profile_dirs(root):
                leveldb_dir = profile_dir / "IndexedDB" / IDB_ORIGIN_PREFIX
                if not leveldb_dir.is_dir():
                    continue
                is_flat_root = profile_dir == root
                folder_label = "(root)" if is_flat_root else profile_dir.name
                display_name, browser_email = _read_profile_metadata(profile_dir, folder_label)
                wa_phone, wa_pushname = _read_wa_local_storage_info(profile_dir)
                last_active_ts, storage_size_bytes = _read_leveldb_stats(leveldb_dir)
                cache_dirs = _resolve_profile_cache_dirs(
                    home_dir, spec, root, profile_dir, folder_label, os_name
                )
                locked, lock_reason = probe_profile_lock(root, leveldb_dir, os_name)
                found.append(
                    DiscoveredProfile(
                        browser_name=spec.name,
                        user_data_dir=root,
                        profile_dir=profile_dir,
                        profile_folder=folder_label,
                        profile_display_name=display_name,
                        leveldb_dir=leveldb_dir,
                        cache_dirs=cache_dirs,
                        is_locked=locked,
                        lock_reason=lock_reason,
                        wa_phone=wa_phone,
                        wa_pushname=wa_pushname,
                        browser_account_email=browser_email,
                        last_active_ts=last_active_ts,
                        storage_size_bytes=storage_size_bytes,
                    )
                )
    return found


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


def _parse_manifest(manifest_path: Path) -> tuple[set[int], set[int]]:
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
    log_nums: set[int] = set()
    if log_num > 0:
        log_nums.add(log_num)
    if prev_log_num > 0:
        log_nums.add(prev_log_num)
    return table_nums, log_nums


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
    manifest_path = leveldb_dir / manifest_name
    if not manifest_path.is_file():
        raise LevelDBParseError(f"Referenced MANIFEST not found: {manifest_path}")

    table_nums, log_nums = _parse_manifest(manifest_path)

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

    for num in sorted(log_nums):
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


class V8Deserializer:
    """Structural V8 SerializedScriptValue parser tracking depth and ObjectReferences."""

    def __init__(self, payload: bytes) -> None:
        self._data = payload
        self._pos = 0
        self._objects: list[Any] = []
        self._trailer_offset: int | None = None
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
                _, self._pos = _read_uvarint(self._data, self._pos)
                if self._pos < len(self._data) and self._data[self._pos] == 0xFE:
                    if self._pos + 13 > len(self._data):
                        raise ValueError("Truncated Blink TrailerOffsetTag header")
                    t_offset, _ = struct.unpack(">QI", self._data[self._pos + 1 : self._pos + 13])
                    # Offset 0 means Blink wrote no trailer (zero offset and size).
                    self._trailer_offset = t_offset if t_offset > 0 else None
                    self._pos += 13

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
        self._register_object(b"")


def parse_v8_ssv(ssv_bytes: bytes) -> Any:
    """Deserialize raw Blink/V8 SerializedScriptValue bytes into Python structures."""
    return V8Deserializer(ssv_bytes).parse()


def parse_idb_record_value(raw_val: bytes) -> Any:
    """Strip IndexedDB version varint prefix and deserialize the V8 SSV object."""
    _, pos = _read_uvarint(raw_val, 0)
    return parse_v8_ssv(raw_val[pos:])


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
    return items


def clean_text(raw: Any) -> str | None:
    """Normalize text strings by removing surrogates/NUL bytes and trimming."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.replace("\x00", "")
    # Strip unpaired UTF-16 surrogates and C0 control chars except whitespace.
    cleaned = "".join(
        ch
        for ch in cleaned
        if not (0xD800 <= ord(ch) <= 0xDFFF) and (ch in ("\t", "\n", "\r") or ord(ch) >= 0x20)
    ).strip()
    return cleaned if cleaned else None


def normalize_timestamp_ms(raw: Any) -> int | None:
    """Normalize WhatsApp Web Unix timestamps to 13-digit milliseconds (reject <= 0 sentinels)."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            num = float(stripped)
        except ValueError:
            return None
    elif isinstance(raw, (int, float)):
        num = float(raw)
    else:
        return None

    if num <= 0:
        return None
    if num < MILLISECONDS_THRESHOLD:
        return int(round(num * 1000))
    return int(round(num))


def canonicalize_jid(raw: Any) -> tuple[str, str] | None:
    """Canonicalize WhatsApp Web JID/ID into ('contact', digits), ('lid', lid), or ('group', jid)."""
    if not isinstance(raw, str):
        return None
    jid = raw.strip()
    if not jid:
        return None
    low = jid.lower()
    if low.endswith("@g.us"):
        return ("group", low)
    if low.endswith("@lid"):
        return ("lid", low)
    if low.endswith("@c.us") or low.endswith("@s.whatsapp.net"):
        user_part = jid.split("@", 1)[0]
        user_part = user_part.split(":", 1)[0]
        digits = re.sub(r"\D+", "", user_part)
        if len(digits) >= 4:
            return ("contact", digits)
        return None
    if "@" not in low:
        digits = re.sub(r"\D+", "", low.split(":", 1)[0])
        if len(digits) >= 4:
            return ("contact", digits)
    return None


def _pick_contact_record_fields(obj: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized contact fields from a single IndexedDB contact object."""
    about = clean_text(obj.get("textStatusString"))
    about_ts = normalize_timestamp_ms(obj.get("textStatusLastUpdateTime")) if about else None
    pushname = clean_text(obj.get("pushname"))
    pn_created_ts = normalize_timestamp_ms(obj.get("phoneNumberCreatedAt"))
    candidates = [ts for ts in (about_ts, pn_created_ts) if ts is not None]
    return {
        "pushname": pushname,
        "about": about,
        "about_ts": about_ts,
        "source_updated_at": max(candidates) if candidates else 0,
    }


def _merge_entry(
    entries: dict[tuple[str, str], dict[str, Any]],
    key: tuple[str, str],
    fields: dict[str, Any],
) -> None:
    """Merge normalized metadata for a canonicalized (entity_type, entity_id)."""
    entity_type, entity_id = key
    target: dict[str, Any] | None = entries.get(key)
    if target is None:
        target = {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "pushname": None,
            "about": None,
            "about_ts": None,
            "is_business": 0,
            "verified_name": None,
            "business_level": None,
            "is_smb": 0,
            "is_api": 0,
            "avatar_url_path": None,
            "avatar_url_paths": [],
            "source_updated_at": 0,
        }
        entries[key] = target

    if fields.get("pushname") and not target["pushname"]:
        target["pushname"] = fields["pushname"]
    if fields.get("about"):
        raw_existing_ts = target["about_ts"]
        existing_ts = int(raw_existing_ts) if isinstance(raw_existing_ts, int) else 0
        raw_inc_ts = fields.get("about_ts")
        incoming_ts = int(raw_inc_ts) if isinstance(raw_inc_ts, int) else 0
        if not target["about"] or incoming_ts >= existing_ts:
            target["about"] = fields["about"]
            if isinstance(raw_inc_ts, int):
                target["about_ts"] = raw_inc_ts
    if fields.get("is_business"):
        target["is_business"] = 1
    if fields.get("verified_name") and not target["verified_name"]:
        target["verified_name"] = fields["verified_name"]
    if fields.get("business_level") and not target["business_level"]:
        target["business_level"] = fields["business_level"]
    if fields.get("is_smb"):
        target["is_smb"] = 1
    if fields.get("is_api"):
        target["is_api"] = 1
    if fields.get("avatar_url_path") and not target["avatar_url_path"]:
        target["avatar_url_path"] = fields["avatar_url_path"]
    cand_paths: list[str] = target["avatar_url_paths"]
    for cand_path in fields.get("avatar_url_paths") or ():
        if cand_path and cand_path not in cand_paths:
            cand_paths.append(cand_path)
    raw_updated = fields.get("source_updated_at")
    inc_updated = raw_updated if isinstance(raw_updated, int) else 0
    existing_updated = target["source_updated_at"]
    if not isinstance(existing_updated, int):
        existing_updated = 0
    if inc_updated > existing_updated:
        target["source_updated_at"] = inc_updated


def _extract_t61_candidates(obj: dict[str, Any]) -> list[str]:
    """Extract distinct /v/t61 CDN relative paths in preference order."""
    paths: list[str] = []
    for field in ("fullDirectPath", "previewDirectPath", "eurl", "previewEurl"):
        raw = obj.get(field)
        if not isinstance(raw, str):
            continue
        idx = raw.find("/v/t61.")
        if idx >= 0:
            path_part = raw[idx:]
            q_idx = path_part.find("?")
            if q_idx >= 0:
                path_part = path_part[:q_idx]
            cleaned = path_part.strip()
            if cleaned and cleaned not in paths:
                paths.append(cleaned)
    return paths


def _extract_t61_path(obj: dict[str, Any]) -> str | None:
    """Extract canonical /v/t61 CDN relative path from a profile-pic-thumb object."""
    candidates = _extract_t61_candidates(obj)
    return candidates[0] if candidates else None


def _has_useful_metadata(
    entry: dict[str, Any], linked_lids: set[str], linked_phones: set[str]
) -> bool:
    """Return True only when an entry has cherry-picked useful metadata to export."""
    if any(
        entry.get(k) for k in ("pushname", "about", "verified_name", "is_business", "avatar_file")
    ):
        return True
    if entry["entity_type"] == "lid" and entry["entity_id"] in linked_lids:
        return True
    if entry["entity_type"] == "contact" and entry["entity_id"] in linked_phones:
        return True
    return False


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
            decoded = gzip.decompress(raw)
        except (OSError, EOFError, zlib.error):
            return None
    elif len(raw) >= 2 and raw[0] == 0x78:
        try:
            decoded = zlib.decompress(raw)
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


def extract_cached_avatars(
    cache_dirs: tuple[Path, ...], wanted_paths: set[str]
) -> dict[str, tuple[bytes, str]]:
    """Extract validated avatar payloads from available Blockfile or SimpleCache directories."""
    if not wanted_paths:
        return {}
    collected: dict[str, tuple[bytes, str]] = {}
    for cache_dir in cache_dirs:
        if not cache_dir.is_dir():
            continue
        remaining = wanted_paths - set(collected.keys())
        if not remaining:
            break
        if (cache_dir / "data_0").is_file() or (cache_dir / "data_1").is_file():
            collected.update(_scan_blockfile_cache(cache_dir, remaining))
        else:
            collected.update(_scan_simple_cache(cache_dir, remaining))
    return collected


def _collect_normalized_entries(
    records: dict[bytes, bytes],
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, str]]:
    """Collect normalized entity dicts and @lid -> phone_digits mappings from IndexedDB records."""
    model_db_id, stores = _find_model_storage_stores(records)

    entries: dict[tuple[str, str], dict[str, Any]] = {}
    lid_to_phone: dict[str, str] = {}

    if "contact" in stores:
        for obj in _extract_store_objects(records, model_db_id, stores["contact"]):
            primary = canonicalize_jid(obj.get("id"))
            if primary is None:
                continue
            fields = _pick_contact_record_fields(obj)
            phone_key = canonicalize_jid(obj.get("phoneNumber"))
            if primary[0] == "lid" and phone_key is not None and phone_key[0] == "contact":
                lid_to_phone[primary[1]] = phone_key[1]
                _merge_entry(entries, phone_key, fields)
            _merge_entry(entries, primary, fields)

    if "verified-business-name" in stores:
        for obj in _extract_store_objects(records, model_db_id, stores["verified-business-name"]):
            primary = canonicalize_jid(obj.get("id"))
            if primary is None:
                continue
            verified_name = clean_text(obj.get("name"))
            is_smb = 1 if obj.get("isSmb") else 0
            is_api = 1 if obj.get("isApi") else 0
            level = clean_text(obj.get("level"))
            if not (verified_name or is_smb or is_api):
                continue
            _merge_entry(
                entries,
                primary,
                {
                    "is_business": 1,
                    "verified_name": verified_name,
                    "business_level": level,
                    "is_smb": is_smb,
                    "is_api": is_api,
                    "source_updated_at": 0,
                },
            )

    if "profile-pic-thumb" in stores:
        for obj in _extract_store_objects(records, model_db_id, stores["profile-pic-thumb"]):
            primary = canonicalize_jid(obj.get("id"))
            if primary is None:
                continue
            t61_candidates = _extract_t61_candidates(obj)
            t61 = t61_candidates[0] if t61_candidates else None
            thumb_ts = normalize_timestamp_ms(obj.get("timestamp"))
            if not t61 and thumb_ts is None:
                continue
            _merge_entry(
                entries,
                primary,
                {
                    "avatar_url_path": t61,
                    "avatar_url_paths": t61_candidates,
                    "source_updated_at": thumb_ts or 0,
                },
            )

    # Propagate business and avatar URL metadata across known @lid <-> phone aliases.
    for lid, phone in lid_to_phone.items():
        lid_key = ("lid", lid)
        phone_key = ("contact", phone)
        lid_entry = entries.get(lid_key)
        phone_entry = entries.get(phone_key)
        if lid_entry is not None and phone_entry is not None:
            _merge_entry(entries, phone_key, lid_entry)
            _merge_entry(entries, lid_key, phone_entry)
        elif lid_entry is not None:
            _merge_entry(entries, phone_key, lid_entry)

    return entries, lid_to_phone


def build_manifest_and_avatars(
    records: dict[bytes, bytes],
    source_meta: dict[str, str],
    cached_avatars: dict[str, tuple[bytes, str]],
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Build cherry-picked manifest and SHA-256 deduplicated avatar file blobs."""
    entries, lid_to_phone = _collect_normalized_entries(records)

    avatar_blobs: dict[str, bytes] = {}
    t61_to_filename: dict[str, str] = {}
    for t61_path, (img_bytes, ext) in cached_avatars.items():
        sha_prefix = hashlib.sha256(img_bytes).hexdigest()[:16]
        arc_name = f"avatars/{sha_prefix}.{ext}"
        avatar_blobs[arc_name] = img_bytes
        t61_to_filename[t61_path] = arc_name

    for entry in entries.values():
        matched_file: str | None = None
        candidates = entry.get("avatar_url_paths") or []
        if not candidates and isinstance(entry.get("avatar_url_path"), str):
            candidates = [entry["avatar_url_path"]]
        for t61 in candidates:
            if isinstance(t61, str) and t61 in t61_to_filename:
                matched_file = t61_to_filename[t61]
                break
        entry["avatar_file"] = matched_file

    linked_lids = set(lid_to_phone.keys())
    linked_phones = set(lid_to_phone.values())

    contacts_out: list[dict[str, Any]] = []
    groups_out: list[dict[str, Any]] = []
    for key in sorted(entries.keys()):
        entry = entries[key]
        if not _has_useful_metadata(entry, linked_lids, linked_phones):
            continue
        clean_entry = {
            "entity_type": entry["entity_type"],
            "entity_id": entry["entity_id"],
            "pushname": entry["pushname"],
            "about": entry["about"],
            "about_ts": entry["about_ts"],
            "is_business": entry["is_business"],
            "verified_name": entry["verified_name"],
            "business_level": entry["business_level"],
            "is_smb": entry["is_smb"],
            "is_api": entry["is_api"],
            "avatar_file": entry["avatar_file"],
            "source_updated_at": entry["source_updated_at"],
        }
        if entry["entity_type"] == "group":
            groups_out.append(clean_entry)
        else:
            contacts_out.append(clean_entry)

    lid_mappings = [
        {"lid": lid, "phone_digits": phone} for lid, phone in sorted(lid_to_phone.items())
    ]

    manifest = {
        "schema_version": 1,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source_meta": source_meta,
        "contacts": contacts_out,
        "groups": groups_out,
        "lid_mappings": lid_mappings,
    }
    return manifest, avatar_blobs


def build_manifest_from_records(
    records: dict[bytes, bytes],
    source_meta: dict[str, str],
) -> dict[str, Any]:
    """Parse IndexedDB records without external cache avatars and return manifest dict."""
    manifest, _ = build_manifest_and_avatars(records, source_meta, {})
    return manifest


def write_export_bundle(
    manifest: dict[str, Any], avatar_blobs: dict[str, bytes], output_path: Path
) -> Path:
    """Write normalized manifest and deduplicated avatars atomically into a zip archive."""
    resolved = output_path.resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

    fd, tmp_name = tempfile.mkstemp(
        prefix=".wa_web_export_", suffix=".zip", dir=str(resolved.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", payload)
            for arc_name in sorted(avatar_blobs.keys()):
                zf.writestr(arc_name, avatar_blobs[arc_name])
        os.replace(tmp_path, resolved)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    return resolved


def write_export_zip(manifest: dict[str, Any], output_path: Path) -> Path:
    """Write manifest-only zip archive cleanly."""
    return write_export_bundle(manifest, {}, output_path)


def export_profile_to_zip(
    profile: DiscoveredProfile, output_path: Path, os_name: str
) -> dict[str, Any]:
    """Verify profile lock, extract IndexedDB + cached avatars, and write portable zip."""
    locked, reason = probe_profile_lock(profile.user_data_dir, profile.leveldb_dir, os_name)
    if locked:
        raise BrowserLockedError(
            f"{profile.browser_name} profile '{profile.profile_folder}' is currently locked "
            f"({reason}). Please close {profile.browser_name} completely and retry."
        )

    records = read_leveldb_snapshot(profile.leveldb_dir)
    entries, _ = _collect_normalized_entries(records)
    wanted_t61: set[str] = set()
    for e in entries.values():
        for cand in e.get("avatar_url_paths") or ():
            if isinstance(cand, str):
                wanted_t61.add(cand)
        if isinstance(e.get("avatar_url_path"), str):
            wanted_t61.add(e["avatar_url_path"])
    cached_avatars = extract_cached_avatars(profile.cache_dirs, wanted_t61)
    manifest, avatar_blobs = build_manifest_and_avatars(
        records,
        {
            "os": os_name,
            "browser": profile.browser_name,
            "profile": profile.profile_folder,
        },
        cached_avatars,
    )
    write_export_bundle(manifest, avatar_blobs, output_path)
    return manifest


def _filter_profiles(
    profiles: list[DiscoveredProfile],
    browser_filter: str | None,
    profile_filter: str | None,
) -> list[DiscoveredProfile]:
    """Filter discovered profiles by optional browser and/or profile flags."""
    filtered = profiles
    if browser_filter is not None:
        want = browser_filter.strip().lower()
        filtered = [p for p in filtered if p.browser_name.lower() == want]
    if profile_filter is not None:
        want_prof = profile_filter.strip().lower()
        filtered = [
            p
            for p in filtered
            if p.profile_folder.lower() == want_prof or p.profile_display_name.lower() == want_prof
        ]
    return filtered


def _format_size(num_bytes: int) -> str:
    """Format byte count into a human-readable size string."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"


def _format_timestamp(ts: float) -> str:
    """Format a POSIX timestamp into a local YYYY-MM-DD HH:MM string."""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def _print_discovery_summary(profiles: list[DiscoveredProfile]) -> None:
    """Display discovered Chromium WhatsApp Web profiles and lock states."""
    print(f"\nFound {len(profiles)} WhatsApp Web browser profile(s):")
    for idx, prof in enumerate(profiles, start=1):
        status = f"LOCKED ({prof.lock_reason})" if prof.is_locked else "Ready"
        label = (
            f"{prof.profile_folder} [{prof.profile_display_name}]"
            if prof.profile_display_name != prof.profile_folder
            else prof.profile_folder
        )
        print(f"  [{idx}] {prof.browser_name} - {label}")
        if prof.wa_phone or prof.wa_pushname:
            if prof.wa_phone and prof.wa_pushname:
                account = f"{prof.wa_phone} ({prof.wa_pushname})"
            else:
                account = prof.wa_phone or prof.wa_pushname or ""
            print(f"      Account:   {account}")
        if prof.browser_account_email:
            print(f"      Browser:   {prof.browser_account_email}")
        activity_parts: list[str] = []
        if prof.last_active_ts is not None:
            activity_parts.append(_format_timestamp(prof.last_active_ts))
        if prof.storage_size_bytes is not None:
            activity_parts.append(_format_size(prof.storage_size_bytes))
        if activity_parts:
            print(f"      Activity:  {' | '.join(activity_parts)}")
        print(f"      IndexedDB: {prof.leveldb_dir}")
        print(f"      Status:    {status}")


def _select_profile_interactive(
    profiles: list[DiscoveredProfile], auto_yes: bool
) -> DiscoveredProfile:
    """Confirm single discovery or prompt user selection when 2+ profiles exist."""
    _print_discovery_summary(profiles)

    if len(profiles) == 1:
        chosen = profiles[0]
        if auto_yes:
            return chosen
        answer = input("\nProceed with extraction from this profile? [Y/n]: ").strip().lower()
        if answer in ("", "y", "yes"):
            return chosen
        raise ExporterError("Extraction cancelled by user.")

    if auto_yes:
        raise ExporterError(
            "Multiple WhatsApp Web profiles discovered; pass --browser and/or --profile with --yes."
        )

    while True:
        choice = input(
            f"\nSelect profile to extract [1-{len(profiles)}] (or 'q' to quit): "
        ).strip()
        if choice.lower() in ("q", "quit", "exit"):
            raise ExporterError("Extraction cancelled by user.")
        if choice.isdigit():
            idx = int(choice)
            if 1 <= idx <= len(profiles):
                return profiles[idx - 1]
        print(f"Please enter a number between 1 and {len(profiles)}, or 'q' to quit.")


def _default_output_path(profile: DiscoveredProfile) -> Path:
    """Compute a sensible default output .zip path in the current working directory."""
    safe_browser = re.sub(r"[^a-z0-9]+", "_", profile.browser_name.lower()).strip("_")
    safe_prof = re.sub(r"[^a-z0-9]+", "_", profile.profile_folder.lower()).strip("_")
    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    return Path.cwd() / f"wa_web_{safe_browser}_{safe_prof}_{stamp}.zip"


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for wa_web_export."""
    parser = argparse.ArgumentParser(
        description="Extract offline WhatsApp Web metadata from local Chromium browsers."
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Destination zip path (default: ./wa_web_<browser>_<profile>_<timestamp>.zip)",
    )
    parser.add_argument(
        "--browser",
        type=str,
        default=None,
        help="Filter discovered profiles by browser name (e.g. Chrome, Microsoft Edge, Brave)",
    )
    parser.add_argument(
        "--profile",
        type=str,
        default=None,
        help="Filter discovered profiles by profile folder or display name (e.g. 'Default')",
    )
    parser.add_argument(
        "--list-profiles",
        action="store_true",
        help="List all discovered WhatsApp Web browser profiles and exit",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip interactive confirmation when exactly one matching profile is found",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print additional progress and extraction statistics",
    )
    return parser


def main(argv: Sequence[str]) -> int:
    """Run CLI discovery, interactive selection/confirmation, and extraction."""
    parser = build_arg_parser()
    args = parser.parse_args(list(argv))

    os_name = normalize_os_name(sys.platform)
    profiles = discover_profiles(Path.home(), os_name)
    matched = _filter_profiles(profiles, args.browser, args.profile)

    if args.list_profiles:
        if not matched:
            print("No Chromium profiles containing WhatsApp Web IndexedDB data were found.")
            return 1
        _print_discovery_summary(matched)
        return 0

    if not matched:
        print(
            "Error: No Chromium profiles containing WhatsApp Web IndexedDB data matched your criteria.",
            file=sys.stderr,
        )
        return 1

    try:
        selected = _select_profile_interactive(matched, args.yes)
        out_path = args.output if args.output is not None else _default_output_path(selected)
        if args.verbose:
            print(f"\nReading LevelDB from {selected.leveldb_dir} ...")
        manifest = export_profile_to_zip(selected, out_path, os_name)
    except ExporterError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    avatars_count = len(
        {
            e["avatar_file"]
            for e in manifest["contacts"] + manifest["groups"]
            if e.get("avatar_file")
        }
    )
    print(f"\nExport complete: {out_path.resolve()}")
    print(f"  Contacts extracted: {len(manifest['contacts'])}")
    print(f"  Groups extracted:   {len(manifest['groups'])}")
    print(f"  @lid mappings:      {len(manifest['lid_mappings'])}")
    print(f"  Avatars bundled:    {avatars_count}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
