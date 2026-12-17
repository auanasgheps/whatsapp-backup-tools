"""Unit and integration tests for wab_archiver.orphan_archiver."""

from __future__ import annotations

import csv
import hashlib
import logging
import os
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import wab_archiver.archive_db as arc
import wab_archiver.main as archiver_main
import wab_archiver.orphan_archiver as orphan_archiver


def _make_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    return logger


def _create_mock_msgstore(db_path: Path, media_paths: list[str], ext_paths: list[str]) -> None:
    """Create a minimal mock Android msgstore.db with message_media and extended_media_data."""
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE message_media (
            message_row_id INTEGER NOT NULL PRIMARY KEY,
            chat_row_id INTEGER,
            file_path TEXT,
            mime_type TEXT,
            message_url TEXT,
            media_name TEXT
        )
        """
    )
    for idx, fp in enumerate(media_paths, 1):
        conn.execute(
            "INSERT INTO message_media (message_row_id, chat_row_id, file_path) VALUES (?, 1, ?)",
            (idx, fp),
        )
    if ext_paths:
        conn.execute(
            """
            CREATE TABLE extended_media_data (
                row_id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_path TEXT,
                mime_type TEXT,
                external_url TEXT
            )
            """
        )
        for fp in ext_paths:
            conn.execute("INSERT INTO extended_media_data (file_path) VALUES (?)", (fp,))
    conn.commit()
    conn.close()


def _write_file(path: Path, data: bytes, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


class TestFilterRules:
    def test_ignores_dot_dirs_profile_photos_stickers_and_junk_files(self, tmp_path):
        wa_root = tmp_path / "WhatsApp"
        media = wa_root / "Media"

        # Ignored directories
        _write_file(media / ".Links" / "link_thumb.jpg", b"junk1")
        _write_file(media / ".Statuses" / "status.mp4", b"junk2")
        _write_file(media / ".Shared" / "shared.bin", b"junk3")
        _write_file(media / ".thumbs" / "thumb.jpg", b"junk4")
        _write_file(media / "WhatsApp Profile Photos" / "profile.jpg", b"junk5")
        _write_file(media / "WhatsApp Business Profile Photos" / "biz_profile.jpg", b"junk6")
        _write_file(media / "WhatsApp Stickers" / "STK-1.webp", b"junk7")
        _write_file(media / "WhatsApp Business Stickers" / "STK-2.webp", b"junk8")
        _write_file(media / "WhatsApp Backup Excluded Stickers" / "STK-3.webp", b"junk9")

        # Ignored files inside valid folders
        _write_file(media / "WhatsApp Images" / ".nomedia", b"x")
        _write_file(media / "WhatsApp Images" / ".DS_Store", b"x")
        _write_file(media / "WhatsApp Images" / "Thumbs.db", b"x")
        _write_file(media / "WhatsApp Images" / "desktop.ini", b"x")
        _write_file(media / "WhatsApp Images" / "._IMG-1.jpg", b"x")
        _write_file(media / "WhatsApp Images" / "IMG-1.jpg.mcrypt1", b"x")
        _write_file(media / "WhatsApp Images" / "msgstore.db.crypt15", b"x")
        _write_file(media / "WhatsApp Images" / "upload.tmp", b"x")
        _write_file(media / "WhatsApp Images" / "download.part", b"x")
        _write_file(media / "WhatsApp Images" / "empty.jpg", b"")

        # Valid orphans
        _write_file(media / "WhatsApp Images" / "IMG-ORPHAN.jpg", b"img_bytes")
        _write_file(media / "WhatsApp Images" / "Sent" / "IMG-SENT.jpg", b"sent_bytes")
        _write_file(media / "WhatsApp Documents" / "doc.pdf", b"pdf_bytes")
        _write_file(media / "WhatsApp Business Images" / "BIZ-1.jpg", b"biz_bytes")

        logger = _make_logger("test_filters")
        candidates = orphan_archiver.scan_orphan_candidates([str(wa_root)], set(), set(), logger)
        rels = [c.rel_under_media for c in candidates]
        assert rels == [
            "WhatsApp Business Images/BIZ-1.jpg",
            "WhatsApp Documents/doc.pdf",
            "WhatsApp Images/IMG-ORPHAN.jpg",
            "WhatsApp Images/Sent/IMG-SENT.jpg",
        ]

    def test_skips_symlinks_and_rejects_path_traversal(self, tmp_path, monkeypatch):
        wa_root = tmp_path / "WhatsApp"
        output = tmp_path / "Archive"
        output.mkdir()
        db_path = tmp_path / "msgstore.db"
        _create_mock_msgstore(db_path, [], [])

        symlink_target = _write_file(
            wa_root / "Media" / "WhatsApp Images" / "SYMLINK.jpg", b"secret"
        )
        regular = _write_file(wa_root / "Media" / "WhatsApp Images" / "REAL.jpg", b"real")

        real_islink = os.path.islink

        def _fake_islink(p):
            if os.path.basename(str(p)) == "SYMLINK.jpg":
                return True
            return real_islink(p)

        monkeypatch.setattr(os.path, "islink", _fake_islink)
        logger = _make_logger("test_symlinks")
        candidates = orphan_archiver.scan_orphan_candidates([str(wa_root)], set(), set(), logger)
        assert [c.source_path for c in candidates] == [str(regular)]
        assert symlink_target.exists()

        # Verify traversal candidate outside _Orphaned/ is rejected
        bad_cand = orphan_archiver.OrphanCandidate(
            rel_media_path="Media/../outside.jpg",
            rel_under_media="../outside.jpg",
            category="..",
            source_path=str(regular),
            size_bytes=4,
            mtime=1700000000.0,
        )
        monkeypatch.setattr(
            orphan_archiver,
            "scan_orphan_candidates",
            lambda *_args, **_kwargs: [bad_cand],
        )
        arc_conn = arc.open_archive_db(str(output))
        msg_conn = sqlite3.connect(str(db_path))
        res = orphan_archiver.archive_orphans(
            msg_conn.cursor(), arc_conn, [str(wa_root)], str(output), logger, False, False, {}, None
        )
        msg_conn.close()
        arc_conn.close()
        assert res.copied == 0
        assert res.warnings == 1
        assert res.report_rows[0]["status"] == "error"
        assert not (output / "outside.jpg").exists()

    def test_normalizes_whatsapp_prefixed_media_paths(self):
        assert (
            orphan_archiver._normalize_rel_path("WhatsApp/Media/WhatsApp Images/IMG-1.jpg")
            == "media/whatsapp images/img-1.jpg"
        )
        assert (
            orphan_archiver._normalize_rel_path(
                "WhatsApp Business\\Media\\WhatsApp Business Images\\BIZ-1.jpg"
            )
            == "media/whatsapp business images/biz-1.jpg"
        )


class TestReferenceAndArchiveExclusion:
    def test_excludes_db_referenced_and_disk_verified_archived_files(self, tmp_path):
        wa_root = tmp_path / "WhatsApp"
        output = tmp_path / "Archive"
        output.mkdir()
        db_path = tmp_path / "msgstore.db"

        # Referenced in message_media and extended_media_data
        _write_file(wa_root / "Media" / "WhatsApp Images" / "active.jpg", b"active")
        _write_file(wa_root / "Media" / "WhatsApp Video" / "ext.mp4", b"ext")
        # Not in msgstore.db, but already archived on disk in Contacts/
        _write_file(wa_root / "Media" / "WhatsApp Images" / "prev_archived.jpg", b"prev")
        # Not in msgstore.db, in archive_copies but missing on disk -> should be recovered as orphan!
        _write_file(wa_root / "Media" / "WhatsApp Images" / "deleted_arc.jpg", b"recover_me")
        # True orphan
        _write_file(wa_root / "Media" / "WhatsApp Documents" / "orphan.pdf", b"orphan")

        _create_mock_msgstore(
            db_path,
            ["Media/WhatsApp Images/active.jpg"],
            ["Media/WhatsApp Video/ext.mp4"],
        )

        arc_conn = arc.open_archive_db(str(output))
        cur = arc_conn.cursor()
        prev_dest = (
            output / "Contacts" / "Alice (+15550101)" / "2024" / "Received" / "prev_archived.jpg"
        )
        _write_file(prev_dest, b"prev")
        arc.record_file_archived(
            cur,
            "Media/WhatsApp Images/prev_archived.jpg",
            hashlib.md5(b"prev").digest(),
            "Contacts/Alice (+15550101)/2024/Received/prev_archived.jpg",
            4,
            0,
            1700000000000,
        )
        arc.record_file_archived(
            cur,
            "Media/WhatsApp Images/deleted_arc.jpg",
            hashlib.md5(b"recover_me").digest(),
            "Contacts/Alice (+15550101)/2024/Received/deleted_arc.jpg",
            10,
            0,
            1700000000000,
        )
        arc_conn.commit()

        msg_conn = sqlite3.connect(str(db_path))
        logger = _make_logger("test_refs")
        result = orphan_archiver.archive_orphans(
            msg_conn.cursor(),
            arc_conn,
            [str(wa_root)],
            str(output),
            logger,
            False,
            False,
            {},
            None,
        )
        msg_conn.close()
        arc_conn.close()

        assert result.copied == 2
        assert (output / "_Orphaned" / "WhatsApp Documents" / "orphan.pdf").is_file()
        assert (output / "_Orphaned" / "WhatsApp Images" / "deleted_arc.jpg").is_file()
        assert not (output / "_Orphaned" / "WhatsApp Images" / "active.jpg").exists()
        assert not (output / "_Orphaned" / "WhatsApp Video" / "ext.mp4").exists()
        assert not (output / "_Orphaned" / "WhatsApp Images" / "prev_archived.jpg").exists()


class TestArchivalBehaviorAndDeduplication:
    def test_preserves_mtime_and_does_not_write_to_archive_db(self, tmp_path):
        wa_root = tmp_path / "WhatsApp"
        output = tmp_path / "Archive"
        output.mkdir()
        db_path = tmp_path / "msgstore.db"
        _create_mock_msgstore(db_path, [], [])

        fixed_mtime = 1650000000.0
        _write_file(
            wa_root / "Media" / "WhatsApp Images" / "Sent" / "IMG-OLD.jpg",
            b"old_photo_data",
            mtime=fixed_mtime,
        )

        arc_conn = arc.open_archive_db(str(output))
        msg_conn = sqlite3.connect(str(db_path))
        logger = _make_logger("test_mtime_db")

        result = orphan_archiver.archive_orphans(
            msg_conn.cursor(),
            arc_conn,
            [str(wa_root)],
            str(output),
            logger,
            False,
            False,
            {},
            None,
        )

        dest = output / "_Orphaned" / "WhatsApp Images" / "Sent" / "IMG-OLD.jpg"
        assert dest.is_file()
        assert abs(dest.stat().st_mtime - fixed_mtime) < 2.0
        assert result.copied == 1

        # Verify .wa_media_archiver.db has zero rows in files and archive_copies
        assert arc_conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0
        assert arc_conn.execute("SELECT COUNT(*) FROM archive_copies").fetchone()[0] == 0

        msg_conn.close()
        arc_conn.close()

    def test_option_a_hardlinks_content_duplicates_when_enabled(self, tmp_path):
        wa_root = tmp_path / "WhatsApp"
        output = tmp_path / "Archive"
        output.mkdir()
        db_path = tmp_path / "msgstore.db"
        _create_mock_msgstore(db_path, [], [])

        shared_bytes = b"identical_media_payload_12345"
        shared_md5 = hashlib.md5(shared_bytes).digest()
        canonical_file = output / "Contacts" / "Bob (+15550102)" / "2024" / "Received" / "IMG-1.jpg"
        _write_file(canonical_file, shared_bytes)

        _write_file(wa_root / "Media" / "WhatsApp Images" / "ORPHAN-DUP.jpg", shared_bytes)

        arc_conn = arc.open_archive_db(str(output))
        msg_conn = sqlite3.connect(str(db_path))
        logger = _make_logger("test_hardlink")
        hash_to_canonical = {shared_md5: str(canonical_file)}

        result = orphan_archiver.archive_orphans(
            msg_conn.cursor(),
            arc_conn,
            [str(wa_root)],
            str(output),
            logger,
            False,
            True,
            hash_to_canonical,
            None,
        )
        msg_conn.close()
        arc_conn.close()

        orphan_dest = output / "_Orphaned" / "WhatsApp Images" / "ORPHAN-DUP.jpg"
        assert orphan_dest.is_file()
        assert result.hardlinked == 1
        assert result.copied == 0
        assert os.stat(orphan_dest).st_ino == os.stat(canonical_file).st_ino

    def test_idempotency_and_collision_suffixing(self, tmp_path):
        wa_root = tmp_path / "WhatsApp"
        output = tmp_path / "Archive"
        output.mkdir()
        db_path = tmp_path / "msgstore.db"
        _create_mock_msgstore(db_path, [], [])

        src = _write_file(wa_root / "Media" / "WhatsApp Images" / "IMG-1.jpg", b"version_one")

        arc_conn = arc.open_archive_db(str(output))
        msg_conn = sqlite3.connect(str(db_path))
        logger = _make_logger("test_idempotent")

        r1 = orphan_archiver.archive_orphans(
            msg_conn.cursor(), arc_conn, [str(wa_root)], str(output), logger, False, False, {}, None
        )
        assert r1.copied == 1

        # Second run with identical content -> skipped_existing
        r2 = orphan_archiver.archive_orphans(
            msg_conn.cursor(), arc_conn, [str(wa_root)], str(output), logger, False, False, {}, None
        )
        assert r2.copied == 0
        assert r2.skipped_existing == 1
        assert r2.report_rows[0]["status"] == "skipped_existing"

        # Modify source content with same filename -> _1 suffix
        _write_file(src, b"version_two_different")
        r3 = orphan_archiver.archive_orphans(
            msg_conn.cursor(), arc_conn, [str(wa_root)], str(output), logger, False, False, {}, None
        )
        assert r3.copied == 1
        assert (
            output / "_Orphaned" / "WhatsApp Images" / "IMG-1_1.jpg"
        ).read_bytes() == b"version_two_different"

        # Re-running with version_two_different should match _1 and report exact _1 archive_path
        r4 = orphan_archiver.archive_orphans(
            msg_conn.cursor(), arc_conn, [str(wa_root)], str(output), logger, False, False, {}, None
        )
        assert r4.skipped_existing == 1
        assert r4.report_rows[0]["archive_path"] == "_Orphaned/WhatsApp Images/IMG-1_1.jpg"

        msg_conn.close()
        arc_conn.close()

    def test_dry_run_skips_previously_archived_files_in_archive_db(self, tmp_path):
        wa_root = tmp_path / "WhatsApp"
        output = tmp_path / "Archive"
        output.mkdir()
        db_path = tmp_path / "msgstore.db"
        _create_mock_msgstore(db_path, [], [])

        _write_file(wa_root / "Media" / "WhatsApp Images" / "prev.jpg", b"prev")
        _write_file(wa_root / "Media" / "WhatsApp Images" / "orphan.jpg", b"orphan")

        arc_conn = arc.open_archive_db(str(output))
        prev_dest = output / "Contacts" / "Alice (+15550101)" / "2024" / "Received" / "prev.jpg"
        _write_file(prev_dest, b"prev")
        arc.record_file_archived(
            arc_conn.cursor(),
            "Media/WhatsApp Images/prev.jpg",
            hashlib.md5(b"prev").digest(),
            "Contacts/Alice (+15550101)/2024/Received/prev.jpg",
            4,
            0,
            1700000000000,
        )
        arc_conn.commit()

        msg_conn = sqlite3.connect(str(db_path))
        logger = _make_logger("test_dry_prev")
        res = orphan_archiver.archive_orphans(
            msg_conn.cursor(), arc_conn, [str(wa_root)], str(output), logger, True, False, {}, None
        )
        msg_conn.close()
        arc_conn.close()

        assert res.copied == 1
        assert [r["original_path"] for r in res.report_rows] == ["Media/WhatsApp Images/orphan.jpg"]

    def test_multi_root_largest_wins_and_dry_run_and_csv_report(self, tmp_path):
        root1 = tmp_path / "Root1"
        root2 = tmp_path / "Root2"
        output = tmp_path / "Archive"
        output.mkdir()
        db_path = tmp_path / "msgstore.db"
        _create_mock_msgstore(db_path, [], [])

        _write_file(root1 / "Media" / "WhatsApp Images" / "IMG-MULTI.jpg", b"small")
        _write_file(root2 / "Media" / "WhatsApp Images" / "IMG-MULTI.jpg", b"much_larger_copy")

        arc_conn = arc.open_archive_db(str(output))
        msg_conn = sqlite3.connect(str(db_path))
        logger = _make_logger("test_multi_dry")

        # Dry run creates no files
        dry_res = orphan_archiver.archive_orphans(
            msg_conn.cursor(),
            arc_conn,
            [str(root1), str(root2)],
            str(output),
            logger,
            True,
            False,
            {},
            None,
        )
        assert dry_res.copied == 1
        assert dry_res.total_bytes == len(b"much_larger_copy")
        assert not (output / "_Orphaned").exists()

        # Real run copies largest and writes CSV
        real_res = orphan_archiver.archive_orphans(
            msg_conn.cursor(),
            arc_conn,
            [str(root1), str(root2)],
            str(output),
            logger,
            False,
            False,
            {},
            None,
        )
        assert (
            output / "_Orphaned" / "WhatsApp Images" / "IMG-MULTI.jpg"
        ).read_bytes() == b"much_larger_copy"

        csv_path = output / "orphaned_media_report.csv"
        orphan_archiver.write_orphan_report(str(csv_path), real_res.report_rows, logger)
        assert csv_path.is_file()
        with open(csv_path, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 1
        assert rows[0]["original_path"] == "Media/WhatsApp Images/IMG-MULTI.jpg"
        assert rows[0]["archive_path"] == "_Orphaned/WhatsApp Images/IMG-MULTI.jpg"
        assert rows[0]["category"] == "WhatsApp Images"
        assert rows[0]["size_bytes"] == str(len(b"much_larger_copy"))
        assert rows[0]["status"] == "copied"

        # Empty rows should not create a CSV
        empty_csv = output / "empty_orphans.csv"
        orphan_archiver.write_orphan_report(str(empty_csv), [], logger)
        assert not empty_csv.exists()

        msg_conn.close()
        arc_conn.close()


class TestCliAndConfigWiring:
    def test_cli_flag_and_toml_config_support(self, tmp_path):
        cfg = tmp_path / "config.toml"
        cfg.write_text(
            f'output = "{(tmp_path / "out").as_posix()}"\n'
            f'wa_root = "{(tmp_path / "wa").as_posix()}"\n'
            "archive_orphans = true\n",
            encoding="utf-8",
        )
        with patch.object(sys, "argv", ["wab-archiver", "archive", "--config", str(cfg)]):
            args = archiver_main.parse_args()
        assert args.archive_orphans is True

        with patch.object(
            sys,
            "argv",
            [
                "wab-archiver",
                "archive",
                "--wa-root",
                str(tmp_path / "wa"),
                "-o",
                str(tmp_path / "out"),
                "--archive-orphans",
            ],
        ):
            cli_args = archiver_main.parse_args()
        assert cli_args.archive_orphans is True

    def test_ios_skips_archive_orphans_with_info_log(self, tmp_path, caplog):
        output = tmp_path / "Archive"
        output.mkdir()
        ios_db = tmp_path / "ChatStorage.sqlite"
        conn = sqlite3.connect(str(ios_db))
        conn.execute(
            "CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, "
            "ZMESSAGEDATE REAL, ZISFROMME INTEGER, ZMEDIAITEM INTEGER, ZTEXT TEXT, "
            "ZMESSAGETYPE INTEGER, ZGROUPMEMBER INTEGER, ZFROMJID TEXT, ZTOJID TEXT, ZPUSHNAME TEXT)"
        )
        conn.execute(
            "CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, "
            "ZPARTNERNAME TEXT, ZSESSIONTYPE INTEGER, ZGROUPINFO INTEGER, "
            "ZCONTACTABID INTEGER, ZLASTMESSAGEDATE REAL)"
        )
        conn.execute(
            "CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, "
            "ZMEDIALOCALPATH TEXT, ZTITLE TEXT, ZVCARDSTRING TEXT, ZVCARDNAME TEXT, "
            "ZXMPPTHUMBPATH TEXT, ZMETADATA BLOB, ZMEDIAURL TEXT)"
        )
        conn.execute(
            "CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, "
            "ZMEMBERJID TEXT, ZCONTACTNAME TEXT, ZISACTIVE INTEGER)"
        )
        conn.execute("CREATE TABLE ZWAGROUPINFO (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER)")
        conn.commit()
        conn.close()

        with patch.object(
            sys,
            "argv",
            [
                "wab-archiver",
                "archive",
                "--ios-backup",
                str(tmp_path),
                "-o",
                str(output),
                "--archive-orphans",
            ],
        ):
            args = archiver_main.parse_args()

        logger = logging.getLogger("test_ios_orphan_skip")
        logger.setLevel(logging.INFO)
        with (
            patch.object(archiver_main, "check_dependencies"),
            patch.object(
                archiver_main,
                "_prepare_input",
                return_value=("ios", lambda _fp: None, None, {}),
            ),
            caplog.at_level(logging.INFO, logger="test_ios_orphan_skip"),
        ):
            args.msgstore = str(ios_db)
            archiver_main.run_forward_mode(args, logger)

        assert any("only supported on Android; skipping" in rec.message for rec in caplog.records)
        assert not (output / "_Orphaned").exists()
