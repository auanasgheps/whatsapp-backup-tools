"""E2E Flow 6: Export ZIP edge matrix and Viewer Web UI ZIP import.

Covers:
- Mixed-locale batch folder import (Android + iOS + custom markers/attached templates)
- --force-group and --chat-title overrides
- Ambiguous date order failure (AmbiguousDateOrder) and recovery with --date-order
- Strict prepend gate rejection on overlapping live timestamps, fallback via --no-merge
- --dry-run isolation (zero DB rows, zero media files)
- Viewer Web UI ZIP import flow (/api/export-import/inspect -> start -> status -> API queries)
"""

from __future__ import annotations

import io
import sqlite3
import time
from pathlib import Path

import pytest
from wab_archiver.export_importer import AmbiguousDateOrder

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


def _seed_live_android_chat(tmp_path: Path, out_dir: Path) -> None:
    """Create a minimal live Android archive with chat_id=1 starting on 2025-05-10."""
    wa_root = tmp_path / "seed_wa"
    (wa_root / "Media" / "WhatsApp Images").mkdir(parents=True, exist_ok=True)
    msgstore = tmp_path / "seed_msgstore.db"
    contacts = tmp_path / "seed_contacts.csv"

    conn = create_android_msgstore(msgstore)
    cur = conn.cursor()
    cur.executemany(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (?, ?, ?, ?)",
        [
            (1, "15550100", "s.whatsapp.net", "15550100@s.whatsapp.net"),
            (2, "15550102", "s.whatsapp.net", "15550102@s.whatsapp.net"),
        ],
    )
    cur.execute(
        "INSERT INTO chat (_id, jid_row_id, hidden, subject, created_timestamp, sort_timestamp, group_type) "
        "VALUES (1, 2, 0, NULL, ?, ?, 0)",
        (ts_ms(2025, 5, 10, 9, 0), ts_ms(2025, 5, 10, 12, 0)),
    )
    cur.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, sort_id) "
        "VALUES (1, 1, 0, 'SEED_1', 2, ?, 0, 'Live baseline message', 1)",
        (ts_ms(2025, 5, 10, 9, 0),),
    )
    conn.commit()
    conn.close()
    write_contacts_csv(contacts, [("Bob", "15550102")], encoding="utf-8")

    run_archiver_cli(
        [
            "archive",
            "--msgstore",
            str(msgstore),
            "--wa-root",
            str(wa_root),
            "--contacts",
            str(contacts),
            "--output",
            str(out_dir),
            "--preserve-deleted",
        ]
    )


class TestE2EExportZipEdgeMatrix:
    def test_batch_folder_mixed_locales_and_custom_markers(self, tmp_path: Path):
        out_dir = tmp_path / "archive"
        batch_dir = tmp_path / "batch_zips"
        batch_dir.mkdir()

        build_export_zip(
            batch_dir / "01_android.zip",
            "WhatsApp Chat with Dave.txt",
            [
                "20/03/2024, 14:15 - Dave: Hello from Android locale",
                "20/03/2024, 14:16 - Dave: CUSTOM_OMITTED_MARKER",
                "20/03/2024, 14:17 - Dave: [attached: photo_custom.jpg]",
                "20/03/2024, 14:18 - Me: Got it!",
            ],
            {"photo_custom.jpg": make_jpeg_bytes("CUSTOM_BATCH")},
        )
        build_export_zip(
            batch_dir / "02_ios.zip",
            "_chat.txt",
            [
                "[04/21/2024, 09:05:10 AM] Eve: Hello from iOS US locale",
                "[04/21/2024, 09:06:00 AM] Me: Hi Eve!",
            ],
            {},
        )

        run_archiver_cli(
            [
                "archive",
                "--import-zip",
                str(batch_dir),
                "--me",
                "Me",
                "--no-merge",
                "--extra-marker",
                "CUSTOM_OMITTED_MARKER",
                "--extra-attached",
                "[attached: %s]",
                "--output",
                str(out_dir),
            ]
        )
        assert_archive_integrity(out_dir)

        preserved_db = out_dir / "Whatsapp Databases" / "preserved_messages.db"
        conn = sqlite3.connect(str(preserved_db))
        chats = conn.execute("SELECT chat_id, subject FROM preserved_chats").fetchall()
        texts = {r[0] for r in conn.execute("SELECT text_body FROM preserved_messages").fetchall()}
        conn.close()

        assert len(chats) == 2
        assert "Hello from Android locale" in texts
        assert "Hello from iOS US locale" in texts

    def test_ambiguous_date_order_fails_then_succeeds_with_override(self, tmp_path: Path):
        out_dir = tmp_path / "archive"
        zip_path = tmp_path / "ambiguous.zip"
        build_export_zip(
            zip_path,
            "chat.txt",
            [
                "01/02/2025, 10:00 - Frank: First ambiguous message",
                "05/06/2025, 11:00 - Me: Second ambiguous message",
            ],
            {},
        )

        with pytest.raises((AmbiguousDateOrder, SystemExit)):
            run_archiver_cli(
                [
                    "archive",
                    "--import-zip",
                    str(zip_path),
                    "--me",
                    "Me",
                    "--no-merge",
                    "--output",
                    str(out_dir),
                ]
            )

        # Retry with explicit --date-order dmy, --chat-title, and --force-group
        run_archiver_cli(
            [
                "archive",
                "--import-zip",
                str(zip_path),
                "--me",
                "Me",
                "--no-merge",
                "--date-order",
                "dmy",
                "--chat-title",
                "Disambiguated Group",
                "--group",
                "--output",
                str(out_dir),
            ]
        )
        preserved_db = out_dir / "Whatsapp Databases" / "preserved_messages.db"
        conn = sqlite3.connect(str(preserved_db))
        row = conn.execute(
            "SELECT chat_type, subject FROM preserved_chats WHERE subject = 'Disambiguated Group'"
        ).fetchone()
        conn.close()
        assert row is not None
        assert row[0] == "group"

    def test_strict_prepend_gate_rejects_overlap_and_allows_no_merge(self, tmp_path: Path):
        out_dir = tmp_path / "archive"
        _seed_live_android_chat(tmp_path, out_dir)

        overlapping_zip = tmp_path / "overlap.zip"
        build_export_zip(
            overlapping_zip,
            "WhatsApp Chat with Bob.txt",
            [
                "12/05/2025, 10:00 - Bob: Overlaps live chat after 2025-05-10",
                "12/05/2025, 10:05 - Me: Should fail prepend gate",
            ],
            {},
        )

        with pytest.raises(SystemExit) as exc_info:
            run_archiver_cli(
                [
                    "archive",
                    "--import-zip",
                    str(overlapping_zip),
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
        assert exc_info.value.code != 0

        # Standalone import with --no-merge must succeed cleanly
        run_archiver_cli(
            [
                "archive",
                "--import-zip",
                str(overlapping_zip),
                "--me",
                "Me",
                "--no-merge",
                "--date-order",
                "dmy",
                "--output",
                str(out_dir),
            ]
        )
        assert_archive_integrity(out_dir)

    def test_import_zip_dry_run_makes_no_mutations(self, tmp_path: Path):
        out_dir = tmp_path / "archive_dry"
        zip_path = tmp_path / "dry.zip"
        build_export_zip(
            zip_path,
            "WhatsApp Chat with Grace.txt",
            [
                "20/04/2024, 12:00 - Grace: Dry run message",
                "20/04/2024, 12:01 - Grace: dry.jpg (file attached)",
                "20/04/2024, 12:02 - Me: Dry run reply",
            ],
            {"dry.jpg": make_jpeg_bytes("DRY_RUN")},
        )

        run_archiver_cli(
            [
                "archive",
                "--import-zip",
                str(zip_path),
                "--me",
                "Me",
                "--no-merge",
                "--date-order",
                "dmy",
                "--dry-run",
                "--output",
                str(out_dir),
            ]
        )

        preserved_db = out_dir / "Whatsapp Databases" / "preserved_messages.db"
        if preserved_db.exists():
            conn = sqlite3.connect(str(preserved_db))
            count = conn.execute("SELECT COUNT(*) FROM preserved_messages").fetchone()[0]
            conn.close()
            assert count == 0
        assert not list(out_dir.rglob("dry.jpg"))

    def test_viewer_web_ui_zip_import_flow(self, tmp_path: Path):
        out_dir = tmp_path / "archive_web"
        _seed_live_android_chat(tmp_path, out_dir)

        zip_path = tmp_path / "web_upload.zip"
        build_export_zip(
            zip_path,
            "WhatsApp Chat with Heidi.txt",
            [
                "19/08/2024, 16:00 - Heidi: Uploaded via Viewer Web UI",
                "19/08/2024, 16:01 - Me: Looks great in the browser!",
            ],
            {},
        )

        client = make_viewer_client(out_dir)

        inspect_resp = client.post(
            "/api/export-import/inspect",
            data={
                "file": (io.BytesIO(zip_path.read_bytes()), "web_upload.zip"),
                "date_order": "dmy",
            },
            content_type="multipart/form-data",
        )
        assert inspect_resp.status_code == 200, inspect_resp.get_data(as_text=True)
        inspect_data = inspect_resp.get_json()
        upload_id = inspect_data["upload_id"]

        start_resp = client.post(
            "/api/export-import/start",
            json={
                "upload_id": upload_id,
                "me": ["Me"],
                "date_order": "dmy",
                "no_merge": True,
                "chat_title": "Heidi Web Import",
            },
        )
        assert start_resp.status_code == 202, start_resp.get_data(as_text=True)
        job_id = start_resp.get_json()["job_id"]

        deadline = time.monotonic() + 10.0
        state = None
        status_data = {}
        while time.monotonic() < deadline:
            status_resp = client.get(f"/api/export-import/status/{job_id}")
            assert status_resp.status_code == 200
            status_data = status_resp.get_json()
            state = status_data["status"]
            if state in ("done", "completed", "error", "failed"):
                break
            time.sleep(0.05)

        assert state in ("done", "completed"), f"Unexpected job state: {status_data}"

        chats = client.get("/api/chats").get_json()
        assert any("Heidi" in str(c.get("display_name", "")) for c in chats)

        hits = client.get("/api/search?q=Uploaded+via+Viewer").get_json()
        assert len(hits) >= 1
