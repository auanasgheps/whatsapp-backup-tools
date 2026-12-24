"""Firefox profile discovery, profiles.ini parsing, LSNG probing, and lock detection."""

from __future__ import annotations

import configparser
import importlib
import json
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from .leveldb import decompress_snappy
from .models import (
    FIREFOX_SPECS,
    GECKO_ORIGIN_DIR,
    BrowserSpec,
    DiscoveredProfile,
    LevelDBParseError,
    clean_text,
)
from .models import (
    extract_phone_from_wid as _extract_phone_from_wid,
)
from .models import (
    pid_is_alive as _pid_is_alive,
)


def _expand_firefox_roots(home_dir: Path, spec: BrowserSpec, os_name: str) -> list[Path]:
    """Resolve concrete existing Firefox profile root directories for one OS."""
    if os_name == "windows":
        patterns = spec.windows_paths
    elif os_name == "macos":
        patterns = spec.macos_paths
    else:
        patterns = spec.linux_paths + spec.flatpak_paths + spec.snap_paths

    roots: list[Path] = []
    seen: set[Path] = set()
    for rel_pattern in patterns:
        cand = home_dir / rel_pattern
        if cand.is_dir() and cand not in seen:
            seen.add(cand)
            roots.append(cand)
    return roots


def _load_profile_names_from_ini(profiles_root: Path) -> dict[str, str]:
    """Read friendly profile names mapped by folder name from profiles.ini."""
    ini_candidates = [profiles_root / "profiles.ini", profiles_root.parent / "profiles.ini"]
    ini_path = next((p for p in ini_candidates if p.is_file()), None)
    if ini_path is None:
        return {}

    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(ini_path, encoding="utf-8")
    except (OSError, configparser.Error):
        return {}

    mapping: dict[str, str] = {}
    for section in parser.sections():
        if not section.startswith("Profile"):
            continue
        name = parser.get(section, "Name", fallback="").strip()
        raw_path = parser.get(section, "Path", fallback="").strip()
        if not name or not raw_path:
            continue
        folder_name = Path(raw_path.replace("\\", "/")).name
        if folder_name:
            mapping[folder_name] = name
    return mapping


def _decode_lsng_value(raw_val: bytes, conversion_type: int, compression_type: int) -> str | None:
    """Decode a Firefox LSNG data.sqlite value and unwrap JSON string quotes."""
    payload = raw_val
    if compression_type == 1:
        try:
            payload = decompress_snappy(raw_val)
        except LevelDBParseError:
            return None

    if conversion_type == 1:
        text = payload.decode("latin-1", errors="replace")
    else:
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError:
            text = payload.decode("utf-16-le", errors="replace")

    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, str):
                text = parsed
        except json.JSONDecodeError:
            text = text[1:-1]
    return clean_text(text)


def _read_firefox_ls_info(origin_dir: Path) -> tuple[str | None, str | None]:
    """Read WhatsApp Web phone number and pushname from Firefox LSNG data.sqlite."""
    ls_db = origin_dir / "ls" / "data.sqlite"
    if not ls_db.is_file():
        return None, None

    found: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="wa_web_ff_ls_") as tmp:
        tmp_dir = Path(tmp)
        working = tmp_dir / ls_db.name
        try:
            shutil.copy2(ls_db, working)
            for suffix in ("-wal", "-shm"):
                sidecar = ls_db.with_name(ls_db.name + suffix)
                if sidecar.is_file():
                    shutil.copy2(sidecar, tmp_dir / sidecar.name)
            conn = sqlite3.connect(str(working))
            try:
                rows = conn.execute(
                    "SELECT key, conversion_type, compression_type, value "
                    "FROM data WHERE key IN ('last-wid-md', 'last-wid', 'pushname')"
                ).fetchall()
            finally:
                conn.close()
        except (OSError, sqlite3.Error):
            return None, None

    for key, conv_type, comp_type, raw_val in rows:
        if not isinstance(key, str) or not isinstance(raw_val, (bytes, bytearray)):
            continue
        decoded = _decode_lsng_value(bytes(raw_val), int(conv_type or 0), int(comp_type or 0))
        if decoded is not None:
            found[key] = decoded

    wa_phone = _extract_phone_from_wid(found.get("last-wid-md")) or _extract_phone_from_wid(
        found.get("last-wid")
    )
    return wa_phone, found.get("pushname")


def _read_idb_stats(idb_dir: Path) -> tuple[float | None, int | None]:
    """Compute last modified timestamp and total byte size for a Firefox idb directory."""
    try:
        entries = list(idb_dir.iterdir())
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
        if latest_mtime is None or st.st_mtime > latest_mtime:
            latest_mtime = st.st_mtime

    if not has_files:
        return None, None
    return latest_mtime, total_bytes


def _probe_firefox_windows_lock(profile_dir: Path) -> tuple[bool, str]:
    """Probe Firefox parent.lock on Windows using exclusive sharing / msvcrt lock."""
    lock_file = profile_dir / "parent.lock"
    if not lock_file.is_file():
        return False, ""
    try:
        msvcrt_mod: Any = importlib.import_module("msvcrt")
    except ImportError:
        msvcrt_mod = None
    try:
        with open(lock_file, "r+b") as handle:
            if msvcrt_mod is not None:
                try:
                    msvcrt_mod.locking(handle.fileno(), msvcrt_mod.LK_NBLCK, 1)
                    msvcrt_mod.locking(handle.fileno(), msvcrt_mod.LK_UNLCK, 1)
                except OSError as exc:
                    return True, f"parent.lock held by running Firefox ({exc})"
    except PermissionError as exc:
        return True, f"parent.lock in use by running Firefox ({exc})"
    except OSError as exc:
        return True, f"parent.lock inaccessible ({exc})"
    return False, ""


def _probe_firefox_posix_lock(profile_dir: Path) -> tuple[bool, str]:
    """Probe Firefox lock symlink and .parentlock fcntl lock on macOS/Linux."""
    lock_symlink = profile_dir / "lock"
    if lock_symlink.is_symlink():
        try:
            target = os.readlink(lock_symlink)
        except OSError:
            target = ""
        if ":+" in target:
            pid_part = target.rsplit(":+", 1)[-1]
            same_uid_owner = False
            getuid_fn = getattr(os, "getuid", None)
            if callable(getuid_fn):
                try:
                    same_uid_owner = profile_dir.stat().st_uid == getuid_fn()
                except OSError:
                    same_uid_owner = False
            if pid_part.isdigit() and _pid_is_alive(int(pid_part), same_uid_owner):
                return True, f"lock symlink active (PID {pid_part})"

    parent_lock = profile_dir / ".parentlock"
    if not parent_lock.is_file():
        return False, ""

    fcntl_mod: Any = importlib.import_module("fcntl")
    try:
        fd = os.open(str(parent_lock), os.O_RDWR)
    except PermissionError:
        return False, ""
    except OSError as exc:
        if getattr(exc, "errno", None) in (11, 13, 35):
            return True, f".parentlock held by running Firefox ({exc})"
        return True, f".parentlock probe failed ({exc})"

    try:
        fcntl_mod.lockf(fd, fcntl_mod.LOCK_EX | fcntl_mod.LOCK_NB)
        fcntl_mod.lockf(fd, fcntl_mod.LOCK_UN)
    except BlockingIOError as exc:
        return True, f".parentlock fcntl write lock held by running Firefox ({exc})"
    except OSError as exc:
        if getattr(exc, "errno", None) in (11, 13, 35):
            return True, f".parentlock held by running Firefox ({exc})"
        return True, f".parentlock probe failed ({exc})"
    finally:
        os.close(fd)
    return False, ""


def probe_firefox_lock(profile_dir: Path, os_name: str) -> tuple[bool, str]:
    """Check whether a Firefox process currently locks the target profile."""
    if os_name == "windows":
        return _probe_firefox_windows_lock(profile_dir)
    return _probe_firefox_posix_lock(profile_dir)


def _resolve_firefox_cache_dirs(
    home_dir: Path,
    spec: BrowserSpec,
    profiles_root: Path,
    profile_dir: Path,
    os_name: str,
) -> tuple[Path, ...]:
    """Resolve existing Firefox cache2/entries directories for a discovered profile."""
    candidates: list[Path] = []
    prof_name = profile_dir.name
    if os_name == "windows":
        candidates.append(
            home_dir
            / "AppData"
            / "Local"
            / "Mozilla"
            / "Firefox"
            / "Profiles"
            / prof_name
            / "cache2"
            / "entries"
        )
    elif os_name == "macos":
        if spec.macos_cache_subpath:
            candidates.append(
                home_dir
                / "Library"
                / "Caches"
                / spec.macos_cache_subpath
                / prof_name
                / "cache2"
                / "entries"
            )
    else:
        root_str = profiles_root.as_posix()
        if "/.var/app/" in root_str and spec.linux_cache_subpath:
            app_id = root_str.split("/.var/app/", 1)[1].split("/", 1)[0]
            candidates.append(
                home_dir
                / ".var"
                / "app"
                / app_id
                / "cache"
                / spec.linux_cache_subpath
                / prof_name
                / "cache2"
                / "entries"
            )
        elif "/snap/" in root_str and spec.linux_cache_subpath:
            pkg = root_str.split("/snap/", 1)[1].split("/", 1)[0]
            for area in ("common", "current"):
                candidates.append(
                    home_dir
                    / "snap"
                    / pkg
                    / area
                    / ".cache"
                    / spec.linux_cache_subpath
                    / prof_name
                    / "cache2"
                    / "entries"
                )
        if spec.linux_cache_subpath:
            candidates.append(
                home_dir / ".cache" / spec.linux_cache_subpath / prof_name / "cache2" / "entries"
            )
    candidates.append(profile_dir / "cache2" / "entries")

    out: list[Path] = []
    seen: set[Path] = set()
    for cand in candidates:
        if cand.is_dir() and cand not in seen:
            seen.add(cand)
            out.append(cand)
    return tuple(out)


def discover_firefox_profiles(home_dir: Path, os_name: str) -> list[DiscoveredProfile]:
    """Scan supported Firefox paths for WhatsApp Web IndexedDB profiles."""
    found: list[DiscoveredProfile] = []
    for spec in FIREFOX_SPECS:
        for root in _expand_firefox_roots(home_dir, spec, os_name):
            ini_names = _load_profile_names_from_ini(root)
            try:
                children = sorted(root.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for profile_dir in children:
                if not profile_dir.is_dir():
                    continue
                origin_dir = profile_dir / "storage" / "default" / GECKO_ORIGIN_DIR
                idb_dir = origin_dir / "idb"
                if not idb_dir.is_dir():
                    continue
                folder_label = profile_dir.name
                display_name = ini_names.get(folder_label, folder_label)
                wa_phone, wa_pushname = _read_firefox_ls_info(origin_dir)
                last_active_ts, storage_size_bytes = _read_idb_stats(idb_dir)
                cache_dirs = _resolve_firefox_cache_dirs(home_dir, spec, root, profile_dir, os_name)
                locked, lock_reason = probe_firefox_lock(profile_dir, os_name)
                found.append(
                    DiscoveredProfile(
                        browser_name=spec.name,
                        user_data_dir=root,
                        profile_dir=profile_dir,
                        profile_folder=folder_label,
                        profile_display_name=display_name,
                        leveldb_dir=idb_dir,
                        cache_dirs=cache_dirs,
                        is_locked=locked,
                        lock_reason=lock_reason,
                        wa_phone=wa_phone,
                        wa_pushname=wa_pushname,
                        browser_account_email=None,
                        last_active_ts=last_active_ts,
                        storage_size_bytes=storage_size_bytes,
                        engine="gecko",
                    )
                )
    return found
