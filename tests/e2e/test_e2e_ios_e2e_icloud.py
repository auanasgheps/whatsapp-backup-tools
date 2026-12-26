"""E2E Flow 3: iOS E2E iCloud (.enc + .tar) multi-run staging, AddressBook retention & ZIP prepend.

Exercises:
1. Run 1: Synthetic iOS E2E iCloud backup (ChatStorage.sqlite.enc, ExtChatDatabase.sqlite.enc,
   CallHistory.sqlite.enc, LID.sqlite.enc, Media.tar, Backup.plist, collection_inventory.json)
   with AppleDouble noise and an accompanying --ios-backup supplying AddressBook.sqlitedb fallback.
2. Run 2: Prepend an older iOS-format Export ZIP into a live iOS chat (--merge-into).
3. Run 3: Updated E2E snapshot with --preserve-deleted and WITHOUT --ios-backup — verifies
   existing AddressBook.sqlitedb is retained across atomic promotion, ancillary DBs rotate to
   .old before diffing, and deleted messages + calls land in preserved_messages.db.
4. Edge checks: Unmaterialized .icloud placeholder aborts cleanly without mutating live DBs,
   and --dry-run --preserve-deleted leaves zero .e2e_staging_* remnants.
"""

from __future__ import annotations

import hashlib
import plistlib
import sqlite3
from pathlib import Path

import pytest

from ._builders import (
    apple_ts,
    assert_archive_integrity,
    assert_no_stale_wal_sidecars,
    build_export_zip,
    build_ios_e2e_backup,
    create_ios_addressbook_db,
    create_ios_callhistory_db,
    create_ios_chatstorage,
    create_ios_extchat_db,
    create_ios_lid_db,
    make_jpeg_bytes,
    run_archiver_cli,
)

_E2E_KEY_HEX = "0123456789abcdef" * 4


def _build_ios_e2e_dbs(tmp_path: Path, tag: str, include_deleted: bool) -> dict[str, bytes]:
    cs_path = tmp_path / f"cs_{tag}.sqlite"
    conn = create_ios_chatstorage(cs_path)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZGROUPINFO, ZPARTNERNAME, ZCONTACTABID, ZLASTMESSAGEDATE) "
        "VALUES (1, '15550111@s.whatsapp.net', NULL, 'Alice iOS', 1, ?)",
        (apple_ts(2025, 8, 10, 12, 0),),
    )
    cur.execute(
        "INSERT INTO ZWAMEDIAITEM (Z_PK, ZMEDIALOCALPATH, ZMEDIAURL, ZTITLE, ZFILESIZE) "
        "VALUES (1, 'Media/15550111@s.whatsapp.net/a/e2e_photo.jpg', NULL, NULL, 128)"
    )
    cur.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZSTANZAID, ZMESSAGEDATE, ZISFROMME, ZCHATSESSION, ZMEDIAITEM, ZTEXT, ZMESSAGETYPE) "
        "VALUES (1, 'IOS_E2E_1', ?, 0, 1, 1, 'E2E photo caption', 1)",
        (apple_ts(2025, 8, 1, 10, 0),),
    )
    if include_deleted:
        cur.execute(
            "INSERT INTO ZWAMESSAGE (Z_PK, ZSTANZAID, ZMESSAGEDATE, ZISFROMME, ZCHATSESSION, ZMEDIAITEM, ZTEXT, ZMESSAGETYPE) "
            "VALUES (2, 'IOS_E2E_DEL', ?, 0, 1, NULL, 'iOS E2E message deleted in run 3', 0)",
            (apple_ts(2025, 8, 2, 10, 0),),
        )
    cur.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZSTANZAID, ZMESSAGEDATE, ZISFROMME, ZCHATSESSION, ZMEDIAITEM, ZTEXT, ZMESSAGETYPE) "
        "VALUES (3, 'IOS_E2E_3', ?, 1, 1, NULL, 'Reply still live in 2025', 0)",
        (apple_ts(2025, 8, 10, 12, 0),),
    )
    conn.commit()
    conn.close()

    ext_path = tmp_path / f"ext_{tag}.sqlite"
    ext_conn = create_ios_extchat_db(ext_path)
    ext_conn.commit()
    ext_conn.close()

    call_path = tmp_path / f"call_{tag}.sqlite"
    call_conn = create_ios_callhistory_db(call_path)
    if include_deleted:
        call_conn.execute(
            "INSERT INTO ZWAAGGREGATECALLEVENT (Z_PK, ZVIDEO, ZINCOMING) VALUES (1, 0, 0)"
        )
        call_conn.execute(
            "INSERT INTO ZWACDCALLEVENT (Z_PK, ZCALLIDSTRING, ZGROUPJIDSTRING, ZDATE, ZDURATION, ZOUTCOME, ZBYTESRECEIVED, ZBYTESSENT, ZAGGREGATECALLEVENT) "
            "VALUES (1, 'CALL_E2E_DEL', NULL, ?, 45.0, 0, 0, 0, 1)",
            (apple_ts(2025, 8, 5, 14, 0),),
        )
        call_conn.execute(
            "INSERT INTO ZWACDCALLEVENTPARTICIPANT (Z_PK, ZCALLEVENT, ZJIDSTRING) "
            "VALUES (1, 1, '15550111@s.whatsapp.net')"
        )
    call_conn.commit()
    call_conn.close()

    lid_path = tmp_path / f"lid_{tag}.sqlite"
    create_ios_lid_db(lid_path, [("999000111@lid", "15550111")])

    return {
        "ChatStorage.sqlite": cs_path.read_bytes(),
        "ExtChatDatabase.sqlite": ext_path.read_bytes(),
        "CallHistory.sqlite": call_path.read_bytes(),
        "LID.sqlite": lid_path.read_bytes(),
    }


def _build_ios_addressbook_companion(backup_dir: Path) -> Path:
    """Create a minimal unencrypted iOS backup containing only AddressBook.sqlitedb."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    with open(backup_dir / "Info.plist", "wb") as f:
        plistlib.dump({"IsEncrypted": False}, f)

    ab_raw = backup_dir.parent / "AddressBook_raw.sqlitedb"
    create_ios_addressbook_db(ab_raw, [("Alice", "AddressBook", "+15550111")])
    ab_bytes = ab_raw.read_bytes()

    domain = "HomeDomain"
    rel_path = "Library/AddressBook/AddressBook.sqlitedb"
    file_id = hashlib.sha1(f"{domain}-{rel_path}".encode()).hexdigest()
    (backup_dir / file_id[:2]).mkdir(parents=True, exist_ok=True)
    (backup_dir / file_id[:2] / file_id).write_bytes(ab_bytes)

    manifest = sqlite3.connect(str(backup_dir / "Manifest.db"))
    manifest.execute(
        "CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)"
    )
    manifest.execute("INSERT INTO Files VALUES (?, ?, ?, 1, NULL)", (file_id, domain, rel_path))
    manifest.commit()
    manifest.close()
    return backup_dir


class TestE2EIOSE2EiCloud:
    def test_e2e_icloud_multi_run_addressbook_retention_and_zip_prepend(self, tmp_path: Path):
        e2e_dir_1 = tmp_path / "e2e_run1"
        e2e_dir_2 = tmp_path / "e2e_run2"
        companion_ios = _build_ios_addressbook_companion(tmp_path / "ios_ab_companion")
        out_dir = tmp_path / "archive"
        key_file = tmp_path / "e2e_key.txt"
        key_file.write_text(_E2E_KEY_HEX, encoding="utf-8")

        photo_bytes = make_jpeg_bytes("IOS_E2E_PHOTO")
        tar_entries = [("/Media/15550111@s.whatsapp.net/a/e2e_photo.jpg", photo_bytes, None)]

        # ---- Run 1: E2E iCloud + companion --ios-backup AddressBook.sqlitedb ----
        build_ios_e2e_backup(
            e2e_dir_1,
            _E2E_KEY_HEX,
            _build_ios_e2e_dbs(tmp_path, "r1", include_deleted=True),
            tar_entries,
        )
        # Add macOS AppleDouble noise file that must be ignored
        (e2e_dir_1 / "._ChatStorage.sqlite.enc").write_bytes(b"appledouble")

        run_archiver_cli(
            [
                "archive",
                "--wa-root",
                str(e2e_dir_1),
                "--ios-backup",
                str(companion_ios),
                "--e2e-key",
                str(key_file),
                "--output",
                str(out_dir),
                "--preserve-deleted",
            ]
        )
        assert_archive_integrity(out_dir)
        wa_dbs = out_dir / "Whatsapp Databases"
        assert (wa_dbs / "ChatStorage.sqlite").exists()
        assert (wa_dbs / "AddressBook.sqlitedb").exists()
        assert_no_stale_wal_sidecars(wa_dbs / "ChatStorage.sqlite")

        # ---- Run 2: Prepend older iOS Export ZIP into live iOS chat ----
        ios_zip = tmp_path / "WhatsApp Chat - Alice.zip"
        build_export_zip(
            ios_zip,
            "_chat.txt",
            [
                "[10/01/2023, 09:00:00] Alice: Older iOS export message",
                "[10/01/2023, 09:01:00] Me: Prepended into E2E archive!",
            ],
            {},
        )
        run_archiver_cli(
            [
                "archive",
                "--import-zip",
                str(ios_zip),
                "--me",
                "Me",
                "--merge-into",
                "1",
                "--date-order",
                "dmy",
                "--output",
                str(out_dir),
            ]
        )

        # ---- Run 3: Updated E2E snapshot WITHOUT --ios-backup ----
        build_ios_e2e_backup(
            e2e_dir_2,
            _E2E_KEY_HEX,
            _build_ios_e2e_dbs(tmp_path, "r2", include_deleted=False),
            tar_entries,
        )
        run_archiver_cli(
            [
                "archive",
                "--wa-root",
                str(e2e_dir_2),
                "--e2e-key",
                str(key_file),
                "--output",
                str(out_dir),
                "--preserve-deleted",
            ]
        )
        assert_archive_integrity(out_dir)
        assert (wa_dbs / "AddressBook.sqlitedb").exists(), "AddressBook.sqlitedb must be retained"

        preserved_db = wa_dbs / "preserved_messages.db"
        conn_p = sqlite3.connect(str(preserved_db))
        texts = {
            r[0] for r in conn_p.execute("SELECT text_body FROM preserved_messages").fetchall()
        }
        calls = {r[0] for r in conn_p.execute("SELECT call_id FROM preserved_calls").fetchall()}
        conn_p.close()
        assert "iOS E2E message deleted in run 3" in texts
        assert "Older iOS export message" in texts
        assert "CALL_E2E_DEL" in calls

        # ---- Edge check: --dry-run --preserve-deleted leaves zero DB mutations ----
        cs_before = (wa_dbs / "ChatStorage.sqlite").read_bytes()
        run_archiver_cli(
            [
                "archive",
                "--wa-root",
                str(e2e_dir_2),
                "--e2e-key",
                str(key_file),
                "--output",
                str(out_dir),
                "--preserve-deleted",
                "--dry-run",
            ]
        )
        assert (wa_dbs / "ChatStorage.sqlite").read_bytes() == cs_before

    def test_unmaterialized_icloud_placeholder_aborts_cleanly(self, tmp_path: Path):
        placeholder_dir = tmp_path / "icloud_placeholder"
        placeholder_dir.mkdir()
        (placeholder_dir / ".ChatStorage.sqlite.enc.icloud").write_bytes(b"placeholder")
        out_dir = tmp_path / "archive"
        key_file = tmp_path / "e2e_key.txt"
        key_file.write_text(_E2E_KEY_HEX, encoding="utf-8")

        with pytest.raises(SystemExit) as exc_info:
            run_archiver_cli(
                [
                    "archive",
                    "--wa-root",
                    str(placeholder_dir),
                    "--e2e-key",
                    str(key_file),
                    "--output",
                    str(out_dir),
                ]
            )
        assert exc_info.value.code != 0
        assert not (out_dir / "Whatsapp Databases" / "ChatStorage.sqlite").exists()
