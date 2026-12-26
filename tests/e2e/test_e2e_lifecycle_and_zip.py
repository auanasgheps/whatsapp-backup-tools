"""E2E Flow 1: Full cross-tool lifecycle with Export ZIP import, Sweeper, re-ingest, and Viewer.

Exercises:
1. Run 1: Android live archive with --preserve-deleted and --link-duplicates.
2. Run 2: Export ZIP import — prepending older 2023 messages into live chat (--merge-into)
   and importing a standalone iOS-format ZIP (--no-merge), plus idempotent re-import.
3. Run 3: Sweeper 4-gate safety planning & execution against simulated phone media tree.
4. Run 4: Android re-ingest after deletions/revokes, contact rename, and swept phone media.
5. Run 5: Flask Viewer API verification across unified live + preserved + ZIP timeline & FTS.
"""

from __future__ import annotations

import csv
import hashlib
import sqlite3
from pathlib import Path
from unittest.mock import patch

from wab_sweeper.config import DEFAULT_INCLUDE_TYPES, ChatTarget, SweeperConfig
from wab_sweeper.planner import validate_safety_handshake

from ._builders import (
    assert_archive_integrity,
    build_export_zip,
    create_android_msgstore,
    make_jpeg_bytes,
    make_viewer_client,
    run_archiver_cli,
    ts_ms,
    write_contacts_csv,
)


def _build_android_run1(wa_root: Path, msgstore_path: Path, contacts_path: Path) -> bytes:
    """Populate Run 1 Android msgstore.db + Media/ tree and return shared photo bytes."""
    media_img = wa_root / "Media" / "WhatsApp Images"
    media_sent = media_img / "Sent"
    media_img.mkdir(parents=True, exist_ok=True)
    media_sent.mkdir(parents=True, exist_ok=True)

    alice_photo = make_jpeg_bytes("LIFECYCLE_ALICE_2025")
    alice_sent = make_jpeg_bytes("LIFECYCLE_ALICE_SENT_2025")
    unarchived_photo = make_jpeg_bytes("UNARCHIVED_PHONE_ONLY")

    (media_img / "IMG-20250601-WA0001.jpg").write_bytes(alice_photo)
    (media_sent / "IMG-20250602-WA0002.jpg").write_bytes(alice_sent)
    (media_img / "IMG-UNARCHIVED-9999.jpg").write_bytes(unarchived_photo)

    conn = create_android_msgstore(msgstore_path)
    cur = conn.cursor()
    cur.executemany(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (?, ?, ?, ?)",
        [
            (1, "15550100", "s.whatsapp.net", "15550100@s.whatsapp.net"),
            (2, "15550101", "s.whatsapp.net", "15550101@s.whatsapp.net"),
            (3, "120363000000000010", "g.us", "120363000000000010@g.us"),
        ],
    )
    cur.executemany(
        "INSERT INTO chat (_id, jid_row_id, hidden, subject, created_timestamp, sort_timestamp, group_type) "
        "VALUES (?, ?, 0, ?, ?, ?, 0)",
        [
            (1, 2, None, ts_ms(2025, 6, 1, 9, 0), ts_ms(2025, 6, 2, 12, 0)),
            (2, 3, "Weekend Crew", ts_ms(2025, 6, 1, 10, 0), ts_ms(2025, 6, 1, 10, 0)),
        ],
    )
    cur.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, sort_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, 1, 0, "LC_MSG_1", 2, ts_ms(2025, 6, 1, 9, 0), 0, "Hello from Alice 2025", 1),
            (2, 1, 0, "LC_MSG_2", 2, ts_ms(2025, 6, 1, 9, 5), 1, "Alice photo caption", 2),
            (
                3,
                1,
                0,
                "LC_MSG_3",
                2,
                ts_ms(2025, 6, 1, 9, 10),
                0,
                "Message Alice will delete later",
                3,
            ),
            (4, 1, 1, "LC_MSG_4", 1, ts_ms(2025, 6, 2, 12, 0), 1, "My reply photo", 4),
            (5, 2, 0, "LC_GRP_1", 2, ts_ms(2025, 6, 1, 10, 0), 0, "Welcome to Weekend Crew", 5),
        ],
    )
    cur.executemany(
        "INSERT INTO message_media (_id, message_row_id, chat_row_id, file_path, file_size, media_name, mime_type, file_hash, transferred) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
        [
            (
                1,
                2,
                1,
                "Media/WhatsApp Images/IMG-20250601-WA0001.jpg",
                len(alice_photo),
                None,
                "image/jpeg",
                hashlib.sha256(alice_photo).hexdigest(),
            ),
            (
                2,
                4,
                1,
                "Media/WhatsApp Images/Sent/IMG-20250602-WA0002.jpg",
                len(alice_sent),
                None,
                "image/jpeg",
                hashlib.sha256(alice_sent).hexdigest(),
            ),
        ],
    )
    conn.commit()
    conn.close()

    write_contacts_csv(contacts_path, [("Alice Old", "15550101")], encoding="utf-8")
    return alice_photo


def _build_android_run2(msgstore_path: Path, contacts_path: Path) -> None:
    """Populate Run 2 Android msgstore.db where message 3 is deleted and Alice is renamed."""
    conn = create_android_msgstore(msgstore_path)
    cur = conn.cursor()
    cur.executemany(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (?, ?, ?, ?)",
        [
            (1, "15550100", "s.whatsapp.net", "15550100@s.whatsapp.net"),
            (2, "15550101", "s.whatsapp.net", "15550101@s.whatsapp.net"),
            (3, "120363000000000010", "g.us", "120363000000000010@g.us"),
        ],
    )
    cur.executemany(
        "INSERT INTO chat (_id, jid_row_id, hidden, subject, created_timestamp, sort_timestamp, group_type) "
        "VALUES (?, ?, 0, ?, ?, ?, 0)",
        [
            (1, 2, None, ts_ms(2025, 6, 1, 9, 0), ts_ms(2026, 2, 1, 15, 0)),
            (2, 3, "Weekend Crew", ts_ms(2025, 6, 1, 10, 0), ts_ms(2025, 6, 1, 10, 0)),
        ],
    )
    cur.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, sort_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, 1, 0, "LC_MSG_1", 2, ts_ms(2025, 6, 1, 9, 0), 0, "Hello from Alice 2025", 1),
            (2, 1, 0, "LC_MSG_2", 2, ts_ms(2025, 6, 1, 9, 5), 1, "Alice photo caption", 2),
            # LC_MSG_3 intentionally deleted on phone
            (4, 1, 1, "LC_MSG_4", 1, ts_ms(2025, 6, 2, 12, 0), 1, "My reply photo", 4),
            (5, 2, 0, "LC_GRP_1", 2, ts_ms(2025, 6, 1, 10, 0), 0, "Welcome to Weekend Crew", 5),
            (6, 1, 0, "LC_MSG_6", 2, ts_ms(2026, 2, 1, 15, 0), 0, "Still here in 2026", 6),
        ],
    )
    # Alice's photo row remains in DB even though phone copy was swept
    alice_photo = make_jpeg_bytes("LIFECYCLE_ALICE_2025")
    alice_sent = make_jpeg_bytes("LIFECYCLE_ALICE_SENT_2025")
    cur.executemany(
        "INSERT INTO message_media (_id, message_row_id, chat_row_id, file_path, file_size, media_name, mime_type, file_hash, transferred) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
        [
            (
                1,
                2,
                1,
                "Media/WhatsApp Images/IMG-20250601-WA0001.jpg",
                len(alice_photo),
                None,
                "image/jpeg",
                hashlib.sha256(alice_photo).hexdigest(),
            ),
            (
                2,
                4,
                1,
                "Media/WhatsApp Images/Sent/IMG-20250602-WA0002.jpg",
                len(alice_sent),
                None,
                "image/jpeg",
                hashlib.sha256(alice_sent).hexdigest(),
            ),
        ],
    )
    conn.commit()
    conn.close()

    # Rename Alice in contacts file
    write_contacts_csv(contacts_path, [("Alice Renamed", "15550101")], encoding="utf-8")


class TestE2ECrossToolLifecycleAndZip:
    def test_full_archiver_zip_sweeper_reingest_viewer_lifecycle(self, tmp_path: Path):
        wa_root = tmp_path / "phone_wa"
        out_dir = tmp_path / "archive"
        run1_db = tmp_path / "run1_msgstore.db"
        run2_db = tmp_path / "run2_msgstore.db"
        contacts_csv = tmp_path / "contacts.csv"
        zip_prepend = tmp_path / "exports" / "WhatsApp Chat with Alice.zip"
        zip_standalone = tmp_path / "exports" / "WhatsApp Chat - Carol.zip"

        _build_android_run1(wa_root, run1_db, contacts_csv)

        # ---- Run 1: Initial Android live archive ----
        run_archiver_cli(
            [
                "archive",
                "--msgstore",
                str(run1_db),
                "--wa-root",
                str(wa_root),
                "--contacts",
                str(contacts_csv),
                "--output",
                str(out_dir),
                "--preserve-deleted",
                "--link-duplicates",
            ]
        )
        assert_archive_integrity(out_dir)

        old_alice_photo = (
            out_dir
            / "Contacts"
            / "Alice Old (0015550101)"
            / "2025"
            / "Received"
            / "IMG-20250601-WA0001.jpg"
        )
        assert old_alice_photo.exists()

        # ---- Run 2a: Prepend older 2023 Android Export ZIP into live Alice chat (chat_id=1) ----
        zip_photo = make_jpeg_bytes("ZIP_ALICE_2023")
        build_export_zip(
            zip_prepend,
            "WhatsApp Chat with Alice.txt",
            [
                "14/05/2023, 10:00 - Alice: Vintage hello from 2023",
                "14/05/2023, 10:05 - Alice: IMG-20230514-WA0001.jpg (file attached)",
                "14/05/2023, 10:06 - Me: Thanks for the vintage photo!",
            ],
            {"IMG-20230514-WA0001.jpg": zip_photo},
        )
        run_archiver_cli(
            [
                "archive",
                "--import-zip",
                str(zip_prepend),
                "--me",
                "Me",
                "--merge-into",
                "15550101",
                "--date-order",
                "dmy",
                "--output",
                str(out_dir),
            ]
        )
        # Re-import same ZIP to verify idempotency (zero duplicate rows)
        run_archiver_cli(
            [
                "archive",
                "--import-zip",
                str(zip_prepend),
                "--me",
                "Me",
                "--merge-into",
                "15550101",
                "--date-order",
                "dmy",
                "--output",
                str(out_dir),
            ]
        )

        # ---- Run 2b: Standalone iOS-format Export ZIP (--no-merge) ----
        build_export_zip(
            zip_standalone,
            "_chat.txt",
            [
                "[15/06/2024, 08:30:00] Carol: Standalone archive note",
                "[15/06/2024, 08:31:00] Me: Received loud and clear",
            ],
            {},
        )
        run_archiver_cli(
            [
                "archive",
                "--import-zip",
                str(zip_standalone),
                "--me",
                "Me",
                "--no-merge",
                "--date-order",
                "dmy",
                "--output",
                str(out_dir),
            ]
        )

        preserved_db = out_dir / "Whatsapp Databases" / "preserved_messages.db"
        conn_p = sqlite3.connect(str(preserved_db))
        zip_count_alice = conn_p.execute(
            "SELECT COUNT(*) FROM preserved_messages WHERE chat_id = '15550101' AND text_body = 'Vintage hello from 2023'"
        ).fetchone()[0]
        conn_p.close()
        assert zip_count_alice == 1, f"Expected idempotent single row, got {zip_count_alice}"

        # ---- Run 3: Sweeper safety handshake & simulated sweep on phone Media/ ----
        sweeper_cfg = SweeperConfig(
            archive_dir=str(out_dir),
            dry_run=False,
            log_path=None,
            device=None,
            android_user_id=0,
            older_than=None,
            keep_last=None,
            target_free_bytes=None,
            sort_by="oldest",
            min_file_size_bytes=None,
            include_types=frozenset(DEFAULT_INCLUDE_TYPES),
            protect_starred=True,
            exclude_sent=False,
            sweep_preserved=False,
            chat=ChatTarget(jid="15550101@s.whatsapp.net", name="Alice Old", sweep_shared=False),
        )
        arc_conn = sqlite3.connect(str(out_dir / ".wa_media_archiver.db"))
        arc_conn.row_factory = sqlite3.Row
        msg_conn = sqlite3.connect(str(out_dir / "Whatsapp Databases" / "msgstore.db"))
        msg_conn.row_factory = sqlite3.Row
        try:
            identities = validate_safety_handshake(sweeper_cfg, arc_conn, msg_conn)
        finally:
            arc_conn.close()
            msg_conn.close()
        assert identities is not None

        # Simulate swept archived file removed from phone while unarchived file stays
        (wa_root / "Media" / "WhatsApp Images" / "IMG-20250601-WA0001.jpg").unlink()
        assert (wa_root / "Media" / "WhatsApp Images" / "IMG-UNARCHIVED-9999.jpg").exists()

        # ---- Run 4: Android re-ingest after deletion, contact rename, and sweep ----
        _build_android_run2(run2_db, contacts_csv)
        run_archiver_cli(
            [
                "archive",
                "--msgstore",
                str(run2_db),
                "--wa-root",
                str(wa_root),
                "--contacts",
                str(contacts_csv),
                "--output",
                str(out_dir),
                "--preserve-deleted",
                "--link-duplicates",
            ]
        )
        assert_archive_integrity(out_dir)

        # Contact folder must have been renamed in place (old folder gone, new folder present)
        assert not (out_dir / "Contacts" / "Alice Old (0015550101)").exists()
        renamed_alice_photo = (
            out_dir
            / "Contacts"
            / "Alice Renamed (0015550101)"
            / "2025"
            / "Received"
            / "IMG-20250601-WA0001.jpg"
        )
        assert renamed_alice_photo.exists()

        # Deleted message 3 must be captured alongside 2023 ZIP prepended messages
        conn_p = sqlite3.connect(str(preserved_db))
        texts_chat1 = {
            r[0]
            for r in conn_p.execute(
                "SELECT text_body FROM preserved_messages WHERE chat_id = '15550101'"
            ).fetchall()
        }
        conn_p.close()
        assert "Message Alice will delete later" in texts_chat1
        assert "Vintage hello from 2023" in texts_chat1

        # Swept file must NOT be falsely reported as missing
        missing_csv = out_dir / "missing_media_report.csv"
        if missing_csv.exists():
            with open(missing_csv, encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            swept_missing = [r for r in rows if "IMG-20250601-WA0001.jpg" in r.get("file_path", "")]
            assert swept_missing == [], f"Swept file falsely flagged missing: {swept_missing}"

        # ---- Run 5: Viewer API verification ----
        with patch.dict("os.environ", {"WAB_DISABLE_STARTUP_RESCAN": "1"}):
            client = make_viewer_client(out_dir)

        chats_resp = client.get("/api/chats")
        assert chats_resp.status_code == 200
        chats = chats_resp.get_json()
        assert any(str(c.get("id")) == "15550101" for c in chats), f"Chats: {chats}"
        assert any(c.get("is_preserved_only") for c in chats), f"Chats: {chats}"

        msgs_resp = client.get("/api/messages?chat_id=15550101&chat_type=contact&limit=100")
        assert msgs_resp.status_code == 200
        msgs = msgs_resp.get_json()
        msg_texts = [m.get("text_body", "") for m in msgs]
        assert "Vintage hello from 2023" in msg_texts
        assert "Message Alice will delete later" in msg_texts
        assert "Still here in 2026" in msg_texts

        # /api/messages returns newest-first: 2026 live < 2025 deleted < 2023 ZIP
        idx_2023 = msg_texts.index("Vintage hello from 2023")
        idx_2025 = msg_texts.index("Message Alice will delete later")
        idx_2026 = msg_texts.index("Still here in 2026")
        assert idx_2026 < idx_2025 < idx_2023

        # Search hits across live + preserved/ZIP domains
        search_resp = client.get("/api/search?q=Vintage")
        assert search_resp.status_code == 200
        search_hits = search_resp.get_json()
        assert len(search_hits) >= 1
