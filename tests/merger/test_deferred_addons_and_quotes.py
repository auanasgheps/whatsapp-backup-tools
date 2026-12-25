"""Tests for Pass 2 deferred add-on resolution and post-pass quote reconciliation in increment_merger."""

from __future__ import annotations

import base64
import logging
import sqlite3

from tests.fixtures.protobuf_factory import (
    build_field,
    build_history_sync_frame,
    build_text_wmi,
)
from wab_archiver import merger as increment_merger

logger = logging.getLogger(__name__)


def _make_pass2_full_db(db_path) -> sqlite3.Connection:
    """Create a synthetic msgstore DB with all tables needed for Pass 2 re-parenting and quote backfill."""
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
            hidden INTEGER DEFAULT 1,
            sort_timestamp INTEGER DEFAULT 0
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
        CREATE TABLE message_edit_info (
            message_row_id INTEGER PRIMARY KEY,
            original_key_id TEXT NOT NULL,
            edited_timestamp INTEGER NOT NULL,
            sender_timestamp INTEGER NOT NULL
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
        CREATE TABLE message_secret (
            message_row_id INTEGER PRIMARY KEY,
            message_secret BLOB
        );
        CREATE TABLE message_association (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_row_id INTEGER NOT NULL,
            parent_message_row_id INTEGER NOT NULL,
            association_type INTEGER
        );

        INSERT INTO jid (user, server, raw_string) VALUES ('15550101', 's.whatsapp.net', '15550101@s.whatsapp.net');
        INSERT INTO chat (jid_row_id, hidden, sort_timestamp) VALUES (1, 1, 0);
    """)
    conn.commit()
    return conn


def _build_protocol_revoke_wmi(
    remote_jid: str, revoke_key_id: str, target_key_id: str, from_me: int, timestamp: int
) -> bytes:
    """Build a standalone ProtocolMessage(REVOKE=0) WMI."""
    key_bytes = (
        build_field(1, 2, remote_jid.encode("utf-8"))
        + build_field(2, 0, from_me)
        + build_field(3, 2, revoke_key_id.encode("utf-8"))
    )
    target_key = (
        build_field(1, 2, remote_jid.encode("utf-8"))
        + build_field(2, 0, from_me)
        + build_field(3, 2, target_key_id.encode("utf-8"))
    )
    proto_msg = build_field(1, 2, target_key) + build_field(2, 0, 0)
    msg_bytes = build_field(12, 2, proto_msg)
    return (
        build_field(1, 2, key_bytes) + build_field(2, 2, msg_bytes) + build_field(3, 0, timestamp)
    )


def _build_protocol_edit_wmi(
    remote_jid: str,
    edit_key_id: str,
    target_key_id: str,
    edited_inner_msg: bytes,
    from_me: int,
    timestamp: int,
    edited_ts_ms: int,
    user_receipts: list[dict] | None = None,
) -> bytes:
    """Build a ProtocolMessage(MESSAGE_EDIT=14) WMI."""
    key_bytes = (
        build_field(1, 2, remote_jid.encode("utf-8"))
        + build_field(2, 0, from_me)
        + build_field(3, 2, edit_key_id.encode("utf-8"))
    )
    target_key = (
        build_field(1, 2, remote_jid.encode("utf-8"))
        + build_field(2, 0, from_me)
        + build_field(3, 2, target_key_id.encode("utf-8"))
    )
    proto_msg = (
        build_field(1, 2, target_key)
        + build_field(2, 0, 14)
        + build_field(14, 2, edited_inner_msg)
        + build_field(15, 0, edited_ts_ms)
    )
    msg_bytes = build_field(12, 2, proto_msg)
    wmi = build_field(1, 2, key_bytes) + build_field(2, 2, msg_bytes) + build_field(3, 0, timestamp)
    for ur in user_receipts or []:
        ub = build_field(1, 2, ur["user_jid"].encode("utf-8"))
        if ur.get("receipt_timestamp"):
            ub += build_field(2, 0, ur["receipt_timestamp"])
        if ur.get("read_timestamp"):
            ub += build_field(3, 0, ur["read_timestamp"])
        wmi += build_field(40, 2, ub)
    return wmi


def test_pass2_deferred_edit_resolves_against_later_target_and_unhides_chat(tmp_path):
    """Out-of-order edit in Pass 2 resolves against target inserted later in Pass 1 and unhides chat."""
    db_path = tmp_path / "msgstore.db"
    conn = _make_pass2_full_db(db_path)

    edited_conv = build_field(1, 2, b"Edited body v2")
    wmi_edit = _build_protocol_edit_wmi(
        "15550101@s.whatsapp.net",
        "EDIT_KEY_1",
        "TARGET_EDIT_1",
        edited_conv,
        1,
        1729000300,
        1729000300000,
    )
    wmi_target = build_text_wmi(
        "15550101@s.whatsapp.net", "TARGET_EDIT_1", "Initial body", 1, 1729000100
    )

    frame = build_history_sync_frame("15550101@s.whatsapp.net", [wmi_edit, wmi_target])
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(frame)

    count = increment_merger.apply_messages_bin(conn, str(bin_path), logger, {}, {}, {})
    assert count == 2

    m_row = conn.execute(
        "SELECT _id, text_data FROM message WHERE key_id = 'TARGET_EDIT_1'"
    ).fetchone()
    assert m_row is not None and m_row[1] == "Edited body v2"

    mei = conn.execute(
        "SELECT original_key_id FROM message_edit_info WHERE message_row_id = ?", (m_row[0],)
    ).fetchone()
    assert mei is not None and mei[0] == "TARGET_EDIT_1"

    ao = conn.execute(
        "SELECT message_add_on_type FROM message_add_on WHERE parent_message_row_id = ?",
        (m_row[0],),
    ).fetchone()
    assert ao is not None and ao[0] == 74

    chat_row = conn.execute("SELECT hidden FROM chat WHERE _id = 1").fetchone()
    assert chat_row[0] == 0
    conn.close()


def test_pass2_deferred_edit_fallback_inserts_standalone_with_aux_tables(tmp_path):
    """When edit target is absent from DB, Pass 2 fallback inserts standalone message with aux tables."""
    db_path = tmp_path / "msgstore.db"
    conn = _make_pass2_full_db(db_path)

    # Note: decode_wmi extracts extendedTextMessage inside MESSAGE_EDIT? Let's use contact/location/extendedText
    # In decode_wmi, proto_type == 14 handles 1 (conversation), 3 (image), 4 (contact), 5 (location), 6 (extendedText), 9 (video)
    edited_ext = build_field(
        6,
        2,
        build_field(1, 2, b"Standalone edited https://example.com/v2")
        + build_field(2, 2, b"https://example.com/v2")
        + build_field(5, 2, b"Updated desc")
        + build_field(6, 2, b"Updated title")
        + build_field(16, 2, b"\xff\xd8\xff\xe0EDITED_LP")
        + build_field(
            17,
            2,
            build_field(1, 2, b"QUOTED_PARENT_1")
            + build_field(2, 2, b"15550101@s.whatsapp.net")
            + build_field(3, 2, build_field(1, 2, b"Quoted text"))
            + build_field(19, 2, b"\xff\xd8\xff\xe0QTHUMB"),
        ),
    )
    wmi_edit = _build_protocol_edit_wmi(
        "15550101@s.whatsapp.net",
        "EDIT_FALLBACK_KEY",
        "MISSING_TARGET_KEY",
        edited_ext,
        1,
        1729000300,
        1729000300000,
        user_receipts=[
            {
                "user_jid": "15550101@s.whatsapp.net",
                "receipt_timestamp": 1729000301000,
                "read_timestamp": 1729000302000,
            },
            {"user_jid": "invalid_jid_skip", "receipt_timestamp": 1729000301000},
        ],
    )

    edited_vcard = build_field(
        4,
        2,
        build_field(1, 2, b"Alice")
        + build_field(2, 2, b"BEGIN:VCARD\nVERSION:3.0\nFN:Alice\nTEL:+1-555-0102\nEND:VCARD"),
    )
    wmi_edit_vcard = _build_protocol_edit_wmi(
        "15550101@s.whatsapp.net",
        "EDIT_FALLBACK_VCARD",
        "MISSING_VCARD_TARGET",
        edited_vcard,
        1,
        1729000305,
        1729000305000,
    )

    frame = build_history_sync_frame("15550101@s.whatsapp.net", [wmi_edit, wmi_edit_vcard])
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(frame)

    count = increment_merger.apply_messages_bin(conn, str(bin_path), logger, {}, {}, {})
    assert count == 2

    m_row = conn.execute(
        "SELECT _id, text_data FROM message WHERE key_id = 'EDIT_FALLBACK_KEY'"
    ).fetchone()
    assert m_row is not None
    assert "Standalone edited" in m_row[1]

    mei = conn.execute(
        "SELECT original_key_id FROM message_edit_info WHERE message_row_id = ?", (m_row[0],)
    ).fetchone()
    assert mei is not None and mei[0] == "MISSING_TARGET_KEY"

    ao = conn.execute(
        "SELECT message_add_on_type FROM message_add_on WHERE parent_message_row_id = ?",
        (m_row[0],),
    ).fetchone()
    assert ao is not None and ao[0] == 74

    assert (
        conn.execute(
            "SELECT read_timestamp FROM receipt_user WHERE message_row_id = ?", (m_row[0],)
        ).fetchone()[0]
        == 1729000302000
    )

    vc_id = conn.execute("SELECT _id FROM message WHERE key_id = 'EDIT_FALLBACK_VCARD'").fetchone()[
        0
    ]
    assert (
        "FN:Alice"
        in conn.execute(
            "SELECT vcard FROM message_vcard WHERE message_row_id = ?", (vc_id,)
        ).fetchone()[0]
    )

    chat_row = conn.execute("SELECT hidden, sort_timestamp FROM chat WHERE _id = 1").fetchone()
    assert chat_row[0] == 0
    assert chat_row[1] >= 1729000300000
    conn.close()


def test_post_pass_quote_reconciliation_via_edit_info_and_thumbnail_backfill(tmp_path):
    """Post-pass quote reconciliation resolves quotes via message_edit_info.original_key_id and backfills message_quoted_media.thumbnail."""
    db_path = tmp_path / "msgstore.db"
    conn = _make_pass2_full_db(db_path)

    # Reply arrives BEFORE parent message; parent was edited (key_id='EDITED_NEW_KEY', original_key_id='ORIG_PARENT_KEY')
    # and parent has a thumbnail in media_hash_thumbnail
    parent_hash = base64.b64encode(b"\x77" * 32).decode("ascii")
    conn.execute(
        "INSERT INTO media_hash_thumbnail (media_hash, thumbnail) VALUES (?, ?)",
        (parent_hash, b"\xff\xd8\xff\xe0BACKFILL_THUMB"),
    )
    conn.commit()

    # Reply quoting ORIG_PARENT_KEY (image message without inline thumbnail)
    q_img = build_field(3, 2, build_field(2, 2, b"image/jpeg"))
    ctx_bytes = (
        build_field(1, 2, b"ORIG_PARENT_KEY")
        + build_field(2, 2, b"15550101@s.whatsapp.net")
        + build_field(3, 2, q_img)
    )
    ext_bytes = build_field(1, 2, b"Replying to edited photo") + build_field(17, 2, ctx_bytes)
    reply_wmi = (
        build_field(
            1,
            2,
            build_field(1, 2, b"15550101@s.whatsapp.net")
            + build_field(2, 0, 1)
            + build_field(3, 2, b"REPLY_TO_EDITED"),
        )
        + build_field(2, 2, build_field(6, 2, ext_bytes))
        + build_field(3, 0, 1729000500)
    )

    # Parent message inserted with key_id='EDITED_NEW_KEY' and edit_info pointing to 'ORIG_PARENT_KEY'
    # We pre-insert the edited parent in DB with message_edit_info and message_media so post-pass finds it via original_key_id
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (300, 1, 0, 'EDITED_NEW_KEY', 1, 1729000400000, 1, 'Edited caption')"
    )
    conn.execute(
        "INSERT INTO message_edit_info (message_row_id, original_key_id, edited_timestamp, sender_timestamp) "
        "VALUES (300, 'ORIG_PARENT_KEY', 1729000450000, 1729000400000)"
    )
    conn.execute(
        "INSERT INTO message_media (message_row_id, chat_row_id, file_hash, mime_type) "
        "VALUES (300, 1, ?, 'image/jpeg')",
        (parent_hash,),
    )
    conn.commit()

    frame = build_history_sync_frame("15550101@s.whatsapp.net", [reply_wmi])
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(frame)

    count = increment_merger.apply_messages_bin(conn, str(bin_path), logger, {}, {}, {})
    assert count == 1

    reply_id = conn.execute("SELECT _id FROM message WHERE key_id = 'REPLY_TO_EDITED'").fetchone()[
        0
    ]
    mq_row = conn.execute(
        "SELECT timestamp, from_me, sender_jid_row_id FROM message_quoted WHERE message_row_id = ?",
        (reply_id,),
    ).fetchone()
    assert mq_row[0] == 1729000400000
    assert mq_row[1] == 0
    assert mq_row[2] == 1

    mqm_thumb = conn.execute(
        "SELECT thumbnail FROM message_quoted_media WHERE message_row_id = ?", (reply_id,)
    ).fetchone()
    assert mqm_thumb is not None and mqm_thumb[0] == b"\xff\xd8\xff\xe0BACKFILL_THUMB"
    conn.close()


def test_pass2_deferred_edit_fallback_empty_receipt_jid_and_unique_collision(tmp_path):
    """Pass 2 fallback edit with empty user_jid uses chat.jid_row_id (not chat._id) and updates on UNIQUE collision."""
    db_path = tmp_path / "msgstore.db"
    conn = _make_pass2_full_db(db_path)

    # Create a UNIQUE constraint on receipt_user(message_row_id, receipt_user_jid_row_id)
    # and make chat._id (10) != chat.jid_row_id (1)
    conn.execute("DELETE FROM chat")
    conn.execute(
        "CREATE UNIQUE INDEX idx_ru_unique ON receipt_user(message_row_id, receipt_user_jid_row_id)"
    )
    conn.execute("INSERT INTO chat (_id, jid_row_id, hidden, sort_timestamp) VALUES (10, 1, 1, 0)")
    conn.commit()

    edited_conv = build_field(1, 2, b"Edited text with empty receipt jid")
    # Build two user_receipt entries with empty user_jid (one with receipt_ts, second with read_ts)
    # to trigger both the chat.jid_row_id fallback and the UNIQUE collision UPDATE path.
    wmi_edit = _build_protocol_edit_wmi(
        "15550101@s.whatsapp.net",
        "EDIT_FB_EMPTY_JID",
        "MISSING_TARGET_EMPTY_JID",
        edited_conv,
        1,
        1729000600,
        1729000600000,
        user_receipts=[
            {"user_jid": "", "receipt_timestamp": 1729000601000},
            {"user_jid": "", "read_timestamp": 1729000602000},
        ],
    )

    frame = build_history_sync_frame("15550101@s.whatsapp.net", [wmi_edit])
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(frame)

    count = increment_merger.apply_messages_bin(conn, str(bin_path), logger, {}, {}, {})
    assert count == 1

    m_id = conn.execute("SELECT _id FROM message WHERE key_id = 'EDIT_FB_EMPTY_JID'").fetchone()[0]
    ru_rows = conn.execute(
        "SELECT receipt_user_jid_row_id, receipt_timestamp, read_timestamp "
        "FROM receipt_user WHERE message_row_id = ?",
        (m_id,),
    ).fetchall()
    assert len(ru_rows) == 1
    assert ru_rows[0][0] == 1  # chat.jid_row_id, NOT chat._id (10)
    assert ru_rows[0][1] == 1729000601000
    assert ru_rows[0][2] == 1729000602000
    conn.close()
