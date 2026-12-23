"""Chromium profile discovery, Local Storage metadata probing, and lock detection."""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
from typing import Any

from .leveldb import read_leveldb_snapshot
from .models import (
    BROWSER_SPECS,
    IDB_ORIGIN_PREFIX,
    SKIP_PROFILE_DIRS,
    BrowserSpec,
    DiscoveredProfile,
    LevelDBParseError,
    clean_text,
)

_LS_WA_ORIGIN_PREFIX = b"_https://web.whatsapp.com\x00"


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
        candidates = (
            sorted(home_dir.glob(rel_pattern)) if "*" in rel_pattern else [home_dir / rel_pattern]
        )
        for cand in candidates:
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
    try:
        fd = os.open(str(lock_file), os.O_RDWR)
    except PermissionError:
        # Read-only directory permissions prevent O_RDWR probing cleanly.
        return False, ""
    except OSError as exc:
        if getattr(exc, "errno", None) in (11, 13, 35):
            return True, f"LOCK held by running browser ({exc})"
        return True, f"LOCK probe failed ({exc})"

    try:
        fcntl_mod.lockf(fd, fcntl_mod.LOCK_EX | fcntl_mod.LOCK_NB)
        fcntl_mod.lockf(fd, fcntl_mod.LOCK_UN)
    except BlockingIOError as exc:
        return True, f"LOCK fcntl write lock held by running browser ({exc})"
    except OSError as exc:
        if getattr(exc, "errno", None) in (11, 13, 35):
            return True, f"LOCK held by running browser ({exc})"
        return True, f"LOCK probe failed ({exc})"
    finally:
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
