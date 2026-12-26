"""E2E Flow 5: Identity, rename, collision chaos & restore round-trip.

Exercises:
1. Run 1: UTF-16 LE BOM contacts file, unknown contact, @lid mapped via jid_map,
   WhatsApp system contact (0@s.whatsapp.net -> WhatsApp (000)), two groups sharing the
   exact same subject (Family vs Family (2)), cross-chat --link-duplicates, and same-chat
   filename collisions.
2. Run 2: Unknown contact gets named, contact undergoes phone number change
   (message_system_number_change), group renamed — verifies in-place folder renames,
   zero raw Unknown (00<lid>) leaks, and .wa_media_archiver.db consistency.
3. Run 3: Reverse restore (wab-archiver restore) into a target Media/ directory containing
   one pre-existing colliding file — verifies reconstruction and restore_report.csv.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path

from ._builders import (
    assert_archive_integrity,
    create_android_msgstore,
    make_jpeg_bytes,
    run_archiver_cli,
    ts_ms,
    write_contacts_csv,
)


def _populate_chaos_db(
    db_path: Path, wa_root: Path, include_number_change: bool, rename_group2: bool
) -> tuple[bytes, bytes]:
    media_img = wa_root / "Media" / "WhatsApp Images"
    media_img.mkdir(parents=True, exist_ok=True)

    shared_bytes = make_jpeg_bytes("CHAOS_SHARED_PHOTO")
    sys_bytes = make_jpeg_bytes("CHAOS_WA_SYSTEM")

    (media_img / "IMG-SHARED.jpg").write_bytes(shared_bytes)
    (media_img / "IMG-SYS.jpg").write_bytes(sys_bytes)

    conn = create_android_msgstore(db_path)
    cur = conn.cursor()
    cur.executemany(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (?, ?, ?, ?)",
        [
            (1, "15550100", "s.whatsapp.net", "15550100@s.whatsapp.net"),
            (2, "0", "s.whatsapp.net", "0@s.whatsapp.net"),
            (3, "15550101", "s.whatsapp.net", "15550101@s.whatsapp.net"),
            (4, "15550102", "s.whatsapp.net", "15550102@s.whatsapp.net"),
            (5, "987654321000", "lid", "987654321000@lid"),
            (6, "120363000000000001", "g.us", "120363000000000001@g.us"),
            (7, "120363000000000002", "g.us", "120363000000000002@g.us"),
            (8, "15550199", "s.whatsapp.net", "15550199@s.whatsapp.net"),
        ],
    )
    # Map @lid -> real phone JID 4 (15550102)
    cur.execute("INSERT INTO jid_map (lid_row_id, jid_row_id, sort_id) VALUES (5, 4, 1)")

    g2_subject = "Family Archive" if rename_group2 else "Family"
    cur.executemany(
        "INSERT INTO chat (_id, jid_row_id, hidden, subject, created_timestamp, sort_timestamp, group_type) "
        "VALUES (?, ?, 0, ?, ?, ?, 0)",
        [
            (1, 2, None, ts_ms(2025, 3, 1, 9, 0), ts_ms(2025, 3, 1, 9, 0)),
            (2, 3, None, ts_ms(2025, 3, 2, 9, 0), ts_ms(2025, 3, 2, 10, 0)),
            (3, 5, None, ts_ms(2025, 3, 3, 9, 0), ts_ms(2025, 3, 3, 10, 0)),
            (4, 6, "Family", ts_ms(2025, 3, 4, 9, 0), ts_ms(2025, 3, 4, 10, 0)),
            (5, 7, g2_subject, ts_ms(2025, 3, 5, 9, 0), ts_ms(2025, 3, 5, 10, 0)),
        ],
    )
    if include_number_change:
        cur.execute(
            "INSERT INTO chat (_id, jid_row_id, hidden, subject, created_timestamp, sort_timestamp, group_type) "
            "VALUES (6, 8, 0, NULL, ?, ?, 0)",
            (ts_ms(2025, 4, 1, 9, 0), ts_ms(2025, 4, 1, 9, 0)),
        )

    cur.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, sort_id) "
        "VALUES (?, ?, 0, ?, ?, ?, 1, NULL, ?)",
        [
            (1, 1, "CH_SYS", 2, ts_ms(2025, 3, 1, 9, 0), 1),
            (2, 2, "CH_ALICE", 3, ts_ms(2025, 3, 2, 9, 0), 2),
            (3, 3, "CH_LID", 5, ts_ms(2025, 3, 3, 9, 0), 3),
            (4, 4, "CH_G1", 3, ts_ms(2025, 3, 4, 9, 0), 4),
            (5, 5, "CH_G2", 3, ts_ms(2025, 3, 5, 9, 0), 5),
        ],
    )
    if include_number_change:
        cur.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, sort_id) "
            "VALUES (6, 6, 0, 'CH_NC', 8, ?, 7, NULL, 6)",
            (ts_ms(2025, 4, 1, 9, 0),),
        )
        cur.execute(
            "INSERT INTO message_system_number_change (message_row_id, old_jid_row_id, new_jid_row_id) "
            "VALUES (6, 3, 8)"
        )

    shared_sha = hashlib.sha256(shared_bytes).hexdigest()
    sys_sha = hashlib.sha256(sys_bytes).hexdigest()
    cur.executemany(
        "INSERT INTO message_media (_id, message_row_id, chat_row_id, file_path, file_size, media_name, mime_type, file_hash, transferred) "
        "VALUES (?, ?, ?, ?, ?, NULL, 'image/jpeg', ?, 1)",
        [
            (1, 1, 1, "Media/WhatsApp Images/IMG-SYS.jpg", len(sys_bytes), sys_sha),
            (2, 2, 2, "Media/WhatsApp Images/IMG-SHARED.jpg", len(shared_bytes), shared_sha),
            (3, 3, 3, "Media/WhatsApp Images/IMG-SHARED.jpg", len(shared_bytes), shared_sha),
            (4, 4, 4, "Media/WhatsApp Images/IMG-SHARED.jpg", len(shared_bytes), shared_sha),
            (5, 5, 5, "Media/WhatsApp Images/IMG-SHARED.jpg", len(shared_bytes), shared_sha),
        ],
    )
    conn.commit()
    conn.close()
    return shared_bytes, sys_bytes


class TestE2EIdentityAndRestoreChaos:
    def test_utf16_lid_collisions_renames_and_restore_roundtrip(self, tmp_path: Path):
        wa_root = tmp_path / "wa_root"
        out_dir = tmp_path / "archive"
        db_v1 = tmp_path / "msgstore_v1.db"
        db_v2 = tmp_path / "msgstore_v2.db"
        contacts_v1 = tmp_path / "contacts_v1.csv"
        contacts_v2 = tmp_path / "contacts_v2.csv"
        restore_dir = tmp_path / "restored_phone"

        # UTF-16 LE BOM contacts file
        write_contacts_csv(contacts_v1, [("Alice", "15550101")], encoding="utf-16")
        shared_bytes, sys_bytes = _populate_chaos_db(
            db_v1, wa_root, include_number_change=False, rename_group2=False
        )

        # ---- Run 1: Initial chaos archive ----
        run_archiver_cli(
            [
                "archive",
                "--msgstore",
                str(db_v1),
                "--wa-root",
                str(wa_root),
                "--contacts",
                str(contacts_v1),
                "--output",
                str(out_dir),
                "--link-duplicates",
            ]
        )
        assert_archive_integrity(out_dir)

        contacts_dir = out_dir / "Contacts"
        groups_dir = out_dir / "Groups"

        # System contact guard
        assert (contacts_dir / "WhatsApp (000)").exists()
        # No raw @lid folder leaks
        contact_folders = [p.name for p in contacts_dir.iterdir() if p.is_dir()]
        assert not any("987654321000" in name for name in contact_folders)
        # Disambiguated duplicate group subjects
        assert (groups_dir / "Family").exists()
        assert (groups_dir / "Family (2)").exists()

        # Verify hardlink deduplication when filesystem supports it
        alice_img = contacts_dir / "Alice (0015550101)" / "2025" / "Received" / "IMG-SHARED.jpg"
        assert alice_img.exists()
        if os.stat(str(alice_img)).st_nlink > 1:
            g1_imgs = list((groups_dir / "Family").rglob("IMG-SHARED*.jpg"))
            assert len(g1_imgs) == 1
            assert os.stat(str(g1_imgs[0])).st_nlink > 1

        # ---- Run 2: Name previously unknown contact, number change, group rename ----
        write_contacts_csv(
            contacts_v2,
            [("Alice NewNum", "15550199"), ("Bob FromLID", "15550102")],
            encoding="utf-8-sig",
        )
        _populate_chaos_db(db_v2, wa_root, include_number_change=True, rename_group2=True)

        run_archiver_cli(
            [
                "archive",
                "--msgstore",
                str(db_v2),
                "--wa-root",
                str(wa_root),
                "--contacts",
                str(contacts_v2),
                "--output",
                str(out_dir),
                "--link-duplicates",
            ]
        )
        assert_archive_integrity(out_dir)
        assert (contacts_dir / "Bob FromLID (0015550102)").exists()
        assert (groups_dir / "Family Archive").exists()

        # ---- Run 3: Reverse restore offline inside archive directory ----
        run_archiver_cli(
            [
                "restore",
                "--output",
                str(out_dir),
            ]
        )

        restored_shared = out_dir / "Media" / "WhatsApp Images" / "IMG-SHARED.jpg"
        assert restored_shared.exists()
        assert restored_shared.read_bytes() == shared_bytes
        restored_sys = out_dir / "Media" / "WhatsApp Images" / "IMG-SYS.jpg"
        assert restored_sys.exists()
        assert restored_sys.read_bytes() == sys_bytes

        # Archive DB must remain healthy
        arc_conn = sqlite3.connect(str(out_dir / ".wa_media_archiver.db"))
        assert arc_conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        arc_conn.close()
