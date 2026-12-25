"""Tests for Case A existing-message updates and Case B auxiliary table replay in increment_merger."""

from __future__ import annotations

import base64
import logging
import sqlite3

import pytest
from tests.fixtures.protobuf_factory import (
    build_audio_wmi,
    build_contact_wmi,
    build_field,
    build_history_sync_frame,
    build_live_location_wmi,
    build_view_once_v2_wmi,
)
from wab_archiver import merger as increment_merger

logger = logging.getLogger(__name__)


def _make_full_aux_db(db_path) -> sqlite3.Connection:
    """Create a synthetic msgstore DB with all auxiliary tables matching ground-truth constraints."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE jid (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            user TEXT NOT NULL,
            server TEXT NOT NULL,
            raw_string TEXT
        );
        CREATE TABLE chat (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            jid_row_id INTEGER NOT NULL UNIQUE,
            subject TEXT,
            hidden INTEGER DEFAULT 0,
            sort_timestamp INTEGER
        );
        CREATE TABLE message (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_row_id INTEGER NOT NULL,
            from_me INTEGER NOT NULL,
            key_id TEXT NOT NULL,
            sender_jid_row_id INTEGER,
            timestamp INTEGER NOT NULL,
            message_type INTEGER NOT NULL,
            text_data TEXT,
            starred INTEGER DEFAULT 0,
            status INTEGER DEFAULT 0
        );
        CREATE TABLE message_media (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_row_id INTEGER NOT NULL,
            chat_row_id INTEGER NOT NULL,
            file_path TEXT,
            file_size INTEGER,
            media_name TEXT,
            message_url TEXT,
            mime_type TEXT,
            file_hash TEXT,
            transferred INTEGER DEFAULT 1
        );
        CREATE TABLE audio_data (
            message_row_id INTEGER PRIMARY KEY,
            waveform BLOB
        );
        CREATE TABLE message_location (
            message_row_id INTEGER PRIMARY KEY,
            chat_row_id INTEGER,
            latitude REAL,
            longitude REAL,
            place_name TEXT,
            place_address TEXT,
            url TEXT,
            live_location_share_duration INTEGER
        );
        CREATE TABLE message_thumbnail (
            message_row_id INTEGER PRIMARY KEY,
            thumbnail BLOB
        );
        CREATE TABLE message_text (
            message_row_id INTEGER PRIMARY KEY,
            description TEXT,
            page_title TEXT,
            url TEXT,
            preview_type INTEGER
        );
        CREATE TABLE mms_thumbnail_metadata (
            message_row_id INTEGER PRIMARY KEY,
            direct_path TEXT,
            media_key BLOB,
            media_key_timestamp INTEGER,
            enc_thumb_hash TEXT,
            thumb_hash TEXT,
            thumb_width INTEGER,
            thumb_height INTEGER,
            transferred INTEGER DEFAULT 0
        );
        CREATE TABLE message_vcard (
            message_row_id INTEGER PRIMARY KEY,
            vcard TEXT
        );
        CREATE TABLE message_view_once_media (
            message_row_id INTEGER PRIMARY KEY,
            state INTEGER NOT NULL
        );
        CREATE TABLE message_revoked (
            message_row_id INTEGER PRIMARY KEY,
            revoked_key_id TEXT,
            admin_jid_row_id INTEGER,
            revoke_timestamp INTEGER
        );
        CREATE TABLE message_quoted (
            message_row_id INTEGER PRIMARY KEY,
            chat_row_id INTEGER NOT NULL,
            parent_message_chat_row_id INTEGER NOT NULL,
            from_me INTEGER NOT NULL,
            key_id TEXT NOT NULL,
            sender_jid_row_id INTEGER,
            timestamp INTEGER,
            message_type INTEGER,
            text_data TEXT
        );
        CREATE TABLE message_quoted_media (
            message_row_id INTEGER PRIMARY KEY,
            thumbnail BLOB,
            mime_type TEXT,
            file_length INTEGER,
            file_size INTEGER,
            media_key BLOB,
            direct_path TEXT,
            message_url TEXT,
            file_hash TEXT,
            enc_file_hash TEXT,
            media_duration INTEGER,
            width INTEGER,
            height INTEGER,
            media_name TEXT
        );
        CREATE TABLE message_quoted_text (
            message_row_id INTEGER PRIMARY KEY,
            thumbnail BLOB
        );
        CREATE TABLE message_mentions (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_row_id INTEGER NOT NULL,
            jid_row_id INTEGER NOT NULL
        );
        CREATE TABLE message_quoted_mentions (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_row_id INTEGER NOT NULL,
            jid_row_id INTEGER NOT NULL
        );
        CREATE TABLE media_hash_thumbnail (
            media_hash TEXT PRIMARY KEY,
            thumbnail BLOB
        );
        CREATE TABLE receipt_user (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_row_id INTEGER NOT NULL,
            receipt_user_jid_row_id INTEGER NOT NULL,
            receipt_timestamp INTEGER,
            read_timestamp INTEGER,
            played_timestamp INTEGER
        );
        CREATE TABLE message_add_on (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_row_id INTEGER,
            from_me INTEGER NOT NULL,
            key_id TEXT NOT NULL,
            sender_jid_row_id INTEGER,
            parent_message_row_id INTEGER NOT NULL,
            status INTEGER DEFAULT 0,
            message_add_on_type INTEGER NOT NULL,
            timestamp INTEGER NOT NULL
        );
        CREATE TABLE message_add_on_reaction (
            message_add_on_row_id INTEGER PRIMARY KEY,
            reaction TEXT NOT NULL,
            sender_timestamp INTEGER NOT NULL
        );

        INSERT INTO jid (user, server, raw_string) VALUES ('15550101', 's.whatsapp.net', '15550101@s.whatsapp.net');
        INSERT INTO chat (jid_row_id) VALUES (1);
    """)
    conn.commit()
    return conn


def _build_full_link_preview_wmi(
    remote_jid: str,
    key_id: str,
    text: str,
    url: str,
    title: str,
    description: str,
    direct_path: str,
    thumb_sha256: bytes,
    thumb_enc_sha256: bytes,
    media_key: bytes,
    jpeg_thumbnail: bytes,
    from_me: int,
    timestamp: int,
) -> bytes:
    """Build an extendedTextMessage WMI with full mms_thumbnail_metadata fields."""
    key_bytes = (
        build_field(1, 2, remote_jid.encode("utf-8"))
        + build_field(2, 0, from_me)
        + build_field(3, 2, key_id.encode("utf-8"))
    )
    ext_bytes = (
        build_field(1, 2, text.encode("utf-8"))
        + build_field(2, 2, url.encode("utf-8"))
        + build_field(5, 2, description.encode("utf-8"))
        + build_field(6, 2, title.encode("utf-8"))
        + build_field(10, 0, 1)
        + build_field(16, 2, jpeg_thumbnail)
        + build_field(19, 2, direct_path.encode("utf-8"))
        + build_field(20, 2, thumb_sha256)
        + build_field(21, 2, thumb_enc_sha256)
        + build_field(22, 2, media_key)
        + build_field(23, 0, timestamp)
        + build_field(24, 0, 120)
        + build_field(25, 0, 240)
    )
    msg_bytes = build_field(6, 2, ext_bytes)
    return (
        build_field(1, 2, key_bytes) + build_field(2, 2, msg_bytes) + build_field(3, 0, timestamp)
    )


def test_case_a_update_revokes_existing_message_and_clears_media(tmp_path):
    """Case A: existing message updated with revoked stub sets message_type=15, writes message_revoked, and clears media/audio."""
    db_path = tmp_path / "msgstore.db"
    conn = _make_full_aux_db(db_path)
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (10, 1, 1, 'KEY_REVOKE_CASE_A', 0, 1729000000000, 2, 'Voice note')"
    )
    conn.execute(
        "INSERT INTO message_media (message_row_id, chat_row_id, file_path, mime_type) "
        "VALUES (10, 1, 'Media/WhatsApp Audio/AUD-01.opus', 'audio/ogg')"
    )
    conn.execute("INSERT INTO audio_data (message_row_id, waveform) VALUES (10, X'010203')")
    conn.commit()

    # messageStubType = 1 (REVOKE) on WebMessageInfo field 24
    key_bytes = (
        build_field(1, 2, b"15550101@s.whatsapp.net")
        + build_field(2, 0, 1)
        + build_field(3, 2, b"KEY_REVOKE_CASE_A")
    )
    wmi_revoked = (
        build_field(1, 2, key_bytes) + build_field(3, 0, 1729000100) + build_field(24, 0, 1)
    )
    frame = build_history_sync_frame("15550101@s.whatsapp.net", [wmi_revoked])

    bins_dir = tmp_path / "bins"
    bins_dir.mkdir()
    bin_path = bins_dir / "messages.bin"
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(frame)

    count = increment_merger.apply_messages_bin(conn, str(bin_path), logger, {}, {}, {})
    assert count == 1

    m_type = conn.execute("SELECT message_type FROM message WHERE _id = 10").fetchone()[0]
    assert m_type == 15
    rev_row = conn.execute(
        "SELECT revoked_key_id FROM message_revoked WHERE message_row_id = 10"
    ).fetchone()
    assert rev_row is not None
    assert rev_row[0] == "KEY_REVOKE_CASE_A"
    assert (
        conn.execute("SELECT COUNT(*) FROM message_media WHERE message_row_id = 10").fetchone()[0]
        == 0
    )
    assert (
        conn.execute("SELECT COUNT(*) FROM audio_data WHERE message_row_id = 10").fetchone()[0] == 0
    )
    conn.close()


def test_case_a_updates_audio_location_and_link_preview(tmp_path):
    """Case A: existing messages updated with audio waveform, location+thumbnail, and link_preview_info."""
    db_path = tmp_path / "msgstore.db"
    conn = _make_full_aux_db(db_path)
    conn.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (?, 1, 1, ?, 0, ?, ?, ?)",
        [
            (20, "KEY_UPD_AUD", 1729000001000, 2, ""),
            (21, "KEY_UPD_LOC", 1729000002000, 16, ""),
            (22, "KEY_UPD_LP", 1729000003000, 0, "https://example.com/post"),
        ],
    )
    conn.commit()

    wmi_aud = build_audio_wmi(
        "15550101@s.whatsapp.net",
        "KEY_UPD_AUD",
        "audio/ogg",
        b"\x11" * 32,
        1024,
        b"\x10\x20\x30\x40",
        1,
        1,
        1729000001,
    )
    wmi_loc = build_live_location_wmi(
        "15550101@s.whatsapp.net",
        "KEY_UPD_LOC",
        48.8566,
        2.3522,
        "Synthetic Plaza",
        900,
        1,
        b"\xff\xd8\xff\xe0LOC",
        1,
        1729000002,
    )
    sha = b"\xaa" * 32
    enc_sha = b"\xbb" * 32
    wmi_lp = _build_full_link_preview_wmi(
        "15550101@s.whatsapp.net",
        "KEY_UPD_LP",
        "Check https://example.com/post",
        "https://example.com/post",
        "Example Post",
        "Synthetic description",
        "/v/t62.1234-24/thumb.enc",
        sha,
        enc_sha,
        b"\xcc" * 32,
        b"\xff\xd8\xff\xe0LP",
        1,
        1729000003,
    )

    frame = build_history_sync_frame("15550101@s.whatsapp.net", [wmi_aud, wmi_loc, wmi_lp])
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(frame)

    count = increment_merger.apply_messages_bin(conn, str(bin_path), logger, {}, {}, {})
    assert count == 3

    # Verify audio_data
    wf = conn.execute("SELECT waveform FROM audio_data WHERE message_row_id = 20").fetchone()
    assert wf is not None and wf[0] == b"\x10\x20\x30\x40"

    # Verify location + thumbnail
    loc = conn.execute(
        "SELECT latitude, longitude FROM message_location WHERE message_row_id = 21"
    ).fetchone()
    assert loc is not None and pytest.approx(loc[0], 0.001) == 48.8566
    loc_thumb = conn.execute(
        "SELECT thumbnail FROM message_thumbnail WHERE message_row_id = 21"
    ).fetchone()
    assert loc_thumb is not None and loc_thumb[0] == b"\xff\xd8\xff\xe0LOC"

    # Verify link_preview_info across message_text, mms_thumbnail_metadata, message_thumbnail
    mt = conn.execute(
        "SELECT description, page_title, url FROM message_text WHERE message_row_id = 22"
    ).fetchone()
    assert mt == ("Synthetic description", "Example Post", "https://example.com/post")

    mms = conn.execute(
        "SELECT direct_path, enc_thumb_hash, thumb_hash, thumb_width, thumb_height "
        "FROM mms_thumbnail_metadata WHERE message_row_id = 22"
    ).fetchone()
    assert mms[0] == "/v/t62.1234-24/thumb.enc"
    assert mms[1] == base64.b64encode(enc_sha).decode("ascii")
    assert mms[2] == base64.b64encode(sha).decode("ascii")
    assert mms[3] == 240 and mms[4] == 120

    lp_thumb = conn.execute(
        "SELECT thumbnail FROM message_thumbnail WHERE message_row_id = 22"
    ).fetchone()
    assert lp_thumb is not None and lp_thumb[0] == b"\xff\xd8\xff\xe0LP"
    conn.close()


def test_case_b_inserts_audio_location_vcard_view_once_and_link_preview(tmp_path):
    """Case B: new messages populate audio_data, message_location+thumbnail, message_vcard, message_view_once_media, and link_preview tables."""
    db_path = tmp_path / "msgstore.db"
    conn = _make_full_aux_db(db_path)

    wmi_aud = build_audio_wmi(
        "15550101@s.whatsapp.net",
        "NEW_AUD",
        "audio/ogg",
        b"\x22" * 32,
        2048,
        b"\x01\x02\x03\x04",
        1,
        0,
        1729000010,
    )
    wmi_loc = build_live_location_wmi(
        "15550101@s.whatsapp.net",
        "NEW_LOC",
        51.5074,
        -0.1278,
        "Test Spot",
        600,
        1,
        b"\xff\xd8\xff\xe0SPOT",
        0,
        1729000011,
    )
    wmi_vcard = build_contact_wmi(
        "15550101@s.whatsapp.net",
        "NEW_VCARD",
        "Alice",
        "BEGIN:VCARD\nVERSION:3.0\nFN:Alice\nTEL:+1-555-0102\nEND:VCARD",
        0,
        1729000012,
    )
    inner_img = build_field(
        3,
        2,
        build_field(1, 2, b"https://cdn.example.com/vo.jpg")
        + build_field(2, 2, b"image/jpeg")
        + build_field(3, 2, b"view once"),
    )
    wmi_vo_out = build_view_once_v2_wmi(
        "15550101@s.whatsapp.net", "NEW_VO_OUT", inner_img, 1, 1729000013
    )
    wmi_vo_in = build_view_once_v2_wmi(
        "15550101@s.whatsapp.net", "NEW_VO_IN", inner_img, 0, 1729000014
    )
    wmi_lp = _build_full_link_preview_wmi(
        "15550101@s.whatsapp.net",
        "NEW_LP",
        "See https://example.com/news",
        "https://example.com/news",
        "Example News",
        "Headline",
        "/v/t62.5555-24/lp.enc",
        b"\x11" * 32,
        b"\x22" * 32,
        b"\x33" * 32,
        b"\xff\xd8\xff\xe0NEWS",
        0,
        1729000015,
    )

    frame = build_history_sync_frame(
        "15550101@s.whatsapp.net",
        [wmi_aud, wmi_loc, wmi_vcard, wmi_vo_out, wmi_vo_in, wmi_lp],
    )
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(frame)

    count = increment_merger.apply_messages_bin(conn, str(bin_path), logger, {}, {}, {})
    assert count == 6

    # Check audio waveform
    aud_id = conn.execute("SELECT _id FROM message WHERE key_id = 'NEW_AUD'").fetchone()[0]
    assert (
        conn.execute(
            "SELECT waveform FROM audio_data WHERE message_row_id = ?", (aud_id,)
        ).fetchone()[0]
        == b"\x01\x02\x03\x04"
    )

    # Check location + thumbnail
    loc_id = conn.execute("SELECT _id FROM message WHERE key_id = 'NEW_LOC'").fetchone()[0]
    assert (
        conn.execute(
            "SELECT thumbnail FROM message_thumbnail WHERE message_row_id = ?", (loc_id,)
        ).fetchone()[0]
        == b"\xff\xd8\xff\xe0SPOT"
    )

    # Check vcard
    vc_id = conn.execute("SELECT _id FROM message WHERE key_id = 'NEW_VCARD'").fetchone()[0]
    assert (
        "FN:Alice"
        in conn.execute(
            "SELECT vcard FROM message_vcard WHERE message_row_id = ?", (vc_id,)
        ).fetchone()[0]
    )

    # Check view once state: from_me=1 -> 2, from_me=0 -> 1
    vo_out_id = conn.execute("SELECT _id FROM message WHERE key_id = 'NEW_VO_OUT'").fetchone()[0]
    vo_in_id = conn.execute("SELECT _id FROM message WHERE key_id = 'NEW_VO_IN'").fetchone()[0]
    assert (
        conn.execute(
            "SELECT state FROM message_view_once_media WHERE message_row_id = ?", (vo_out_id,)
        ).fetchone()[0]
        == 2
    )
    assert (
        conn.execute(
            "SELECT state FROM message_view_once_media WHERE message_row_id = ?", (vo_in_id,)
        ).fetchone()[0]
        == 1
    )

    # Check link preview
    lp_id = conn.execute("SELECT _id FROM message WHERE key_id = 'NEW_LP'").fetchone()[0]
    assert (
        conn.execute(
            "SELECT page_title FROM message_text WHERE message_row_id = ?", (lp_id,)
        ).fetchone()[0]
        == "Example News"
    )
    assert (
        conn.execute(
            "SELECT direct_path FROM mms_thumbnail_metadata WHERE message_row_id = ?", (lp_id,)
        ).fetchone()[0]
        == "/v/t62.5555-24/lp.enc"
    )
    assert (
        conn.execute(
            "SELECT thumbnail FROM message_thumbnail WHERE message_row_id = ?", (lp_id,)
        ).fetchone()[0]
        == b"\xff\xd8\xff\xe0NEWS"
    )
    conn.close()


def test_case_b_quoted_thumbnail_from_media_hash_and_mentions_filtering(tmp_path):
    """Case B: quoted media inherits thumbnail via media_hash_thumbnail, and invalid mention/receipt JIDs are skipped."""
    db_path = tmp_path / "msgstore.db"
    conn = _make_full_aux_db(db_path)

    parent_hash = base64.b64encode(b"\x55" * 32).decode("ascii")
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (50, 1, 0, 'PARENT_HASH_KEY', 1, 1729000000000, 1, 'Photo')"
    )
    conn.execute(
        "INSERT INTO message_media (message_row_id, chat_row_id, file_hash, mime_type) "
        "VALUES (50, 1, ?, 'image/jpeg')",
        (parent_hash,),
    )
    conn.execute(
        "INSERT INTO media_hash_thumbnail (media_hash, thumbnail) VALUES (?, ?)",
        (parent_hash, b"\xff\xd8\xff\xe0HASH_THUMB"),
    )
    conn.commit()

    # Quoted image message without inline thumbnail, plus mentions (valid + invalid) and user_receipts (invalid JID)
    q_img = build_field(3, 2, build_field(2, 2, b"image/jpeg"))
    ctx_bytes = (
        build_field(1, 2, b"PARENT_HASH_KEY")
        + build_field(2, 2, b"15550101@s.whatsapp.net")
        + build_field(3, 2, q_img)
        + build_field(15, 2, b"15550102@s.whatsapp.net")
        + build_field(15, 2, b"not_a_valid_jid")
    )
    ext_bytes = build_field(1, 2, b"Nice photo @15550102") + build_field(17, 2, ctx_bytes)
    msg_bytes = build_field(6, 2, ext_bytes)
    key_bytes = (
        build_field(1, 2, b"15550101@s.whatsapp.net")
        + build_field(2, 0, 1)
        + build_field(3, 2, b"REPLY_TO_HASH")
    )
    ur_invalid = build_field(1, 2, b"bad_jid_format") + build_field(2, 0, 1729000005)
    wmi = (
        build_field(1, 2, key_bytes)
        + build_field(2, 2, msg_bytes)
        + build_field(3, 0, 1729000020)
        + build_field(40, 2, ur_invalid)
    )

    frame = build_history_sync_frame("15550101@s.whatsapp.net", [wmi])
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(frame)

    count = increment_merger.apply_messages_bin(conn, str(bin_path), logger, {}, {}, {})
    assert count == 1

    reply_id = conn.execute("SELECT _id FROM message WHERE key_id = 'REPLY_TO_HASH'").fetchone()[0]
    mqm_thumb = conn.execute(
        "SELECT thumbnail FROM message_quoted_media WHERE message_row_id = ?", (reply_id,)
    ).fetchone()
    assert mqm_thumb is not None and mqm_thumb[0] == b"\xff\xd8\xff\xe0HASH_THUMB"

    # Only the valid mention JID should be inserted
    mentions = conn.execute(
        "SELECT j.raw_string FROM message_mentions mm JOIN jid j ON j._id = mm.jid_row_id WHERE mm.message_row_id = ?",
        (reply_id,),
    ).fetchall()
    assert [r[0] for r in mentions] == ["15550102@s.whatsapp.net"]
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM receipt_user WHERE message_row_id = ?", (reply_id,)
        ).fetchone()[0]
        == 0
    )
    conn.close()


def test_case_a_message_media_updates_in_place_preserving_extra_columns(tmp_path):
    """Case A update modifies message_media in place instead of wiping extra columns via INSERT OR REPLACE."""
    db_path = tmp_path / "msgstore.db"
    conn = _make_full_aux_db(db_path)
    conn.execute("ALTER TABLE message_media ADD COLUMN width INTEGER")
    conn.execute("ALTER TABLE message_media ADD COLUMN height INTEGER")

    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data, status) "
        "VALUES (77, 1, 1, 'IMG_UPD_KEY', 0, 1729000000000, 1, 'Initial', 4)"
    )
    conn.execute(
        "INSERT INTO message_media (_id, message_row_id, chat_row_id, file_path, file_size, mime_type, width, height) "
        "VALUES (555, 77, 1, 'Media/WhatsApp Images/existing.jpg', 4096, 'image/jpeg', 1920, 1080)"
    )
    conn.commit()

    img_msg = build_field(
        3,
        2,
        build_field(1, 2, b"https://example.com/updated.enc")
        + build_field(2, 2, b"image/jpeg")
        + build_field(3, 2, b"Updated caption")
        + build_field(4, 0, 0),
    )
    key_bytes = (
        build_field(1, 2, b"15550101@s.whatsapp.net")
        + build_field(2, 0, 1)
        + build_field(3, 2, b"IMG_UPD_KEY")
    )
    wmi = (
        build_field(1, 2, key_bytes)
        + build_field(2, 2, img_msg)
        + build_field(3, 0, 1729000010)
        + build_field(4, 0, 4)
    )
    frame = build_history_sync_frame("15550101@s.whatsapp.net", [wmi])
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(frame)

    increment_merger.apply_messages_bin(conn, str(bin_path), logger, {}, {}, {})

    row = conn.execute(
        "SELECT _id, file_path, file_size, message_url, width, height "
        "FROM message_media WHERE message_row_id = 77"
    ).fetchone()
    assert row is not None
    assert row[0] == 555  # in-place UPDATE preserved PK
    assert row[1] == "Media/WhatsApp Images/existing.jpg"
    assert row[2] == 4096  # file_size=0 in update did not wipe existing 4096
    assert row[3] == "https://example.com/updated.enc"
    assert row[4] == 1920
    assert row[5] == 1080
    conn.close()
