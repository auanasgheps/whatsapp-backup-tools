"""Synthetic tests for WhatsApp 2.27.1.71 merger hardening & inter-increment preservation."""

from __future__ import annotations

import json
import logging
import sqlite3
import zipfile
from pathlib import Path

import pytest
from tests.fixtures.protobuf_factory import build_field, encode_varint
from wab_archiver.merger.archive_io import unpack_increment_archive
from wab_archiver.merger.message_replay import apply_messages_bin
from wab_archiver.merger.runner import apply_increment_folder
from wab_archiver.preservation.storage import open_preservation_db


def _wrap_history_sync(
    frames: list[tuple[str, bytes, int]],
) -> bytes:
    """Wrap (remote_jid, wmi_bytes, msg_order_id) tuples into a delimited HistorySync stream."""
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


def _create_base_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE props (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE NOT NULL,
            value TEXT
        );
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
            sort_timestamp INTEGER DEFAULT 0,
            last_message_row_id INTEGER,
            display_message_row_id INTEGER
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
        """
    )
    conn.commit()
    return conn


def _corrupt_zip_member_crc(zip_path: Path, target_name: str) -> None:
    """Flip a byte in the CRC-32 field of target_name's local & central headers."""
    data = bytearray(zip_path.read_bytes())
    name_bytes = target_name.encode("utf-8")
    # Local file header signature PK\x03\x04: CRC-32 is at offset +14
    idx = 0
    while True:
        pos = data.find(b"PK\x03\x04", idx)
        if pos == -1:
            break
        name_len = int.from_bytes(data[pos + 26 : pos + 28], "little")
        entry_name = bytes(data[pos + 30 : pos + 30 + name_len])
        if entry_name == name_bytes:
            data[pos + 14] ^= 0xFF
        idx = pos + 4
    # Central directory header signature PK\x01\x02: CRC-32 is at offset +16
    idx = 0
    while True:
        pos = data.find(b"PK\x01\x02", idx)
        if pos == -1:
            break
        name_len = int.from_bytes(data[pos + 28 : pos + 30], "little")
        entry_name = bytes(data[pos + 46 : pos + 46 + name_len])
        if entry_name == name_bytes:
            data[pos + 16] ^= 0xFF
        idx = pos + 4
    zip_path.write_bytes(bytes(data))


def test_entity_delete_before_modify_allows_recreate_same_natural_key(tmp_path: Path):
    """Deleting and recreating an entity with the same natural key succeeds in one increment."""
    conn = _create_base_db(tmp_path / "msgstore.db")
    conn.execute("INSERT INTO props (key, value) VALUES ('theme_mode', 'old_val')")
    conn.commit()

    inc_dir = tmp_path / "inc1"
    inc_dir.mkdir()
    (inc_dir / "header.json").write_text(
        json.dumps({"creation_date": 1750000500}), encoding="utf-8"
    )
    (inc_dir / "props_deleted_0.json").write_text(
        json.dumps({"deleted_ids": ["theme_mode"]}), encoding="utf-8"
    )
    (inc_dir / "props_modified_0.json").write_text(
        json.dumps([{"key": "theme_mode", "value": "new_val"}]), encoding="utf-8"
    )

    apply_increment_folder(
        conn, str(inc_dir), logging.getLogger("test_hardening"), {}, {}, {}, {}, None, None
    )

    row = conn.execute("SELECT value FROM props WHERE key = 'theme_mode'").fetchone()
    assert row is not None
    assert row[0] == "new_val"
    conn.close()


def test_deleted_chat_messages_pass_gate4_and_preserve_as_chat_deleted(tmp_path: Path):
    """Messages of 1-to-1 and group chats deleted in the same increment retain full chat identity."""
    out_root = tmp_path / "archive_out"
    out_root.mkdir()
    conn = _create_base_db(tmp_path / "msgstore.db")
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES "
        "(1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net'), "
        "(2, '120363000001', 'g.us', '120363000001@g.us')"
    )
    conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject) VALUES (10, 1, NULL), (20, 2, 'Weekend Hike')"
    )
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES "
        "(5, 10, 0, 'MSG_CHAT_DEL_1', 1, 1750000100000, 0, 'Hello from deleted chat'), "
        "(6, 20, 0, 'MSG_GRP_DEL_1', 1, 1750000105000, 0, 'Trail starts at 9')"
    )
    conn.commit()

    inc_dir = tmp_path / "inc_chat_del"
    inc_dir.mkdir()
    (inc_dir / "header.json").write_text(
        json.dumps(
            {
                "creation_date": 1750000500,
                "sequences": "sequences.json",
                "deleted_message_ids_files": ["deletedMessages_0.json"],
            }
        ),
        encoding="utf-8",
    )
    (inc_dir / "sequences.json").write_text(
        json.dumps({"sequences": [{"name": "message", "value": 10}]}), encoding="utf-8"
    )
    (inc_dir / "chat_deleted_0.json").write_text(
        json.dumps({"deleted_ids": [{"jid_row_id": 1}, {"jid_row_id": 2}]}), encoding="utf-8"
    )
    (inc_dir / "deletedMessages_0.json").write_text(
        json.dumps({"deleted_ids": [5, 6]}), encoding="utf-8"
    )

    stats = apply_increment_folder(
        conn,
        str(inc_dir),
        logging.getLogger("test_hardening_chat_del"),
        {},
        {},
        {},
        {},
        None,
        str(out_root),
    )

    assert stats["entity_deleted"] == 2
    assert stats["messages_deleted"] == 2
    assert conn.execute("SELECT COUNT(*) FROM chat WHERE _id IN (10, 20)").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM message WHERE _id IN (5, 6)").fetchone()[0] == 0

    pres_conn = open_preservation_db(str(out_root))
    dm_row = pres_conn.execute(
        "SELECT chat_id, chat_type, chat_jid, text_body, preservation_reason "
        "FROM preserved_messages WHERE stanza_id = 'MSG_CHAT_DEL_1'"
    ).fetchone()
    assert dm_row is not None
    assert tuple(dm_row) == (
        "15550101",
        "contact",
        "15550101@s.whatsapp.net",
        "Hello from deleted chat",
        "chat_deleted",
    )

    grp_row = pres_conn.execute(
        "SELECT chat_id, chat_type, chat_jid, text_body, preservation_reason "
        "FROM preserved_messages WHERE stanza_id = 'MSG_GRP_DEL_1'"
    ).fetchone()
    assert grp_row is not None
    assert tuple(grp_row) == (
        "20",
        "group",
        "120363000001@g.us",
        "Trail starts at 9",
        "chat_deleted",
    )

    grp_chat_row = pres_conn.execute(
        "SELECT subject FROM preserved_chats WHERE chat_id = '20' AND chat_type = 'group'"
    ).fetchone()
    assert grp_chat_row is not None
    assert grp_chat_row[0] == "Weekend Hike"
    pres_conn.close()
    conn.close()


def test_inter_increment_direct_revoke_preserves_original_message(tmp_path: Path):
    """Direct revoke frame in messages.bin snapshots original message before overwriting."""
    out_root = tmp_path / "archive_out"
    out_root.mkdir()
    conn = _create_base_db(tmp_path / "msgstore.db")
    logger = logging.getLogger("test_direct_revoke_pres")

    orig_wmi = _build_text_wmi(
        "15550101@s.whatsapp.net", "MSG_REV_DIRECT", 1750000100, "Secret before revoke"
    )
    orig_bin = tmp_path / "orig.bin"
    orig_bin.write_bytes(_wrap_history_sync([("15550101@s.whatsapp.net", orig_wmi, 10)]))
    apply_messages_bin(conn, str(orig_bin), logger, {}, {}, {}, str(out_root))

    # Revoke stub (messageStubType=1 -> message_type=15) for the same key_id
    key_msg = (
        build_field(1, 2, b"15550101@s.whatsapp.net")
        + build_field(2, 0, 0)
        + build_field(3, 2, b"MSG_REV_DIRECT")
    )
    revoke_wmi = build_field(1, 2, key_msg) + build_field(3, 0, 1750000200) + build_field(24, 0, 1)
    revoke_bin = tmp_path / "revoke.bin"
    revoke_bin.write_bytes(_wrap_history_sync([("15550101@s.whatsapp.net", revoke_wmi, 11)]))
    apply_messages_bin(conn, str(revoke_bin), logger, {}, {}, {}, str(out_root))

    mtype = conn.execute(
        "SELECT message_type FROM message WHERE key_id = 'MSG_REV_DIRECT'"
    ).fetchone()[0]
    assert mtype == 15

    pres_conn = open_preservation_db(str(out_root))
    pres_row = pres_conn.execute(
        "SELECT text_body, preservation_reason FROM preserved_messages WHERE stanza_id = 'MSG_REV_DIRECT'"
    ).fetchone()
    assert pres_row is not None
    assert pres_row[0] == "Secret before revoke"
    assert pres_row[1] == "revoked_by_sender"
    pres_conn.close()
    conn.close()


def test_inter_increment_protocol_revoke_preserves_and_cleans_sticker_audio(tmp_path: Path):
    """Protocol revoke snapshots original audio sticker and deletes sticker_audio_media."""
    out_root = tmp_path / "archive_out"
    out_root.mkdir()
    conn = _create_base_db(tmp_path / "msgstore.db")
    logger = logging.getLogger("test_proto_revoke_pres")

    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    conn.execute("INSERT INTO chat (_id, jid_row_id, subject) VALUES (1, 1, NULL)")
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type) "
        "VALUES (20, 1, 0, 'STK_REV_PROTO', 1, 1750000100000, 20)"
    )
    conn.execute(
        "INSERT INTO message_media (message_row_id, chat_row_id, file_path, mime_type) "
        "VALUES (20, 1, 'Media/WhatsApp Stickers/STK-20.webp', 'image/webp')"
    )
    conn.execute(
        "INSERT INTO sticker_audio_media (message_row_id, mimetype, duration_seconds, file_path, transferred) "
        "VALUES (20, 'audio/ogg; codecs=opus', 3, 'Media/WhatsApp Stickers/STK-20.opus', 1)"
    )
    conn.commit()

    target_key = (
        build_field(1, 2, b"15550101@s.whatsapp.net")
        + build_field(2, 0, 0)
        + build_field(3, 2, b"STK_REV_PROTO")
    )
    proto_msg = build_field(1, 2, target_key) + build_field(2, 0, 0)
    rev_key = (
        build_field(1, 2, b"15550101@s.whatsapp.net")
        + build_field(2, 0, 0)
        + build_field(3, 2, b"REV_WRAPPER_1")
    )
    rev_wmi = (
        build_field(1, 2, rev_key)
        + build_field(2, 2, build_field(12, 2, proto_msg))
        + build_field(3, 0, 1750000300)
    )
    rev_bin = tmp_path / "proto_revoke.bin"
    rev_bin.write_bytes(_wrap_history_sync([("15550101@s.whatsapp.net", rev_wmi, 21)]))
    apply_messages_bin(conn, str(rev_bin), logger, {}, {}, {}, str(out_root))

    assert conn.execute("SELECT COUNT(*) FROM sticker_audio_media").fetchone()[0] == 0
    assert (
        conn.execute("SELECT message_type FROM message WHERE key_id = 'STK_REV_PROTO'").fetchone()[
            0
        ]
        == 15
    )

    pres_conn = open_preservation_db(str(out_root))
    pres_row = pres_conn.execute(
        "SELECT original_path, preservation_reason FROM preserved_messages WHERE stanza_id = 'STK_REV_PROTO'"
    ).fetchone()
    assert pres_row is not None
    assert pres_row[0] == "Media/WhatsApp Stickers/STK-20.webp"
    assert pres_row[1] == "revoked_by_sender"
    pres_conn.close()
    conn.close()


def test_msg_order_id_preserved_as_message_id_when_unoccupied_and_fallback_on_collision(
    tmp_path: Path,
):
    """Unoccupied msgOrderId is used as message._id; colliding order_id falls back safely."""
    conn = _create_base_db(tmp_path / "msgstore.db")
    conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    conn.execute("INSERT INTO chat (_id, jid_row_id, subject) VALUES (1, 1, NULL)")
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type, text_data) "
        "VALUES (100, 1, 0, 'EXISTING_100', 1, 1750000050000, 0, 'Original at 100')"
    )
    conn.commit()

    wmi_500 = _build_text_wmi("15550101@s.whatsapp.net", "MSG_500", 1750000100, "At order 500")
    wmi_collide = _build_text_wmi(
        "15550101@s.whatsapp.net", "MSG_COLLIDE", 1750000101, "Colliding order 100"
    )
    bin_path = tmp_path / "orders.bin"
    bin_path.write_bytes(
        _wrap_history_sync(
            [
                ("15550101@s.whatsapp.net", wmi_500, 500),
                ("15550101@s.whatsapp.net", wmi_collide, 100),
            ]
        )
    )
    apply_messages_bin(conn, str(bin_path), logging.getLogger("test_order_id"), {}, {}, {})

    assert conn.execute("SELECT _id FROM message WHERE key_id = 'MSG_500'").fetchone()[0] == 500
    assert (
        conn.execute("SELECT text_data FROM message WHERE _id = 100").fetchone()[0]
        == "Original at 100"
    )
    collide_id = conn.execute("SELECT _id FROM message WHERE key_id = 'MSG_COLLIDE'").fetchone()[0]
    assert collide_id > 500
    conn.close()


def test_header_json_telemetry_warns_on_missing_files_and_count_drift(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    """header.json telemetry warns on missing declared files and count mismatches."""
    conn = _create_base_db(tmp_path / "msgstore.db")
    inc_dir = tmp_path / "inc_telemetry"
    inc_dir.mkdir()
    (inc_dir / "header.json").write_text(
        json.dumps(
            {
                "creation_date": 1750000500,
                "sequences": "sequences.json",
                "deleted_message_ids_files": ["deletedMessages_missing.json"],
                "messages_updated": 5,
                "messages_deleted": 3,
            }
        ),
        encoding="utf-8",
    )
    (inc_dir / "sequences.json").write_text(
        json.dumps({"sequences": [{"name": "message", "value": 10}]}), encoding="utf-8"
    )

    logger = logging.getLogger("test_header_telemetry")
    with caplog.at_level(logging.WARNING, logger="test_header_telemetry"):
        stats = apply_increment_folder(conn, str(inc_dir), logger, {}, {}, {}, {}, None, None)

    assert stats["missing_declared_files"] == ["deletedMessages_missing.json"]
    assert stats["header_expected_updated"] == 5
    assert stats["header_expected_deleted"] == 3
    assert any("deletedMessages_missing.json" in rec.message for rec in caplog.records)
    assert any("declared 5 updated" in rec.message for rec in caplog.records)
    assert any("declared 3 deleted" in rec.message for rec in caplog.records)
    conn.close()


def test_safe_extract_zip_rejects_zip_slip(tmp_path: Path):
    """unpack_increment_archive blocks zip-slip path traversal entries."""
    bad_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(bad_zip, "w") as z:
        z.writestr("../escaped.txt", "should not write")

    dest_dir = tmp_path / "out"
    with pytest.raises(ValueError, match="Unsafe ZIP entry path"):
        unpack_increment_archive(str(bad_zip), None, str(dest_dir), logging.getLogger("test_zip"))
    assert not (tmp_path / "escaped.txt").exists()


def test_safe_extract_zip_tolerates_corrupt_undeclared_entry_but_rejects_corrupt_declared_entry(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    """Corrupt undeclared ZIP entry is tolerated if header.json files extracted; corrupt declared file fails."""
    logger = logging.getLogger("test_zip_corrupt")

    # Case 1: Undeclared trailing entry is corrupt, but header.json + sequences.json are intact
    ok_zip = tmp_path / "tolerate.zip"
    with zipfile.ZipFile(ok_zip, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("header.json", json.dumps({"sequences": "sequences.json"}))
        z.writestr("sequences.json", json.dumps({"sequences": []}))
        z.writestr("trailing_junk.bin", "corrupt me" * 20)
    _corrupt_zip_member_crc(ok_zip, "trailing_junk.bin")

    dest_ok = tmp_path / "dest_ok"
    with caplog.at_level(logging.WARNING, logger="test_zip_corrupt"):
        unpack_increment_archive(str(ok_zip), None, str(dest_ok), logger)
    assert (dest_ok / "header.json").is_file()
    assert (dest_ok / "sequences.json").is_file()
    assert any("Tolerated 1 invalid ZIP entry" in rec.message for rec in caplog.records)

    # Case 2: Declared file (sequences.json) is corrupt -> must raise ValueError
    fail_zip = tmp_path / "fail_declared.zip"
    with zipfile.ZipFile(fail_zip, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("header.json", json.dumps({"sequences": "sequences.json"}))
        z.writestr("sequences.json", json.dumps({"sequences": [{"name": "message", "value": 1}]}))
    _corrupt_zip_member_crc(fail_zip, "sequences.json")

    dest_fail = tmp_path / "dest_fail"
    with pytest.raises(ValueError, match="missing header.json-declared"):
        unpack_increment_archive(str(fail_zip), None, str(dest_fail), logger)
