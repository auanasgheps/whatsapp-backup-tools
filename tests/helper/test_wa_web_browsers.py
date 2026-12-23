"""Unit tests for Chromium profile discovery, Local Storage probing, and lock detection."""

from __future__ import annotations

import errno
import json
import os
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest
from wab_helper.wa_web import browsers, models

pytestmark = pytest.mark.helper


def test_read_profile_metadata_fallbacks_and_email_precedence(tmp_path: Path) -> None:
    """Preferences_02 fallback, invalid/non-dict JSON, and email precedence rules."""
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert browsers._read_profile_metadata(empty_dir, "Fallback") == ("Fallback", None)

    prefs2 = tmp_path / "prefs2"
    prefs2.mkdir()
    (prefs2 / "Preferences_02").write_text(
        json.dumps(
            {
                "profile": {"name": "  Work Profile  "},
                "google": {"services": {"username": "alice@example.com"}},
            }
        ),
        encoding="utf-8",
    )
    assert browsers._read_profile_metadata(prefs2, "Default") == (
        "Work Profile",
        "alice@example.com",
    )

    user_name_dir = tmp_path / "user_name"
    user_name_dir.mkdir()
    (user_name_dir / "Preferences").write_text(
        json.dumps({"profile": {"user_name": "bob@example.org"}}),
        encoding="utf-8",
    )
    assert browsers._read_profile_metadata(user_name_dir, "Profile 1") == (
        "Profile 1",
        "bob@example.org",
    )

    account_info_dir = tmp_path / "account_info"
    account_info_dir.mkdir()
    (account_info_dir / "Preferences").write_text(
        json.dumps(
            {
                "account_info": [{"email": "carol@example.net"}],
                "profile": {"user_name": "ignored@example.com"},
            }
        ),
        encoding="utf-8",
    )
    assert browsers._read_profile_metadata(account_info_dir, "Profile 2") == (
        "Profile 2",
        "carol@example.net",
    )

    bad_json = tmp_path / "bad_json"
    bad_json.mkdir()
    (bad_json / "Preferences").write_text("{not valid json", encoding="utf-8")
    assert browsers._read_profile_metadata(bad_json, "Bad") == ("Bad", None)

    list_json = tmp_path / "list_json"
    list_json.mkdir()
    (list_json / "Preferences").write_text("[1, 2, 3]", encoding="utf-8")
    assert browsers._read_profile_metadata(list_json, "List") == ("List", None)


def test_decode_local_storage_key_and_value_encodings() -> None:
    """Decode Latin-1 and UTF-16-LE WA Local Storage entries and reject unknown prefixes/flags."""
    wa_prefix = b"_https://web.whatsapp.com\x00"
    assert browsers._decode_local_storage_key(b"_https://example.com\x00\x01k") is None
    assert browsers._decode_local_storage_key(wa_prefix + b"\x01") is None
    assert browsers._decode_local_storage_key(wa_prefix + b"\x01pushname") == "pushname"
    assert (
        browsers._decode_local_storage_key(wa_prefix + b"\x00" + "last-wid".encode("utf-16-le"))
        == "last-wid"
    )
    assert browsers._decode_local_storage_key(wa_prefix + b"\x09pushname") is None

    assert browsers._decode_local_storage_value(b"") is None
    assert browsers._decode_local_storage_value(b'\x01"15550101:12@c.us"') == "15550101:12@c.us"
    assert browsers._decode_local_storage_value(b"\x00" + '"Alice"'.encode("utf-16-le")) == "Alice"
    assert browsers._decode_local_storage_value(b'\x01"unterminated\\escape"') == (
        "unterminated\\escape"
    )
    assert browsers._decode_local_storage_value(b"\x07raw") is None


def test_extract_phone_from_wid_edge_cases() -> None:
    """Normalize E.164 numbers from device-suffixed WIDs and reject invalid inputs."""
    assert browsers._extract_phone_from_wid(None) is None
    assert browsers._extract_phone_from_wid("") is None
    assert browsers._extract_phone_from_wid("15550101:42@c.us") == "+15550101"
    assert browsers._extract_phone_from_wid("123456@c.us") is None
    assert browsers._extract_phone_from_wid("alice@c.us") is None


def test_read_wa_local_storage_info_handles_errors(tmp_path: Path) -> None:
    """Local Storage probing degrades cleanly on missing dirs and parse errors."""
    assert browsers._read_wa_local_storage_info(tmp_path) == (None, None)

    ls_dir = tmp_path / "Local Storage" / "leveldb"
    ls_dir.mkdir(parents=True)
    with patch.object(browsers, "read_leveldb_snapshot", side_effect=OSError("boom")):
        assert browsers._read_wa_local_storage_info(tmp_path) == (None, None)

    wa_prefix = b"_https://web.whatsapp.com\x00\x01"
    records = {
        wa_prefix + b"last-wid-md": b'\x01"15550102:3@c.us"',
        wa_prefix + b"pushname": b'\x01"Bob"',
    }
    with patch.object(browsers, "read_leveldb_snapshot", return_value=records):
        assert browsers._read_wa_local_storage_info(tmp_path) == ("+15550102", "Bob")


def test_read_leveldb_stats_empty_missing_and_excludes_lock(tmp_path: Path) -> None:
    """Stats exclude LOCK from latest_mtime and handle missing/empty directories."""
    assert browsers._read_leveldb_stats(tmp_path / "missing") == (None, None)

    empty = tmp_path / "empty"
    empty.mkdir()
    assert browsers._read_leveldb_stats(empty) == (None, None)

    db_dir = tmp_path / "db"
    db_dir.mkdir()
    data_file = db_dir / "000001.ldb"
    lock_file = db_dir / "LOCK"
    data_file.write_bytes(b"1234")
    lock_file.write_bytes(b"56")
    os.utime(data_file, (1_700_000_100, 1_700_000_100))
    os.utime(lock_file, (1_700_000_999, 1_700_000_999))

    mtime, total_bytes = browsers._read_leveldb_stats(db_dir)
    assert total_bytes == 6
    assert mtime == pytest.approx(1_700_000_100, abs=2.0)


def test_probe_windows_lock_missing_and_errors(tmp_path: Path) -> None:
    """Windows lock probe handles missing LOCK, absent msvcrt, PermissionError, and OSError."""
    assert browsers._probe_windows_lock(tmp_path) == (False, "")

    lock_file = tmp_path / "LOCK"
    lock_file.write_bytes(b"")

    with patch.object(browsers.importlib, "import_module", side_effect=ImportError("no msvcrt")):
        assert browsers._probe_windows_lock(tmp_path) == (False, "")

    with patch("builtins.open", side_effect=PermissionError("sharing violation")):
        locked, reason = browsers._probe_windows_lock(tmp_path)
        assert locked is True
        assert "in use" in reason

    with patch("builtins.open", side_effect=OSError("io error")):
        locked, reason = browsers._probe_windows_lock(tmp_path)
        assert locked is True
        assert "inaccessible" in reason


def test_pid_is_alive_edge_cases() -> None:
    """Verify POSIX PID liveness checks including Flatpak/Snap PID namespace guard."""
    assert browsers._pid_is_alive(0, False) is False
    assert browsers._pid_is_alive(-5, True) is False

    with patch.object(browsers.os, "kill", return_value=None):
        assert browsers._pid_is_alive(4242, True) is True

    with patch.object(browsers.os, "kill", side_effect=ProcessLookupError()):
        assert browsers._pid_is_alive(4242, False) is False

    with patch.object(browsers.os, "kill", side_effect=PermissionError()):
        assert browsers._pid_is_alive(2, True) is False
        assert browsers._pid_is_alive(2, False) is True

    with patch.object(browsers.os, "kill", side_effect=OSError("other")):
        assert browsers._pid_is_alive(4242, True) is True


def test_probe_posix_lock_singleton_and_fcntl(tmp_path: Path) -> None:
    """POSIX lock probe checks SingletonLock symlinks and fcntl LOCK_EX/LOCK_NB errors."""
    user_data_dir = tmp_path / "chrome"
    leveldb_dir = user_data_dir / "Default" / "IndexedDB" / models.IDB_ORIGIN_PREFIX
    leveldb_dir.mkdir(parents=True)

    # No SingletonLock and no LOCK -> unlocked.
    assert browsers._probe_posix_lock(user_data_dir, leveldb_dir) == (False, "")

    # Simulate SingletonLock symlink pointing to a live PID.
    with (
        patch.object(Path, "is_symlink", return_value=True),
        patch.object(browsers.os, "readlink", return_value="host-9876"),
        patch.object(browsers, "_pid_is_alive", return_value=True),
    ):
        locked, reason = browsers._probe_posix_lock(user_data_dir, leveldb_dir)
        assert locked is True
        assert "9876" in reason

    lock_file = leveldb_dir / "LOCK"
    lock_file.write_bytes(b"")

    fake_fcntl = types.SimpleNamespace(
        LOCK_EX=2,
        LOCK_NB=4,
        LOCK_UN=8,
        lockf=lambda fd, op: None,
    )
    with (
        patch.object(browsers.importlib, "import_module", return_value=fake_fcntl),
        patch.object(browsers.os, "open", return_value=99),
        patch.object(browsers.os, "close") as mock_close,
    ):
        assert browsers._probe_posix_lock(user_data_dir, leveldb_dir) == (False, "")
        mock_close.assert_called_once_with(99)

    def _raise_blocking(_fd: int, _op: int) -> None:
        raise BlockingIOError("busy")

    fake_fcntl_busy = types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, lockf=_raise_blocking)
    with (
        patch.object(browsers.importlib, "import_module", return_value=fake_fcntl_busy),
        patch.object(browsers.os, "open", return_value=77),
        patch.object(browsers.os, "close"),
    ):
        locked, reason = browsers._probe_posix_lock(user_data_dir, leveldb_dir)
        assert locked is True
        assert "fcntl" in reason

    with (
        patch.object(browsers.importlib, "import_module", return_value=fake_fcntl),
        patch.object(browsers.os, "open", side_effect=PermissionError("read-only")),
    ):
        assert browsers._probe_posix_lock(user_data_dir, leveldb_dir) == (False, "")

    eagain = OSError(errno.EAGAIN, "temporarily unavailable")
    with (
        patch.object(browsers.importlib, "import_module", return_value=fake_fcntl),
        patch.object(browsers.os, "open", side_effect=eagain),
    ):
        locked, reason = browsers._probe_posix_lock(user_data_dir, leveldb_dir)
        assert locked is True
        assert "running browser" in reason

    other_oserr = OSError(errno.EIO, "io failure")
    with (
        patch.object(browsers.importlib, "import_module", return_value=fake_fcntl),
        patch.object(browsers.os, "open", side_effect=other_oserr),
    ):
        locked, reason = browsers._probe_posix_lock(user_data_dir, leveldb_dir)
        assert locked is True
        assert "probe failed" in reason


def test_iter_profile_dirs_and_cache_dir_resolution(tmp_path: Path) -> None:
    """Flat-root IndexedDB fallback, legacy Cache/, Flatpak, Snap, and skipped profiles."""
    # Unreadable directory returns []
    assert browsers._iter_profile_dirs(tmp_path / "does-not-exist") == []

    # Flat-root fallback when only IndexedDB origin directory exists
    flat_root = tmp_path / "flat"
    (flat_root / "IndexedDB" / models.IDB_ORIGIN_PREFIX).mkdir(parents=True)
    assert browsers._iter_profile_dirs(flat_root) == [flat_root]

    # Legacy Cache/ fallback when Cache/Cache_Data is absent
    legacy_cache = flat_root / "Cache"
    legacy_cache.mkdir()
    chrome_spec = next(s for s in models.BROWSER_SPECS if s.name == "Chrome")
    assert browsers._resolve_profile_cache_dirs(
        tmp_path, chrome_spec, flat_root, flat_root, "(root)", "windows"
    ) == (legacy_cache,)

    # Flatpak cache resolution on Linux
    home = tmp_path / "home"
    fp_ud = home / ".var" / "app" / "com.google.Chrome" / "config" / "google-chrome"
    fp_prof = fp_ud / "Default"
    fp_cache = (
        home
        / ".var"
        / "app"
        / "com.google.Chrome"
        / "cache"
        / chrome_spec.linux_cache_subpath
        / "Default"
        / "Cache"
        / "Cache_Data"
    )
    fp_prof.mkdir(parents=True)
    fp_cache.mkdir(parents=True)
    resolved_fp = browsers._resolve_profile_cache_dirs(
        home, chrome_spec, fp_ud, fp_prof, "Default", "linux"
    )
    assert fp_cache in resolved_fp

    # Snap cache resolution on Linux
    snap_ud = home / "snap" / "chromium" / "common" / "chromium"
    snap_prof = snap_ud / "Default"
    chromium_spec = next(s for s in models.BROWSER_SPECS if s.name == "Chromium")
    snap_cache = (
        home
        / "snap"
        / "chromium"
        / "common"
        / ".cache"
        / chromium_spec.linux_cache_subpath
        / "Default"
        / "Cache"
        / "Cache_Data"
    )
    snap_prof.mkdir(parents=True)
    snap_cache.mkdir(parents=True)
    resolved_snap = browsers._resolve_profile_cache_dirs(
        home, chromium_spec, snap_ud, snap_prof, "Default", "linux"
    )
    assert snap_cache in resolved_snap

    # discover_profiles skips profiles that have Preferences but no WhatsApp IndexedDB dir
    no_wa = home / ".config" / "google-chrome" / "Default"
    no_wa.mkdir(parents=True)
    (no_wa / "Preferences").write_text("{}", encoding="utf-8")
    assert browsers.discover_profiles(home, "linux") == []

    # Confirm non-Windows branch of probe_profile_lock delegates to POSIX check
    with patch.object(browsers, "_probe_posix_lock", return_value=(False, "")) as mock_posix:
        assert browsers.probe_profile_lock(fp_ud, fp_prof, "linux") == (False, "")
        mock_posix.assert_called_once_with(fp_ud, fp_prof)
    if sys.platform != "win32":
        assert browsers.probe_profile_lock(fp_ud, fp_prof, "windows") == (False, "")


def test_probe_posix_lock_treats_lockf_eacces_as_locked(tmp_path: Path) -> None:
    """EACCES raised by fcntl.lockf must report locked (not confused with os.open PermissionError)."""
    user_data_dir = tmp_path / "ud"
    leveldb_dir = user_data_dir / "idb"
    leveldb_dir.mkdir(parents=True)
    (leveldb_dir / "LOCK").write_bytes(b"")

    def _raise_eacces(_fd: int, _op: int) -> None:
        raise PermissionError(errno.EACCES, "locked")

    fake_fcntl = types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, lockf=_raise_eacces)
    with (
        patch.object(browsers.importlib, "import_module", return_value=fake_fcntl),
        patch.object(browsers.os, "open", return_value=88),
        patch.object(browsers.os, "close") as mock_close,
    ):
        locked, reason = browsers._probe_posix_lock(user_data_dir, leveldb_dir)
    assert locked is True
    assert "running browser" in reason
    mock_close.assert_called_once_with(88)


def test_expand_browser_roots_handles_metacharacters_in_home(tmp_path: Path) -> None:
    """Glob metacharacters like [brackets] in home_dir must not break wildcard discovery."""
    weird_home = tmp_path / "home[test]"
    arc_root = (
        weird_home
        / "AppData/Local/Packages/TheBrowserCompany.Arc_abc123/LocalCache/Local/Arc/User Data"
    )
    arc_root.mkdir(parents=True)
    arc_spec = next(s for s in models.BROWSER_SPECS if s.name == "Arc")
    assert browsers._expand_browser_roots(weird_home, arc_spec, "windows") == [arc_root]
