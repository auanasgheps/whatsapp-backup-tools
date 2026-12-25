"""Unit and Flask route tests for Phase 3 browser export ZIP import."""

from __future__ import annotations

import io
import sqlite3
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.viewer.conftest import _make_android_app
from wab_archiver.export_importer import ExportInspectionOptions, inspect_export_zip
from wab_viewer.context import get_app_viewer_context
from wab_viewer.export_import_jobs import resolve_max_import_zip_bytes


def _ts_ms(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp() * 1000)


def _minimal_jpeg() -> bytes:
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _build_zip_bytes(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            data = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(name, data)
    return buf.getvalue()


def _write_zip(path: Path, files: dict[str, bytes | str]) -> Path:
    path.write_bytes(_build_zip_bytes(files))
    return path


def _seed_live_diana(wa_conn, archive_conn, root: Path, start_ts_ms: int) -> None:
    wa_conn.execute("INSERT INTO jid (_id, user) VALUES (42, '15550142')")
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp, display_message_row_id) "
        "VALUES (42, 42, NULL, 0, ?, 421)",
        (start_ts_ms,),
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (421, 42, 0, 42, ?, 'Hello from live backup', 0)",
        (start_ts_ms,),
    )
    wa_conn.commit()
    archive_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550142', 'Diana', 'Diana')"
    )
    archive_conn.commit()


def test_inspect_android_1v1_with_media_and_auto_date_order(tmp_path: Path):
    zip_path = _write_zip(
        tmp_path / "WhatsApp Chat with Alice.zip",
        {
            "WhatsApp Chat with Alice.txt": (
                "25/07/2021, 14:10 - Alice: Hello Bob\n"
                "25/07/2021, 14:11 - Bob: Hi Alice!\n"
                "25/07/2021, 14:12 - Alice: IMG-20210725-WA0001.jpg (file attached)\n"
                "25/07/2021, 14:13 - Bob: <Media omitted>\n"
            ),
            "IMG-20210725-WA0001.jpg": _minimal_jpeg(),
        },
    )

    info = inspect_export_zip(
        str(zip_path),
        ExportInspectionOptions(
            output_root=str(tmp_path),
            display_filename="WhatsApp Chat with Alice.zip",
            date_order=None,
            chat_title=None,
            force_group=False,
            timezone_name="UTC",
            extra_markers=[],
            extra_attached=[],
        ),
    )

    assert info["platform"] == "android"
    assert info["chat_title"] == "Alice"
    assert info["chat_type"] == "contact"
    assert info["date_order"] == "dmy"
    assert info["date_order_ambiguous"] is False
    assert info["media_attached_count"] == 1
    assert info["media_omitted_count"] == 1
    assert info["media_bytes"] == len(_minimal_jpeg())
    assert {s["name"]: s["count"] for s in info["speakers"]} == {"Alice": 2, "Bob": 2}
    assert info["merge"]["status"] == "preserved_only"


def test_inspect_ambiguous_dates_and_group_classification(tmp_path: Path):
    zip_path = _write_zip(
        tmp_path / "WhatsApp Chat with Study Group.zip",
        {
            "WhatsApp Chat with Study Group.txt": (
                "03/04/2021, 09:00 - Alice: Morning\n"
                "04/05/2021, 09:05 - Bob: Hey\n"
                "05/06/2021, 09:10 - Charlie: Ready?\n"
            )
        },
    )

    ambig = inspect_export_zip(
        str(zip_path),
        ExportInspectionOptions(
            output_root=str(tmp_path),
            display_filename="WhatsApp Chat with Study Group.zip",
            date_order=None,
            chat_title=None,
            force_group=False,
            timezone_name="UTC",
            extra_markers=[],
            extra_attached=[],
        ),
    )
    assert ambig["date_order"] is None
    assert ambig["date_order_ambiguous"] is True
    assert len(ambig["date_samples"]) >= 1
    assert ambig["date_samples"][0]["dmy_label"] == "3 Apr 2021"
    assert ambig["date_samples"][0]["mdy_label"] == "4 Mar 2021"
    assert ambig["chat_type"] == "group"

    resolved = inspect_export_zip(
        str(zip_path),
        ExportInspectionOptions(
            output_root=str(tmp_path),
            display_filename="WhatsApp Chat with Study Group.zip",
            date_order="mdy",
            chat_title=None,
            force_group=False,
            timezone_name="UTC",
            extra_markers=[],
            extra_attached=[],
        ),
    )
    assert resolved["date_order"] == "mdy"
    assert resolved["date_order_ambiguous"] is False
    assert resolved["export_min_iso"].startswith("2021-03-04")


def test_flask_inspect_reinspect_start_poll_and_fts_index(tmp_path: Path):
    app = _make_android_app(
        tmp_path,
        lambda wa, arc, root: _seed_live_diana(wa, arc, root, _ts_ms(2024, 6, 1)),
    )
    client = app.test_client()

    zip_bytes = _build_zip_bytes(
        {
            "WhatsApp Chat with Diana.txt": (
                "03/04/2021, 10:00 - Diana: Vintage coffee recipe\n"
                "04/05/2021, 10:05 - Bob: Sounds delicious!\n"
            )
        }
    )

    # 1. Streamed upload -> ambiguous date order detected, live match pending date order
    resp = client.post(
        "/api/export-import/inspect",
        data={"file": (io.BytesIO(zip_bytes), "WhatsApp Chat with Diana.zip"), "timezone": "UTC"},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    inspected = resp.get_json()
    upload_id = inspected["upload_id"]
    assert inspected["date_order_ambiguous"] is True
    assert inspected["merge"]["status"] == "pending_date_order"

    # 2. Instant JSON re-inspect without re-upload resolves date & enables clean prepend merge
    re_resp = client.post(
        "/api/export-import/inspect",
        json={"upload_id": upload_id, "date_order": "dmy", "timezone": "UTC"},
    )
    assert re_resp.status_code == 200
    resolved = re_resp.get_json()
    assert resolved["date_order"] == "dmy"
    assert resolved["merge"]["status"] == "prepend_single"
    assert resolved["merge"]["matches"][0]["can_merge"] is True

    # 3. Missing --me is rejected loudly
    bad_start = client.post(
        "/api/export-import/start",
        json={"upload_id": upload_id, "me": [], "date_order": "dmy"},
    )
    assert bad_start.status_code == 400

    # 4. Start background import merging into live Alice
    start = client.post(
        "/api/export-import/start",
        json={
            "upload_id": upload_id,
            "me": ["Bob"],
            "date_order": "dmy",
            "timezone": "UTC",
            "merge_into": resolved["merge"]["matches"][0]["chat_id"],
            "no_merge": False,
        },
    )
    assert start.status_code == 202
    job_id = start.get_json()["job_id"]

    status_data = None
    for _ in range(100):
        st = client.get(f"/api/export-import/status/{job_id}")
        assert st.status_code == 200
        status_data = st.get_json()
        if status_data["status"] in ("done", "error"):
            break
        time.sleep(0.05)

    assert status_data is not None
    assert status_data["status"] == "done", status_data
    res = status_data["result"]
    assert res["messages_inserted"] == 2
    assert res["merged_into_live"] is True
    assert res["fts_indexed"] is True

    # Verify preserved_messages.db row & FTS5 search hit
    ctx = get_app_viewer_context(app)
    assert ctx.preserved_db_path is not None and ctx.preserved_db_path.is_file()
    with sqlite3.connect(str(ctx.preserved_db_path)) as p_conn:
        cnt = p_conn.execute(
            "SELECT COUNT(*) FROM preserved_messages WHERE chat_id = ?",
            (res["chat_id"],),
        ).fetchone()[0]
    assert cnt == 2

    with ctx.cache_write_lock:
        fts_hits = (
            ctx.get_cache()
            .execute(
                "SELECT COUNT(*) FROM message_index_fts WHERE message_index_fts MATCH 'recipe'"
            )
            .fetchone()[0]
        )
    assert fts_hits == 1


def test_flask_overlap_blocked_corrupt_zip_staging_delete_and_size_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = _make_android_app(
        tmp_path,
        lambda wa, arc, root: _seed_live_diana(wa, arc, root, _ts_ms(2021, 1, 1)),
    )
    client = app.test_client()

    # Overlap with live start (2021-01-01) -> blocked_overlap
    overlap_zip = _build_zip_bytes(
        {
            "WhatsApp Chat with Diana.txt": (
                "15/06/2021, 10:00 - Diana: Overlapping msg\n15/06/2021, 10:01 - Bob: Yep\n"
            )
        }
    )
    r = client.post(
        "/api/export-import/inspect",
        data={"file": (io.BytesIO(overlap_zip), "WhatsApp Chat with Diana.zip")},
        content_type="multipart/form-data",
    )
    assert r.status_code == 200
    data = r.get_json()
    assert data["merge"]["status"] in ("blocked_overlap", "blocked_newer")

    # Cancel cleans up staged upload
    del_resp = client.delete(f"/api/export-import/staging/{data['upload_id']}")
    assert del_resp.status_code == 200
    assert del_resp.get_json()["deleted"] is True

    # Invalid upload_id rejected (traversal guard)
    assert client.delete("/api/export-import/staging/..%2F..%2Fetc").status_code in (400, 404)

    # Corrupt ZIP rejected with 400
    bad_zip = client.post(
        "/api/export-import/inspect",
        data={"file": (io.BytesIO(b"not a zip file"), "broken.zip")},
        content_type="multipart/form-data",
    )
    assert bad_zip.status_code == 400

    # WAB_MAX_IMPORT_ZIP_MB unset -> unlimited (None); set -> exact bytes
    monkeypatch.delenv("WAB_MAX_IMPORT_ZIP_MB", raising=False)
    assert resolve_max_import_zip_bytes() is None

    monkeypatch.setenv("WAB_MAX_IMPORT_ZIP_MB", "1")
    assert resolve_max_import_zip_bytes() == 1024 * 1024
    too_big = client.post(
        "/api/export-import/inspect",
        data={"file": (io.BytesIO(b"0" * (1024 * 1024 + 512)), "huge.zip")},
        content_type="multipart/form-data",
    )
    assert too_big.status_code == 413


def test_targeted_chat_import_skips_name_guessing(tmp_path: Path):
    app = _make_android_app(
        tmp_path,
        lambda wa, arc, root: _seed_live_diana(wa, arc, root, _ts_ms(2024, 6, 1)),
    )
    client = app.test_client()

    # Export title differs from live contact name ('Old Contact Alias' vs 'Diana'),
    # but explicit target_chat_id='15550142' binds directly without guessing.
    zip_bytes = _build_zip_bytes(
        {
            "WhatsApp Chat with Old Contact Alias.txt": (
                "25/04/2021, 10:00 - Old Contact Alias: Hey from years ago\n"
                "25/04/2021, 10:01 - Bob: Long time no see!\n"
            )
        }
    )

    untargeted = client.post(
        "/api/export-import/inspect",
        data={"file": (io.BytesIO(zip_bytes), "old-alias.zip"), "timezone": "UTC"},
        content_type="multipart/form-data",
    )
    assert untargeted.status_code == 200
    assert untargeted.get_json()["merge"]["status"] == "none"

    targeted = client.post(
        "/api/export-import/inspect",
        json={
            "upload_id": untargeted.get_json()["upload_id"],
            "target_chat_id": "15550142",
            "timezone": "UTC",
        },
    )
    assert targeted.status_code == 200
    t_data = targeted.get_json()
    assert t_data["merge"]["status"] == "prepend_targeted"
    assert t_data["merge"]["matches"][0]["chat_id"] == "15550142"
    assert t_data["merge"]["matches"][0]["display_name"] == "Diana"


def test_viewer_created_archive_db_migrates_legacy_pk_and_accepts_media(tmp_path: Path):
    from wab_viewer.db_cache import open_and_migrate_archive_db

    # 1. Legacy viewer-created DB with single-column PK on archive_copies
    legacy_db = tmp_path / ".wa_media_archiver.db"
    conn = sqlite3.connect(legacy_db)
    conn.execute(
        """
        CREATE TABLE archive_copies (
            original_path TEXT PRIMARY KEY,
            archive_path TEXT NOT NULL,
            sha256 TEXT,
            is_hardlink INTEGER NOT NULL DEFAULT 0,
            timestamp_ms INTEGER
        )
        """
    )
    conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path, sha256, is_hardlink, timestamp_ms) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            "Media/WhatsApp Images/IMG-1.jpg",
            "Contacts/Alice/2021/Received/IMG-1.jpg",
            None,
            0,
            1000,
        ),
    )
    conn.commit()
    conn.close()

    migrated, _ = open_and_migrate_archive_db(legacy_db, False, False, False)
    try:
        pk_cols = [
            r[1]
            for r in sorted(
                migrated.execute("PRAGMA table_info(archive_copies)").fetchall(), key=lambda r: r[5]
            )
            if r[5] > 0
        ]
        assert pk_cols == ["original_path", "archive_path"]
        tables = {
            r[0]
            for r in migrated.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "files" in tables
        rows = migrated.execute(
            "SELECT original_path, archive_path, exif_stamped FROM archive_copies"
        ).fetchall()
        assert [tuple(r) for r in rows] == [
            ("Media/WhatsApp Images/IMG-1.jpg", "Contacts/Alice/2021/Received/IMG-1.jpg", 0)
        ]
    finally:
        migrated.close()


def test_raw_stream_unicode_filename_and_review_fixes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import logging
    import threading
    from urllib.parse import quote

    from wab_viewer.export_import_jobs import ExportImportJob, _JobProgressLogHandler
    from wab_viewer.main import create_app

    # 1. Invalid WAB_MAX_IMPORT_ZIP_MB fails loudly at create_app() startup
    monkeypatch.setenv("WAB_MAX_IMPORT_ZIP_MB", "not-a-number")
    with pytest.raises(ValueError, match="WAB_MAX_IMPORT_ZIP_MB"):
        create_app(tmp_path)
    monkeypatch.delenv("WAB_MAX_IMPORT_ZIP_MB", raising=False)

    # 2. _JobProgressLogHandler transitions from 'parsing' -> 'importing'
    job = ExportImportJob(job_id="abc", upload_id="0" * 32, chat_title="Test", phase="parsing")
    handler = _JobProgressLogHandler(job, threading.Lock())
    rec = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Importing 10 messages from test.zip",
        args=(),
        exc_info=None,
    )
    handler.emit(rec)
    assert job.phase == "importing"
    assert job.percent >= 35

    # 3. Raw binary body upload with emoji filename & query params (no multipart buffering)
    app = _make_android_app(
        tmp_path,
        lambda wa, arc, root: _seed_live_diana(wa, arc, root, _ts_ms(2024, 6, 1)),
    )
    client = app.test_client()
    zip_bytes = _build_zip_bytes(
        {
            "WhatsApp Chat with Diana.txt": (
                "25/04/2021, 10:00 - Diana: Hello raw stream\n"
                "25/04/2021, 10:01 - Bob: Stream works!\n"
            )
        }
    )
    emoji_name = "Chat with Diana \U0001f3dd.zip"
    resp = client.post(
        f"/api/export-import/inspect?filename={quote(emoji_name)}&timezone=UTC&target_chat_id=15550142",
        data=zip_bytes,
        content_type="application/octet-stream",
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["filename"] == emoji_name
    assert data["merge"]["status"] == "prepend_targeted"

    # 4. Unknown target_chat_id returns target_not_found
    nf_resp = client.post(
        "/api/export-import/inspect",
        json={"upload_id": data["upload_id"], "target_chat_id": "999999999", "timezone": "UTC"},
    )
    assert nf_resp.status_code == 200
    assert nf_resp.get_json()["merge"]["status"] == "target_not_found"

    # 5. Contradictory merge_into + no_merge=True rejected with 400
    conflict_resp = client.post(
        "/api/export-import/start",
        json={
            "upload_id": data["upload_id"],
            "me": ["Bob"],
            "date_order": "dmy",
            "merge_into": "15550142",
            "no_merge": True,
        },
    )
    assert conflict_resp.status_code == 400
    assert "no_merge" in conflict_resp.get_json()["error"]


def test_web_import_chat_type_override_group_to_contact(tmp_path: Path) -> None:
    """Switching an auto-detected 2-speaker group back to 'contact' must persist."""
    app = _make_android_app(
        tmp_path,
        lambda wa, arc, root: _seed_live_diana(wa, arc, root, _ts_ms(2024, 6, 1)),
    )
    client = app.test_client()
    # Android 2-speaker chat whose filename doesn't match either speaker -> auto-detected as group
    zip_bytes = _build_zip_bytes(
        {
            "WhatsApp Chat with Project Alpha.txt": (
                "25/04/2021, 10:00 - Alice: Hello\n25/04/2021, 10:01 - Bob: Hi there\n"
            )
        }
    )
    resp = client.post(
        "/api/export-import/inspect?filename=WhatsApp%20Chat%20with%20Project%20Alpha.zip&timezone=UTC",
        data=zip_bytes,
        content_type="application/octet-stream",
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["chat_type"] == "group"

    # Re-inspect with explicit chat_type='contact' -> stays 'contact'
    re_resp = client.post(
        "/api/export-import/inspect",
        json={
            "upload_id": data["upload_id"],
            "date_order": "dmy",
            "chat_type": "contact",
            "timezone": "UTC",
        },
    )
    assert re_resp.status_code == 200
    assert re_resp.get_json()["chat_type"] == "contact"

    # Start import with chat_type='contact' -> imported as contact
    start_resp = client.post(
        "/api/export-import/start",
        json={
            "upload_id": data["upload_id"],
            "me": ["Bob"],
            "date_order": "dmy",
            "chat_title": "Project Alpha",
            "chat_type": "contact",
            "timezone": "UTC",
            "no_merge": True,
        },
    )
    assert start_resp.status_code == 202
    job_id = start_resp.get_json()["job_id"]
    final = None
    for _ in range(100):
        st = client.get(f"/api/export-import/status/{job_id}")
        assert st.status_code == 200
        final = st.get_json()
        if final["status"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert final is not None
    assert final["status"] == "done"
    assert final["result"]["chat_type"] == "contact"


def test_web_import_sync_validation_preserves_staging_and_progress_cb(tmp_path: Path) -> None:
    """Invalid start params return 400 without deleting staged upload; progress_cb fires."""
    from wab_archiver.export_importer import import_single_zip
    from wab_viewer.export_import_jobs import ExportImportJobManager, build_import_config

    app = _make_android_app(
        tmp_path,
        lambda wa, arc, root: _seed_live_diana(wa, arc, root, _ts_ms(2024, 6, 1)),
    )
    client = app.test_client()
    zip_bytes = _build_zip_bytes(
        {
            "WhatsApp Chat with Clara.txt": (
                "25/04/2021, 10:00 - Clara: Hello\n25/04/2021, 10:01 - Bob: Hi!\n"
            )
        }
    )
    resp = client.post(
        "/api/export-import/inspect?filename=WhatsApp%20Chat%20with%20Clara.zip&timezone=UTC",
        data=zip_bytes,
        content_type="application/octet-stream",
    )
    assert resp.status_code == 200
    upload_id = resp.get_json()["upload_id"]

    # Bad timezone rejected synchronously with 400, leaving staged ZIP intact
    bad = client.post(
        "/api/export-import/start",
        json={
            "upload_id": upload_id,
            "me": ["Bob"],
            "date_order": "dmy",
            "timezone": "Invalid/Not_A_Zone",
            "no_merge": True,
        },
    )
    assert bad.status_code == 400
    assert "Unknown timezone" in bad.get_json()["error"]

    # Retrying with a valid timezone succeeds using the same staged upload
    ok = client.post(
        "/api/export-import/start",
        json={
            "upload_id": upload_id,
            "me": ["Bob"],
            "date_order": "dmy",
            "timezone": "UTC",
            "no_merge": True,
        },
    )
    assert ok.status_code == 202
    job_id = ok.get_json()["job_id"]
    final = None
    for _ in range(100):
        st = client.get(f"/api/export-import/status/{job_id}")
        assert st.status_code == 200
        final = st.get_json()
        if final["status"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert final is not None and final["status"] == "done"

    # Direct progress_cb test on import_single_zip
    import logging

    events: list[tuple[str, int, int]] = []
    zp_path = tmp_path / "prog.zip"
    zp_path.write_bytes(zip_bytes)
    cfg = build_import_config(
        output_root=tmp_path / "prog_out",
        me_values=["Bob"],
        date_order="dmy",
        chat_title=None,
        force_group=False,
        extra_markers=[],
        extra_attached=[],
        timezone_name="UTC",
        exif_timestamps=False,
        link_duplicates=False,
        merge_into=None,
        no_merge=True,
    )
    from dataclasses import replace

    import_single_zip(
        str(zp_path),
        replace(cfg, progress_cb=lambda ph, cur, tot: events.append((ph, cur, tot))),
        logging.getLogger("test_progress"),
    )
    assert any(ph == "importing" and cur == tot and tot == 2 for ph, cur, tot in events)

    # Staged upload cap evicts oldest unclaimed upload
    mgr = ExportImportJobManager(tmp_path / "cap_root", max_staged_uploads=2)
    s1 = mgr.spool_upload(io.BytesIO(zip_bytes), "a.zip", None)
    s2 = mgr.spool_upload(io.BytesIO(zip_bytes), "b.zip", None)
    s3 = mgr.spool_upload(io.BytesIO(zip_bytes), "c.zip", None)
    assert not s1.path.exists()
    assert s2.path.is_file()
    assert s3.path.is_file()
    mgr.cleanup_all()
