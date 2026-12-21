"""Synthetic coverage tests for wab_viewer.routes.media endpoints and helpers."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from unittest.mock import patch

from tests.conftest import (
    make_android_db,
    make_archive_db,
    make_ios_db,
    make_preserved_db,
    seed_android_db,
)
from wab_viewer import main as viewer
from wab_viewer.context import get_app_viewer_context
from wab_viewer.routes import media as media_routes

_JPEG_THUMB = b"\xff\xd8\xff\xe0\x00\x10JFIF_THUMBNAIL_PAYLOAD\xff\xd9"
_PNG_THUMB = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR_THUMBNAIL_PAYLOAD"
_WEBP_THUMB = b"RIFF\x20\x00\x00\x00WEBPVP8 THUMBNAIL_PAYLOAD"


def test_media_helper_edge_cases() -> None:
    assert media_routes._parse_optional_limit(None) is None
    assert media_routes._parse_optional_limit("") is None
    assert media_routes._parse_optional_limit("abc") is None
    assert media_routes._parse_optional_limit("9999", max_limit=200) == 200
    assert media_routes._parse_optional_limit("0", max_limit=200) == 1

    # _select_preferred_archive_row prefers Groups/ for group chats and handles empty paths
    candidates = [
        {"archive_path": "", "from_me": 0},
        {"archive_path": "Contacts/Alice/img.jpg", "from_me": 0},
        {"archive_path": "Groups/Team/img.jpg", "from_me": 0},
    ]
    assert (
        media_routes._select_preferred_archive_row(candidates, "group")["archive_path"]
        == "Groups/Team/img.jpg"
    )


def test_serve_media_security_and_range_edge_cases(tmp_path: Path) -> None:
    wa = make_android_db(tmp_path / "msgstore.db")
    arch = make_archive_db(tmp_path / ".wa_media_archiver.db")
    seed_android_db(wa, arch)
    wa.close()
    arch.close()

    media_dir = tmp_path / "Alice (00123456789)"
    media_dir.mkdir(parents=True)
    sample = media_dir / "sample.bin"
    sample.write_bytes(b"0123456789")
    empty = media_dir / "empty.bin"
    empty.write_bytes(b"")

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        assert client.get("/media/../secret.txt").status_code in (403, 404)
        assert client.get("/media/Alice (00123456789)/missing.bin").status_code == 404

        # Zero-byte Range -> 416
        r_empty = client.get("/media/Alice (00123456789)/empty.bin", headers={"Range": "bytes=0-1"})
        assert r_empty.status_code == 416

        # Invalid Range variants -> 416
        for bad_range in ("items=0-2", "bytes=0-1,2-3", "bytes=-", "bytes=-0", "bytes=99-100"):
            resp = client.get("/media/Alice (00123456789)/sample.bin", headers={"Range": bad_range})
            assert resp.status_code == 416, bad_range

        # Valid suffix range -> 206 last 4 bytes
        r_suf = client.get("/media/Alice (00123456789)/sample.bin", headers={"Range": "bytes=-4"})
        assert r_suf.status_code == 206
        assert r_suf.data == b"6789"
        assert r_suf.headers["Content-Range"] == "bytes 6-9/10"


def test_api_media_links_documents_and_preserved_merge(tmp_path: Path) -> None:
    wa = make_android_db(tmp_path / "msgstore.db")
    arch = make_archive_db(tmp_path / ".wa_media_archiver.db")
    seed_android_db(wa, arch)
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, timestamp, text_data, message_type, key_id) "
        "VALUES (10, 10, 1, 1700000010000, 'https://example.com/1', 0, 'K10')"
    )
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, timestamp, text_data, message_type, key_id) "
        "VALUES (11, 10, 1, 1700000010000, 'https://example.com/2', 0, 'K11')"
    )
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, timestamp, message_type, key_id) "
        "VALUES (12, 10, 0, 1700000012000, 9, 'K12')"
    )
    wa.execute(
        "INSERT INTO message_media (message_row_id, file_path, media_name) VALUES (12, NULL, 'report.pdf')"
    )
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, timestamp, message_type, key_id) "
        "VALUES (13, 10, 0, 1700000013000, 2, 'K13')"
    )
    wa.execute(
        "INSERT INTO message_media (message_row_id, file_path, media_name) VALUES (13, 'Media/Voice Notes/v.opus', 'v.opus')"
    )
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, timestamp, message_type, key_id) "
        "VALUES (14, 10, 0, 1700000014000, 13, 'K14')"
    )
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, timestamp, message_type, key_id) "
        "VALUES (15, 10, 0, 1700000015000, 20, 'K15')"
    )
    wa.commit()
    wa.close()
    arch.close()

    pres = make_preserved_db(tmp_path / "preserved_messages.db")
    pres.execute(
        """
        INSERT INTO preserved_messages (
            stanza_id, msg_id, chat_id, chat_type, from_me, sender, timestamp_ms,
            media_type, text_body, archive_path, is_view_once, preserved_at, preservation_reason, source_platform
        ) VALUES (
            'PRES_VO', 90, '123456789', 'contact', 0, 'Alice', 1700000020000,
            'image', '', NULL, 1, '2026-12-16T00:00:00Z', 'deleted', 'android'
        )
        """
    )
    pres.execute(
        """
        INSERT INTO preserved_messages (
            stanza_id, msg_id, chat_id, chat_type, from_me, sender, timestamp_ms,
            media_type, text_body, archive_path, is_view_once, preserved_at, preservation_reason, source_platform
        ) VALUES (
            'PRES_LINK', 91, '123456789', 'contact', 0, 'Alice', 1700000021000,
            'link', 'https://example.org/pres', NULL, 0, '2026-12-16T00:00:00Z', 'deleted', 'android'
        )
        """
    )
    pres.commit()
    pres.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        # Filters for gif, sticker, voice
        assert (
            len(client.get("/api/media?chat_id=123456789&chat_type=contact&types=gif").get_json())
            == 1
        )
        assert (
            len(
                client.get(
                    "/api/media?chat_id=123456789&chat_type=contact&types=sticker"
                ).get_json()
            )
            == 1
        )
        assert (
            len(client.get("/api/media?chat_id=123456789&chat_type=contact&types=voice").get_json())
            == 1
        )
        assert (
            len(
                client.get(
                    "/api/media?chat_id=123456789&chat_type=contact&types=all&archived=1"
                ).get_json()
            )
            == 0
        )

        # Links pagination with before, before_id, limit
        links = client.get(
            "/api/media/links?chat_id=123456789&chat_type=contact&before=1700000010000&before_id=11&limit=5"
        ).get_json()
        assert any(r["msg_id"] == 10 for r in links)

        # Documents endpoint
        docs = client.get("/api/media/documents?chat_id=123456789&chat_type=contact").get_json()
        assert len(docs) == 1
        assert docs[0]["media_name"] == "report.pdf"

        # Documents when WA DB is unavailable -> []
        ctx = get_app_viewer_context(app)
        with patch.object(ctx, "get_wa", return_value=None):
            assert (
                client.get("/api/media/documents?chat_id=123456789&chat_type=contact").get_json()
                == []
            )

        # Favicon + index fallback when get_cache fails
        fav = client.get("/static/favicon.svg")
        assert fav.status_code == 200
        with patch.object(ctx, "get_cache", side_effect=RuntimeError("no cache")):
            idx_resp = client.get("/")
            assert idx_resp.status_code == 200


def test_api_thumbnail_android_and_preserved_chains(tmp_path: Path) -> None:
    wa = make_android_db(tmp_path / "msgstore.db")
    wa.executescript("""
        CREATE TABLE message_thumbnail (message_row_id INTEGER PRIMARY KEY, thumbnail BLOB);
        CREATE TABLE message_quoted_media (message_row_id INTEGER PRIMARY KEY, thumbnail BLOB);
        CREATE TABLE message_quoted_text (message_row_id INTEGER PRIMARY KEY, thumbnail BLOB);
        CREATE TABLE message_quoted_location (message_row_id INTEGER PRIMARY KEY, thumbnail BLOB);
        CREATE TABLE media_hash_thumbnail (media_hash TEXT PRIMARY KEY, thumbnail BLOB);
        ALTER TABLE message_media ADD COLUMN file_hash TEXT;
    """)
    wa.execute("INSERT INTO jid (_id, user) VALUES (1, '15550101')")
    wa.execute("INSERT INTO chat (_id, jid_row_id, hidden) VALUES (1, 1, 0)")

    # 1. message_thumbnail (PNG)
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (1, 1, 0, 1, 'K1')"
    )
    wa.execute("INSERT INTO message_thumbnail VALUES (1, ?)", (_PNG_THUMB,))

    # 2. media_hash_thumbnail (WebP)
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (2, 1, 0, 1, 'K2')"
    )
    wa.execute("INSERT INTO message_media (message_row_id, file_hash) VALUES (2, 'HASH_2')")
    wa.execute("INSERT INTO media_hash_thumbnail VALUES ('HASH_2', ?)", (_WEBP_THUMB,))

    # 3. message_quoted_media
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (3, 1, 0, 0, 'K3')"
    )
    wa.execute(
        "INSERT INTO message_quoted (message_row_id, chat_row_id, parent_message_chat_row_id, key_id) VALUES (3, 1, 1, 'K_MISS')"
    )
    wa.execute("INSERT INTO message_quoted_media VALUES (3, ?)", (_JPEG_THUMB,))

    # 4. message_quoted_location
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (4, 1, 0, 0, 'K4')"
    )
    wa.execute(
        "INSERT INTO message_quoted (message_row_id, chat_row_id, parent_message_chat_row_id, key_id) VALUES (4, 1, 1, 'K_MISS2')"
    )
    wa.execute("INSERT INTO message_quoted_location VALUES (4, ?)", (_JPEG_THUMB,))

    # 5. Forward quote fallback: msg 5 quotes msg 1 (message_thumbnail)
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (5, 1, 0, 0, 'K5')"
    )
    wa.execute(
        "INSERT INTO message_quoted (message_row_id, chat_row_id, parent_message_chat_row_id, key_id) VALUES (5, 1, 1, 'K1')"
    )

    # 6. Plain text message with no thumbnail -> 404 cached
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (6, 1, 0, 0, 'K6')"
    )
    wa.commit()
    wa.close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()

    # Preserved thumbnail entries
    (tmp_path / "pres_thumb.png").write_bytes(_PNG_THUMB)
    pres = make_preserved_db(tmp_path / "preserved_messages.db")
    pres.execute(
        """
        INSERT INTO preserved_messages (
            stanza_id, msg_id, chat_id, chat_type, from_me, sender, timestamp_ms,
            media_type, text_body, archive_path, quoted_thumbnail, service_metadata,
            preserved_at, preservation_reason, source_platform
        ) VALUES (
            'PRES_STZ_1', 1, '15550101', 'contact', 0, 'Alice', 1700000000000,
            'image', '', 'pres_thumb.png', ?, NULL, '2026-12-16T00:00:00Z', 'deleted', 'android'
        )
        """,
        (_JPEG_THUMB,),
    )
    sm_json = json.dumps(
        {"link_preview": {"thumbnail_b64": base64.b64encode(_JPEG_THUMB).decode()}}
    )
    pres.execute(
        """
        INSERT INTO preserved_messages (
            stanza_id, msg_id, chat_id, chat_type, from_me, sender, timestamp_ms,
            media_type, text_body, archive_path, quoted_thumbnail, service_metadata,
            preserved_at, preservation_reason, source_platform
        ) VALUES (
            'PRES_STZ_2', 2, '15550101', 'contact', 0, 'Alice', 1700000001000,
            'link', 'https://example.com', NULL, NULL, ?, '2026-12-16T00:00:00Z', 'deleted', 'android'
        )
        """,
        (sm_json,),
    )
    pres.commit()
    pres.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        r1 = client.get("/api/thumbnail/1")
        assert r1.status_code == 200 and r1.mimetype == "image/png"

        r2 = client.get("/api/thumbnail/2")
        assert r2.status_code == 200 and r2.mimetype == "image/webp"

        assert client.get("/api/thumbnail/3").status_code == 200
        assert client.get("/api/thumbnail/4").status_code == 200
        assert client.get("/api/thumbnail/5").status_code == 200
        # Stanza ID lookup
        assert client.get("/api/thumbnail/K1").status_code == 200
        # Negative cache 404
        assert client.get("/api/thumbnail/6").status_code == 404
        assert client.get("/api/thumbnail/6").status_code == 404

        # Preserved: quoted=1 -> quoted_thumbnail, default -> archive_path png, row 2 -> link_preview b64
        rp_q = client.get("/api/thumbnail/-1?quoted=1")
        assert rp_q.status_code == 200 and rp_q.mimetype == "image/jpeg"
        rp_a = client.get("/api/thumbnail/-1")
        assert rp_a.status_code == 200 and rp_a.mimetype == "image/png"
        rp_b = client.get("/api/thumbnail/-2")
        assert rp_b.status_code == 200 and rp_b.data == _JPEG_THUMB
        # Stanza fallback directly into preserved_messages.service_metadata
        assert client.get("/api/thumbnail/PRES_STZ_2").status_code == 200


def test_api_thumbnail_ios_disk_and_zmetadata(tmp_path: Path) -> None:
    ios = make_ios_db(tmp_path / "ChatStorage.sqlite")
    ios.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME) VALUES (1, '15550101@s.whatsapp.net', 'Alice')"
    )
    ios.execute(
        "INSERT INTO ZWAMEDIAITEM (Z_PK, ZXMPPTHUMBPATH, ZMETADATA) VALUES (1, 'thumb1.jpg', NULL)"
    )
    ios.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZSTANZAID, ZMESSAGETYPE, ZMEDIAITEM) VALUES (1, 1, 0, 700000000.0, 'IOS_S1', 1, 1)"
    )

    blob = b"\x00\x01prefix" + _JPEG_THUMB + b"suffix"
    ios.execute(
        "INSERT INTO ZWAMEDIAITEM (Z_PK, ZXMPPTHUMBPATH, ZMETADATA) VALUES (2, NULL, ?)", (blob,)
    )
    ios.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZSTANZAID, ZMESSAGETYPE, ZMEDIAITEM) VALUES (2, 1, 0, 700000001.0, 'IOS_S2', 1, 2)"
    )

    # Reply message quoting msg 2 with no own thumbnail
    ios.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZSTANZAID, ZMESSAGETYPE, ZPARENTMESSAGE) VALUES (3, 1, 0, 700000002.0, 'IOS_S3', 1, 2)"
    )
    ios.commit()
    ios.close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()

    thumb_dir = tmp_path / "Whatsapp Databases" / ".thumbnails"
    thumb_dir.mkdir(parents=True)
    (thumb_dir / "thumb1.jpg").write_bytes(_JPEG_THUMB)

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        assert client.get("/api/thumbnail/1").status_code == 200
        assert client.get("/api/thumbnail/2").status_code == 200
        assert client.get("/api/thumbnail/3").status_code == 200
        assert client.get("/api/thumbnail/IOS_S1").status_code == 200


def test_api_media_ios_filters_and_android_quote_thumbnail_fallbacks(tmp_path: Path) -> None:
    # 1. iOS gif / sticker / voice / documents endpoints
    ios_dir = tmp_path / "ios_media"
    ios_dir.mkdir()
    ios = make_ios_db(ios_dir / "ChatStorage.sqlite")
    ios.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME) VALUES (1, '15550101@s.whatsapp.net', 'Alice')"
    )
    ios.execute(
        "INSERT INTO ZWAMEDIAITEM (Z_PK, ZMEDIALOCALPATH, ZTITLE) VALUES (1, 'Media/a.gif', NULL)"
    )
    ios.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZSTANZAID, ZMESSAGETYPE, ZMEDIAITEM) VALUES (1, 1, 0, 700000001.0, 'S1', 11, 1)"
    )
    ios.execute(
        "INSERT INTO ZWAMEDIAITEM (Z_PK, ZMEDIALOCALPATH, ZTITLE) VALUES (2, 'Media/s.webp', NULL)"
    )
    ios.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZSTANZAID, ZMESSAGETYPE, ZMEDIAITEM) VALUES (2, 1, 0, 700000002.0, 'S2', 15, 2)"
    )
    ios.execute(
        "INSERT INTO ZWAMEDIAITEM (Z_PK, ZMEDIALOCALPATH, ZTITLE) VALUES (3, 'Media/doc.pdf', 'doc.pdf')"
    )
    ios.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZSTANZAID, ZMESSAGETYPE, ZMEDIAITEM) VALUES (3, 1, 0, 700000003.0, 'S3', 8, 3)"
    )
    ios.commit()
    ios.close()
    make_archive_db(ios_dir / ".wa_media_archiver.db").close()

    app_i = viewer.create_app(ios_dir, rescan=False)
    app_i.config["TESTING"] = True
    with app_i.test_client() as client:
        assert len(client.get("/api/media?chat_id=1&chat_type=contact&types=gif").get_json()) == 1
        assert (
            len(client.get("/api/media?chat_id=1&chat_type=contact&types=sticker").get_json()) == 1
        )
        assert len(client.get("/api/media/documents?chat_id=1&chat_type=contact").get_json()) == 1

    # 2. Android reverse quote & forward quote thumbnail fallback chains
    and_dir = tmp_path / "android_thumb_chain"
    and_dir.mkdir()
    wa = make_android_db(and_dir / "msgstore.db")
    wa.executescript("""
        CREATE TABLE message_thumbnail (message_row_id INTEGER PRIMARY KEY, thumbnail BLOB);
        CREATE TABLE message_quoted_media (message_row_id INTEGER PRIMARY KEY, thumbnail BLOB);
        CREATE TABLE message_quoted_text (message_row_id INTEGER PRIMARY KEY, thumbnail BLOB);
        CREATE TABLE media_hash_thumbnail (media_hash TEXT PRIMARY KEY, thumbnail BLOB);
        ALTER TABLE message_media ADD COLUMN file_hash TEXT;
    """)
    wa.execute("INSERT INTO jid (_id, user) VALUES (1, '15550101')")
    wa.execute("INSERT INTO chat (_id, jid_row_id, hidden) VALUES (1, 1, 0)")

    # Msg 10 (image with no own thumb) is quoted by msg 11 whose message_quoted_media has the thumb
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (10, 1, 0, 1, 'K10')"
    )
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (11, 1, 0, 0, 'K11')"
    )
    wa.execute(
        "INSERT INTO message_quoted (message_row_id, chat_row_id, parent_message_chat_row_id, key_id) VALUES (11, 1, 1, 'K10')"
    )
    wa.execute("INSERT INTO message_quoted_media VALUES (11, ?)", (_JPEG_THUMB,))

    # Msg 20 (image with media_hash_thumbnail) is quoted by msg 21
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (20, 1, 0, 1, 'K20')"
    )
    wa.execute("INSERT INTO message_media (message_row_id, file_hash) VALUES (20, 'H20')")
    wa.execute("INSERT INTO media_hash_thumbnail VALUES ('H20', ?)", (_PNG_THUMB,))
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (21, 1, 0, 0, 'K21')"
    )
    wa.execute(
        "INSERT INTO message_quoted (message_row_id, chat_row_id, parent_message_chat_row_id, key_id) VALUES (21, 1, 1, 'K20')"
    )

    # Msg 30 (text with message_quoted_text)
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (30, 1, 0, 0, 'K30')"
    )
    wa.execute("INSERT INTO message_quoted_text VALUES (30, ?)", (_JPEG_THUMB,))

    # Msg 40 quotes msg 41 which has message_quoted_media
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (40, 1, 0, 0, 'K40')"
    )
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, message_type, key_id) VALUES (41, 1, 0, 1, 'K41')"
    )
    wa.execute(
        "INSERT INTO message_quoted (message_row_id, chat_row_id, parent_message_chat_row_id, key_id) VALUES (40, 1, 1, 'K41')"
    )
    wa.execute("INSERT INTO message_quoted_media VALUES (41, ?)", (_JPEG_THUMB,))

    wa.commit()
    wa.close()
    make_archive_db(and_dir / ".wa_media_archiver.db").close()

    app_a = viewer.create_app(and_dir, rescan=False)
    app_a.config["TESTING"] = True
    with app_a.test_client() as client:
        assert client.get("/api/thumbnail/10").status_code == 200
        assert client.get("/api/thumbnail/21").status_code == 200
        assert client.get("/api/thumbnail/30").status_code == 200
        assert client.get("/api/thumbnail/40").status_code == 200
