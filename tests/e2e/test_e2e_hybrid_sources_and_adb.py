"""E2E Flow 4: Hybrid multi-root Syncthing conflicts, --since backfill & --archive-orphans.

Exercises:
1. Run 1: Multiple --wa-root directories (Root A has zero-byte/truncated Syncthing conflict
   files; Root B has intact copies + older media outside --since) with --since cutoff.
   Verifies source_conflicts_report.csv, largest-wins resolution, and --since filtering.
2. Run 2: Drop --since and enable --archive-orphans (with unreferenced media present in
   Root B). Verifies older referenced media is backfilled, unreferenced media moves to
   _Orphaned/, and .wa_media_archiver.db contains zero _Orphaned/ entries.
3. ADB staging resume check: verifies adb_pull_state disk-verified skip logic via
   _is_done_path_valid (truncated and missing staged files re-queued, intact file skipped).
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

from wab_archiver import adb_extractor

from ._builders import (
    assert_archive_integrity,
    create_android_msgstore,
    make_jpeg_bytes,
    run_archiver_cli,
    ts_ms,
    write_contacts_csv,
)


class TestE2EHybridSourcesAndADB:
    def test_multi_root_conflict_resolution_since_backfill_and_orphans(self, tmp_path: Path):
        root_a = tmp_path / "syncthing_a"
        root_b = tmp_path / "syncthing_b"
        img_a = root_a / "Media" / "WhatsApp Images"
        img_b = root_b / "Media" / "WhatsApp Images"
        img_a.mkdir(parents=True)
        img_b.mkdir(parents=True)

        out_dir = tmp_path / "archive"
        msgstore = tmp_path / "msgstore.db"
        contacts = tmp_path / "contacts.csv"
        write_contacts_csv(contacts, [("Alice", "15550101")], encoding="utf-8")

        recent_photo = make_jpeg_bytes("RECENT_INTACT_LARGE_PAYLOAD_2026")
        old_photo = make_jpeg_bytes("OLD_BACKFILL_2024")
        orphan_photo = make_jpeg_bytes("UNREFERENCED_ORPHAN_MEDIA")

        # Root A has zero-byte truncated copy (skipped silently); Root B has intact copy
        # Also place two non-empty different-sized copies to trigger source_conflicts_report.csv
        (img_a / "IMG-RECENT.jpg").write_bytes(recent_photo[:16])
        (img_b / "IMG-RECENT.jpg").write_bytes(recent_photo)
        # Older referenced media only in Root B (outside Run 1 --since window)
        (img_b / "IMG-OLD.jpg").write_bytes(old_photo)
        # Unreferenced orphan media in Root B
        (img_b / "IMG-ORPHAN.jpg").write_bytes(orphan_photo)

        conn = create_android_msgstore(msgstore)
        cur = conn.cursor()
        cur.executemany(
            "INSERT INTO jid (_id, user, server, raw_string) VALUES (?, ?, ?, ?)",
            [
                (1, "15550100", "s.whatsapp.net", "15550100@s.whatsapp.net"),
                (2, "15550101", "s.whatsapp.net", "15550101@s.whatsapp.net"),
            ],
        )
        cur.execute(
            "INSERT INTO chat (_id, jid_row_id, hidden, subject, created_timestamp, sort_timestamp, group_type) "
            "VALUES (1, 2, 0, NULL, ?, ?, 0)",
            (ts_ms(2024, 1, 10, 9, 0), ts_ms(2026, 1, 15, 12, 0)),
        )
        cur.executemany(
            "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, sort_id) "
            "VALUES (?, 1, 0, ?, 2, ?, 1, ?, ?)",
            [
                (1, "HYB_OLD", ts_ms(2024, 1, 10, 9, 0), "Old 2024 photo", 1),
                (2, "HYB_REC", ts_ms(2026, 1, 15, 12, 0), "Recent 2026 photo", 2),
            ],
        )
        cur.executemany(
            "INSERT INTO message_media (_id, message_row_id, chat_row_id, file_path, file_size, media_name, mime_type, file_hash, transferred) "
            "VALUES (?, ?, 1, ?, ?, NULL, 'image/jpeg', ?, 1)",
            [
                (
                    1,
                    1,
                    "Media/WhatsApp Images/IMG-OLD.jpg",
                    len(old_photo),
                    hashlib.sha256(old_photo).hexdigest(),
                ),
                (
                    2,
                    2,
                    "Media/WhatsApp Images/IMG-RECENT.jpg",
                    len(recent_photo),
                    hashlib.sha256(recent_photo).hexdigest(),
                ),
            ],
        )
        conn.commit()
        conn.close()

        # ---- Run 1: --since 2025-01-01 across two roots (largest wins over zero-byte) ----
        run_archiver_cli(
            [
                "archive",
                "--msgstore",
                str(msgstore),
                "--wa-root",
                str(root_a),
                "--wa-root",
                str(root_b),
                "--contacts",
                str(contacts),
                "--since",
                "2025-01-01",
                "--output",
                str(out_dir),
            ]
        )
        assert_archive_integrity(out_dir)

        rec_out = (
            out_dir / "Contacts" / "Alice (0015550101)" / "2026" / "Received" / "IMG-RECENT.jpg"
        )
        old_out = out_dir / "Contacts" / "Alice (0015550101)" / "2024" / "Received" / "IMG-OLD.jpg"
        assert rec_out.exists()
        assert rec_out.read_bytes() == recent_photo
        assert not old_out.exists()

        # Conflict report should record Root A zero-byte vs Root B intact file
        conflict_csv = out_dir / "source_conflicts_report.csv"
        assert conflict_csv.exists()
        assert "IMG-RECENT.jpg" in conflict_csv.read_text(encoding="utf-8")

        # ---- Run 2: Drop --since and enable --archive-orphans ----
        run_archiver_cli(
            [
                "archive",
                "--msgstore",
                str(msgstore),
                "--wa-root",
                str(root_a),
                "--wa-root",
                str(root_b),
                "--contacts",
                str(contacts),
                "--archive-orphans",
                "--output",
                str(out_dir),
            ]
        )
        assert_archive_integrity(out_dir)
        assert old_out.exists()
        assert old_out.read_bytes() == old_photo

        orphan_files = list((out_dir / "_Orphaned").rglob("IMG-ORPHAN.jpg"))
        assert len(orphan_files) == 1

        # Orphaned media must NEVER be recorded in .wa_media_archiver.db
        arc_conn = sqlite3.connect(str(out_dir / ".wa_media_archiver.db"))
        orphan_rows = arc_conn.execute(
            "SELECT COUNT(*) FROM archive_copies WHERE archive_path LIKE '%_Orphaned%'"
        ).fetchone()[0]
        arc_conn.close()
        assert orphan_rows == 0

    def test_adb_staging_resume_validates_done_entries_on_disk(self, tmp_path: Path):
        staging = tmp_path / "adb_staging"
        media_dir = staging / "Media" / "WhatsApp Images"
        media_dir.mkdir(parents=True)

        intact_data = make_jpeg_bytes("ADB_INTACT")
        trunc_data = make_jpeg_bytes("ADB_TRUNCATED_FULL_SIZE")

        intact_path = media_dir / "IMG-INTACT.jpg"
        trunc_path = media_dir / "IMG-TRUNC.jpg"
        missing_path = media_dir / "IMG-MISSING.jpg"

        intact_path.write_bytes(intact_data)
        trunc_path.write_bytes(trunc_data[:8])  # Simulated partial/corrupted pull

        wa_media_root = "/sdcard/Android/media/com.whatsapp/WhatsApp/Media"
        assert (
            adb_extractor._is_done_path_valid(
                f"{wa_media_root}/WhatsApp Images/IMG-INTACT.jpg",
                len(intact_data),
                wa_media_root,
                str(staging),
            )
            is True
        )
        assert (
            adb_extractor._is_done_path_valid(
                f"{wa_media_root}/WhatsApp Images/IMG-TRUNC.jpg",
                len(trunc_data),
                wa_media_root,
                str(staging),
            )
            is False
        )
        assert (
            adb_extractor._is_done_path_valid(
                f"{wa_media_root}/WhatsApp Images/IMG-MISSING.jpg",
                100,
                wa_media_root,
                str(staging),
            )
            is False
        )
