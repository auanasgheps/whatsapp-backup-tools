"""Synthetic tests for expanded per-increment Android deletion & revocation preservation."""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path

import pytest
from tests.fixtures.protobuf_factory import build_field, encode_varint
from wab_archiver.merger.add_ons import apply_protocol_record
from wab_archiver.merger.runner import apply_increment_folder
from wab_archiver.preservation.android_diff import diff_and_extract_android
from wab_archiver.preservation.storage import open_preservation_db
from wab_viewer.preserved import _hydrate_preserved_rows


def _wrap_history_sync(frames: list[tuple[str, bytes, int]]) -> bytes:
    out = bytearray()
    for remote_jid, wmi_bytes, order_id in frames:
        hs_msg = build_field(1, 2, wmi_bytes) + build_field(2, 0, order_id)
        conv = build_field(1, 2, remote_jid.encode("utf-8")) + build_field(2, 2, hs_msg)
        hs = build_field(2, 2, conv)
        out.extend(encode_varint(len(hs)) + hs)
    return bytes(out)


def _build_text_wmi(remote_jid: str, key_id: str, ts_sec: int, text: str) -> bytes:
    key_msg = (
        build_field(1, 2, remote_jid.encode("utf-8"))
        + build_field(2, 0, 0)
        + build_field(3, 2, key_id.encode("utf-8"))
    )
    e2e = build_field(1, 2, text.encode("utf-8"))
    return build_field(1, 2, key_msg) + build_field(2, 2, e2e) + build_field(3, 0, ts_sec)


def _build_edit_wmi(
    remote_jid: str,
    edit_key_id: str,
    target_key_id: str,
    ts_sec: int,
    new_text: str,
) -> bytes:
    outer_key = (
        build_field(1, 2, remote_jid.encode("utf-8"))
        + build_field(2, 0, 0)
        + build_field(3, 2, edit_key_id.encode("utf-8"))
    )
    target_key = (
        build_field(1, 2, remote_jid.encode("utf-8"))
        + build_field(2, 0, 0)
        + build_field(3, 2, target_key_id.encode("utf-8"))
    )
    edited_e2e = build_field(1, 2, new_text.encode("utf-8"))
    # ProtocolMessage: tag 1 = key, tag 2 = type (14 = MESSAGE_EDIT), tag 14 = editedMessage, tag 15 = timestampMs
    proto_msg = (
        build_field(1, 2, target_key)
        + build_field(2, 0, 14)
        + build_field(14, 2, edited_e2e)
        + build_field(15, 0, ts_sec * 1000)
    )
    e2e = build_field(12, 2, proto_msg)
    return build_field(1, 2, outer_key) + build_field(2, 2, e2e) + build_field(3, 0, ts_sec)


def _build_protocol_revoke_wmi(
    remote_jid: str,
    revoke_key_id: str,
    target_key_id: str,
    ts_sec: int,
    participant: str | None = None,
) -> bytes:
    outer_key = (
        build_field(1, 2, remote_jid.encode("utf-8"))
        + build_field(2, 0, 0)
        + build_field(3, 2, revoke_key_id.encode("utf-8"))
    )
    target_key = (
        build_field(1, 2, remote_jid.encode("utf-8"))
        + build_field(2, 0, 0)
        + build_field(3, 2, target_key_id.encode("utf-8"))
    )
    proto_msg = build_field(1, 2, target_key) + build_field(2, 0, 0)
    e2e = build_field(12, 2, proto_msg)
    wmi = build_field(1, 2, outer_key) + build_field(2, 2, e2e) + build_field(3, 0, ts_sec)
    if participant:
        wmi += build_field(5, 2, participant.encode("utf-8"))
    return wmi


def _create_archive_db(
    output_root: Path,
    contacts: list[tuple[str, str]],
    archive_copies: list[tuple[str, str]] | None = None,
) -> Path:
    arch_path = output_root / ".wa_media_archiver.db"
    conn = sqlite3.connect(str(arch_path))
    conn.executescript(
        """
        CREATE TABLE contacts (
            number TEXT PRIMARY KEY,
            display_name TEXT,
            folder TEXT
        );
        CREATE TABLE archive_copies (
            original_path TEXT PRIMARY KEY,
            archive_path TEXT NOT NULL
        );
        """
    )
    conn.executemany("INSERT INTO contacts (number, display_name) VALUES (?, ?)", contacts)
    if archive_copies:
        conn.executemany(
            "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
            archive_copies,
        )
    conn.commit()
    conn.close()
    return arch_path


def _create_full_msgstore_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE jid (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            user TEXT NOT NULL,
            server TEXT NOT NULL,
            agent INTEGER DEFAULT 0,
            device INTEGER DEFAULT 0,
            type INTEGER DEFAULT 0,
            raw_string TEXT
        );
        CREATE TABLE jid_map (
            lid_row_id INTEGER PRIMARY KEY,
            jid_row_id INTEGER NOT NULL
        );
        CREATE TABLE chat (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            jid_row_id INTEGER UNIQUE,
            hidden INTEGER DEFAULT 0,
            subject TEXT,
            description TEXT,
            created_timestamp INTEGER,
            creator_jid_row_id INTEGER,
            ephemeral_expiration INTEGER DEFAULT 0,
            archived INTEGER DEFAULT 0,
            sort_timestamp INTEGER DEFAULT 0,
            last_message_row_id INTEGER,
            display_message_row_id INTEGER
        );
        CREATE TABLE group_participant_user (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_jid_row_id INTEGER NOT NULL,
            user_jid_row_id INTEGER NOT NULL,
            rank INTEGER DEFAULT 0
        );
        CREATE TABLE call_log (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            jid_row_id INTEGER NOT NULL,
            from_me INTEGER NOT NULL,
            call_id TEXT NOT NULL,
            transaction_id INTEGER DEFAULT 0,
            timestamp INTEGER NOT NULL,
            video_call INTEGER DEFAULT 0,
            duration INTEGER DEFAULT 0,
            call_result INTEGER DEFAULT 0,
            bytes_transferred INTEGER DEFAULT 0,
            group_jid_row_id INTEGER DEFAULT 0
        );
        CREATE TABLE call_log_participant_v2 (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            call_log_row_id INTEGER NOT NULL,
            jid_row_id INTEGER NOT NULL,
            call_result INTEGER DEFAULT 0
        );
        CREATE TABLE message (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_row_id INTEGER NOT NULL,
            from_me INTEGER NOT NULL,
            key_id TEXT NOT NULL,
            sender_jid_row_id INTEGER NOT NULL DEFAULT 0,
            status INTEGER DEFAULT 0,
            timestamp INTEGER NOT NULL,
            received_timestamp INTEGER DEFAULT 0,
            message_type INTEGER NOT NULL,
            text_data TEXT,
            starred INTEGER DEFAULT 0,
            sort_id INTEGER DEFAULT 0
        );
        CREATE TABLE message_media (
            message_row_id INTEGER PRIMARY KEY,
            chat_row_id INTEGER NOT NULL,
            file_path TEXT,
            file_size INTEGER,
            media_name TEXT,
            message_url TEXT,
            mime_type TEXT,
            file_hash TEXT,
            transferred INTEGER DEFAULT 1
        );
        CREATE TABLE sticker_audio_media (
            message_row_id INTEGER PRIMARY KEY,
            url TEXT,
            mimetype TEXT,
            duration_seconds INTEGER,
            file_path TEXT,
            transferred INTEGER DEFAULT 0
        );
        CREATE TABLE message_quoted (
            message_row_id INTEGER PRIMARY KEY,
            chat_row_id INTEGER NOT NULL,
            from_me INTEGER NOT NULL,
            key_id TEXT,
            sender_jid_row_id INTEGER,
            timestamp INTEGER,
            text_data TEXT
        );
        CREATE TABLE message_system (
            message_row_id INTEGER PRIMARY KEY,
            action_type INTEGER NOT NULL
        );
        CREATE TABLE message_system_chat_participant (
            message_row_id INTEGER NOT NULL,
            user_jid_row_id INTEGER NOT NULL
        );
        CREATE TABLE message_edit_info (
            message_row_id INTEGER PRIMARY KEY,
            original_key_id TEXT,
            edited_timestamp INTEGER,
            sender_timestamp INTEGER
        );
        CREATE TABLE message_revoked (
            message_row_id INTEGER PRIMARY KEY,
            revoked_key_id TEXT,
            admin_jid_row_id INTEGER,
            revoke_timestamp INTEGER
        );
        CREATE TABLE message_add_on (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            parent_message_row_id INTEGER NOT NULL,
            from_me INTEGER NOT NULL,
            sender_jid_row_id INTEGER,
            status INTEGER DEFAULT 0,
            message_add_on_type INTEGER NOT NULL,
            timestamp INTEGER NOT NULL,
            key_id TEXT NOT NULL,
            chat_row_id INTEGER
        );
        """
    )
    conn.commit()
    return conn


def test_deleted_call_log_and_participants_preserved(tmp_path: Path) -> None:
    """call_log_participant_v2_deleted + call_log_deleted in one increment preserve full call + roster."""
    db_path = tmp_path / "msgstore.db"
    out_root = tmp_path / "archive"
    out_root.mkdir()
    _create_archive_db(out_root, [("15550101", "Alice"), ("15550102", "Bob")])

    conn = _create_full_msgstore_db(db_path)
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (2, '15550102', 's.whatsapp.net', '15550102@s.whatsapp.net')"
    )
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (3, '1203630001', 'g.us', '1203630001@g.us')"
    )
    conn.execute(
        "INSERT INTO call_log (_id, jid_row_id, from_me, call_id, timestamp, video_call, duration, call_result, bytes_transferred, group_jid_row_id) "
        "VALUES (50, 1, 0, 'CALL_SYNTH_001', 1700001000000, 1, 145, 5, 204800, 3)"
    )
    conn.execute(
        "INSERT INTO call_log_participant_v2 (_id, call_log_row_id, jid_row_id, call_result) VALUES (101, 50, 1, 5)"
    )
    conn.execute(
        "INSERT INTO call_log_participant_v2 (_id, call_log_row_id, jid_row_id, call_result) VALUES (102, 50, 2, 2)"
    )
    conn.commit()

    inc_dir = tmp_path / "inc_calls"
    inc_dir.mkdir()
    (inc_dir / "header.json").write_text(
        json.dumps({"creation_date": 1700002000}), encoding="utf-8"
    )
    (inc_dir / "call_log_participant_v2_deleted_1.json").write_text(
        json.dumps([101, 102]), encoding="utf-8"
    )
    (inc_dir / "call_log_deleted_1.json").write_text(json.dumps([50]), encoding="utf-8")

    stats = apply_increment_folder(
        conn,
        str(inc_dir),
        logging.getLogger("test"),
        {},
        {},
        {},
        {},
        None,
        str(out_root),
        {},
    )
    conn.close()

    assert stats["calls_preserved"] == 1
    pres_conn = open_preservation_db(str(out_root))
    row = pres_conn.execute(
        "SELECT call_id, chat_id, chat_jid, caller_name, is_video, duration_seconds, is_group_call, participants "
        "FROM preserved_calls WHERE call_id = 'CALL_SYNTH_001'"
    ).fetchone()
    pres_conn.close()

    assert row is not None
    assert row["chat_id"] == "1203630001"
    assert row["chat_jid"] == "1203630001@g.us"
    assert row["caller_name"] == "Alice"
    assert row["is_video"] == 1
    assert row["duration_seconds"] == 145
    assert row["is_group_call"] == 1
    participants = json.loads(row["participants"])
    assert len(participants) == 2
    assert {p["name"] for p in participants} == {"Alice", "Bob"}


def test_deleted_group_roster_and_implicit_orphan_messages_preserved(tmp_path: Path) -> None:
    """Deleting group_participant_user + chat preserves members_json and unlisted orphan messages."""
    db_path = tmp_path / "msgstore.db"
    out_root = tmp_path / "archive"
    out_root.mkdir()
    _create_archive_db(out_root, [("15550101", "Alice"), ("15550102", "Bob")])

    conn = _create_full_msgstore_db(db_path)
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (2, '15550102', 's.whatsapp.net', '15550102@s.whatsapp.net')"
    )
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (3, '1203630009', 'g.us', '1203630009@g.us')"
    )
    conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, description) VALUES (10, 3, 'Project Alpha', 'Synthetic group')"
    )
    conn.execute(
        "INSERT INTO group_participant_user (_id, group_jid_row_id, user_jid_row_id, rank) VALUES (1, 3, 1, 1)"
    )
    conn.execute(
        "INSERT INTO group_participant_user (_id, group_jid_row_id, user_jid_row_id, rank) VALUES (2, 3, 2, 0)"
    )
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (100, 10, 0, 'GRP_LISTED', 1, 1700001000000, 0, 'Listed in deletedMessages')"
    )
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (101, 10, 0, 'GRP_ORPHAN', 2, 1700001005000, 0, 'Implicitly orphaned by chat delete')"
    )
    conn.commit()

    inc_dir = tmp_path / "inc_grp_del"
    inc_dir.mkdir()
    (inc_dir / "header.json").write_text(
        json.dumps({"creation_date": 1700002000}), encoding="utf-8"
    )
    (inc_dir / "group_participant_user_deleted_1.json").write_text(
        json.dumps([1, 2]), encoding="utf-8"
    )
    (inc_dir / "chat_deleted_1.json").write_text(json.dumps([10]), encoding="utf-8")
    (inc_dir / "deletedMessages_1.json").write_text(json.dumps([100]), encoding="utf-8")

    stats = apply_increment_folder(
        conn,
        str(inc_dir),
        logging.getLogger("test"),
        {},
        {},
        {},
        {},
        None,
        str(out_root),
        {},
    )
    conn.close()

    assert stats["messages_preserved"] == 2
    pres_conn = open_preservation_db(str(out_root))
    msgs = pres_conn.execute(
        "SELECT stanza_id, sender, text_body, preservation_reason FROM preserved_messages ORDER BY stanza_id"
    ).fetchall()
    chat_row = pres_conn.execute(
        "SELECT chat_id, subject, members_json FROM preserved_chats WHERE chat_type = 'group'"
    ).fetchone()
    pres_conn.close()

    assert [(m["stanza_id"], m["sender"], m["preservation_reason"]) for m in msgs] == [
        ("GRP_LISTED", "Alice", "chat_deleted"),
        ("GRP_ORPHAN", "Bob", "chat_deleted"),
    ]
    assert chat_row is not None
    assert chat_row["subject"] == "Project Alpha"
    members = json.loads(chat_row["members_json"])
    assert len(members) == 2
    assert {m["name"] for m in members} == {"Alice", "Bob"}


def test_incremental_enrichment_parity_contacts_system_admin_revoke_and_sticker_audio(
    tmp_path: Path,
) -> None:
    """Enrichment parity: contact names, system service_metadata, admin revoke metadata, and audio stickers."""
    db_path = tmp_path / "msgstore.db"
    out_root = tmp_path / "archive"
    out_root.mkdir()
    _create_archive_db(
        out_root,
        [("15550101", "Alice"), ("15550102", "Bob")],
        [("Media/WhatsApp Stickers/STK-AUDIO-1.ogg", "2025/01/STK-AUDIO-1.ogg")],
    )

    conn = _create_full_msgstore_db(db_path)
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (2, '15550102', 's.whatsapp.net', '15550102@s.whatsapp.net')"
    )
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (3, '1203630010', 'g.us', '1203630010@g.us')"
    )
    conn.execute("INSERT INTO chat (_id, jid_row_id, subject) VALUES (10, 3, 'Parity Group')")
    # Message 1: reply with quoted sender (deleted)
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (1, 10, 0, 'KEY_QUOTED', 1, 1700001000000, 0, 'Replying to Bob')"
    )
    conn.execute(
        "INSERT INTO message_quoted (message_row_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, text_data) "
        "VALUES (1, 10, 0, 'KEY_ORIG', 2, 1700000900000, 'Bob said hi')"
    )
    # Message 2: system message (deleted)
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (2, 10, 0, 'KEY_SYS', 1, 1700001001000, 7, 'Added Bob')"
    )
    conn.execute("INSERT INTO message_system (message_row_id, action_type) VALUES (2, 12)")
    conn.execute(
        "INSERT INTO message_system_chat_participant (message_row_id, user_jid_row_id) VALUES (2, 2)"
    )
    # Message 3: audio sticker (deleted)
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (3, 10, 0, 'KEY_ASTK', 2, 1700001002000, 20, NULL)"
    )
    conn.execute(
        "INSERT INTO message_media (message_row_id, chat_row_id, file_path, mime_type) "
        "VALUES (3, 10, 'Media/WhatsApp Stickers/STK-1.webp', 'image/webp')"
    )
    conn.execute(
        "INSERT INTO sticker_audio_media (message_row_id, mimetype, duration_seconds, file_path, transferred) "
        "VALUES (3, 'audio/ogg; codecs=opus', 4, 'Media/WhatsApp Stickers/STK-AUDIO-1.ogg', 1)"
    )
    # Message 4: target for admin revoke (stub_type=68 / message_type=64 via direct Case A)
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (4, 10, 0, 'KEY_ADMIN_REV', 2, 1700001003000, 0, 'Off-topic message')"
    )
    conn.commit()

    inc_dir = tmp_path / "inc_parity"
    inc_dir.mkdir()
    (inc_dir / "header.json").write_text(
        json.dumps({"creation_date": 1700002000}), encoding="utf-8"
    )
    (inc_dir / "deletedMessages_1.json").write_text(json.dumps([1, 2, 3]), encoding="utf-8")

    # Build direct admin revoke WMI (tag 24 = StubType.ADMIN_REVOKE = 132 -> message_type=64, tag 5 = participant = Alice)
    rev_key = (
        build_field(1, 2, b"1203630010@g.us")
        + build_field(2, 0, 0)
        + build_field(3, 2, b"KEY_ADMIN_REV")
    )
    rev_wmi = (
        build_field(1, 2, rev_key)
        + build_field(3, 0, 1700001500)
        + build_field(5, 2, b"15550101@s.whatsapp.net")
        + build_field(24, 0, 132)
    )
    (inc_dir / "messages.bin").write_bytes(_wrap_history_sync([("1203630010@g.us", rev_wmi, 5)]))

    apply_increment_folder(
        conn,
        str(inc_dir),
        logging.getLogger("test"),
        {},
        {},
        {},
        {},
        None,
        str(out_root),
        {},
    )
    conn.close()

    pres_conn = open_preservation_db(str(out_root))
    rows_by_key = {
        r["stanza_id"]: r
        for r in pres_conn.execute("SELECT rowid, * FROM preserved_messages").fetchall()
    }
    pres_conn.close()

    assert rows_by_key["KEY_QUOTED"]["sender"] == "Alice"
    assert rows_by_key["KEY_QUOTED"]["quoted_sender"] == "Bob"

    sys_meta = json.loads(rows_by_key["KEY_SYS"]["service_metadata"])
    assert sys_meta["action_type"] == 12
    assert sys_meta["participant_name"] == "Bob"

    admin_meta = json.loads(rows_by_key["KEY_ADMIN_REV"]["service_metadata"])
    assert rows_by_key["KEY_ADMIN_REV"]["preservation_reason"] == "revoked_by_admin"
    assert admin_meta["revoked_by"] == "admin"
    assert admin_meta["admin_jid"] == "15550101@s.whatsapp.net"
    assert admin_meta["admin_name"] == "Alice"
    assert admin_meta["revoke_timestamp"] == 1700001500000

    stk_meta = json.loads(rows_by_key["KEY_ASTK"]["service_metadata"])
    assert stk_meta["sticker_audio"]["path"] == "2025/01/STK-AUDIO-1.ogg"
    assert stk_meta["sticker_audio"]["duration"] == 4
    assert stk_meta["sticker_audio"]["mime"] == "audio/ogg; codecs=opus"

    # Viewer hydration unpacks sticker_audio seamlessly
    hydrated = _hydrate_preserved_rows([rows_by_key["KEY_ASTK"]])[0]
    assert hydrated["sticker_audio_path"] == "2025/01/STK-AUDIO-1.ogg"
    assert hydrated["sticker_audio_duration"] == 4
    assert hydrated["sticker_audio_mime"] == "audio/ogg; codecs=opus"


def test_cross_increment_pre_edit_text_preserved_on_subsequent_delete(tmp_path: Path) -> None:
    """Inc 1 insert -> Inc 2 edit (stays live, not preserved) -> Inc 3 delete preserves original_text_body."""
    db_path = tmp_path / "msgstore.db"
    out_root = tmp_path / "archive"
    out_root.mkdir()
    conn = _create_full_msgstore_db(db_path)
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    conn.execute("INSERT INTO chat (_id, jid_row_id) VALUES (1, 1)")
    conn.commit()

    pre_edit_texts: dict[str, str] = {}
    logger = logging.getLogger("test")

    # Increment 1: insert message
    inc1 = tmp_path / "inc1"
    inc1.mkdir()
    (inc1 / "header.json").write_text(json.dumps({"creation_date": 1700001000}), encoding="utf-8")
    (inc1 / "messages.bin").write_bytes(
        _wrap_history_sync(
            [
                (
                    "15550101@s.whatsapp.net",
                    _build_text_wmi(
                        "15550101@s.whatsapp.net", "KEY_EDIT_FLOW", 1700000500, "Original text v1"
                    ),
                    10,
                )
            ]
        )
    )
    apply_increment_folder(
        conn, str(inc1), logger, {}, {}, {}, {}, None, str(out_root), pre_edit_texts
    )

    # Increment 2: edit message (should NOT write to preserved_messages.db while still live)
    inc2 = tmp_path / "inc2"
    inc2.mkdir()
    (inc2 / "header.json").write_text(json.dumps({"creation_date": 1700002000}), encoding="utf-8")
    (inc2 / "messages.bin").write_bytes(
        _wrap_history_sync(
            [
                (
                    "15550101@s.whatsapp.net",
                    _build_edit_wmi(
                        "15550101@s.whatsapp.net",
                        "KEY_EDIT_CMD",
                        "KEY_EDIT_FLOW",
                        1700001500,
                        "Edited text v2",
                    ),
                    11,
                )
            ]
        )
    )
    stats2 = apply_increment_folder(
        conn, str(inc2), logger, {}, {}, {}, {}, None, str(out_root), pre_edit_texts
    )
    assert stats2["messages_preserved"] == 0
    assert pre_edit_texts["KEY_EDIT_FLOW"] == "Original text v1"
    assert not (out_root / "Whatsapp Databases" / "preserved_messages.db").exists()

    # Increment 3: delete edited message
    inc3 = tmp_path / "inc3"
    inc3.mkdir()
    (inc3 / "header.json").write_text(json.dumps({"creation_date": 1700003000}), encoding="utf-8")
    (inc3 / "deletedMessages_1.json").write_text(json.dumps([10]), encoding="utf-8")
    stats3 = apply_increment_folder(
        conn, str(inc3), logger, {}, {}, {}, {}, None, str(out_root), pre_edit_texts
    )
    conn.close()

    assert stats3["messages_preserved"] == 1
    pres_conn = open_preservation_db(str(out_root))
    row = pres_conn.execute(
        "SELECT text_body, original_text_body, is_edited FROM preserved_messages WHERE stanza_id = 'KEY_EDIT_FLOW'"
    ).fetchone()
    pres_conn.close()

    assert row is not None
    assert row["text_body"] == "Edited text v2"
    assert row["original_text_body"] == "Original text v1"
    assert row["is_edited"] == 1


def test_single_increment_batching_and_telemetry(tmp_path: Path) -> None:
    """Multiple revokes, message deletions, and call deletions flush in one batched session per increment."""
    db_path = tmp_path / "msgstore.db"
    out_root = tmp_path / "archive"
    out_root.mkdir()
    conn = _create_full_msgstore_db(db_path)
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    conn.execute("INSERT INTO chat (_id, jid_row_id) VALUES (1, 1)")
    for mid, key, txt in (
        (1, "K_REV_1", "Revoke target 1"),
        (2, "K_REV_2", "Revoke target 2"),
        (3, "K_DEL_1", "Delete target 1"),
        (4, "K_DEL_2", "Delete target 2"),
    ):
        conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
            "VALUES (?, 1, 0, ?, 0, 1700001000000, 0, ?)",
            (mid, key, txt),
        )
    conn.execute(
        "INSERT INTO call_log (_id, jid_row_id, from_me, call_id, timestamp, video_call, duration, call_result) "
        "VALUES (7, 1, 1, 'CALL_BATCH_1', 1700001000000, 0, 30, 5)"
    )
    conn.commit()

    inc_dir = tmp_path / "inc_batch"
    inc_dir.mkdir()
    (inc_dir / "header.json").write_text(
        json.dumps({"creation_date": 1700002000}), encoding="utf-8"
    )
    (inc_dir / "call_log_deleted_1.json").write_text(json.dumps([7]), encoding="utf-8")
    (inc_dir / "deletedMessages_1.json").write_text(json.dumps([3, 4]), encoding="utf-8")
    (inc_dir / "messages.bin").write_bytes(
        _wrap_history_sync(
            [
                (
                    "15550101@s.whatsapp.net",
                    _build_protocol_revoke_wmi(
                        "15550101@s.whatsapp.net", "REV_CMD_1", "K_REV_1", 1700001100
                    ),
                    20,
                ),
                (
                    "15550101@s.whatsapp.net",
                    _build_protocol_revoke_wmi(
                        "15550101@s.whatsapp.net", "REV_CMD_2", "K_REV_2", 1700001200
                    ),
                    21,
                ),
            ]
        )
    )

    stats = apply_increment_folder(
        conn,
        str(inc_dir),
        logging.getLogger("test"),
        {},
        {},
        {},
        {},
        None,
        str(out_root),
        {},
    )
    conn.close()

    assert stats["messages_preserved"] == 4
    assert stats["calls_preserved"] == 1

    pres_conn = open_preservation_db(str(out_root))
    runs = pres_conn.execute(
        "SELECT messages_preserved, calls_preserved FROM preservation_runs ORDER BY run_id"
    ).fetchall()
    pres_conn.close()

    assert [(r["messages_preserved"], r["calls_preserved"]) for r in runs] == [(4, 0), (0, 1)]


def test_full_diff_android_preserves_sticker_audio_metadata(tmp_path: Path) -> None:
    """Full-backup Android diff also preserves sticker_audio_media into service_metadata."""
    out_root = tmp_path / "archive"
    out_root.mkdir()
    arch_path = _create_archive_db(
        out_root,
        [("15550101", "Alice")],
        [("Media/WhatsApp Stickers/STK-FULL.ogg", "2025/02/STK-FULL.ogg")],
    )

    old_db = tmp_path / "old_msgstore.db"
    new_db = tmp_path / "new_msgstore.db"

    old_conn = _create_full_msgstore_db(old_db)
    old_conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    old_conn.execute("INSERT INTO chat (_id, jid_row_id) VALUES (1, 1)")
    old_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (1, 1, 0, 'KEY_FULL_ASTK', 0, 1700001000000, 20, NULL)"
    )
    old_conn.execute(
        "INSERT INTO message_media (message_row_id, chat_row_id, file_path, mime_type) "
        "VALUES (1, 1, 'Media/WhatsApp Stickers/STK-FULL.webp', 'image/webp')"
    )
    old_conn.execute(
        "INSERT INTO sticker_audio_media (message_row_id, mimetype, duration_seconds, file_path, transferred) "
        "VALUES (1, 'audio/ogg; codecs=opus', 6, 'Media/WhatsApp Stickers/STK-FULL.ogg', 1)"
    )
    old_conn.commit()
    old_conn.close()

    new_conn = _create_full_msgstore_db(new_db)
    new_conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    new_conn.execute("INSERT INTO chat (_id, jid_row_id) VALUES (1, 1)")
    new_conn.commit()
    new_conn.close()

    extracted = diff_and_extract_android(
        str(old_db), str(new_db), str(arch_path), logging.getLogger("test")
    )
    assert len(extracted) == 1
    meta = json.loads(extracted[0]["service_metadata"])
    assert meta["sticker_audio"]["path"] == "2025/02/STK-FULL.ogg"
    assert meta["sticker_audio"]["duration"] == 6


def test_protocol_admin_revoke_preserves_type_64_and_admin_jid(tmp_path: Path) -> None:
    """Protocol admin revoke (message_type=64) sets message_type=64, admin_jid_row_id, and service_metadata."""
    db_path = tmp_path / "msgstore.db"
    out_root = tmp_path / "archive"
    out_root.mkdir()
    _create_archive_db(out_root, [("15550101", "Alice"), ("15550102", "Bob")])

    conn = _create_full_msgstore_db(db_path)
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (2, '15550102', 's.whatsapp.net', '15550102@s.whatsapp.net')"
    )
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (3, '1203630020', 'g.us', '1203630020@g.us')"
    )
    conn.execute("INSERT INTO chat (_id, jid_row_id, subject) VALUES (10, 3, 'Admin Group')")
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (1, 10, 0, 'KEY_PROTO_ADM', 2, 1700001000000, 0, 'Rule-breaking post')"
    )
    conn.commit()

    applied = apply_protocol_record(
        conn,
        {
            "message_type": 64,
            "participant": "15550101@s.whatsapp.net",
            "revoke_info": {"target_key_id": "KEY_PROTO_ADM"},
        },
        1,
        0,
        1700001500000,
        {},
        {},
        logging.getLogger("test"),
        10,
        {},
        str(out_root),
    )
    conn.commit()
    assert applied is True

    live_type = conn.execute("SELECT message_type FROM message WHERE _id = 1").fetchone()[0]
    rev_row = conn.execute(
        "SELECT admin_jid_row_id, revoke_timestamp FROM message_revoked WHERE message_row_id = 1"
    ).fetchone()
    conn.close()

    assert live_type == 64
    assert rev_row == (1, 1700001500000)

    pres_conn = open_preservation_db(str(out_root))
    p_row = pres_conn.execute(
        "SELECT preservation_reason, text_body, service_metadata FROM preserved_messages WHERE stanza_id = 'KEY_PROTO_ADM'"
    ).fetchone()
    pres_conn.close()

    assert p_row["preservation_reason"] == "revoked_by_admin"
    assert p_row["text_body"] == "Rule-breaking post"
    meta = json.loads(p_row["service_metadata"])
    assert meta["revoked_by"] == "admin"
    assert meta["admin_name"] == "Alice"
    assert meta["admin_jid"] == "15550101@s.whatsapp.net"


def test_deleted_call_log_by_string_call_id_preserved(tmp_path: Path) -> None:
    """call_log_deleted_*.json using string 'call:...' IDs preserves the call into preserved_calls."""
    db_path = tmp_path / "msgstore.db"
    out_root = tmp_path / "archive"
    out_root.mkdir()
    _create_archive_db(out_root, [("15550101", "Alice")])

    conn = _create_full_msgstore_db(db_path)
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    conn.execute(
        "INSERT INTO call_log (_id, jid_row_id, from_me, call_id, timestamp, video_call, duration, call_result) "
        "VALUES (9, 1, 0, 'call:SYNTH_STR_01', 1700001000000, 0, 42, 5)"
    )
    conn.commit()

    inc_dir = tmp_path / "inc_str_call"
    inc_dir.mkdir()
    (inc_dir / "header.json").write_text(
        json.dumps({"creation_date": 1700002000}), encoding="utf-8"
    )
    (inc_dir / "call_log_deleted_1.json").write_text(
        json.dumps(["call:SYNTH_STR_01"]), encoding="utf-8"
    )

    stats = apply_increment_folder(
        conn, str(inc_dir), logging.getLogger("test"), {}, {}, {}, {}, None, str(out_root), {}
    )
    conn.close()

    assert stats["calls_preserved"] == 1
    pres_conn = open_preservation_db(str(out_root))
    row = pres_conn.execute(
        "SELECT call_id, caller_name, duration_seconds FROM preserved_calls WHERE call_id = 'call:SYNTH_STR_01'"
    ).fetchone()
    pres_conn.close()
    assert row is not None
    assert row["caller_name"] == "Alice"
    assert row["duration_seconds"] == 42


def test_increment_rollback_does_not_flush_preservation_db(tmp_path: Path) -> None:
    """If an error aborts apply_increment_folder() before commit, preserved_messages.db is not created/mutated."""
    db_path = tmp_path / "msgstore.db"
    out_root = tmp_path / "archive"
    out_root.mkdir()

    conn = _create_full_msgstore_db(db_path)
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    conn.execute("INSERT INTO chat (_id, jid_row_id) VALUES (1, 1)")
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (1, 1, 0, 'K_ROLLBACK', 0, 1700001000000, 0, 'Should roll back')"
    )
    conn.commit()

    inc_dir = tmp_path / "inc_fail"
    inc_dir.mkdir()
    (inc_dir / "header.json").write_text(
        json.dumps({"creation_date": 1700002000}), encoding="utf-8"
    )
    (inc_dir / "deletedMessages_1.json").write_text(json.dumps([1]), encoding="utf-8")
    # Corrupt sequences.json so Step 5 raises JSONDecodeError inside `with conn:`
    (inc_dir / "sequences.json").write_text("{not valid json", encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        apply_increment_folder(
            conn, str(inc_dir), logging.getLogger("test"), {}, {}, {}, {}, None, str(out_root), {}
        )

    # Message 1 must still exist in msgstore.db (rolled back) and preserved_messages.db must not exist
    assert conn.execute("SELECT COUNT(*) FROM message WHERE _id = 1").fetchone()[0] == 1
    conn.close()
    assert not (out_root / "Whatsapp Databases" / "preserved_messages.db").exists()
