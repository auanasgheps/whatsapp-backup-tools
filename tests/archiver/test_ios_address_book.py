"""Unit tests for iOS AddressBook.sqlitedb extraction, LID mapping, and E2E CLI routing."""

from __future__ import annotations

import hashlib
import logging
import plistlib
import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from wab_archiver import backup_reader, ios_handler
from wab_archiver import main as archiver_main

_TEST_LOGGER = logging.getLogger("test_ios_address_book")


def _create_address_book_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE ABPerson (
            ROWID INTEGER PRIMARY KEY,
            First TEXT,
            Middle TEXT,
            Last TEXT,
            Prefix TEXT,
            Suffix TEXT,
            Organization TEXT,
            DisplayName TEXT,
            CompositeNameFallback TEXT,
            PersonLink INTEGER DEFAULT -1
        );
        CREATE TABLE ABMultiValue (
            UID INTEGER PRIMARY KEY,
            record_id INTEGER,
            property INTEGER,
            value TEXT
        );
        CREATE TABLE ABPersonLink (
            ROWID INTEGER PRIMARY KEY,
            PreferredNamePersonID INTEGER DEFAULT -1
        );
        INSERT INTO ABPersonLink (ROWID, PreferredNamePersonID) VALUES (10, 2);
        INSERT INTO ABPerson (ROWID, First, Last, PersonLink) VALUES (1, 'AliceOld', 'Smith', 10);
        INSERT INTO ABPerson (ROWID, First, Last, PersonLink) VALUES (2, 'Alice', 'Preferred', 10);
        INSERT INTO ABPerson (ROWID, DisplayName, PersonLink) VALUES (3, 'Bob Example', -1);
        INSERT INTO ABMultiValue (UID, record_id, property, value) VALUES (100, 1, 3, '+1 (555) 010-1');
        INSERT INTO ABMultiValue (UID, record_id, property, value) VALUES (101, 3, 3, '15550102');
        INSERT INTO ABMultiValue (UID, record_id, property, value) VALUES (102, 3, 4, 'bob@example.com');
        """
    )
    conn.commit()
    conn.close()


def test_load_ios_address_book_contacts_with_linked_preferred_name(tmp_path: Path) -> None:
    ab_path = tmp_path / "AddressBook.sqlitedb"
    _create_address_book_db(ab_path)

    contacts = ios_handler.load_ios_address_book_contacts(str(ab_path), _TEST_LOGGER)
    assert contacts["15550101"] == "Alice Preferred"
    assert contacts["15550102"] == "Bob Example"
    assert "bob@example.com" not in contacts


def test_load_ios_lid_db_map(tmp_path: Path) -> None:
    lid_path = tmp_path / "LID.sqlite"
    conn = sqlite3.connect(lid_path)
    conn.executescript(
        """
        CREATE TABLE ZWAZACCOUNT (ZIDENTIFIER TEXT, ZPHONENUMBER TEXT);
        INSERT INTO ZWAZACCOUNT VALUES ('1234567890@lid', '+1-555-0101');
        """
    )
    conn.commit()
    conn.close()

    mapping = ios_handler.load_ios_lid_db_map(str(lid_path), _TEST_LOGGER)
    assert mapping == {"1234567890": "15550101"}


def test_extract_address_book_plaintext_itunes_backup(tmp_path: Path) -> None:
    itunes_dir = tmp_path / "itunes"
    itunes_dir.mkdir()
    (itunes_dir / "Manifest.plist").write_bytes(plistlib.dumps({"IsEncrypted": False}))

    ab_src = tmp_path / "src_ab.sqlitedb"
    _create_address_book_db(ab_src)

    rel_path = "Library/AddressBook/AddressBook.sqlitedb"
    file_id = hashlib.sha1(f"HomeDomain-{rel_path}".encode()).hexdigest()
    (itunes_dir / file_id[:2]).mkdir()
    shutil.copy2(ab_src, itunes_dir / file_id[:2] / file_id)

    manifest_conn = sqlite3.connect(itunes_dir / "Manifest.db")
    manifest_conn.execute(
        "CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)"
    )
    manifest_conn.execute(
        "INSERT INTO Files VALUES (?, 'HomeDomain', ?, 1, X'00')",
        (file_id, rel_path),
    )
    manifest_conn.commit()
    manifest_conn.close()

    dest = tmp_path / "out" / "AddressBook.sqlitedb"
    extracted = backup_reader.extract_address_book(str(itunes_dir), None, str(dest), _TEST_LOGGER)
    assert extracted == str(dest)
    assert dest.is_file()


def test_extract_address_book_encrypted_itunes_backup(tmp_path: Path) -> None:
    itunes_dir = tmp_path / "enc_itunes"
    itunes_dir.mkdir()
    (itunes_dir / "Manifest.plist").write_bytes(plistlib.dumps({"IsEncrypted": True}))

    ab_src = tmp_path / "src_ab.sqlitedb"
    _create_address_book_db(ab_src)

    def _fake_extract(relative_path: str, domain_like: str, output_filename: str) -> None:
        assert relative_path == "Library/AddressBook/AddressBook.sqlitedb"
        assert domain_like == "HomeDomain"
        shutil.copy2(ab_src, output_filename)

    mock_backup = MagicMock()
    mock_backup.extract_file.side_effect = _fake_extract

    dest = tmp_path / "out" / "AddressBook.sqlitedb"
    with patch("iphone_backup_decrypt.EncryptedBackup", return_value=mock_backup):
        extracted = backup_reader.extract_address_book(
            str(itunes_dir), "secret", str(dest), _TEST_LOGGER
        )
    assert extracted == str(dest)
    assert dest.is_file()


def test_cli_allows_e2e_wa_root_with_ios_backup_and_rejects_non_e2e(tmp_path: Path) -> None:
    e2e_dir = tmp_path / "e2e"
    e2e_dir.mkdir()
    (e2e_dir / "ChatStorage.sqlite.enc").write_bytes(b"enc")
    key_file = tmp_path / "key.txt"
    key_file.write_text("00" * 32, encoding="utf-8")
    itunes_dir = tmp_path / "itunes"
    itunes_dir.mkdir()
    out_dir = tmp_path / "out"

    with patch(
        "sys.argv",
        [
            "wab-archiver",
            "--wa-root",
            str(e2e_dir),
            "--e2e-key",
            str(key_file),
            "--ios-backup",
            str(itunes_dir),
            "--output",
            str(out_dir),
        ],
    ):
        args = archiver_main.parse_args()
        assert args._is_e2e_mode is True

    # Non-E2E wa_root + --ios-backup must still be rejected
    normal_root = tmp_path / "normal"
    normal_root.mkdir()
    with (
        patch(
            "sys.argv",
            [
                "wab-archiver",
                "--wa-root",
                str(normal_root),
                "--ios-backup",
                str(itunes_dir),
                "--output",
                str(out_dir),
            ],
        ),
        pytest.raises(SystemExit),
    ):
        archiver_main.parse_args()


def test_e2e_retains_existing_address_book_when_ios_backup_omitted(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    db_dir = out_dir / "Whatsapp Databases"
    db_dir.mkdir(parents=True)
    existing_ab = db_dir / "AddressBook.sqlitedb"
    _create_address_book_db(existing_ab)
    original_bytes = existing_ab.read_bytes()

    staged_dir = tmp_path / "staged"
    (staged_dir / "databases").mkdir(parents=True)
    staged_chat = staged_dir / "databases" / "ChatStorage.sqlite"
    conn = sqlite3.connect(staged_chat)
    conn.executescript(
        """
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZTEXT TEXT, ZCHATSESSION INTEGER, ZMESSAGEDATE REAL, ZISFROMME INTEGER, ZSTANZAID TEXT, ZMESSAGETYPE INTEGER);
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT);
        CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, ZMEDIALOCALPATH TEXT);
        """
    )
    conn.commit()
    conn.close()

    fake_result = SimpleNamespace(
        staging_dir=staged_dir,
        db_dir=staged_dir / "databases",
        media_root=staged_dir / "Message",
        chat_storage_path=staged_chat,
        auxiliary_dbs={},
        backup_plist={},
    )
    args = SimpleNamespace(
        output=str(out_dir),
        wa_roots=[str(tmp_path / "e2e")],
        e2e_key=str(tmp_path / "key.txt"),
        ios_backup=None,
        ios_password=None,
        dry_run=False,
        preserve_deleted=False,
    )

    with (
        patch("wab_archiver.main.ios_e2e_reader.stage_e2e_backup", return_value=fake_result),
        patch("wab_archiver.main.ios_handler.validate_ios_schema"),
    ):
        archiver_main._prepare_e2e_source(args, _TEST_LOGGER)  # ty: ignore[invalid-argument-type]

    assert existing_ab.is_file()
    assert existing_ab.read_bytes() == original_bytes
    assert (db_dir / "ChatStorage.sqlite").is_file()


def test_prepare_e2e_source_cleans_staging_dir_on_error(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    args = SimpleNamespace(
        output=str(out_dir),
        wa_roots=[str(tmp_path / "e2e")],
        e2e_key="00" * 32,
        ios_backup=None,
        ios_password=None,
        dry_run=False,
        preserve_deleted=False,
    )
    with (
        patch(
            "wab_archiver.main.ios_e2e_reader.stage_e2e_backup",
            side_effect=archiver_main.ios_e2e_reader.E2EBackupError("bad key"),
        ),
        pytest.raises(SystemExit),
    ):
        archiver_main._prepare_e2e_source(args, _TEST_LOGGER)  # ty: ignore[invalid-argument-type]

    leftovers = list(out_dir.glob(".e2e_staging_*"))
    assert leftovers == []
