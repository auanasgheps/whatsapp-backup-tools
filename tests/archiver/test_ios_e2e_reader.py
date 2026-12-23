"""Unit tests for wab_archiver.ios_e2e_reader."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import plistlib
import sqlite3
import struct
from pathlib import Path

import lzfse
import pytest
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from wab_archiver import ios_e2e_reader

_TEST_LOGGER = logging.getLogger("test_ios_e2e_reader")
_TEST_KEY_HEX = "0123456789abcdef" * 4


def _encrypt_standalone(
    plaintext: bytes,
    backup_key: bytes,
    compress: bool,
    flags_override: int | None = None,
) -> bytes:
    zero32 = b"\x00" * 32
    file_key = ios_e2e_reader.wa_hkdf(backup_key, zero32, b"file", 32)
    auth_key = ios_e2e_reader.wa_hkdf(backup_key, zero32, b"file-verify", 32)

    if compress:
        comp = lzfse.compress(plaintext)  # ty: ignore[missing-attribute]
        body = (
            b"pbze"
            + struct.pack(">Q", 1048576)
            + struct.pack(">QQ", len(plaintext), len(comp))
            + comp
        )
        flags = 0x83
    else:
        body = plaintext
        flags = 0x03

    if flags_override is not None:
        flags = flags_override

    iv = b"\x11" * 16
    padder = padding.PKCS7(128).padder()
    padded = padder.update(body) + padder.finalize()
    cipher = Cipher(algorithms.AES(file_key), modes.CBC(iv))
    enc = cipher.encryptor()
    ct = enc.update(padded) + enc.finalize()
    header_and_ct = bytes([flags, 1]) + iv + ct
    tag = hmac.new(auth_key, header_and_ct, hashlib.sha256).digest()
    return header_and_ct + tag


def _make_tar_header(name: str, size: int) -> bytearray:
    hdr = bytearray(512)
    name_b = name.encode("ascii")
    hdr[: len(name_b)] = name_b
    hdr[100:108] = b"0000644\x00"
    hdr[108:116] = b"0000000\x00"
    hdr[116:124] = b"0000000\x00"
    hdr[124:136] = f"{size:011o}\x00".encode("ascii")
    hdr[136:148] = b"00000000000\x00"
    hdr[148:156] = b"        "
    hdr[156:157] = b"W"
    hdr[257:263] = b"ustar\x00"
    hdr[263:265] = b"00"
    chk = sum(hdr)
    hdr[148:156] = f"{chk:06o}\x00 ".encode("ascii")
    return hdr


def _build_tar(entries: list[tuple[str, bytes | None, str | None]], backup_key: bytes) -> bytes:
    tar_root_key = ios_e2e_reader.wa_hkdf(backup_key, b"\x00" * 32, b"tar", 32)
    out = bytearray()
    headers = bytearray()
    for idx, (rel_path, content, link_target) in enumerate(entries):
        salt = bytes([idx + 1]) * 32
        salt_name = base64.urlsafe_b64encode(salt).decode("ascii")
        derived = ios_e2e_reader.wa_hkdf(tar_root_key, salt, b"\x00", 80)
        aes_key, mac_key, iv = derived[:32], derived[32:64], derived[64:80]

        path_b = rel_path.encode("utf-8")
        if link_target is None:
            assert content is not None
            rec = (
                bytes([1, 0])
                + struct.pack(">Q", 1700000000000)
                + bytes([len(path_b)])
                + path_b
                + struct.pack(">Q", len(content))
                + content
            )
        else:
            rec = (
                bytes([1, 1])
                + struct.pack(">Q", 1700000000000)
                + bytes([len(path_b)])
                + path_b
                + link_target.encode("utf-8")
            )

        padder = padding.PKCS7(128).padder()
        padded = padder.update(rec) + padder.finalize()
        cipher = Cipher(algorithms.AES(aes_key), modes.CBC(iv))
        enc = cipher.encryptor()
        ct = enc.update(padded) + enc.finalize()
        tag = hmac.new(mac_key, iv + ct, hashlib.sha256).digest()
        payload = ct + tag

        hdr = _make_tar_header(salt_name, len(payload))
        headers.extend(hdr)
        out.extend(hdr)
        out.extend(payload)
        pad_len = (-len(payload)) % 512
        out.extend(b"\x00" * pad_len)

    out.extend(b"\x00" * 1024)
    trailer_tag = hmac.new(tar_root_key, bytes(headers), hashlib.sha256).digest()
    out.append(1)
    out.extend(trailer_tag)
    return bytes(out)


def _create_sqlite_bytes(tmp_path: Path, name: str, ddl: str) -> bytes:
    db_file = tmp_path / name
    conn = sqlite3.connect(db_file)
    conn.executescript(ddl)
    conn.commit()
    conn.close()
    return db_file.read_bytes()


def _create_synthetic_e2e_dir(tmp_path: Path) -> tuple[Path, Path]:
    e2e_dir = tmp_path / "e2e_backup"
    e2e_dir.mkdir()
    key_path = tmp_path / "e2e_key.txt"
    key_path.write_text(_TEST_KEY_HEX, encoding="utf-8")
    backup_key = bytes.fromhex(_TEST_KEY_HEX)

    chat_bytes = _create_sqlite_bytes(
        tmp_path,
        "ChatStorage_src.sqlite",
        "CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZTEXT TEXT);",
    )
    lid_bytes = _create_sqlite_bytes(
        tmp_path,
        "LID_src.sqlite",
        "CREATE TABLE ZWAZACCOUNT (ZIDENTIFIER TEXT, ZPHONENUMBER TEXT);",
    )

    (e2e_dir / "ChatStorage.sqlite.enc").write_bytes(
        _encrypt_standalone(chat_bytes, backup_key, compress=True)
    )
    (e2e_dir / "LID.sqlite.enc").write_bytes(
        _encrypt_standalone(lid_bytes, backup_key, compress=False)
    )

    media_tar = _build_tar(
        [("/Media/15550101@s.whatsapp.net/a/img1.jpg", b"jpeg-data", None)],
        backup_key,
    )
    media1_tar = _build_tar(
        [
            (
                "/Media/15550101@s.whatsapp.net/a/img1_link.jpg",
                None,
                "/Media/15550101@s.whatsapp.net/a/img1.jpg",
            )
        ],
        backup_key,
    )
    (e2e_dir / "Media.tar").write_bytes(media_tar)
    (e2e_dir / "Media_1.tar").write_bytes(media1_tar)

    plist_data = {
        "Version": 7,
        "Date": "2026-12-06T00:00:00Z",
        "E": {
            "Ch": (e2e_dir / "ChatStorage.sqlite.enc").stat().st_size,
            "Me": len(media_tar),
            "Me1": len(media1_tar),
        },
        "S": 999999999,
    }
    (e2e_dir / "Backup.plist").write_bytes(plistlib.dumps(plist_data))

    inv_files = []
    for p in sorted(e2e_dir.iterdir()):
        inv_files.append(
            {
                "name": p.name,
                "size": p.stat().st_size,
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            }
        )
    (e2e_dir / "collection_inventory.json").write_text(
        json.dumps({"format_version": 1, "files": inv_files}),
        encoding="utf-8",
    )
    return e2e_dir, key_path


def test_detect_e2e_source(tmp_path: Path) -> None:
    assert ios_e2e_reader.detect_e2e_source(tmp_path) == "none"

    ph_dir = tmp_path / "placeholder"
    ph_dir.mkdir()
    (ph_dir / ".ChatStorage.sqlite.enc.icloud").write_bytes(b"placeholder")
    assert ios_e2e_reader.detect_e2e_source(ph_dir) == "placeholder"

    ok_dir = tmp_path / "materialized"
    ok_dir.mkdir()
    (ok_dir / "ChatStorage.sqlite.enc").write_bytes(b"enc")
    assert ios_e2e_reader.detect_e2e_source(ok_dir) == "e2e"


def test_load_e2e_key_validation(tmp_path: Path) -> None:
    # Direct 64-char hex string (with optional surrounding whitespace)
    assert ios_e2e_reader.load_e2e_key(_TEST_KEY_HEX) == bytes.fromhex(_TEST_KEY_HEX)
    assert ios_e2e_reader.load_e2e_key(f"  {_TEST_KEY_HEX}\n") == bytes.fromhex(_TEST_KEY_HEX)

    with pytest.raises(ios_e2e_reader.E2EBackupError, match="64 hexadecimal"):
        ios_e2e_reader.load_e2e_key("abcd")

    with pytest.raises(ios_e2e_reader.E2EBackupError, match="non-hexadecimal"):
        ios_e2e_reader.load_e2e_key("z" * 64)

    # Key file Path still supported
    key_file = tmp_path / "key.txt"
    key_file.write_text(_TEST_KEY_HEX + "\n", encoding="utf-8")
    assert ios_e2e_reader.load_e2e_key(key_file) == bytes.fromhex(_TEST_KEY_HEX)

    bad_len = tmp_path / "short.txt"
    bad_len.write_text("abcd", encoding="utf-8")
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="64 hexadecimal"):
        ios_e2e_reader.load_e2e_key(bad_len)

    bad_hex = tmp_path / "nonhex.txt"
    bad_hex.write_text("z" * 64, encoding="utf-8")
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="non-hexadecimal"):
        ios_e2e_reader.load_e2e_key(bad_hex)

    # 64-character file path string must still be read as a file
    sixty_four_name = "k" * (64 - len(str(tmp_path)) - 1 - 4) + ".txt"
    if len(str(tmp_path / sixty_four_name)) == 64:
        key_64_path = tmp_path / sixty_four_name
        key_64_path.write_text(_TEST_KEY_HEX, encoding="utf-8")
        assert ios_e2e_reader.load_e2e_key(str(key_64_path)) == bytes.fromhex(_TEST_KEY_HEX)


def test_stage_e2e_backup_success(tmp_path: Path) -> None:
    e2e_dir, _ = _create_synthetic_e2e_dir(tmp_path)
    staging = tmp_path / "staging"

    result = ios_e2e_reader.stage_e2e_backup(e2e_dir, _TEST_KEY_HEX, staging, _TEST_LOGGER)

    assert result.chat_storage_path.is_file()
    assert "LID.sqlite" in result.auxiliary_dbs
    assert (
        result.media_root / "Media/15550101@s.whatsapp.net/a/img1.jpg"
    ).read_bytes() == b"jpeg-data"
    assert (
        result.media_root / "Media/15550101@s.whatsapp.net/a/img1_link.jpg"
    ).read_bytes() == b"jpeg-data"


def test_stage_e2e_backup_rejects_wrong_key_and_tampering(tmp_path: Path) -> None:
    e2e_dir, _ = _create_synthetic_e2e_dir(tmp_path)
    wrong_key = tmp_path / "wrong.txt"
    wrong_key.write_text("ff" * 32, encoding="utf-8")

    with pytest.raises(ios_e2e_reader.E2EBackupError, match="HMAC authentication failed"):
        ios_e2e_reader.stage_e2e_backup(e2e_dir, wrong_key, tmp_path / "s1", _TEST_LOGGER)

    # Tamper Backup.plist.E size
    plist_path = e2e_dir / "Backup.plist"
    meta = plistlib.loads(plist_path.read_bytes())
    meta["E"]["Ch"] += 1
    plist_path.write_bytes(plistlib.dumps(meta))
    (e2e_dir / "collection_inventory.json").unlink()

    key_path = tmp_path / "e2e_key.txt"
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Payload size mismatch"):
        ios_e2e_reader.stage_e2e_backup(e2e_dir, key_path, tmp_path / "s2", _TEST_LOGGER)


def test_inventory_mismatch_detected(tmp_path: Path) -> None:
    e2e_dir, key_path = _create_synthetic_e2e_dir(tmp_path)
    # Flip a byte in Media.tar
    tar_path = e2e_dir / "Media.tar"
    raw = bytearray(tar_path.read_bytes())
    raw[-1] ^= 0xFF
    tar_path.write_bytes(bytes(raw))

    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Transfer SHA-256 mismatch"):
        ios_e2e_reader.stage_e2e_backup(e2e_dir, key_path, tmp_path / "s3", _TEST_LOGGER)


def test_tar_security_and_trailer_checks(tmp_path: Path) -> None:
    backup_key = bytes.fromhex(_TEST_KEY_HEX)
    tar_root_key = ios_e2e_reader.wa_hkdf(backup_key, b"\x00" * 32, b"tar", 32)

    # Path traversal
    bad_tar = tmp_path / "bad_path.tar"
    bad_tar.write_bytes(_build_tar([("../escape.jpg", b"x", None)], backup_key))
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Path traversal"):
        ios_e2e_reader.extract_tar_archive(bad_tar, tmp_path / "out1", tar_root_key, [], set())

    # Colon in non-root segment (NTFS ADS hazard)
    ads_tar = tmp_path / "ads_path.tar"
    ads_tar.write_bytes(_build_tar([("/Media/foo:stream.jpg", b"x", None)], backup_key))
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Unsafe colon"):
        ios_e2e_reader.extract_tar_archive(ads_tar, tmp_path / "out_ads", tar_root_key, [], set())

    # Negative tar entry size
    neg_hdr = bytearray(512)
    neg_hdr[:4] = b"salt"
    neg_hdr[124:136] = b"-0000000001\x00"
    neg_hdr[148:156] = b"        "
    neg_hdr[156:157] = b"W"
    chk = sum(neg_hdr)
    neg_hdr[148:156] = f"{chk:06o}\x00 ".encode("ascii")
    neg_tar = tmp_path / "neg_size.tar"
    neg_tar.write_bytes(bytes(neg_hdr) + (b"\x00" * 1024))
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="negative tar entry size"):
        ios_e2e_reader.extract_tar_archive(neg_tar, tmp_path / "out_neg", tar_root_key, [], set())

    # Chained tar links resolved across passes
    chain_root = tmp_path / "chain_out"
    (chain_root / "Media").mkdir(parents=True)
    (chain_root / "Media" / "base.jpg").write_bytes(b"chained-data")
    ios_e2e_reader.resolve_tar_links(
        chain_root,
        [("Media/link2.jpg", "Media/link1.jpg"), ("Media/link1.jpg", "Media/base.jpg")],
    )
    assert (chain_root / "Media" / "link2.jpg").read_bytes() == b"chained-data"

    # Inventory path traversal rejected
    inv_dir = tmp_path / "inv_traversal"
    inv_dir.mkdir()
    (inv_dir / "collection_inventory.json").write_text(
        json.dumps(
            {"format_version": 1, "files": [{"name": "../outside", "size": 1, "sha256": "00"}]}
        ),
        encoding="utf-8",
    )
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Path traversal"):
        ios_e2e_reader.verify_collection_inventory(inv_dir, _TEST_LOGGER)

    # Invalid base64url salt rejected (strict validation)
    bad_salt_hdr = _make_tar_header("not*valid!salt", 48)
    bad_salt_tar = tmp_path / "bad_salt.tar"
    bad_salt_tar.write_bytes(bytes(bad_salt_hdr) + (b"\x00" * 512) + (b"\x00" * 1024))
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Invalid base64url salt"):
        ios_e2e_reader.extract_tar_archive(
            bad_salt_tar, tmp_path / "out_salt", tar_root_key, [], set()
        )

    # Altered trailer HMAC
    good_bytes = bytearray(_build_tar([("/Media/ok.jpg", b"x", None)], backup_key))
    good_bytes[-1] ^= 0x01
    bad_trailer = tmp_path / "bad_trailer.tar"
    bad_trailer.write_bytes(bytes(good_bytes))
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="trailer HMAC"):
        ios_e2e_reader.extract_tar_archive(bad_trailer, tmp_path / "out2", tar_root_key, [], set())

    # Regular (non-E2E) iCloud backup key type 0x01 / 0x81
    enc_01 = tmp_path / "key01.enc"
    enc_01.write_bytes(
        _encrypt_standalone(b"hello", backup_key, compress=False, flags_override=0x81)
    )
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Regular \\(non-E2E\\)"):
        ios_e2e_reader.decrypt_standalone_file(
            enc_01,
            tmp_path / "out.bin",
            ios_e2e_reader.wa_hkdf(backup_key, b"\x00" * 32, b"file", 32),
            ios_e2e_reader.wa_hkdf(backup_key, b"\x00" * 32, b"file-verify", 32),
        )

    # Unsupported standalone key type 0x02
    enc_02 = tmp_path / "key02.enc"
    enc_02.write_bytes(
        _encrypt_standalone(b"hello", backup_key, compress=False, flags_override=0x02)
    )
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Unsupported key type"):
        ios_e2e_reader.decrypt_standalone_file(
            enc_02,
            tmp_path / "out.bin",
            ios_e2e_reader.wa_hkdf(backup_key, b"\x00" * 32, b"file", 32),
            ios_e2e_reader.wa_hkdf(backup_key, b"\x00" * 32, b"file-verify", 32),
        )


def test_stage_e2e_backup_ignores_appledouble_files(tmp_path: Path) -> None:
    e2e_dir, _ = _create_synthetic_e2e_dir(tmp_path)
    (e2e_dir / "._ChatStorage.sqlite.enc").write_bytes(b"appledouble-enc")
    (e2e_dir / "._Media.tar").write_bytes(b"appledouble-tar")
    staging = tmp_path / "staging_ad"

    result = ios_e2e_reader.stage_e2e_backup(e2e_dir, _TEST_KEY_HEX, staging, _TEST_LOGGER)
    assert result.chat_storage_path.is_file()


def test_verify_collection_inventory_validates_types(tmp_path: Path) -> None:
    inv_dir = tmp_path / "inv_types"
    inv_dir.mkdir()
    inv_path = inv_dir / "collection_inventory.json"

    inv_path.write_text("[]", encoding="utf-8")
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="top-level JSON value"):
        ios_e2e_reader.verify_collection_inventory(inv_dir, _TEST_LOGGER)

    inv_path.write_text(json.dumps({"files": ["not-a-dict"]}), encoding="utf-8")
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Malformed file entry"):
        ios_e2e_reader.verify_collection_inventory(inv_dir, _TEST_LOGGER)

    inv_path.write_text(
        json.dumps({"files": [{"name": "a.enc", "size": True, "sha256": "00"}]}),
        encoding="utf-8",
    )
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Malformed file entry"):
        ios_e2e_reader.verify_collection_inventory(inv_dir, _TEST_LOGGER)

    inv_path.write_bytes(b"\xff\xfeinvalid-utf8")
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Failed to parse"):
        ios_e2e_reader.verify_collection_inventory(inv_dir, _TEST_LOGGER)


def test_validate_backup_plist_rejects_non_dict_root(tmp_path: Path) -> None:
    plist_dir = tmp_path / "plist_list"
    plist_dir.mkdir()
    (plist_dir / "Backup.plist").write_bytes(plistlib.dumps(["not", "a", "dict"]))
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="top-level plist value"):
        ios_e2e_reader.validate_backup_plist(plist_dir, _TEST_LOGGER)


def test_decrypt_standalone_file_streams_multiblock_pbze(tmp_path: Path) -> None:
    backup_key = bytes.fromhex(_TEST_KEY_HEX)
    file_key = ios_e2e_reader.wa_hkdf(backup_key, b"\x00" * 32, b"file", 32)
    auth_key = ios_e2e_reader.wa_hkdf(backup_key, b"\x00" * 32, b"file-verify", 32)

    block1_raw = b"A" * 512
    block1_comp = lzfse.compress(block1_raw)  # ty: ignore[missing-attribute]
    block2_raw = b"uncompressed-block"
    pbze = (
        b"pbze"
        + struct.pack(">Q", 512)
        + struct.pack(">QQ", len(block1_raw), len(block1_comp))
        + block1_comp
        + struct.pack(">QQ", len(block2_raw), len(block2_raw))
        + block2_raw
    )

    iv = b"\x22" * 16
    padder = padding.PKCS7(128).padder()
    padded = padder.update(pbze) + padder.finalize()
    cipher = Cipher(algorithms.AES(file_key), modes.CBC(iv))
    enc = cipher.encryptor()
    ct = enc.update(padded) + enc.finalize()
    body = bytes([0x83, 1]) + iv + ct
    tag = hmac.new(auth_key, body, hashlib.sha256).digest()

    src = tmp_path / "multi.pbze.enc"
    dst = tmp_path / "multi.out"
    src.write_bytes(body + tag)

    info = ios_e2e_reader.decrypt_standalone_file(src, dst, file_key, auth_key)
    assert dst.read_bytes() == block1_raw + block2_raw
    assert info["pt_size"] == len(pbze)
    assert info["raw_size"] == len(block1_raw) + len(block2_raw)


def test_extract_tar_archive_validates_padded_size_and_utf8_decoding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backup_key = bytes.fromhex(_TEST_KEY_HEX)
    tar_root_key = ios_e2e_reader.wa_hkdf(backup_key, b"\x00" * 32, b"tar", 32)

    # Declared padded_size exceeds remaining bytes in archive
    oversized_hdr = _make_tar_header(base64.urlsafe_b64encode(b"\x01" * 32).decode("ascii"), 4096)
    oversized_tar = tmp_path / "oversized.tar"
    oversized_tar.write_bytes(bytes(oversized_hdr) + b"\x00" * 100)
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Truncated tar entry payload"):
        ios_e2e_reader.extract_tar_archive(
            oversized_tar, tmp_path / "out_over", tar_root_key, [], set()
        )

    # Non-ASCII tar entry name
    non_ascii_hdr = bytearray(512)
    non_ascii_hdr[:4] = b"\xff\xfe\xfd\xfc"
    non_ascii_hdr[124:136] = b"00000000000\x00"
    non_ascii_hdr[148:156] = b"        "
    non_ascii_hdr[156:157] = b"W"
    chk = sum(non_ascii_hdr)
    non_ascii_hdr[148:156] = f"{chk:06o}\x00 ".encode("ascii")
    non_ascii_tar = tmp_path / "non_ascii_name.tar"
    non_ascii_tar.write_bytes(bytes(non_ascii_hdr) + b"\x00" * 1024)
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Invalid non-ASCII tar entry name"):
        ios_e2e_reader.extract_tar_archive(
            non_ascii_tar, tmp_path / "out_ascii", tar_root_key, [], set()
        )

    # Invalid UTF-8 entry path & link target inside valid encrypted tar records
    def _build_raw_record_tar(rec: bytes) -> bytes:
        salt = b"\x09" * 32
        salt_name = base64.urlsafe_b64encode(salt).decode("ascii")
        derived = ios_e2e_reader.wa_hkdf(tar_root_key, salt, b"\x00", 80)
        aes_key, mac_key, iv = derived[:32], derived[32:64], derived[64:80]
        padder = padding.PKCS7(128).padder()
        padded = padder.update(rec) + padder.finalize()
        cipher = Cipher(algorithms.AES(aes_key), modes.CBC(iv))
        enc = cipher.encryptor()
        ct = enc.update(padded) + enc.finalize()
        tag = hmac.new(mac_key, iv + ct, hashlib.sha256).digest()
        payload = ct + tag
        hdr = _make_tar_header(salt_name, len(payload))
        out = bytearray(hdr) + payload + b"\x00" * ((-len(payload)) % 512)
        out.extend(b"\x00" * 1024)
        out.append(1)
        out.extend(hmac.new(tar_root_key, bytes(hdr), hashlib.sha256).digest())
        return bytes(out)

    bad_path_rec = (
        bytes([1, 0]) + struct.pack(">Q", 0) + bytes([3]) + b"\xff\xfe\xfd" + struct.pack(">Q", 0)
    )
    bad_path_tar = tmp_path / "bad_utf8_path.tar"
    bad_path_tar.write_bytes(_build_raw_record_tar(bad_path_rec))
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Invalid UTF-8 entry path"):
        ios_e2e_reader.extract_tar_archive(
            bad_path_tar, tmp_path / "out_utf8p", tar_root_key, [], set()
        )

    good_path = b"/Media/a.jpg"
    bad_link_rec = (
        bytes([1, 1]) + struct.pack(">Q", 0) + bytes([len(good_path)]) + good_path + b"\xff\xfe"
    )
    bad_link_tar = tmp_path / "bad_utf8_link.tar"
    bad_link_tar.write_bytes(_build_raw_record_tar(bad_link_rec))
    with pytest.raises(ios_e2e_reader.E2EBackupError, match="Invalid UTF-8 link target"):
        ios_e2e_reader.extract_tar_archive(
            bad_link_tar, tmp_path / "out_utf8l", tar_root_key, [], set()
        )

    # Multi-chunk streaming tar extraction (small chunk size forces multiple iterations)
    monkeypatch.setattr(ios_e2e_reader, "_STREAM_CHUNK_SIZE", 64)
    large_payload = bytes(range(256)) * 4
    stream_tar = tmp_path / "stream.tar"
    stream_tar.write_bytes(
        _build_tar(
            [
                ("/Media/15550101@s.whatsapp.net/big.bin", large_payload, None),
                (
                    "/Media/15550101@s.whatsapp.net/big_link.bin",
                    None,
                    "/Media/15550101@s.whatsapp.net/big.bin",
                ),
            ],
            backup_key,
        )
    )
    stream_out = tmp_path / "stream_out"
    pending: list[tuple[str, str]] = []
    count = ios_e2e_reader.extract_tar_archive(stream_tar, stream_out, tar_root_key, pending, set())
    assert count == 1
    assert (stream_out / "Media/15550101@s.whatsapp.net/big.bin").read_bytes() == large_payload
    ios_e2e_reader.resolve_tar_links(stream_out, pending)
    assert (stream_out / "Media/15550101@s.whatsapp.net/big_link.bin").read_bytes() == large_payload
