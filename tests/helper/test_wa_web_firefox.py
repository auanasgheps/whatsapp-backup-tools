"""Synthetic tests for Firefox profile discovery, LSNG probing, and cache2 avatar parsing."""

from __future__ import annotations

import gzip
import io
import math
import sqlite3
import struct
from pathlib import Path
from unittest.mock import patch

import pytest
from tests.helper.test_wa_web_gecko_sc import _encode_snappy_uncompressed, _sc_doc
from wab_helper.wa_web.cache_store import _ScanProgress, extract_cached_avatars
from wab_helper.wa_web.exporter import export_profile_to_zip
from wab_helper.wa_web.firefox import _decode_lsng_value, discover_firefox_profiles
from wab_helper.wa_web.models import CACHE2_CHUNK_SIZE, GECKO_ORIGIN_DIR, BrowserLockedError

pytestmark = pytest.mark.helper

_FAKE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _write_cache2_entry(path: Path, key: str, payload: bytes, version: int = 4) -> None:
    key_bytes = key.encode("utf-8")
    meta_offset = len(payload)
    hash_size = 4 + math.ceil(meta_offset / CACHE2_CHUNK_SIZE) * 2
    hashes = b"\x00" * hash_size
    if version >= 2:
        header = struct.pack(">8I", version, 1, 0, 0, 0, 0, len(key_bytes), 0)
    else:
        header = struct.pack(">7I", version, 1, 0, 0, 0, len(key_bytes), 0)
    meta_footer = struct.pack(">I", meta_offset)
    path.write_bytes(payload + hashes + header + key_bytes + meta_footer)


def _create_firefox_profile(
    home: Path,
    profiles_rel: str,
    cache_rel: str,
    prof_name: str,
    display_name: str,
) -> tuple[Path, Path]:
    prof_root = home / profiles_rel
    prof_dir = prof_root / prof_name
    origin_dir = prof_dir / "storage" / "default" / GECKO_ORIGIN_DIR
    idb_dir = origin_dir / "idb"
    ls_dir = origin_dir / "ls"
    idb_dir.mkdir(parents=True)
    ls_dir.mkdir(parents=True)

    ini_parent = prof_root.parent if prof_root.name == "Profiles" else prof_root
    ini_parent.mkdir(parents=True, exist_ok=True)
    (ini_parent / "profiles.ini").write_text(
        f"[Profile0]\nName={display_name}\nIsRelative=1\nPath={prof_name}\n",
        encoding="utf-8",
    )

    ls_conn = sqlite3.connect(str(ls_dir / "data.sqlite"))
    ls_conn.execute(
        "CREATE TABLE data (key TEXT PRIMARY KEY, utf16_length INTEGER NOT NULL, conversion_type INTEGER NOT NULL, compression_type INTEGER NOT NULL, last_access_time INTEGER NOT NULL, value BLOB NOT NULL)"
    )
    ls_conn.execute(
        "INSERT INTO data VALUES ('last-wid-md', 22, 1, 0, 0, ?)",
        (b'"15550100123:1@c.us"',),
    )
    ls_conn.execute(
        "INSERT INTO data VALUES ('pushname', 7, 1, 0, 0, ?)",
        (b'"Alice"',),
    )
    ls_conn.commit()
    ls_conn.close()

    db_conn = sqlite3.connect(str(idb_dir / "123456model-storage.sqlite"))
    db_conn.execute("CREATE TABLE database (name TEXT NOT NULL PRIMARY KEY, origin TEXT NOT NULL)")
    db_conn.execute(
        "CREATE TABLE object_store (id INTEGER PRIMARY KEY, auto_increment INTEGER NOT NULL, name TEXT NOT NULL, key_path TEXT)"
    )
    db_conn.execute(
        "CREATE TABLE object_data (object_store_id INTEGER NOT NULL, key BLOB NOT NULL, index_data_values BLOB, file_ids TEXT, data BLOB NOT NULL, PRIMARY KEY (object_store_id, key))"
    )
    db_conn.execute(
        "INSERT INTO database (name, origin) VALUES ('model-storage', 'https://web.whatsapp.com')"
    )
    db_conn.execute("INSERT INTO object_store (id, auto_increment, name) VALUES (1, 0, 'contact')")
    db_conn.execute(
        "INSERT INTO object_store (id, auto_increment, name) VALUES (2, 0, 'profile-pic-thumb')"
    )
    db_conn.execute(
        "INSERT INTO object_data (object_store_id, key, data) VALUES (1, X'01', ?)",
        (
            _encode_snappy_uncompressed(
                _sc_doc(
                    {
                        "id": "15550100123@s.whatsapp.net",
                        "pushname": "Alice",
                        "textStatusString": "Hello!",
                        "textStatusLastUpdateTime": 1700000000,
                    }
                )
            ),
        ),
    )
    db_conn.execute(
        "INSERT INTO object_data (object_store_id, key, data) VALUES (2, X'02', ?)",
        (
            _encode_snappy_uncompressed(
                _sc_doc(
                    {
                        "id": "15550100123@c.us",
                        "fullDirectPath": "/v/t61.24694-24/synthetic_alice.jpg?oe=1",
                        "timestamp": 1700000100,
                    }
                )
            ),
        ),
    )
    db_conn.commit()
    db_conn.close()

    cache_entries = home / cache_rel / prof_name / "cache2" / "entries"
    cache_entries.mkdir(parents=True)
    return prof_dir, cache_entries


@pytest.mark.parametrize(
    ("os_name", "profiles_rel", "cache_rel"),
    [
        (
            "windows",
            "AppData/Roaming/Mozilla/Firefox/Profiles",
            "AppData/Local/Mozilla/Firefox/Profiles",
        ),
        (
            "macos",
            "Library/Application Support/Firefox/Profiles",
            "Library/Caches/Firefox/Profiles",
        ),
        ("linux", ".mozilla/firefox", ".cache/mozilla/firefox"),
        (
            "linux",
            ".var/app/org.mozilla.firefox/.mozilla/firefox",
            ".var/app/org.mozilla.firefox/cache/mozilla/firefox",
        ),
        (
            "linux",
            "snap/firefox/common/.mozilla/firefox",
            "snap/firefox/common/.cache/mozilla/firefox",
        ),
    ],
)
def test_discover_firefox_profiles_cross_os(
    tmp_path: Path, os_name: str, profiles_rel: str, cache_rel: str
) -> None:
    _, cache_entries = _create_firefox_profile(
        tmp_path, profiles_rel, cache_rel, "abcd1234.default-release", "default-release"
    )
    found = discover_firefox_profiles(tmp_path, os_name)
    assert len(found) == 1
    prof = found[0]
    assert prof.browser_name == "Firefox"
    assert prof.engine == "gecko"
    assert prof.profile_folder == "abcd1234.default-release"
    assert prof.profile_display_name == "default-release"
    assert prof.wa_phone == "+15550100123"
    assert prof.wa_pushname == "Alice"
    assert prof.cache_dirs == (cache_entries,)


def test_extract_cached_avatars_firefox_cache2_v4_and_v1_and_gzip(tmp_path: Path) -> None:
    entries = tmp_path / "cache2" / "entries"
    entries.mkdir(parents=True)
    t61_a = "/v/t61.24694-24/alice.jpg"
    t61_b = "/v/t61.24694-24/bob.jpg"
    _write_cache2_entry(
        entries / "ENTRY_A",
        f"O^partitionKey=(https,whatsapp.com),:https://pps.whatsapp.net{t61_a}?oe=1",
        _FAKE_JPEG,
        version=4,
    )
    _write_cache2_entry(
        entries / "ENTRY_B",
        f"https://pps.whatsapp.net{t61_b}?oe=2",
        gzip.compress(_FAKE_JPEG),
        version=1,
    )

    out = extract_cached_avatars((entries,), {t61_a, t61_b})
    assert set(out.keys()) == {t61_a, t61_b}
    assert out[t61_a] == (_FAKE_JPEG, "jpg")
    assert out[t61_b] == (_FAKE_JPEG, "jpg")


def test_export_firefox_profile_end_to_end(tmp_path: Path) -> None:
    _, cache_entries = _create_firefox_profile(
        tmp_path,
        "AppData/Roaming/Mozilla/Firefox/Profiles",
        "AppData/Local/Mozilla/Firefox/Profiles",
        "abcd1234.default-release",
        "default-release",
    )
    _write_cache2_entry(
        cache_entries / "AVATAR1",
        "O^partitionKey=(https,whatsapp.com),:https://pps.whatsapp.net/v/t61.24694-24/synthetic_alice.jpg?oe=1",
        _FAKE_JPEG,
        version=4,
    )
    prof = discover_firefox_profiles(tmp_path, "windows")[0]
    zip_out = tmp_path / "out.zip"
    manifest = export_profile_to_zip(prof, zip_out, "windows")
    assert zip_out.is_file()
    assert manifest["source_meta"]["browser"] == "Firefox"
    assert len(manifest["contacts"]) == 1
    assert manifest["contacts"][0]["pushname"] == "Alice"
    assert manifest["contacts"][0]["about"] == "Hello!"
    assert manifest["contacts"][0]["avatar_file"] is not None


def test_decode_lsng_value_snappy_compressed() -> None:
    compressed = _encode_snappy_uncompressed(b'"15550100999:1@c.us"')
    assert _decode_lsng_value(compressed, conversion_type=1, compression_type=1) == (
        "15550100999:1@c.us"
    )


def test_extract_cached_avatars_skips_malformed_cache2_entries(tmp_path: Path) -> None:
    entries = tmp_path / "cache2" / "entries"
    entries.mkdir(parents=True)
    (entries / "TOO_SMALL").write_bytes(b"tiny")
    (entries / "BAD_OFFSET").write_bytes(b"\x00" * 44 + struct.pack(">I", 99999))
    (entries / "ZERO_OFFSET").write_bytes(b"\x00" * 44 + struct.pack(">I", 0))

    assert extract_cached_avatars((entries,), {"/v/t61.24694-24/missing.jpg"}) == {}


def test_export_firefox_profile_raises_when_locked(tmp_path: Path) -> None:
    _create_firefox_profile(
        tmp_path,
        "AppData/Roaming/Mozilla/Firefox/Profiles",
        "AppData/Local/Mozilla/Firefox/Profiles",
        "abcd1234.default-release",
        "default-release",
    )
    prof = discover_firefox_profiles(tmp_path, "windows")[0]
    with patch(
        "wab_helper.wa_web.exporter.probe_firefox_lock",
        return_value=(True, "parent.lock in use"),
    ):
        with pytest.raises(BrowserLockedError, match="Firefox"):
            export_profile_to_zip(prof, tmp_path / "out.zip", "windows")


def test_extract_cached_avatars_cache2_large_key_beyond_tail_buffer(tmp_path: Path) -> None:
    entries = tmp_path / "cache2" / "entries"
    entries.mkdir(parents=True)
    t61 = "/v/t61.24694-24/longkey.jpg"
    # Key longer than the 4096-byte tail buffer forces the seek fallback path.
    long_key = f"https://pps.whatsapp.net{t61}?pad=" + ("a" * 5000)
    _write_cache2_entry(entries / "LONGKEY", long_key, _FAKE_JPEG, version=4)

    out = extract_cached_avatars((entries,), {t61})
    assert out == {t61: (_FAKE_JPEG, "jpg")}


def test_scan_progress_tty_and_non_tty() -> None:
    class _FakeTTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    tty = _FakeTTY()
    with patch("wab_helper.wa_web.cache_store._enable_windows_vt"):
        prog = _ScanProgress("Scanning Firefox cache", tty)
        prog.update(1, 0)
        prog.finish(12, 3)
    tty_out = tty.getvalue()
    assert "\033[?25l" in tty_out
    assert "\033[?25h" in tty_out
    assert "\rScanning Firefox cache: 1 | matched: 0" in tty_out
    assert "\rScanning Firefox cache: 12 | matched: 3" in tty_out
    assert tty_out.endswith("\n")

    non_tty = io.StringIO()
    prog_pipe = _ScanProgress("Scanning Firefox cache", non_tty)
    prog_pipe.update(1, 0)
    prog_pipe.update(1000, 2)
    prog_pipe.finish(1005, 2)
    assert non_tty.getvalue().splitlines() == [
        "Scanning Firefox cache: 1,000 | matched: 2",
        "Scanning Firefox cache: 1,005 | matched: 2",
    ]
