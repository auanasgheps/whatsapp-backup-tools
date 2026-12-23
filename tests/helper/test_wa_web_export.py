"""Unit tests for standalone Stage 1 WhatsApp Web LevelDB/V8 SSV exporter."""

from __future__ import annotations

import ast
import gzip
import hashlib
import json
import struct
import sys
import zipfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from wab_helper import wa_web as exporter


def _encode_uvarint(value: int) -> bytes:
    """Encode unsigned integer as LEB128 varint."""
    out = bytearray()
    n = value
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _encode_slice(data: bytes) -> bytes:
    """Encode length-prefixed LevelDB slice."""
    return _encode_uvarint(len(data)) + data


def _encode_idb_int(value: int) -> bytes:
    """Encode minimal little-endian integer matching Chromium EncodeInt."""
    out = bytearray()
    n = value
    while True:
        out.append(n & 0xFF)
        n >>= 8
        if not n:
            return bytes(out)


def _encode_idb_prefix(db_id: int, store_id: int, index_id: int) -> bytes:
    """Encode Chromium IndexedDB KeyPrefix."""
    b_db = _encode_idb_int(db_id)
    b_st = _encode_idb_int(store_id)
    b_ix = _encode_idb_int(index_id)
    meta = ((len(b_db) - 1) << 5) | ((len(b_st) - 1) << 2) | (len(b_ix) - 1)
    return bytes([meta]) + b_db + b_st + b_ix


def _encode_idb_string_with_length(text: str) -> bytes:
    """Encode Chromium EncodeStringWithLength (UTF-16 code unit varint + UTF-16BE)."""
    raw = text.encode("utf-16-be")
    return _encode_uvarint(len(raw) // 2) + raw


def _encode_ssv_string(text: str, mode: str) -> bytes:
    """Encode string using V8 SSV tag ('onebyte', 'utf8', or 'twobyte')."""
    if mode == "onebyte":
        raw = text.encode("latin-1")
        return b"\x22" + _encode_uvarint(len(raw)) + raw
    if mode == "utf8":
        raw = text.encode("utf-8")
        return b"\x53" + _encode_uvarint(len(raw)) + raw
    raw = text.encode("utf-16-le")
    return b"\x63" + _encode_uvarint(len(raw)) + raw


def _build_sstable(entries: list[tuple[bytes, int, int, bytes]], compress_snappy: bool) -> bytes:
    """Build a valid LevelDB SSTable (.ldb) with InternalKeys."""
    sorted_entries = sorted(
        entries,
        key=lambda item: (item[0], -((item[1] << 8) | item[2])),
    )
    block = bytearray()
    prev_key = b""
    for user_key, seq, val_type, val in sorted_entries:
        internal_key = user_key + struct.pack("<Q", (seq << 8) | val_type)
        shared = 0
        while (
            shared < len(prev_key)
            and shared < len(internal_key)
            and prev_key[shared] == internal_key[shared]
        ):
            shared += 1
        delta = internal_key[shared:]
        block.extend(_encode_uvarint(shared))
        block.extend(_encode_uvarint(len(delta)))
        block.extend(_encode_uvarint(len(val)))
        block.extend(delta)
        block.extend(val)
        prev_key = internal_key
    # Single restart point at offset 0.
    block.extend(struct.pack("<II", 0, 1))
    raw_data_block = bytes(block)

    if compress_snappy:
        # Uncompressed snappy literal frame for test portability.
        comp_payload = _encode_uvarint(len(raw_data_block))
        if len(raw_data_block) <= 60:
            comp_payload += bytes([((len(raw_data_block) - 1) << 2)]) + raw_data_block
        else:
            len_minus_1 = len(raw_data_block) - 1
            nbytes = (len_minus_1.bit_length() + 7) // 8
            comp_payload += (
                bytes([((59 + nbytes) << 2)])
                + len_minus_1.to_bytes(nbytes, "little")
                + raw_data_block
            )
        comp_type = b"\x01"
        data_section = comp_payload + comp_type + b"\x00\x00\x00\x00"
        data_size = len(comp_payload)
    else:
        data_section = raw_data_block + b"\x00\x00\x00\x00\x00"
        data_size = len(raw_data_block)

    data_handle = _encode_uvarint(0) + _encode_uvarint(data_size)
    idx_block = bytearray()
    idx_block.extend(_encode_uvarint(0))
    idx_block.extend(_encode_uvarint(1))
    idx_block.extend(_encode_uvarint(len(data_handle)))
    idx_block.extend(b"k")
    idx_block.extend(data_handle)
    idx_block.extend(struct.pack("<II", 0, 1))
    idx_bytes = bytes(idx_block)

    idx_offset = len(data_section)
    idx_section = idx_bytes + b"\x00\x00\x00\x00\x00"

    footer_handles = (
        _encode_uvarint(0)
        + _encode_uvarint(0)
        + _encode_uvarint(idx_offset)
        + _encode_uvarint(len(idx_bytes))
    )
    footer = footer_handles.ljust(40, b"\x00") + exporter.LEVELDB_FOOTER_MAGIC
    return data_section + idx_section + footer


def _build_log_file(records: list[bytes]) -> bytes:
    """Pack logical records into LevelDB 32 KB block-framed log format."""
    out = bytearray()
    for rec in records:
        header = struct.pack("<IHB", 0, len(rec), 1)
        out.extend(header)
        out.extend(rec)
    return bytes(out)


def _build_write_batch(seq_start: int, ops: list[tuple[int, bytes, bytes]]) -> bytes:
    """Build a LevelDB WAL WriteBatch payload."""
    out = bytearray(struct.pack("<QI", seq_start, len(ops)))
    for val_type, key, val in ops:
        out.append(val_type)
        out.extend(_encode_slice(key))
        if val_type == 1:
            out.extend(_encode_slice(val))
    return bytes(out)


def _build_version_edit(
    new_files: list[tuple[int, int]],
    deleted_files: list[tuple[int, int]],
    log_number: int,
) -> bytes:
    """Build a LevelDB MANIFEST VersionEdit record."""
    out = bytearray()
    if log_number > 0:
        out.append(2)
        out.extend(_encode_uvarint(log_number))
    for level, fnum in new_files:
        out.append(7)
        out.extend(_encode_uvarint(level))
        out.extend(_encode_uvarint(fnum))
        out.extend(_encode_uvarint(100))
        out.extend(_encode_slice(b"a"))
        out.extend(_encode_slice(b"z"))
    for level, fnum in deleted_files:
        out.append(6)
        out.extend(_encode_uvarint(level))
        out.extend(_encode_uvarint(fnum))
    return bytes(out)


def test_stdlib_only_imports() -> None:
    """wab_helper/wa_web/ must use strictly Python stdlib modules."""
    pkg_dir = Path(exporter.__file__).resolve().parent
    files = sorted(pkg_dir.glob("*.py"))
    stdlib_names = sys.stdlib_module_names
    for src_file in files:
        tree = ast.parse(src_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    assert root in stdlib_names, f"Non-stdlib import in {src_file.name}: {root}"
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
                root = node.module.split(".", 1)[0]
                if root == "wab_helper":
                    continue
                assert root in stdlib_names, f"Non-stdlib import in {src_file.name}: {root}"


def test_snappy_overlapping_rle_decompression() -> None:
    """Snappy decompressor must expand overlapping RLE copy offsets accurately."""
    # Uncompressed length = 12 ("ABC" + copy offset=3 len=5 -> "ABCAB" + copy offset=1 len=4 -> "BBBB")
    raw = bytearray()
    raw.extend(_encode_uvarint(12))
    raw.extend(b"\x08ABC")  # literal len 3 ("ABC")
    raw.extend(bytes([((5 - 4) << 2) | 1, 3]))  # 1-byte copy: len=5, offset=3 -> "ABCAB"
    raw.extend(bytes([((4 - 4) << 2) | 1, 1]))  # 1-byte copy: len=4, offset=1 -> "BBBB"
    assert exporter.decompress_snappy(bytes(raw)) == b"ABCABCABBBBB"


def test_v8_ssv_nested_privacy_mode_references_and_tags() -> None:
    """V8 SSV parser must isolate nested objects, ObjectReferences, and all string/sentinel tags."""
    # Dual Blink(ver=21) + TrailerOffsetTag(end) + V8(ver=15):
    # root obj(id=0):
    #   name -> "Bob's Café" (OneByte Latin-1)
    #   about -> "Hi 🌍" (TwoByte UTF-16LE)
    #   utf8Tag -> "Olá" (Utf8String 0x53)
    #   privacyMode -> nested obj(id=1): { id: "nested_should_not_win", actualActors: 1 }
    #   privacyCopy -> ObjectReference(1)
    #   id -> "15550101" (outer id AFTER privacyMode!)
    #   unset -> undefined (0x5F)
    #   nullable -> null (0x30)
    #   ts -> -1 (ZigZag Int32)
    #   flag -> True (0x54)
    #   arr -> DenseJSArray([10, False])
    body = bytearray()
    body.append(0x6F)  # BeginJSObject (id=0)
    body.extend(_encode_ssv_string("name", "onebyte"))
    body.extend(_encode_ssv_string("Bob's Café", "onebyte"))
    body.extend(_encode_ssv_string("about", "onebyte"))
    body.extend(_encode_ssv_string("Hi 🌍", "twobyte"))
    body.extend(_encode_ssv_string("utf8Tag", "onebyte"))
    body.extend(_encode_ssv_string("Olá", "utf8"))

    body.extend(_encode_ssv_string("privacyMode", "onebyte"))
    body.append(0x6F)  # BeginJSObject (id=1)
    body.extend(_encode_ssv_string("id", "onebyte"))
    body.extend(_encode_ssv_string("nested_id", "onebyte"))
    body.extend(_encode_ssv_string("actualActors", "onebyte"))
    body.extend(b"\x49" + _encode_uvarint(2))  # ZigZag(1) == 2
    body.extend(b"\x7b" + _encode_uvarint(2))  # EndJSObject (2 props)

    body.extend(_encode_ssv_string("privacyCopy", "onebyte"))
    body.extend(b"\x5e" + _encode_uvarint(1))  # ObjectReference(id=1)

    body.extend(_encode_ssv_string("id", "onebyte"))
    body.extend(_encode_ssv_string("15550101", "onebyte"))
    body.extend(_encode_ssv_string("unset", "onebyte"))
    body.append(0x5F)
    body.extend(_encode_ssv_string("nullable", "onebyte"))
    body.append(0x30)
    body.extend(_encode_ssv_string("ts", "onebyte"))
    body.extend(b"\x49" + _encode_uvarint(1))  # ZigZag(-1) == 1
    body.extend(_encode_ssv_string("flag", "onebyte"))
    body.append(0x54)

    body.extend(_encode_ssv_string("arr", "onebyte"))
    body.extend(b"\x41" + _encode_uvarint(2))  # DenseJSArray len=2
    body.extend(b"\x49" + _encode_uvarint(20))  # 10
    body.append(0x46)  # False
    body.extend(b"\x24" + _encode_uvarint(0) + _encode_uvarint(2))

    body.extend(b"\x7b" + _encode_uvarint(10))  # EndJSObject root

    prefix_blink = b"\xff" + _encode_uvarint(21)
    trailer_placeholder = b"\xfe" + struct.pack(">QI", 0, 0)
    prefix_v8 = b"\xff" + _encode_uvarint(15)
    trailer_offset = len(prefix_blink) + len(trailer_placeholder) + len(prefix_v8) + len(body)
    header = prefix_blink + b"\xfe" + struct.pack(">QI", trailer_offset, 4) + prefix_v8
    stream = header + bytes(body) + b"\x00\x00\x00\x00"

    parsed = exporter.parse_v8_ssv(stream)
    assert parsed["id"] == "15550101"
    assert parsed["name"] == "Bob's Café"
    assert parsed["about"] == "Hi 🌍"
    assert parsed["utf8Tag"] == "Olá"
    assert parsed["privacyMode"]["id"] == "nested_id"
    assert parsed["privacyCopy"] == {"id": "nested_id", "actualActors": 1}
    assert parsed["unset"] is None
    assert parsed["nullable"] is None
    assert parsed["ts"] == -1
    assert parsed["flag"] is True
    assert parsed["arr"] == [10, False]


def test_leveldb_manifest_sstable_wal_precedence_and_normalization(tmp_path: Path) -> None:
    """LevelDB + IndexedDB parser must honor MANIFEST active tables, WAL tombstones, and dynamic stores."""
    db_dir = tmp_path / "leveldb"
    db_dir.mkdir()

    # Dynamic store IDs (intentionally non-sequential).
    contact_store = 17
    biz_store = 29
    thumb_store = 43

    db_meta_key = (
        _encode_idb_prefix(0, 0, 0)
        + bytes([201])
        + _encode_idb_string_with_length("https_web.whatsapp.com_0")
        + _encode_idb_string_with_length("model-storage")
    )
    store_key_contact = (
        _encode_idb_prefix(5, 0, 0) + bytes([50]) + _encode_uvarint(contact_store) + bytes([0])
    )
    store_key_biz = (
        _encode_idb_prefix(5, 0, 0) + bytes([50]) + _encode_uvarint(biz_store) + bytes([0])
    )
    store_key_thumb = (
        _encode_idb_prefix(5, 0, 0) + bytes([50]) + _encode_uvarint(thumb_store) + bytes([0])
    )

    def wrap_ssv_obj(props: list[tuple[str, bytes]], idb_ver: int) -> bytes:
        obj = bytearray(b"\xff\x0f\x6f")
        for k, v in props:
            obj.extend(_encode_ssv_string(k, "onebyte"))
            obj.extend(v)
        obj.extend(b"\x7b" + _encode_uvarint(len(props)))
        # Ensure idb_version=255 (encoded as 0xFF 0x01) is parsed properly.
        return _encode_uvarint(idb_ver) + bytes(obj)

    k_alice = _encode_idb_prefix(5, contact_store, 1) + b"alice"
    k_deleted = _encode_idb_prefix(5, contact_store, 1) + b"deleted"
    k_empty = _encode_idb_prefix(5, contact_store, 1) + b"empty"
    k_biz = _encode_idb_prefix(5, biz_store, 1) + b"biz1"
    k_group_contact = _encode_idb_prefix(5, contact_store, 1) + b"grp1"
    k_thumb_group = _encode_idb_prefix(5, thumb_store, 1) + b"grp1t"
    k_thumb_uncached_only = _encode_idb_prefix(5, thumb_store, 1) + b"grp2t"

    v_alice_old = wrap_ssv_obj(
        [
            ("id", _encode_ssv_string("900000000001@lid", "onebyte")),
            ("phoneNumber", _encode_ssv_string("15550101@c.us", "onebyte")),
            ("textStatusString", _encode_ssv_string("Old bio", "onebyte")),
            ("textStatusLastUpdateTime", _encode_ssv_string("1700000000", "onebyte")),
        ],
        idb_ver=255,
    )
    v_alice_new = wrap_ssv_obj(
        [
            ("id", _encode_ssv_string("900000000001@lid", "onebyte")),
            ("phoneNumber", _encode_ssv_string("15550101@c.us", "onebyte")),
            ("pushname", _encode_ssv_string("Alice ✨", "twobyte")),
            ("textStatusString", _encode_ssv_string("Updated bio 🎉", "twobyte")),
            ("textStatusLastUpdateTime", _encode_ssv_string("1700000500", "onebyte")),
        ],
        idb_ver=256,
    )
    v_deleted = wrap_ssv_obj(
        [
            ("id", _encode_ssv_string("15550199@s.whatsapp.net", "onebyte")),
            ("pushname", _encode_ssv_string("Should Be Tombstoned", "onebyte")),
        ],
        idb_ver=2,
    )
    v_empty = wrap_ssv_obj(
        [
            ("id", _encode_ssv_string("15550188@s.whatsapp.net", "onebyte")),
            ("textStatusString", b"\x30"),
            ("textStatusLastUpdateTime", b"\x49" + _encode_uvarint(1)),  # -1 sentinel
        ],
        idb_ver=3,
    )
    v_biz = wrap_ssv_obj(
        [
            ("id", _encode_ssv_string("15550102", "onebyte")),  # bare digits
            ("name", _encode_ssv_string("Acme Support", "onebyte")),
            ("isSmb", b"\x54"),
            ("isApi", b"\x46"),
            ("level", _encode_ssv_string("high", "onebyte")),
            (
                "privacyMode",
                b"\x6f"
                + _encode_ssv_string("id", "onebyte")
                + _encode_ssv_string("privacy_nested", "onebyte")
                + b"\x7b\x01",
            ),
        ],
        idb_ver=4,
    )
    v_group_contact = wrap_ssv_obj(
        [
            ("id", _encode_ssv_string("120363000000000001@g.us", "onebyte")),
            ("pushname", _encode_ssv_string("Weekend Hiking Group", "onebyte")),
        ],
        idb_ver=5,
    )
    v_thumb_group = wrap_ssv_obj(
        [
            ("id", _encode_ssv_string("120363000000000001@g.us", "onebyte")),
            (
                "fullDirectPath",
                _encode_ssv_string("/v/t61.24694-24/abc123.jpg?ccb=11-4", "onebyte"),
            ),
            ("timestamp", b"\x4e" + struct.pack("<d", 1700000999.0)),
        ],
        idb_ver=6,
    )
    v_thumb_uncached_only = wrap_ssv_obj(
        [
            ("id", _encode_ssv_string("120363000000000099@g.us", "onebyte")),
            (
                "fullDirectPath",
                _encode_ssv_string("/v/t61.24694-24/uncached.jpg", "onebyte"),
            ),
        ],
        idb_ver=7,
    )

    # Orphaned SSTable #1 (deleted in MANIFEST -> must be ignored!)
    v_orphan = wrap_ssv_obj(
        [
            ("id", _encode_ssv_string("15550999@c.us", "onebyte")),
            ("pushname", _encode_ssv_string("Orphan Ghost", "onebyte")),
        ],
        idb_ver=1,
    )
    (db_dir / "000001.ldb").write_bytes(_build_sstable([(b"orphan", 9999, 1, v_orphan)], False))

    # Active SSTable #2 (Snappy-compressed) contains metadata + old Alice + deleted contact.
    sst2 = _build_sstable(
        [
            (db_meta_key, 1, 1, _encode_idb_int(5)),
            (store_key_contact, 2, 1, "contact".encode("utf-16-be")),
            (store_key_biz, 3, 1, "verified-business-name".encode("utf-16-be")),
            (store_key_thumb, 4, 1, "profile-pic-thumb".encode("utf-16-be")),
            (k_alice, 10, 1, v_alice_old),
            (k_deleted, 11, 1, v_deleted),
            (k_empty, 12, 1, v_empty),
            (k_biz, 13, 1, v_biz),
            (k_group_contact, 14, 1, v_group_contact),
            (k_thumb_group, 15, 1, v_thumb_group),
            (k_thumb_uncached_only, 16, 1, v_thumb_uncached_only),
        ],
        True,
    )
    (db_dir / "000002.ldb").write_bytes(sst2)

    # WAL #5 updates Alice (seq=20) and deletes k_deleted (seq=21).
    wal_rec = _build_write_batch(20, [(1, k_alice, v_alice_new), (0, k_deleted, b"")])
    (db_dir / "000005.log").write_bytes(_build_log_file([wal_rec]))

    manifest_data = _build_log_file(
        [
            _build_version_edit([(0, 1)], [], 4),
            _build_version_edit([(0, 2)], [(0, 1)], 5),
        ]
    )
    (db_dir / "MANIFEST-000003").write_bytes(manifest_data)
    (db_dir / "CURRENT").write_text("MANIFEST-000003\n", encoding="utf-8")

    records = exporter.read_leveldb_snapshot(db_dir)
    manifest = exporter.build_manifest_from_records(
        records,
        {"os": "linux", "browser": "Chrome", "profile": "Default"},
    )

    contacts_by_id = {(c["entity_type"], c["entity_id"]): c for c in manifest["contacts"]}
    assert ("contact", "15550199") not in contacts_by_id
    assert ("contact", "15550188") not in contacts_by_id
    assert ("contact", "15550999") not in contacts_by_id

    alice_phone = contacts_by_id[("contact", "15550101")]
    assert alice_phone["pushname"] == "Alice ✨"
    assert alice_phone["about"] == "Updated bio 🎉"
    assert alice_phone["about_ts"] == 1700000500000

    acme = contacts_by_id[("contact", "15550102")]
    assert acme["is_business"] == 1
    assert acme["verified_name"] == "Acme Support"
    assert acme["is_smb"] == 1
    assert acme["is_api"] == 0
    assert acme["business_level"] == "high"

    assert manifest["lid_mappings"] == [{"lid": "900000000001@lid", "phone_digits": "15550101"}]
    assert len(manifest["groups"]) == 1
    assert manifest["groups"][0]["entity_id"] == "120363000000000001@g.us"
    assert manifest["groups"][0]["pushname"] == "Weekend Hiking Group"
    assert manifest["groups"][0]["source_updated_at"] == 1700000999000


def test_cross_platform_discovery_and_interactive_cli(tmp_path: Path) -> None:
    """Discovery scans Windows/macOS/Linux/Flatpak/Snap roots and confirms before exporting."""
    home = tmp_path / "home"

    # Linux Standard Chrome + Flatpak Brave + Snap Chromium + skipped Guest Profile.
    chrome_default = home / ".config/google-chrome/Default"
    (chrome_default / "Preferences").parent.mkdir(parents=True)
    (chrome_default / "Preferences").write_text(
        json.dumps({"profile": {"name": "Personal"}}), encoding="utf-8"
    )
    (chrome_default / "IndexedDB" / exporter.IDB_ORIGIN_PREFIX).mkdir(parents=True)

    guest = home / ".config/google-chrome/Guest Profile"
    guest.mkdir(parents=True)
    (guest / "Preferences").write_text("{}", encoding="utf-8")
    (guest / "IndexedDB" / exporter.IDB_ORIGIN_PREFIX).mkdir(parents=True)

    snap_prof = home / "snap/chromium/common/chromium/Default"
    snap_prof.mkdir(parents=True)
    (snap_prof / "Preferences_02").write_text("{}", encoding="utf-8")
    (snap_prof / "IndexedDB" / exporter.IDB_ORIGIN_PREFIX).mkdir(parents=True)

    found_linux = exporter.discover_profiles(home, "linux")
    assert [(p.browser_name, p.profile_folder, p.profile_display_name) for p in found_linux] == [
        ("Chrome", "Default", "Personal"),
        ("Chromium", "Default", "Default"),
    ]

    # Windows Opera flat-root fallback + Edge.
    win_home = tmp_path / "win_home"
    opera_root = win_home / "AppData/Roaming/Opera Software/Opera Stable"
    opera_root.mkdir(parents=True)
    (opera_root / "Preferences").write_text("{}", encoding="utf-8")
    (opera_root / "IndexedDB" / exporter.IDB_ORIGIN_PREFIX).mkdir(parents=True)

    found_win = exporter.discover_profiles(win_home, "windows")
    assert len(found_win) == 1
    assert found_win[0].browser_name == "Opera"
    assert found_win[0].profile_folder == "(root)"


def test_lock_detection_blocks_export_and_cli_selection(tmp_path: Path) -> None:
    """Exporter fails loudly on locked profiles and requires explicit selection with 2+ accounts."""
    prof = exporter.DiscoveredProfile(
        browser_name="Chrome",
        user_data_dir=tmp_path,
        profile_dir=tmp_path / "Default",
        profile_folder="Default",
        profile_display_name="Default",
        leveldb_dir=tmp_path / "Default/IndexedDB/https_web.whatsapp.com_0.indexeddb.leveldb",
        cache_dirs=(),
        is_locked=True,
        lock_reason="active",
    )
    from wab_helper.wa_web import exporter as exporter_mod

    out_zip = tmp_path / "out.zip"
    with patch.object(exporter_mod, "probe_profile_lock", return_value=(True, "held by pid 1")):
        with pytest.raises(exporter.BrowserLockedError, match="Chrome"):
            exporter.export_profile_to_zip(prof, out_zip, "linux")

    prof2 = exporter.DiscoveredProfile(
        browser_name="Brave",
        user_data_dir=tmp_path,
        profile_dir=tmp_path / "Profile 1",
        profile_folder="Profile 1",
        profile_display_name="Work",
        leveldb_dir=tmp_path / "Profile 1/IndexedDB/https_web.whatsapp.com_0.indexeddb.leveldb",
        cache_dirs=(),
        is_locked=False,
        lock_reason="",
    )
    with pytest.raises(exporter.ExporterError, match="Multiple"):
        exporter._select_profile_interactive([prof, prof2], True)

    with patch("builtins.input", return_value="2"):
        chosen = exporter._select_profile_interactive([prof, prof2], False)
    assert chosen.browser_name == "Brave"

    # Windows real file sharing lock verification on actual Windows host.
    if sys.platform == "win32":
        lock_dir = tmp_path / "locked_db"
        lock_dir.mkdir()
        lock_file = lock_dir / "LOCK"
        lock_file.write_bytes(b"")
        import msvcrt

        with open(lock_file, "r+b") as handle:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                is_locked, reason = exporter.probe_profile_lock(tmp_path, lock_dir, "windows")
                assert is_locked is True
                assert "LOCK" in reason
            finally:
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def test_write_export_zip_and_cli_list_profiles(tmp_path: Path) -> None:
    """write_export_zip writes UTF-8 manifest.json atomically and --list-profiles exits cleanly."""
    manifest = {
        "schema_version": 1,
        "exported_at": "2026-12-16T00:00:00Z",
        "source_meta": {"os": "windows", "browser": "Chrome", "profile": "Default"},
        "contacts": [{"entity_type": "contact", "entity_id": "15550101", "pushname": "Alice"}],
        "groups": [],
        "lid_mappings": [],
    }
    zip_path = tmp_path / "nested" / "bundle.zip"
    exporter.write_export_zip(manifest, zip_path)
    with zipfile.ZipFile(zip_path, "r") as zf:
        assert "manifest.json" in zf.namelist()
        loaded = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert loaded["contacts"][0]["pushname"] == "Alice"

    from wab_helper.wa_web import cli as cli_mod

    stdout = StringIO()
    with (
        patch.object(cli_mod, "discover_profiles", return_value=[]),
        patch.object(sys, "stdout", stdout),
    ):
        rc = exporter.main(["--list-profiles"])
    assert rc == 1
    assert "No Chromium profiles" in stdout.getvalue()


def _make_blockfile_addr(file_type: int, file_num: int, start_block: int, num_blocks: int) -> int:
    """Pack Chromium Blockfile CacheAddr bitfield."""
    return (
        (1 << 31)
        | ((file_type & 0x7) << 28)
        | (((num_blocks - 1) & 0x3) << 24)
        | ((file_num & 0xFF) << 16)
        | (start_block & 0xFFFF)
    )


def _pack_entry_store(
    next_addr: int,
    key_bytes: bytes,
    long_key_addr: int,
    stream1_size: int,
    stream1_addr: int,
    num_blocks: int,
) -> bytes:
    """Build a 1..4 block Chromium Blockfile EntryStore record."""
    header = struct.pack(
        "<IIIiiiQiI4i4II4iI",
        0x11223344,  # hash
        next_addr,
        0,  # rankings_node
        1,  # reuse_count
        0,  # refetch_count
        0,  # state
        0,  # creation_time
        len(key_bytes),
        long_key_addr,
        0,
        stream1_size,
        0,
        0,
        0,
        stream1_addr,
        0,
        0,
        0,  # flags
        0,
        0,
        0,
        0,
        0,  # self_hash
    )
    assert len(header) == 96
    buf = bytearray(num_blocks * 256)
    buf[:96] = header
    if long_key_addr == 0:
        buf[96 : 96 + len(key_bytes)] = key_bytes
    return bytes(buf)


def test_blockfile_cache_multi_block_nik_external_and_dedup(tmp_path: Path) -> None:
    """Windows Blockfile parser handles multi-block EntryStore, _dk_ NIK keys, external f_ files, and deduplication."""
    cache_dir = tmp_path / "Cache_Data"
    cache_dir.mkdir()

    jpeg_bytes = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"
    )
    html_corrupt = b"<html>403 Forbidden</html>"

    # Build data_1 (256B blocks, 8192-byte header):
    # - block 0..1 (2 blocks): multi-block inline _dk_ NIK key (length ~185 bytes > 160) -> JPEG body in f_000001
    # - block 2 (1 block): bucket-chained EntryStore with long_key in data_2 -> gzipped PNG body in data_2 block 1
    # - block 3 (1 block): entry with corrupt HTML body -> must be rejected!
    data1 = bytearray(8192 + 8 * 256)
    data2 = bytearray(8192 + 4 * 1024)

    t61_alice = "/v/t61.24694-24/alice_avatar_unique_long_token.jpg"
    t61_group = "/v/t61.24694-24/group_icon_shared.png"
    t61_bad = "/v/t61.24694-24/bad_payload.jpg"

    nik_long_inline_key = (
        f"_dk_https://web.whatsapp.com https://web.whatsapp.com "
        f"https://pps.whatsapp.net{t61_alice}?ccb=11-4&oh={'x' * 75}"
    ).encode()
    assert len(nik_long_inline_key) > 160

    ext_file_addr = _make_blockfile_addr(0, 0, 1, 1)  # file_type=0 external file f_000001
    (cache_dir / "f_000001").write_bytes(jpeg_bytes)

    addr_entry_corrupt = _make_blockfile_addr(2, 1, 3, 1)
    bad_key = f"https://pps.whatsapp.net{t61_bad}".encode()
    bad_body_addr = _make_blockfile_addr(2, 2, 2, 1)
    data2[8192 + 2 * 1024 : 8192 + 2 * 1024 + len(html_corrupt)] = html_corrupt
    data1[8192 + 3 * 256 : 8192 + 4 * 256] = _pack_entry_store(
        0, bad_key, 0, len(html_corrupt), bad_body_addr, 1
    )

    # Chain entry_group -> entry_corrupt on the same hash bucket!
    gz_png = gzip.compress(png_bytes)
    long_key_bytes = f"1/0/https://pps.whatsapp.net{t61_group}?oe=12345".encode()
    long_key_addr = _make_blockfile_addr(2, 2, 0, 1)
    data2[8192 : 8192 + len(long_key_bytes)] = long_key_bytes
    group_body_addr = _make_blockfile_addr(3, 2, 1, 1)
    data2[8192 + 1024 : 8192 + 1024 + len(gz_png)] = gz_png
    addr_entry_group = _make_blockfile_addr(2, 1, 2, 1)
    data1[8192 + 2 * 256 : 8192 + 3 * 256] = _pack_entry_store(
        addr_entry_corrupt, long_key_bytes, long_key_addr, len(gz_png), group_body_addr, 1
    )

    addr_entry_alice = _make_blockfile_addr(2, 1, 0, 2)
    data1[8192 : 8192 + 512] = _pack_entry_store(
        0, nik_long_inline_key, 0, len(jpeg_bytes), ext_file_addr, 2
    )

    (cache_dir / "data_1").write_bytes(bytes(data1))
    (cache_dir / "data_2").write_bytes(bytes(data2))

    # Index file with table_len = 4
    idx_header = bytearray(368)
    struct.pack_into("<I", idx_header, 0, exporter.BLOCKFILE_INDEX_MAGIC)
    struct.pack_into("<i", idx_header, 28, 4)
    idx_table = struct.pack("<4I", addr_entry_alice, 0, addr_entry_group, 0)
    (cache_dir / "index").write_bytes(bytes(idx_header) + idx_table)

    wanted = {t61_alice, t61_group, t61_bad}
    found = exporter.extract_cached_avatars((cache_dir,), wanted)
    assert found[t61_alice] == (jpeg_bytes, "jpg")
    assert found[t61_group] == (png_bytes, "png")
    assert t61_bad not in found


def test_simplecache_reverse_eof_and_full_bundle_deduplication(tmp_path: Path) -> None:
    """macOS/Linux SimpleCache reader handles reverse-stream EOF + FLAG_HAS_KEY_SHA256 and deduplicates."""
    cache_dir = tmp_path / "Cache_Data"
    cache_dir.mkdir()

    webp_bytes = b"RIFF\x10\x00\x00\x00WEBP\x00\x00\x00\x00\x00\x00"
    t61_path = "/v/t61.24694-24/simple_avatar.webp"
    key_bytes = f"1/0/https://pps.whatsapp.net{t61_path}?ccb=11-4".encode()

    # Write <hash>_0 in exact reverse SimpleCache layout with FLAG_HAS_KEY_SHA256.
    header = struct.pack("<QIIII", exporter.SIMPLECACHE_INITIAL_MAGIC, 5, len(key_bytes), 0, 0)
    gz_webp = gzip.compress(webp_bytes)
    eof1 = struct.pack("<QIII", exporter.SIMPLECACHE_FINAL_MAGIC, 0, 0, len(gz_webp))
    stream0_headers = b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\n"
    key_sha256 = hashlib.sha256(key_bytes).digest()
    eof0 = struct.pack(
        "<QIII",
        exporter.SIMPLECACHE_FINAL_MAGIC,
        exporter.SIMPLECACHE_FLAG_HAS_KEY_SHA256,
        0,
        len(stream0_headers),
    )
    (cache_dir / "deadbeef01234567_0").write_bytes(
        header + key_bytes + gz_webp + eof1 + stream0_headers + key_sha256 + eof0
    )

    # Also test companion _1 layout for a group PNG icon sharing identical bytes with another path.
    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    t61_grp_a = "/v/t61.24694-24/grp_a.png"
    key_a = f"https://pps.whatsapp.net{t61_grp_a}".encode()
    hdr_a = struct.pack("<QIIII", exporter.SIMPLECACHE_INITIAL_MAGIC, 5, len(key_a), 0, 0)
    eof_s0_only = struct.pack("<QIII", exporter.SIMPLECACHE_FINAL_MAGIC, 0, 0, 0)
    (cache_dir / "feedface00000001_0").write_bytes(hdr_a + key_a + eof_s0_only)
    (cache_dir / "feedface00000001_1").write_bytes(hdr_a + key_a + png_bytes + eof_s0_only)

    extracted = exporter.extract_cached_avatars((cache_dir,), {t61_path, t61_grp_a})
    assert extracted[t61_path] == (webp_bytes, "webp")
    assert extracted[t61_grp_a] == (png_bytes, "png")

    # Verify macOS & Linux XDG cache root resolution cleanly.
    mac_home = tmp_path / "mac_home"
    mac_prof = mac_home / "Library/Application Support/Google/Chrome/Default"
    mac_cache = mac_home / "Library/Caches/Google/Chrome/Default/Cache/Cache_Data"
    (mac_prof / "IndexedDB" / exporter.IDB_ORIGIN_PREFIX).mkdir(parents=True)
    (mac_prof / "Preferences").write_text("{}", encoding="utf-8")
    mac_cache.mkdir(parents=True)
    discovered_mac = exporter.discover_profiles(mac_home, "macos")
    assert len(discovered_mac) == 1
    assert discovered_mac[0].cache_dirs == (mac_cache,)

    # Verify end-to-end IndexedDB + avatar deduplication across @c.us and @g.us in export ZIP.
    db_dir = mac_prof / "IndexedDB" / exporter.IDB_ORIGIN_PREFIX
    contact_store, thumb_store = 4, 9
    db_meta_key = (
        _encode_idb_prefix(0, 0, 0)
        + bytes([201])
        + _encode_idb_string_with_length("https_web.whatsapp.com_0")
        + _encode_idb_string_with_length("model-storage")
    )
    sk1 = _encode_idb_prefix(1, 0, 0) + bytes([50]) + _encode_uvarint(contact_store) + bytes([0])
    sk2 = _encode_idb_prefix(1, 0, 0) + bytes([50]) + _encode_uvarint(thumb_store) + bytes([0])

    def _ssv(props: list[tuple[str, bytes]]) -> bytes:
        body = bytearray(b"\xff\x0f\x6f")
        for k, v in props:
            body.extend(_encode_ssv_string(k, "onebyte"))
            body.extend(v)
        body.extend(b"\x7b" + _encode_uvarint(len(props)))
        return _encode_uvarint(1) + bytes(body)

    k1 = _encode_idb_prefix(1, contact_store, 1) + b"c1"
    v1 = _ssv(
        [
            ("id", _encode_ssv_string("15550101@s.whatsapp.net", "onebyte")),
            ("pushname", _encode_ssv_string("Alice", "onebyte")),
        ]
    )
    kt1 = _encode_idb_prefix(1, thumb_store, 1) + b"t1"
    vt1 = _ssv(
        [
            ("id", _encode_ssv_string("15550101@c.us", "onebyte")),
            ("fullDirectPath", _encode_ssv_string(t61_path, "onebyte")),
        ]
    )
    kt2 = _encode_idb_prefix(1, thumb_store, 1) + b"t2"
    vt2 = _ssv(
        [
            ("id", _encode_ssv_string("120363000000000002@g.us", "onebyte")),
            ("fullDirectPath", _encode_ssv_string(t61_grp_a, "onebyte")),
        ]
    )
    kt3 = _encode_idb_prefix(1, thumb_store, 1) + b"t3"
    # Second contact referencing same webp avatar path -> deduplicated single zip file!
    vt3 = _ssv(
        [
            ("id", _encode_ssv_string("15550103@c.us", "onebyte")),
            ("fullDirectPath", _encode_ssv_string(t61_path, "onebyte")),
        ]
    )

    sst = _build_sstable(
        [
            (db_meta_key, 1, 1, _encode_idb_int(1)),
            (sk1, 2, 1, "contact".encode("utf-16-be")),
            (sk2, 3, 1, "profile-pic-thumb".encode("utf-16-be")),
            (k1, 4, 1, v1),
            (kt1, 5, 1, vt1),
            (kt2, 6, 1, vt2),
            (kt3, 7, 1, vt3),
        ],
        False,
    )
    (db_dir / "000001.ldb").write_bytes(sst)
    (db_dir / "MANIFEST-000002").write_bytes(
        _build_log_file([_build_version_edit([(0, 1)], [], 0)])
    )
    (db_dir / "CURRENT").write_text("MANIFEST-000002\n", encoding="utf-8")

    # Populate mac_cache with our SimpleCache avatar files.
    for f in cache_dir.iterdir():
        (mac_cache / f.name).write_bytes(f.read_bytes())

    out_zip = tmp_path / "full_export.zip"
    prof = exporter.discover_profiles(mac_home, "macos")[0]
    manifest = exporter.export_profile_to_zip(prof, out_zip, "macos")

    with zipfile.ZipFile(out_zip, "r") as zf:
        avatar_names = [n for n in zf.namelist() if n.startswith("avatars/")]
        assert len(avatar_names) == 2
        assert manifest["groups"][0]["entity_id"] == "120363000000000002@g.us"
        assert manifest["groups"][0]["avatar_file"] in avatar_names
        contacts = {c["entity_id"]: c for c in manifest["contacts"]}
        assert contacts["15550101"]["avatar_file"] == contacts["15550103"]["avatar_file"]


def test_parse_v8_ssv_ignores_zero_trailer_offset() -> None:
    """Blink envelope with a zero trailer offset (no trailer) must still deserialize."""
    v8_body = b"\xff\x10" + b"o" + b'"\x02id' + b'"\x03abc' + b"{" + b"\x01"
    blink_header = b"\xff\x15\xfe" + b"\x00" * 12
    assert exporter.parse_v8_ssv(blink_header + v8_body) == {"id": "abc"}


def test_v8_ssv_depth_limit_iterative_verify_and_shared_view() -> None:
    """V8 SSV enforces depth limits cleanly, handles repeated 0x3F iteratively, and skips shared 0x56 views."""
    # Deeply nested JS objects exceed MAX_SSV_DEPTH -> ValueError (never RecursionError).
    deep_obj = b"\xff\x10" + (b"o" + _encode_ssv_string("a", "onebyte")) * 300 + b"0"
    with pytest.raises(ValueError, match="nesting depth"):
        exporter.parse_v8_ssv(deep_obj)

    # Iterative kVerifyObjectCount (0x3F) prefixes above MAX_SSV_DEPTH succeed cleanly.
    many_verify = b"\xff\x10" + (b"\x3f\x00" * 300) + _encode_ssv_string("ok", "onebyte")
    assert exporter.parse_v8_ssv(many_verify) == "ok"

    # Root object (id=0), ArrayBuffer (id=1) followed by ObjectReference(1) + kArrayBufferView (0x56).
    shared_view = (
        b"\xff\x10"
        b"o"
        + _encode_ssv_string("buf", "onebyte")
        + b"B\x02hi"
        + _encode_ssv_string("view", "onebyte")
        + b"^\x01V\x01\x00\x02\x00"
        + b"{\x02"
    )
    parsed = exporter.parse_v8_ssv(shared_view)
    assert parsed["buf"] == b"hi"
    assert parsed["view"] == b"hi"


def test_preview_direct_path_fallback_when_full_uncached() -> None:
    """Exporter falls back to previewDirectPath when fullDirectPath is absent from disk cache."""
    contact_store, thumb_store = 4, 9
    db_meta_key = (
        _encode_idb_prefix(0, 0, 0)
        + bytes([201])
        + _encode_idb_string_with_length("https_web.whatsapp.com_0")
        + _encode_idb_string_with_length("model-storage")
    )
    sk1 = _encode_idb_prefix(1, 0, 0) + bytes([50]) + _encode_uvarint(contact_store) + bytes([0])
    sk2 = _encode_idb_prefix(1, 0, 0) + bytes([50]) + _encode_uvarint(thumb_store) + bytes([0])

    def _ssv(props: list[tuple[str, bytes]]) -> bytes:
        body = bytearray(b"\xff\x0f\x6f")
        for k, v in props:
            body.extend(_encode_ssv_string(k, "onebyte"))
            body.extend(v)
        body.extend(b"\x7b" + _encode_uvarint(len(props)))
        return _encode_uvarint(1) + bytes(body)

    full_path = "/v/t61.24694-24/full_uncached.jpg"
    preview_path = "/v/t61.24694-24/preview_cached.jpg"
    records = {
        db_meta_key: _encode_idb_int(1),
        sk1: "contact".encode("utf-16-be"),
        sk2: "profile-pic-thumb".encode("utf-16-be"),
        _encode_idb_prefix(1, contact_store, 1) + b"c1": _ssv(
            [
                ("id", _encode_ssv_string("15550104@c.us", "onebyte")),
                ("pushname", _encode_ssv_string("Dana", "onebyte")),
            ]
        ),
        _encode_idb_prefix(1, thumb_store, 1) + b"t1": _ssv(
            [
                ("id", _encode_ssv_string("15550104@c.us", "onebyte")),
                ("fullDirectPath", _encode_ssv_string(full_path, "onebyte")),
                ("previewDirectPath", _encode_ssv_string(preview_path, "onebyte")),
            ]
        ),
    }
    jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00"
    manifest, blobs = exporter.build_manifest_and_avatars(
        records,
        {"os": "linux", "browser": "Chrome", "profile": "Default"},
        {preview_path: (jpg, "jpg")},
    )
    assert manifest["contacts"][0]["avatar_file"] in blobs


def test_discovery_enriches_wa_account_browser_email_and_activity(tmp_path: Path) -> None:
    """Discovery extracts WhatsApp phone/pushname, browser email, and IndexedDB stats safely."""
    home = tmp_path / "home"
    prof_dir = home / ".config/google-chrome/Default"
    idb_dir = prof_dir / "IndexedDB" / exporter.IDB_ORIGIN_PREFIX
    ls_dir = prof_dir / "Local Storage" / "leveldb"
    idb_dir.mkdir(parents=True)
    ls_dir.mkdir(parents=True)

    (prof_dir / "Preferences").write_text(
        json.dumps(
            {
                "profile": {"name": "Work"},
                "account_info": [{"email": "alice@example.com"}],
            }
        ),
        encoding="utf-8",
    )
    (idb_dir / "000005.ldb").write_bytes(b"x" * 2048)

    # Build Local Storage LevelDB with last-wid-md (1-byte) and pushname (UTF-16LE).
    ls_entries = [
        (
            b"_https://web.whatsapp.com\x00\x01last-wid-md",
            1,
            1,
            b'\x01"15550101234:12@s.whatsapp.net"',
        ),
        (
            b"_https://web.whatsapp.com\x00\x01pushname",
            2,
            1,
            b"\x00" + '"Alice"'.encode("utf-16-le"),
        ),
        (
            b"_https://example.com\x00\x01last-wid-md",
            3,
            1,
            b'\x01"15550109999:1@s.whatsapp.net"',
        ),
    ]
    (ls_dir / "000003.ldb").write_bytes(_build_sstable(ls_entries, compress_snappy=False))
    (ls_dir / "MANIFEST-000001").write_bytes(
        _build_log_file([_build_version_edit([(0, 3)], [], 4)])
    )
    (ls_dir / "CURRENT").write_text("MANIFEST-000001\n", encoding="utf-8")

    found = exporter.discover_profiles(home, "linux")
    assert len(found) == 1
    prof = found[0]
    assert prof.profile_display_name == "Work"
    assert prof.browser_account_email == "alice@example.com"
    assert prof.wa_phone == "+15550101234"
    assert prof.wa_pushname == "Alice"
    assert prof.storage_size_bytes == 2048
    assert prof.last_active_ts is not None

    stdout = StringIO()
    with patch.object(sys, "stdout", stdout):
        exporter._print_discovery_summary(found)
    rendered = stdout.getvalue()
    assert "Account:   +15550101234 (Alice)" in rendered
    assert "Browser:   alice@example.com" in rendered
    assert "Activity:  " in rendered
    assert "2.0 KB" in rendered


def test_discovery_handles_corrupt_or_missing_local_storage_gracefully(tmp_path: Path) -> None:
    """Discovery still succeeds when Local Storage is corrupt or lacks WhatsApp keys."""
    home = tmp_path / "home"
    prof_dir = home / ".config/google-chrome/Profile 1"
    idb_dir = prof_dir / "IndexedDB" / exporter.IDB_ORIGIN_PREFIX
    ls_dir = prof_dir / "Local Storage" / "leveldb"
    idb_dir.mkdir(parents=True)
    ls_dir.mkdir(parents=True)

    (prof_dir / "Preferences").write_text(
        json.dumps({"google": {"services": {"username": "bob@example.com"}}}),
        encoding="utf-8",
    )
    (ls_dir / "CURRENT").write_text("MANIFEST-999999\n", encoding="utf-8")

    found = exporter.discover_profiles(home, "linux")
    assert len(found) == 1
    assert found[0].wa_phone is None
    assert found[0].wa_pushname is None
    assert found[0].browser_account_email == "bob@example.com"


def test_normalize_timestamp_ms_rejects_non_finite() -> None:
    """NaN and infinity values must return None instead of raising ValueError/OverflowError."""
    from wab_helper.wa_web.models import normalize_timestamp_ms

    assert normalize_timestamp_ms(float("nan")) is None
    assert normalize_timestamp_ms(float("inf")) is None
    assert normalize_timestamp_ms(float("-inf")) is None
    assert normalize_timestamp_ms("inf") is None
    assert normalize_timestamp_ms("nan") is None


def test_leveldb_rejects_traversal_current_and_replays_newer_logs(tmp_path: Path) -> None:
    """CURRENT rejects path separators/.. and snapshot replays all numeric *.log >= log_num."""
    bad_dir = tmp_path / "bad_ldb"
    bad_dir.mkdir()
    for bad_name in ("../MANIFEST-000001", "sub/MANIFEST-000001", "a\\MANIFEST-000001"):
        (bad_dir / "CURRENT").write_text(bad_name + "\n", encoding="utf-8")
        with pytest.raises(exporter.LevelDBParseError, match="Invalid MANIFEST filename"):
            exporter.read_leveldb_snapshot(bad_dir)

    db_dir = tmp_path / "multi_log"
    db_dir.mkdir()
    # Tag 2 = kLogNumber (10), Tag 9 = kPrevLogNumber (5)
    manifest_edit = _build_version_edit([], [], 10) + bytes([9]) + _encode_uvarint(5)
    manifest_data = _build_log_file([manifest_edit])
    (db_dir / "MANIFEST-000001").write_bytes(manifest_data)
    (db_dir / "CURRENT").write_text("MANIFEST-000001\n", encoding="utf-8")
    (db_dir / "000005.log").write_bytes(
        _build_log_file([_build_write_batch(1, [(1, b"prev_k", b"prev_v")])])
    )
    (db_dir / "000007.log").write_bytes(
        _build_log_file([_build_write_batch(2, [(1, b"stale_k", b"stale_v")])])
    )
    (db_dir / "000010.log").write_bytes(
        _build_log_file([_build_write_batch(3, [(1, b"cur_k", b"cur_v")])])
    )
    (db_dir / "000012.log").write_bytes(
        _build_log_file([_build_write_batch(4, [(1, b"newer_k", b"newer_v")])])
    )
    records = exporter.read_leveldb_snapshot(db_dir)
    assert records[b"prev_k"] == b"prev_v"
    assert records[b"cur_k"] == b"cur_v"
    assert records[b"newer_k"] == b"newer_v"
    assert b"stale_k" not in records


def test_build_manifest_filters_unreferenced_avatar_blobs() -> None:
    """Unreferenced cached avatars must not be bundled into avatar_blobs."""
    contact_store = 4
    db_meta_key = (
        _encode_idb_prefix(0, 0, 0)
        + bytes([201])
        + _encode_idb_string_with_length("https_web.whatsapp.com_0")
        + _encode_idb_string_with_length("model-storage")
    )
    sk1 = _encode_idb_prefix(1, 0, 0) + bytes([50]) + _encode_uvarint(contact_store) + bytes([0])
    body = (
        b"\xff\x0f\x6f"
        + _encode_ssv_string("id", "onebyte")
        + _encode_ssv_string("15550101@c.us", "onebyte")
        + _encode_ssv_string("pushname", "onebyte")
        + _encode_ssv_string("Alice", "onebyte")
        + b"\x7b\x02"
    )
    records = {
        db_meta_key: _encode_idb_int(1),
        sk1: "contact".encode("utf-16-be"),
        _encode_idb_prefix(1, contact_store, 1) + b"c1": _encode_uvarint(1) + body,
    }
    unused_jpg = b"\xff\xd8\xff\xe0unused"
    _, blobs = exporter.build_manifest_and_avatars(
        records,
        {"os": "linux", "browser": "Chrome", "profile": "Default"},
        {"/v/t61.24694-24/unused.jpg": (unused_jpg, "jpg")},
    )
    assert blobs == {}
