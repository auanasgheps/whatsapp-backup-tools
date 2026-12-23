"""Unit and integration tests for Static HTML / ZIP chat export."""

from __future__ import annotations

import re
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
        assert "media/2023/Sent/photo_1.jpg" in names
        assert "media/2023/Sent/clip_1.mp4" in names
        assert zf.getinfo("index.html").compress_type == zipfile.ZIP_DEFLATED
        assert zf.getinfo("media/2023/Sent/photo_1.jpg").compress_type == zipfile.ZIP_STORED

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
        assert "media/2023/Sent/photo_1.jpg" in names
        assert "media/2023/Sent/clip_1.mp4" not in names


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
    used_arc_paths: set[str] = set()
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
            "timestamp_ms": 1700000020000,
            "from_me": 1,
            "archive_path": "Contacts/5550103/Sent/photo_1.jpg",
            "live_photo_path": "Contacts/5550103/Sent/live_1.mp4",
            "live_photo_video_path": "Contacts/5550103/Sent/live_1.mp4",
            "has_thumbnail": 1,
            "quoted_has_thumb": 1,
        },
        opts,
        media_map,
        used_arc_paths,
    )
    assert prepared["live_photo_path"] == "media/2023/Sent/live_1.mp4"
    assert prepared["live_photo_video_path"] == "media/2023/Sent/live_1.mp4"
    assert prepared["has_thumbnail"] == 0
    assert prepared["quoted_has_thumb"] == 0
    assert live_vid.resolve() in media_map

    html_doc = html_exporter._build_inline_export_html(
        "Test", {}, [{"text_body": "<!-- <script>alert(1)</script> -->"}]
    )
    assert 'id="map-provider-google"' in html_doc
    assert 'id="map-copy-coords-btn"' in html_doc
    assert "\\u003c!--" in html_doc
    assert "<!-- <script>" not in html_doc


def test_pyproject_includes_static_export_package_data():
    import tomllib

    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    pkg_data = data["tool"]["setuptools"]["package-data"]["wab_viewer.chat_viewer"]
    assert "static_export/*" in pkg_data


def test_export_ios_chat_html_and_markdown(tmp_path: Path):
    from tests.conftest import make_archive_db, make_ios_db
    from wab_viewer import main as viewer
    from wab_viewer.export.fetcher import estimate_chat_export
    from wab_viewer.export.markdown import export_chat_markdown

    ios_dir = tmp_path / "ios_app"
    ios_dir.mkdir()
    wa_conn = make_ios_db(ios_dir / "ChatStorage.sqlite")
    arch_conn = make_archive_db(ios_dir / ".wa_media_archiver.db")

    wa_conn.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZHIDDEN, ZLASTMESSAGEDATE) "
        "VALUES (1, '5550177@s.whatsapp.net', 'Bob iOS', 0, 720000000.0)"
    )
    wa_conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZSTANZAID, ZMESSAGETYPE, ZTEXT) "
        "VALUES (10, 1, 0, 720000000.0, 'st-ios-1', 0, 'Hello from iOS')"
    )
    wa_conn.commit()
    wa_conn.close()
    arch_conn.close()

    app = viewer.create_app(ios_dir, rescan=False)
    ctx = get_app_viewer_context(app)

    est = estimate_chat_export(ctx, "1", "contact", None, None)
    assert est["message_count"] == 1

    md_path = tmp_path / "ios.md"
    md_res = export_chat_markdown(
        ctx,
        ExportOptions(
            chat_id="1",
            chat_type="contact",
            export_format="md",
            include_media=False,
            include_videos=False,
            start_ms=None,
            end_ms=None,
        ),
        md_path,
    )
    assert md_res["message_count"] == 1
    assert "Hello from iOS" in md_path.read_text(encoding="utf-8")

    html_path = tmp_path / "ios.html"
    html_res = html_exporter.export_chat_html(
        ctx,
        ExportOptions(
            chat_id="1",
            chat_type="contact",
            export_format="html",
            include_media=False,
            include_videos=False,
            start_ms=None,
            end_ms=None,
        ),
        html_path,
    )
    assert html_res["message_count"] == 1
    assert "Hello from iOS" in html_path.read_text(encoding="utf-8")


def _seed_hardlinked_cross_chat(wa_conn, archive_conn, root: Path) -> None:
    other_dir = root / "Contacts" / "OtherPerson" / "2022" / "Received"
    other_dir.mkdir(parents=True, exist_ok=True)
    shared_img = other_dir / "shared_from_other.jpg"
    shared_img.write_bytes(b"\xff\xd8\xff\xe0SHARED1")

    grp_dir = root / "Groups" / "Secret_Group" / "2021"
    grp_dir.mkdir(parents=True, exist_ok=True)
    grp_vid = grp_dir / "group_video.mp4"
    grp_vid.write_bytes(b"\x00\x00\x00\x18ftypmp42GRP")

    dup_dir_a = root / "Contacts" / "ContactA" / "2022" / "Sent"
    dup_dir_a.mkdir(parents=True, exist_ok=True)
    (dup_dir_a / "dup.jpg").write_bytes(b"\xff\xd8\xff\xe0DUPA")

    dup_dir_b = root / "Groups" / "GroupB" / "2022"
    dup_dir_b.mkdir(parents=True, exist_ok=True)
    (dup_dir_b / "dup.jpg").write_bytes(b"\xff\xd8\xff\xe0DUPB")

    wa_conn.execute("INSERT INTO jid (_id, user) VALUES (40, '5550199')")
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp, display_message_row_id) "
        "VALUES (40, 40, NULL, 0, 1700000030000, 502)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (501, 40, 1, 40, 1700000010000, 'Sent shared photo', 1)"
    )
    wa_conn.execute(
        "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
        "VALUES (501, 'WhatsApp/Media/WhatsApp Images/Sent/shared_from_other.jpg', 'shared_from_other.jpg', 'image/jpeg')"
    )
    archive_conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
        (
            "WhatsApp/Media/WhatsApp Images/Sent/shared_from_other.jpg",
            "Contacts/OtherPerson/2022/Received/shared_from_other.jpg",
        ),
    )

    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (502, 40, 0, 40, 1700000020000, 'Received group vid', 3)"
    )
    wa_conn.execute(
        "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
        "VALUES (502, 'WhatsApp/Media/WhatsApp Video/group_video.mp4', 'group_video.mp4', 'video/mp4')"
    )
    archive_conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
        (
            "WhatsApp/Media/WhatsApp Video/group_video.mp4",
            "Groups/Secret_Group/2021/group_video.mp4",
        ),
    )

    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (41, '120363000111', '120363000111@g.us')"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp, display_message_row_id) "
        "VALUES (41, 41, 'Exported Group', 0, 1700000040000, 603)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (601, 41, 1, 40, 1700000010000, 'First ref', 1)"
    )
    wa_conn.execute(
        "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
        "VALUES (601, 'WhatsApp/Media/WhatsApp Images/Sent/shared_from_other.jpg', 'shared_from_other.jpg', 'image/jpeg')"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (602, 41, 0, 40, 1700000020000, 'Second ref same file', 1)"
    )
    wa_conn.execute(
        "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
        "VALUES (602, 'WhatsApp/Media/WhatsApp Images/Sent/shared_from_other.jpg', 'shared_from_other.jpg', 'image/jpeg')"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (603, 41, 1, 40, 1700000030000, 'Dup A', 1)"
    )
    wa_conn.execute(
        "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
        "VALUES (603, 'WhatsApp/Media/WhatsApp Images/Sent/dup_a.jpg', 'dup.jpg', 'image/jpeg')"
    )
    archive_conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
        ("WhatsApp/Media/WhatsApp Images/Sent/dup_a.jpg", "Contacts/ContactA/2022/Sent/dup.jpg"),
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (604, 41, 0, 40, 1700000040000, 'Dup B', 1)"
    )
    wa_conn.execute(
        "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
        "VALUES (604, 'WhatsApp/Media/WhatsApp Images/dup_b.jpg', 'dup.jpg', 'image/jpeg')"
    )
    archive_conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
        ("WhatsApp/Media/WhatsApp Images/dup_b.jpg", "Groups/GroupB/2022/dup.jpg"),
    )

    wa_conn.commit()
    archive_conn.commit()


def test_export_html_zip_hides_hardlinked_cross_chat_paths(tmp_path: Path):
    app = _make_android_app(tmp_path, _seed_hardlinked_cross_chat)
    ctx = get_app_viewer_context(app)

    zip_path = tmp_path / "contact_clean.zip"
    res = html_exporter.export_chat_html(
        ctx,
        ExportOptions(
            chat_id="40",
            chat_type="contact",
            export_format="html",
            include_media=True,
            include_videos=True,
            start_ms=None,
            end_ms=None,
        ),
        zip_path,
    )
    assert res["media_count"] == 2
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert "media/2023/Sent/shared_from_other.jpg" in names
        assert "media/2023/Received/group_video.mp4" in names
        index_html = zf.read("index.html").decode("utf-8")
        msgs_match = re.search(r"window\.EXPORT_MESSAGES=(.*?);</script>", index_html)
        assert msgs_match is not None
        msgs_json = msgs_match.group(1)
        for forbidden in ("OtherPerson", "Secret_Group", "Contacts/", "Groups/"):
            assert all(forbidden not in n for n in names)
            assert forbidden not in msgs_json


def test_export_html_zip_group_chat_structure_and_dedup(tmp_path: Path):
    app = _make_android_app(tmp_path, _seed_hardlinked_cross_chat)
    ctx = get_app_viewer_context(app)

    zip_path = tmp_path / "group_clean.zip"
    res = html_exporter.export_chat_html(
        ctx,
        ExportOptions(
            chat_id="41",
            chat_type="group",
            export_format="html",
            include_media=True,
            include_videos=True,
            start_ms=None,
            end_ms=None,
        ),
        zip_path,
    )
    assert res["media_count"] == 3
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert "media/2023/shared_from_other.jpg" in names
        assert "media/2023/dup.jpg" in names
        assert "media/2023/dup_2.jpg" in names
        index_html = zf.read("index.html").decode("utf-8")
        msgs_match = re.search(r"window\.EXPORT_MESSAGES=(.*?);</script>", index_html)
        assert msgs_match is not None
        msgs_json = msgs_match.group(1)
        for forbidden in (
            "OtherPerson",
            "ContactA",
            "GroupB",
            "Contacts/",
            "Groups/",
            "/Sent/",
            "/Received/",
        ):
            assert all(forbidden not in n for n in names)
            assert forbidden not in msgs_json
