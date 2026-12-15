"""Unit and integration tests for Static HTML / ZIP chat export."""

from __future__ import annotations

import zipfile
from pathlib import Path

from tests.viewer.conftest import _make_android_app
from wab_viewer.context import get_app_viewer_context
from wab_viewer.export import html_exporter
from wab_viewer.export.fetcher import ExportOptions


def _seed_media_chat(wa_conn, archive_conn, root: Path) -> None:
    media_dir = root / "Contacts" / "5550103" / "Sent"
    media_dir.mkdir(parents=True, exist_ok=True)
    img_file = media_dir / "photo_1.jpg"
    img_file.write_bytes(b"\xff\xd8\xff\xe0FAKEJPEG")
    vid_file = media_dir / "clip_1.mp4"
    vid_file.write_bytes(b"\x00\x00\x00\x18ftypmp42FAKEVIDEO")

    wa_conn.execute("INSERT INTO jid (_id, user) VALUES (22, '5550103')")
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp, display_message_row_id) "
        "VALUES (4, 22, NULL, 0, 1700000040000, 403)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (401, 4, 1, 22, 1700000010000, 'Text with </script> tag', 0)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (402, 4, 1, 22, 1700000020000, 'Photo caption', 1)"
    )
    wa_conn.execute(
        "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
        "VALUES (402, 'WhatsApp/Media/WhatsApp Images/Sent/photo_1.jpg', 'photo_1.jpg', 'image/jpeg')"
    )
    archive_conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
        (
            "WhatsApp/Media/WhatsApp Images/Sent/photo_1.jpg",
            "Contacts/5550103/Sent/photo_1.jpg",
        ),
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (403, 4, 1, 22, 1700000030000, 'Video caption', 3)"
    )
    wa_conn.execute(
        "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
        "VALUES (403, 'WhatsApp/Media/WhatsApp Video/Sent/clip_1.mp4', 'clip_1.mp4', 'video/mp4')"
    )
    archive_conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
        (
            "WhatsApp/Media/WhatsApp Video/Sent/clip_1.mp4",
            "Contacts/5550103/Sent/clip_1.mp4",
        ),
    )
    wa_conn.commit()
    archive_conn.commit()


def test_export_html_single_file_no_media(tmp_path: Path):
    app = _make_android_app(tmp_path, _seed_media_chat)
    ctx = get_app_viewer_context(app)
    dest = tmp_path / "chat.html"
    res = html_exporter.export_chat_html(
        ctx,
        ExportOptions(
            chat_id="4",
            chat_type="contact",
            export_format="html",
            include_media=False,
            include_videos=False,
            start_ms=None,
            end_ms=None,
        ),
        dest,
    )
    html_text = dest.read_text(encoding="utf-8")
    assert res["message_count"] == 3
    assert res["media_count"] == 0
    assert "STATIC_EXPORT = true" in html_text
    assert ".direction-badge" in html_text
    assert "margin-right: 4px" in html_text
    # Ensure </script> inside message text was escaped
    assert "<\\/script>" in html_text
    assert "Text with </script> tag" not in html_text


def test_export_html_zip_with_and_without_videos(tmp_path: Path):
    app = _make_android_app(tmp_path, _seed_media_chat)
    ctx = get_app_viewer_context(app)

    zip_all = tmp_path / "all_media.zip"
    res_all = html_exporter.export_chat_html(
        ctx,
        ExportOptions(
            chat_id="4",
            chat_type="contact",
            export_format="html",
            include_media=True,
            include_videos=True,
            start_ms=None,
            end_ms=None,
        ),
        zip_all,
    )
    assert res_all["media_count"] == 2
    with zipfile.ZipFile(zip_all, "r") as zf:
        names = set(zf.namelist())
        assert "index.html" in names
        assert "media/Contacts/5550103/Sent/photo_1.jpg" in names
        assert "media/Contacts/5550103/Sent/clip_1.mp4" in names
        assert zf.getinfo("index.html").compress_type == zipfile.ZIP_DEFLATED
        assert (
            zf.getinfo("media/Contacts/5550103/Sent/photo_1.jpg").compress_type
            == zipfile.ZIP_STORED
        )

    zip_no_vid = tmp_path / "no_videos.zip"
    res_no_vid = html_exporter.export_chat_html(
        ctx,
        ExportOptions(
            chat_id="4",
            chat_type="contact",
            export_format="html",
            include_media=True,
            include_videos=False,
            start_ms=None,
            end_ms=None,
        ),
        zip_no_vid,
    )
    assert res_no_vid["media_count"] == 1
    with zipfile.ZipFile(zip_no_vid, "r") as zf:
        names = set(zf.namelist())
        assert "media/Contacts/5550103/Sent/photo_1.jpg" in names
        assert "media/Contacts/5550103/Sent/clip_1.mp4" not in names


def test_export_html_zip_chunked_mode(tmp_path: Path, monkeypatch):
    app = _make_android_app(tmp_path, _seed_media_chat)
    ctx = get_app_viewer_context(app)
    monkeypatch.setattr(html_exporter, "EXPORT_PAGE_SIZE", 2)
    monkeypatch.setattr(html_exporter, "EXPORT_CHUNK_THRESHOLD", 2)

    zip_chunked = tmp_path / "chunked.zip"
    res = html_exporter.export_chat_html(
        ctx,
        ExportOptions(
            chat_id="4",
            chat_type="contact",
            export_format="html",
            include_media=True,
            include_videos=True,
            start_ms=None,
            end_ms=None,
        ),
        zip_chunked,
    )
    assert res["chunked"] is True
    with zipfile.ZipFile(zip_chunked, "r") as zf:
        names = set(zf.namelist())
        assert "index.html" in names
        assert "data/index.js" in names
        assert "data/page_001.js" in names
        assert "data/page_002.js" in names
        p1 = zf.read("data/page_001.js").decode("utf-8")
        assert p1.startswith("window.__EXPORT_PAGE_CB(1,")


def test_export_html_registers_live_photo_path_and_map_modal(tmp_path: Path):
    app = _make_android_app(tmp_path, _seed_media_chat)
    ctx = get_app_viewer_context(app)
    live_vid = ctx.output_root / "Contacts" / "5550103" / "Sent" / "live_1.mp4"
    live_vid.write_bytes(b"\x00\x00\x00\x18ftypmp42LIVE")

    media_map: dict[Path, str] = {}
    opts = ExportOptions(
        chat_id="4",
        chat_type="contact",
        export_format="html",
        include_media=True,
        include_videos=True,
        start_ms=None,
        end_ms=None,
    )
    prepared = html_exporter._prepare_row_for_export(
        ctx,
        {
            "msg_id": 999,
            "media_type": "image",
            "archive_path": "Contacts/5550103/Sent/photo_1.jpg",
            "live_photo_path": "Contacts/5550103/Sent/live_1.mp4",
            "has_thumbnail": 1,
            "quoted_has_thumb": 1,
        },
        opts,
        media_map,
    )
    assert prepared["live_photo_path"] == "media/Contacts/5550103/Sent/live_1.mp4"
    assert prepared["has_thumbnail"] == 0
    assert prepared["quoted_has_thumb"] == 0
    assert live_vid.resolve() in media_map

    html_doc = html_exporter._build_export_html_document("Test", {}, [], False)
    assert 'id="map-provider-google"' in html_doc
    assert 'id="map-copy-coords-btn"' in html_doc
