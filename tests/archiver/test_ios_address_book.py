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
        assert domain_like == "HomeDomain"
        if relative_path in (
            "Library/AddressBook/AddressBook.sqlitedb-wal",
            "Library/AddressBook/AddressBook.sqlitedb-shm",
        ):
            raise FileNotFoundError(relative_path)
        assert relative_path == "Library/AddressBook/AddressBook.sqlitedb"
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


def test_save_db_to_output_and_extract_address_book_clean_stale_sidecars(tmp_path: Path) -> None:
    out_dir = tmp_path / "Whatsapp Databases"
    out_dir.mkdir(parents=True)

    # Pre-create stale SQLite DB + WAL/SHM/journal sidecars
    existing_chat = out_dir / "ChatStorage.sqlite"
    existing_chat.write_bytes(b"OLD")
    for ext in ("-wal", "-shm", "-journal"):
        (out_dir / f"ChatStorage.sqlite{ext}").write_bytes(b"STALE_SIDECAR")

    src_chat = tmp_path / "src_chat.sqlite"
    with sqlite3.connect(src_chat) as conn:
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute("INSERT INTO t VALUES (42)")
        conn.commit()

    dest_chat = backup_reader._save_db_to_output(
        str(src_chat), str(out_dir), "ChatStorage.sqlite", _TEST_LOGGER
    )
    assert dest_chat == str(existing_chat)
    for ext in ("-wal", "-shm", "-journal"):
        assert not (out_dir / f"ChatStorage.sqlite{ext}").exists()
    with sqlite3.connect(dest_chat) as conn:
        assert conn.execute("SELECT x FROM t").fetchone()[0] == 42

    # Repeat for extract_address_book
    itunes_dir = tmp_path / "itunes_sidecar"
    itunes_dir.mkdir()
    (itunes_dir / "Manifest.plist").write_bytes(plistlib.dumps({"IsEncrypted": False}))
    ab_src = tmp_path / "src_ab.sqlitedb"
    _create_address_book_db(ab_src)
    rel_path = "Library/AddressBook/AddressBook.sqlitedb"
    file_id = hashlib.sha1(f"HomeDomain-{rel_path}".encode()).hexdigest()
    (itunes_dir / file_id[:2]).mkdir()
    shutil.copy2(ab_src, itunes_dir / file_id[:2] / file_id)
    with sqlite3.connect(itunes_dir / "Manifest.db") as mconn:
        mconn.execute(
            "CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)"
        )
        mconn.execute(
            "INSERT INTO Files VALUES (?, 'HomeDomain', ?, 1, X'00')",
            (file_id, rel_path),
        )
        mconn.commit()

    dest_ab = out_dir / "AddressBook.sqlitedb"
    dest_ab.write_bytes(b"OLD_AB")
    for ext in ("-wal", "-shm", "-journal"):
        (out_dir / f"AddressBook.sqlitedb{ext}").write_bytes(b"STALE_AB_SIDECAR")

    extracted = backup_reader.extract_address_book(
        str(itunes_dir), None, str(dest_ab), _TEST_LOGGER
    )
    assert extracted == str(dest_ab)
    for ext in ("-wal", "-shm", "-journal"):
        assert not (out_dir / f"AddressBook.sqlitedb{ext}").exists()


def test_empty_contacts_v2_triggers_address_book_fallback(tmp_path: Path) -> None:
    itunes_dir = tmp_path / "itunes_empty_cv2"
    itunes_dir.mkdir()
    (itunes_dir / "Manifest.plist").write_bytes(plistlib.dumps({"IsEncrypted": False}))

    chat_src = tmp_path / "ChatStorage.sqlite"
    with sqlite3.connect(chat_src) as conn:
        conn.executescript(
            """
            CREATE TABLE ZWAMESSAGE (
                Z_PK INTEGER PRIMARY KEY, ZTEXT TEXT, ZCHATSESSION INTEGER,
                ZMESSAGEDATE REAL, ZISFROMME INTEGER, ZSTANZAID TEXT, ZMESSAGETYPE INTEGER,
                ZMEDIAITEM INTEGER, ZGROUPMEMBER INTEGER, ZPUSHNAME TEXT, ZFROMJID TEXT, ZTOJID TEXT
            );
            CREATE TABLE ZWACHATSESSION (
                Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT,
                ZGROUPINFO INTEGER, ZCONTACTABID INTEGER, ZLASTMESSAGEDATE REAL
            );
            CREATE TABLE ZWAMEDIAITEM (
                Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, ZMEDIALOCALPATH TEXT,
                ZVCARDNAME TEXT, ZMEDIAURL TEXT, ZTITLE TEXT, ZMETADATA BLOB
            );
            CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZMEMBERJID TEXT);
            """
        )

    empty_cv2 = tmp_path / "ContactsV2.sqlite"
    with sqlite3.connect(empty_cv2) as conn:
        conn.execute(
            "CREATE TABLE ZWAADDRESSBOOKCONTACT (ZWHATSAPPID TEXT, ZLID TEXT, ZFULLNAME TEXT)"
        )

    ab_src = tmp_path / "AddressBook.sqlitedb"
    _create_address_book_db(ab_src)

    entries = [
        ("AppDomainGroup-group.net.whatsapp.WhatsApp.shared", "ChatStorage.sqlite", chat_src),
        ("AppDomainGroup-group.net.whatsapp.WhatsApp.shared", "ContactsV2.sqlite", empty_cv2),
        ("HomeDomain", "Library/AddressBook/AddressBook.sqlitedb", ab_src),
    ]
    with sqlite3.connect(itunes_dir / "Manifest.db") as mconn:
        mconn.execute(
            "CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)"
        )
        for domain, rel, src in entries:
            fid = hashlib.sha1(f"{domain}-{rel}".encode()).hexdigest()
            (itunes_dir / fid[:2]).mkdir(exist_ok=True)
            shutil.copy2(src, itunes_dir / fid[:2] / fid)
            mconn.execute("INSERT INTO Files VALUES (?, ?, ?, 1, X'00')", (fid, domain, rel))
        mconn.commit()

    out_dir = tmp_path / "out"
    _, msgstore_path, contacts_path = backup_reader.extract_plaintext(
        str(itunes_dir), str(out_dir), None, False, _TEST_LOGGER
    )
    assert contacts_path is not None
    # Empty ContactsV2.sqlite should have triggered AddressBook.sqlitedb fallback extraction
    extracted_ab = out_dir / "Whatsapp Databases" / "AddressBook.sqlitedb"
    assert extracted_ab.is_file()

    # And run_forward_mode must fall back to AddressBook.sqlitedb even when load_ios_contacts returns {"0": "WhatsApp"}
    args = SimpleNamespace(
        from_adb=False,
        e2e_key=None,
        ios_backup=str(itunes_dir),
        ios_password=None,
        ios_contacts=None,
        business=False,
        timezone=None,
        since=None,
        limit=None,
        dry_run=True,
        preserve_deleted=False,
        output=str(out_dir),
        contacts=None,
        wa_roots=None,
        msgstore=msgstore_path,
        link_duplicates=False,
        exif_timestamps=False,
        ping_url=None,
        log=None,
        _is_e2e_mode=False,
    )
    captured_contacts: dict[str, str] = {}

    def _capture_process_rows(*p_args, **_p_kwargs):
        captured_contacts.update(p_args[2])
        return ({"copied": 0, "skipped": 0, "missing": 0, "warnings": 0}, {}, {}, [])

    with (
        patch("wab_archiver.main.process_rows", side_effect=_capture_process_rows),
        patch("wab_archiver.main.ios_handler.validate_ios_schema"),
    ):
        archiver_main.run_forward_mode(args, _TEST_LOGGER)  # ty: ignore[invalid-argument-type]

    assert captured_contacts.get("0") == "WhatsApp"
    assert captured_contacts.get("15550101") == "Alice Preferred"
    assert captured_contacts.get("15550102") == "Bob Example"


def test_e2e_dry_run_prefers_staged_lid_sqlite_over_live_output(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    live_db_dir = out_dir / "Whatsapp Databases"
    live_db_dir.mkdir(parents=True)
    # Stale LID.sqlite in live archive
    with sqlite3.connect(live_db_dir / "LID.sqlite") as conn:
        conn.execute("CREATE TABLE ZWAZACCOUNT (ZIDENTIFIER TEXT, ZPHONENUMBER TEXT)")
        conn.execute("INSERT INTO ZWAZACCOUNT VALUES ('9990001@lid', '+1-555-0199')")
        conn.commit()

    # Fresh staged LID.sqlite next to staged ChatStorage.sqlite
    staged_dir = tmp_path / "staged"
    staged_db_dir = staged_dir / "databases"
    staged_db_dir.mkdir(parents=True)
    staged_chat = staged_db_dir / "ChatStorage.sqlite"
    with sqlite3.connect(staged_chat) as conn:
        conn.executescript(
            """
            CREATE TABLE ZWAMESSAGE (
                Z_PK INTEGER PRIMARY KEY, ZTEXT TEXT, ZCHATSESSION INTEGER,
                ZMESSAGEDATE REAL, ZISFROMME INTEGER, ZSTANZAID TEXT, ZMESSAGETYPE INTEGER,
                ZMEDIAITEM INTEGER, ZGROUPMEMBER INTEGER, ZPUSHNAME TEXT, ZFROMJID TEXT, ZTOJID TEXT
            );
            CREATE TABLE ZWACHATSESSION (
                Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT,
                ZGROUPINFO INTEGER, ZCONTACTABID INTEGER, ZLASTMESSAGEDATE REAL
            );
            CREATE TABLE ZWAMEDIAITEM (
                Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, ZMEDIALOCALPATH TEXT,
                ZVCARDNAME TEXT, ZMEDIAURL TEXT, ZTITLE TEXT, ZMETADATA BLOB
            );
            CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZMEMBERJID TEXT);
            """
        )
    with sqlite3.connect(staged_db_dir / "LID.sqlite") as conn:
        conn.execute("CREATE TABLE ZWAZACCOUNT (ZIDENTIFIER TEXT, ZPHONENUMBER TEXT)")
        conn.execute("INSERT INTO ZWAZACCOUNT VALUES ('9990001@lid', '+1-555-0111')")
        conn.commit()

    fake_result = SimpleNamespace(
        staging_dir=staged_dir,
        db_dir=staged_db_dir,
        media_root=staged_dir / "Message",
        chat_storage_path=staged_chat,
        auxiliary_dbs={"LID.sqlite": staged_db_dir / "LID.sqlite"},
        backup_plist={},
    )
    (staged_dir / "Message").mkdir(parents=True)
    args = SimpleNamespace(
        from_adb=False,
        e2e_key="00" * 32,
        ios_backup=None,
        ios_password=None,
        ios_contacts=None,
        business=False,
        timezone=None,
        since=None,
        limit=None,
        dry_run=True,
        preserve_deleted=False,
        output=str(out_dir),
        contacts=None,
        wa_roots=[str(tmp_path / "e2e")],
        msgstore=None,
        link_duplicates=False,
        exif_timestamps=False,
        ping_url=None,
        log=None,
        _is_e2e_mode=True,
    )
    captured_num_map: dict[str, str] = {}

    def _capture_process_rows(*p_args, **_p_kwargs):
        captured_num_map.update(p_args[3])
        return ({"copied": 0, "skipped": 0, "missing": 0, "warnings": 0}, {}, {}, [])

    with (
        patch("wab_archiver.main.check_dependencies"),
        patch("wab_archiver.main.ios_e2e_reader.stage_e2e_backup", return_value=fake_result),
        patch("wab_archiver.main.ios_handler.validate_ios_schema"),
        patch("wab_archiver.main.ios_handler.validate_ios_wa_root"),
        patch("wab_archiver.main.process_rows", side_effect=_capture_process_rows),
    ):
        archiver_main.run_forward_mode(args, _TEST_LOGGER)  # ty: ignore[invalid-argument-type]

    assert captured_num_map.get("9990001") == "15550111"
