"""Synthetic tests for wab-viewer preserved_only mode and imported-export integration."""

from __future__ import annotations

import logging
import os
import sqlite3
import zipfile
from pathlib import Path

from shared import source_detection
from wab_archiver.export_importer import ImportConfig, import_single_zip
from wab_viewer import db_cache, fts
from wab_viewer import main as viewer_main


def _make_minimal_jpeg() -> bytes:
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _seed_imported_archive(tmp_path: Path) -> Path:
    zip_path = tmp_path / "chat.zip"
    img_bytes = _make_minimal_jpeg()
    txt = (
        "14/03/2025, 09:00 - Alice: Hello Bob! https://example.com/hello <This message was edited>\n"
        "14/03/2025, 09:01 - Bob: Hey Alice\n"
        "14/03/2025, 09:02 - Bob: IMG-20250314-WA0001.jpg (file attached)\n"
        "Look at this photo\n"
        "14/03/2025, 09:03 - Alice: <Media omitted>\n"
        "14/03/2025, 09:04 - Alice: DOC-20250314-WA0001. (file attached)\n"
    )
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("WhatsApp Chat with Bob.txt", txt)
        zf.writestr("IMG-20250314-WA0001.jpg", img_bytes)
        zf.writestr("DOC-20250314-WA0001.", b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")

    out_dir = tmp_path / "archive"
    cfg = ImportConfig(
        output_root=str(out_dir),
        me_values=["Alice"],
        date_order="dmy",
        chat_title=None,
        force_group=False,
        extra_markers=[],
        extra_attached=[],
        timezone_name="UTC",
        exif_timestamps=False,
        link_duplicates=False,
        dry_run=False,
        set_file_times_fn=lambda p, ts_ms: os.utime(p, (ts_ms / 1000.0, ts_ms / 1000.0)),
        merge_into=None,
        no_merge=False,
        interactive=False,
        prompt_fn=lambda _msg: "",
    )
    import_single_zip(str(zip_path), cfg, logging.getLogger("test_preserved_only"))
    return out_dir


def test_source_detection_preserved_only_fallback(tmp_path: Path) -> None:
    out_dir = _seed_imported_archive(tmp_path)
    stype, path = source_detection.detect_source(str(out_dir))
    assert stype == "preserved_only"
    assert path is not None and path.endswith("preserved_messages.db")

    # Adding a live msgstore.db supersedes preserved_only cleanly
    msgstore = out_dir / "Whatsapp Databases" / "msgstore.db"
    msgstore.write_bytes(b"")
    stype2, path2 = source_detection.detect_source(str(out_dir))
    assert stype2 == "android"
    assert path2 == str(msgstore)


def test_preserved_only_viewer_end_to_end(tmp_path: Path) -> None:
    out_dir = _seed_imported_archive(tmp_path)
    app = viewer_main.create_app(out_dir, rescan=True)
    app.config["TESTING"] = True
    client = app.test_client()

    # 1. Index HTML hides live-only tabs and filters
    html = client.get("/").get_data(as_text=True)
    assert "Imported Exports" in html
    assert 'id="tab-btn-calls"' not in html
    assert 'id="tab-btn-starred"' not in html
    assert 'id="tab-btn-archived"' not in html
    assert 'data-filter="unread"' not in html
    assert 'data-filter="communities"' not in html
    assert 'data-filter="group"' in html

    # 2. Chat list exposes clean display name and is_imported_export flag
    chats_resp = client.get("/api/chats")
    assert chats_resp.status_code == 200
    chats = chats_resp.get_json()
    assert len(chats) == 1
    chat = chats[0]
    assert chat["id"] == "export:bob"
    assert chat["display_name"] == "Bob"
    assert chat["is_preserved_only"] is True
    assert chat["is_imported_export"] is True

    # 3. Messages endpoint returns imported rows (newest-first) & serves media file
    msgs_resp = client.get("/api/messages?chat_id=export:bob&chat_type=contact")
    assert msgs_resp.status_code == 200
    msgs = msgs_resp.get_json()
    assert len(msgs) == 5
    by_text = {m["text_body"]: m for m in msgs}
    hello_msg = by_text["Hello Bob! https://example.com/hello"]
    assert hello_msg["from_me"] == 1
    assert hello_msg["is_edited"] == 1
    photo_msg = by_text["Look at this photo"]
    assert photo_msg["is_imported_export"] == 1
    assert photo_msg["preservation_reason"] == "imported_export"
    assert photo_msg["archive_path"] == "Contacts/Bob/2025/Received/IMG-20250314-WA0001.jpg"
    media_resp = client.get(f"/media/{photo_msg['archive_path']}")
    assert media_resp.status_code == 200
    assert media_resp.data == _make_minimal_jpeg()

    # Extensionless PDF serves application/pdf via magic-byte sniffing
    pdf_resp = client.get("/media/Contacts/Bob/2025/Sent/DOC-20250314-WA0001")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["Content-Type"] == "application/pdf"

    # Media gallery documents, links, and count (generic 'omitted' excluded from document)
    docs = client.get("/api/media/documents?chat_id=export:bob&chat_type=contact").get_json()
    assert len(docs) == 1
    assert docs[0]["archive_path"] == "Contacts/Bob/2025/Sent/DOC-20250314-WA0001"
    links = client.get("/api/media/links?chat_id=export:bob&chat_type=contact").get_json()
    assert len(links) == 1
    assert links[0]["link_url"] == "https://example.com/hello"
    mcount = client.get("/api/media/count?chat_id=export:bob&chat_type=contact").get_json()
    assert mcount["by_type"]["document"] == {"count": 1, "missing": 0}
    assert mcount["by_type"]["link"] == {"count": 1, "missing": 0}
    assert "omitted" not in mcount["by_type"]

    # 4. Chat info and media size
    info_resp = client.get("/api/chat-info?chat_id=export:bob&chat_type=contact")
    assert info_resp.status_code == 200
    info = info_resp.get_json()
    assert info["total"] == 5
    assert info["sent"] == 3
    assert info["received"] == 2

    sz_resp = client.get("/api/chat-info/media-size?chat_id=export:bob&chat_type=contact")
    assert sz_resp.status_code == 200
    expected_bytes = len(_make_minimal_jpeg()) + len(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
    assert sz_resp.get_json()["bytes"] == expected_bytes

    # 5. Calls returns empty gracefully
    assert client.get("/api/calls").get_json()["calls"] == []

    # 6. Stats endpoints return real preserved_only stats (no 500s)
    ov = client.get("/api/global-stats/overview").get_json()
    assert ov["total_messages"] == 5
    assert ov["dm_chats"] == 1
    assert ov["media_files"] == 2
    act = client.get("/api/global-stats/activity").get_json()
    assert len(act["yearly_messages"]) == 1
    users = client.get("/api/global-stats/users").get_json()
    assert users["most_active_contacts"][0]["message_count"] == 5
    stor = client.get("/api/global-stats/storage").get_json()
    assert stor["archived_bytes"] == expected_bytes
    assert stor["missing_files"] == 0
    cov = client.get("/api/chat-stats/export:bob/overview?chat_type=contact").get_json()
    assert cov["total_messages"] == 5
    assert cov["balance"] == {"you": 3, "them": 2}
    ctl = client.get("/api/chat-stats/export:bob/timeline?chat_type=contact").get_json()
    assert len(ctl["monthly"]) == 1
    cst = client.get("/api/chat-stats/export:bob/storage?chat_type=contact").get_json()
    assert cst["archived_bytes"] == expected_bytes

    # 7. FTS5 indexing works in preserved_only mode
    ctx = app.extensions["viewer"]
    fts.bg_index_all(ctx)
    search_resp = client.get("/api/search?q=Hello")
    assert search_resp.status_code == 200
    hits = search_resp.get_json()["results"]
    assert len(hits) == 1

    # 8. Contacts management surfaces export:<slug> and renames disk + preserved_messages atomically
    contacts_resp = client.get("/api/contacts")
    assert contacts_resp.status_code == 200
    c_items = contacts_resp.get_json()["contacts"]
    assert len(c_items) == 1
    assert c_items[0]["number"] == "export:bob"
    assert c_items[0]["display_name"] == "Bob"

    prev_resp = client.post(
        "/api/contacts/preview-update",
        json={"updates": [{"number": "export:bob", "new_display_name": "Robert"}]},
    )
    assert prev_resp.status_code == 200
    assert prev_resp.get_json()["previews"][0]["new_folder"] == "Robert"

    apply_resp = client.post(
        "/api/contacts/apply",
        json={
            "confirmed": True,
            "updates": [{"number": "export:bob", "new_display_name": "Robert"}],
        },
    )
    assert apply_resp.status_code == 200
    assert (
        out_dir / "Contacts" / "Robert" / "2025" / "Received" / "IMG-20250314-WA0001.jpg"
    ).is_file()
    with sqlite3.connect(out_dir / "Whatsapp Databases" / "preserved_messages.db") as conn:
        updated_path = conn.execute(
            "SELECT archive_path FROM preserved_messages WHERE archive_path IS NOT NULL"
        ).fetchone()[0]
        updated_subject = conn.execute(
            "SELECT subject FROM preserved_chats WHERE chat_id = 'export:bob'"
        ).fetchone()[0]
    assert updated_path == "Contacts/Robert/2025/Received/IMG-20250314-WA0001.jpg"
    assert updated_subject == "Robert"


def test_source_changed_tracks_wal_sidecar(tmp_path: Path) -> None:
    db_file = tmp_path / "preserved_messages.db"
    db_file.write_bytes(b"base")
    wal_file = tmp_path / "preserved_messages.db-wal"

    cache = db_cache._open_cache_db(tmp_path)
    try:
        db_cache._save_source_stamp(cache, str(db_file))
        assert not db_cache._source_changed(cache, str(db_file))
        wal_file.write_bytes(b"wal-data-1234")
        assert db_cache._source_changed(cache, str(db_file))
    finally:
        cache.close()
