"""Synthetic tests for Android audio stickers across merger, archiver, and viewer."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from tests.fixtures.protobuf_factory import build_field, encode_varint
from wab_archiver import android_handler, orphan_archiver
from wab_archiver.merger.add_ons import PendingAddOn
from wab_archiver.merger.deferred_pass import run_deferred_pass_and_finalize
from wab_archiver.merger.deletions import apply_message_deletions
from wab_archiver.merger.message_aux import ReplayContext
from wab_archiver.merger.message_replay import apply_messages_bin
from wab_archiver.merger.wmi_context import parse_wire_fields, unwrap_message_container
from wab_archiver.merger.wmi_decoder import decode_wmi
from wab_viewer.context import ViewerContext
from wab_viewer.export.fetcher import ExportOptions
from wab_viewer.export.html_exporter import _prepare_row_for_export
from wab_viewer.hydration.rows import _hydrate_sticker_audio

_STICKER_AUDIO_MEDIA_DDL = """
CREATE TABLE sticker_audio_media (
    message_row_id INTEGER PRIMARY KEY,
    url TEXT,
    direct_path TEXT,
    media_key BLOB,
    media_key_timestamp INTEGER,
    media_key_domain INTEGER,
    e2ee_media_key BLOB,
    file_sha256 BLOB,
    file_enc_sha256 BLOB,
    file_length INTEGER,
    duration_seconds INTEGER,
    mimetype TEXT,
    waveform BLOB,
    streaming_sidecar BLOB,
    file_path TEXT,
    transferred INTEGER DEFAULT 0,
    upload_handle TEXT
)
"""


def _build_audio_sticker_wmi(
    remote_jid: str,
    key_id: str,
    timestamp_sec: int,
    wrapper_tag: int,
    include_audio: bool,
    local_path: str | None,
) -> bytes:
    """Build a synthetic WebMessageInfo frame for an audio/lottie sticker."""
    key_msg = (
        build_field(1, 2, remote_jid.encode("utf-8"))
        + build_field(2, 0, 0)
        + build_field(3, 2, key_id.encode("utf-8"))
    )
    stk_payload = (
        build_field(1, 2, b"https://example.com/stk.webp")
        + build_field(2, 2, b"\xaa" * 32)
        + build_field(5, 2, b"image/webp")
        + build_field(9, 0, 12345)
    )
    if include_audio:
        audio_msg = (
            build_field(1, 2, b"https://example.com/stk_audio.ogg")
            + build_field(2, 2, b"audio/ogg; codecs=opus")
            + build_field(3, 2, b"\xbb" * 32)
            + build_field(4, 0, 4321)
            + build_field(5, 0, 3)
            + build_field(7, 2, b"\xcc" * 32)
            + build_field(8, 2, b"\xdd" * 32)
            + build_field(9, 2, b"/v/t62.7117-24/synthetic_audio")
            + build_field(10, 0, timestamp_sec)
            + build_field(18, 2, b"\xee" * 16)
            + build_field(19, 2, bytes(range(64)))
        )
        stk_payload += build_field(26, 2, audio_msg)

    inner_e2e = build_field(26, 2, stk_payload)
    outer_e2e = (
        build_field(wrapper_tag, 2, build_field(1, 2, inner_e2e)) if wrapper_tag else inner_e2e
    )

    wmi = (
        build_field(1, 2, key_msg) + build_field(2, 2, outer_e2e) + build_field(3, 0, timestamp_sec)
    )
    if local_path:
        wmi += build_field(38, 2, build_field(1, 2, local_path.encode("utf-8")))
    return wmi


def _wrap_history_sync(wmi_bytes: bytes, remote_jid: str, msg_order_id: int) -> bytes:
    """Wrap a WebMessageInfo into a delimited HistorySync stream."""
    hs_msg = build_field(1, 2, wmi_bytes) + build_field(2, 0, msg_order_id)
    conv = build_field(1, 2, remote_jid.encode("utf-8")) + build_field(2, 2, hs_msg)
    hs = build_field(2, 2, conv)
    return encode_varint(len(hs)) + hs


def _create_base_msgstore(db_path: Path, include_sticker_audio_table: bool) -> sqlite3.Connection:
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
        """
    )
    if include_sticker_audio_table:
        conn.execute(_STICKER_AUDIO_MEDIA_DDL)
    conn.commit()
    return conn


def test_unwrap_sticker_future_proof_containers():
    """Tags 74, 134, and 142 FutureProofMessage wrappers unwrap to inner stickerMessage."""
    inner_stk = build_field(26, 2, build_field(5, 2, b"image/webp"))
    for fp_tag in (74, 134, 142):
        wrapped = build_field(fp_tag, 2, build_field(1, 2, inner_stk))
        unwrapped, _ = unwrap_message_container(parse_wire_fields(wrapped), 4)
        assert 26 in unwrapped


def test_decode_wmi_audio_sticker_tag_134():
    """decode_wmi unwraps Tag 134 audioStickerMessage and decodes StickerMessage Tag 26."""
    wmi = _build_audio_sticker_wmi(
        "15550101@s.whatsapp.net",
        "STK_AUDIO_001",
        1750000000,
        134,
        True,
        "Media/WhatsApp Stickers/STK-20260101-WA0001.webp",
    )
    decoded = decode_wmi(wmi)
    assert decoded["message_type"] == 20
    assert decoded["media_info"]["media_type"] == "sticker"
    assert decoded["media_info"]["file_path"] == "Media/WhatsApp Stickers/STK-20260101-WA0001.webp"

    sa = decoded["sticker_audio_info"]
    assert sa is not None
    assert sa["url"] == "https://example.com/stk_audio.ogg"
    assert sa["mimetype"] == "audio/ogg; codecs=opus"
    assert sa["file_length"] == 4321
    assert sa["duration_seconds"] == 3
    assert sa["file_sha256"] == b"\xbb" * 32
    assert sa["media_key"] == b"\xcc" * 32
    assert sa["direct_path"] == "/v/t62.7117-24/synthetic_audio"
    assert sa["waveform"] == bytes(range(64))


def test_apply_messages_bin_persists_preserves_and_cascades_sticker_audio(tmp_path: Path):
    """Merger upserts sticker_audio_media, preserves existing file_path, and cascades delete."""
    db_path = tmp_path / "msgstore.db"
    conn = _create_base_msgstore(db_path, True)
    logger = logging.getLogger("test_audio_stickers")

    wmi = _build_audio_sticker_wmi(
        "15550101@s.whatsapp.net",
        "STK_AUDIO_002",
        1750000100,
        134,
        True,
        "Media/WhatsApp Stickers/STK-20260101-WA0002.webp",
    )
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(_wrap_history_sync(wmi, "15550101@s.whatsapp.net", 1))

    schema_cache: dict[str, set[str]] = {}
    inserted = apply_messages_bin(conn, str(bin_path), logger, {}, {}, schema_cache)
    assert inserted == 1

    row = conn.execute(
        "SELECT message_row_id, url, mimetype, duration_seconds, file_length, file_path "
        "FROM sticker_audio_media"
    ).fetchone()
    assert row is not None
    msg_id = row[0]
    assert row[1] == "https://example.com/stk_audio.ogg"
    assert row[2] == "audio/ogg; codecs=opus"
    assert row[3] == 3
    assert row[4] == 4321
    assert row[5] is None

    # Simulate base backup having a verified on-disk file_path; replaying delta must preserve it
    conn.execute(
        "UPDATE sticker_audio_media SET file_path = ?, transferred = 1 WHERE message_row_id = ?",
        ("Media/WhatsApp Stickers/STK-AUDIO-0002.opus", msg_id),
    )
    conn.commit()

    apply_messages_bin(conn, str(bin_path), logger, {}, {}, schema_cache)
    preserved_path = conn.execute(
        "SELECT file_path FROM sticker_audio_media WHERE message_row_id = ?", (msg_id,)
    ).fetchone()[0]
    assert preserved_path == "Media/WhatsApp Stickers/STK-AUDIO-0002.opus"

    # Cascade deletion must remove sticker_audio_media row
    del_json = tmp_path / "deletedMessages_0.json"
    del_json.write_text(json.dumps({"deleted_ids": [msg_id]}), encoding="utf-8")
    deleted = apply_message_deletions(
        conn,
        str(del_json),
        logger,
        schema_cache,
        1750000500000,
        msg_id + 10,
        0,
        None,
        None,
    )
    assert deleted == 1
    assert conn.execute("SELECT COUNT(*) FROM sticker_audio_media").fetchone()[0] == 0
    conn.close()


def test_apply_messages_bin_gracefully_skips_when_table_absent(tmp_path: Path):
    """Older msgstore.db without sticker_audio_media replays audio stickers cleanly."""
    db_path = tmp_path / "msgstore_old.db"
    conn = _create_base_msgstore(db_path, False)
    logger = logging.getLogger("test_audio_stickers_old")

    wmi = _build_audio_sticker_wmi(
        "15550101@s.whatsapp.net",
        "STK_AUDIO_003",
        1750000200,
        134,
        True,
        "Media/WhatsApp Stickers/STK-20260101-WA0003.webp",
    )
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(_wrap_history_sync(wmi, "15550101@s.whatsapp.net", 1))

    inserted = apply_messages_bin(conn, str(bin_path), logger, {}, {}, {})
    assert inserted == 1
    msg_type = conn.execute(
        "SELECT message_type FROM message WHERE key_id = 'STK_AUDIO_003'"
    ).fetchone()[0]
    assert msg_type == 20
    conn.close()


def test_archiver_queries_and_orphan_collection_include_sticker_audio(tmp_path: Path):
    """android_handler and orphan_archiver discover sticker_audio_media file paths."""
    db_path = tmp_path / "msgstore.db"
    conn = _create_base_msgstore(db_path, True)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    cur.execute("INSERT INTO chat (_id, jid_row_id, subject) VALUES (1, 1, NULL)")
    cur.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type) "
        "VALUES (10, 1, 0, 'STK_A1', 0, 1750000300000, 20)"
    )
    cur.execute(
        "INSERT INTO message_media (message_row_id, chat_row_id, file_path, mime_type) "
        "VALUES (10, 1, 'Media/WhatsApp Stickers/STK-20260101-WA0010.webp', 'image/webp')"
    )
    cur.execute(
        "INSERT INTO sticker_audio_media (message_row_id, url, duration_seconds, mimetype, file_path, transferred) "
        "VALUES (10, 'https://example.com/a1.ogg', 4, 'audio/ogg; codecs=opus', "
        "'Media/WhatsApp Stickers/STK-AUDIO-0010.opus', 1)"
    )
    conn.commit()

    assert android_handler.has_sticker_audio_support(cur) is True
    sa_query = android_handler.build_sticker_audio_query(None, None, True, True, False)
    rows = cur.execute(sa_query).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == 10
    assert rows[0][2] == "Media/WhatsApp Stickers/STK-AUDIO-0010.opus"
    assert rows[0][3] == "audio/ogg; codecs=opus"

    paths = android_handler.get_media_file_paths(cur, None, False)
    assert "Media/WhatsApp Stickers/STK-AUDIO-0010.opus" in paths

    referenced = orphan_archiver.collect_referenced_media_paths(cur)
    assert "media/whatsapp stickers/stk-audio-0010.opus" in referenced
    conn.close()


def test_viewer_hydrate_sticker_audio(tmp_path: Path):
    """_hydrate_sticker_audio populates companion audio metadata and prefers archive_path."""
    db_path = tmp_path / "msgstore.db"
    arch_path = tmp_path / ".wa_media_archiver.db"
    conn = _create_base_msgstore(db_path, True)
    conn.execute(
        "INSERT INTO sticker_audio_media (message_row_id, duration_seconds, mimetype, file_path, transferred) "
        "VALUES (42, 5, 'audio/ogg; codecs=opus', 'Media/WhatsApp Stickers/STK-AUDIO-0042.opus', 1)"
    )
    conn.commit()

    arch_conn = sqlite3.connect(str(arch_path))
    arch_conn.execute("CREATE TABLE archive_copies (original_path TEXT, archive_path TEXT)")
    arch_conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
        (
            "Media/WhatsApp Stickers/STK-AUDIO-0042.opus",
            "Contacts/Alice (0015550101)/Stickers/2026-01-01_STK-AUDIO-0042.opus",
        ),
    )
    arch_conn.commit()
    arch_conn.close()

    conn.execute(f"ATTACH DATABASE '{os.fspath(arch_path)}' AS arch")
    rows = [
        {"msg_id": 42, "media_type": "sticker"},
        {"msg_id": 43, "media_type": "image"},
    ]
    _hydrate_sticker_audio(rows, "android", conn)
    assert (
        rows[0]["sticker_audio_path"]
        == "Contacts/Alice (0015550101)/Stickers/2026-01-01_STK-AUDIO-0042.opus"
    )
    assert rows[0]["sticker_audio_duration"] == 5
    assert rows[0]["sticker_audio_mime"] == "audio/ogg; codecs=opus"
    assert "sticker_audio_path" not in rows[1]
    conn.close()


def test_viewer_hydrate_sticker_audio_without_archive_db(tmp_path: Path):
    """_hydrate_sticker_audio falls back to raw file_path when arch DB is not attached."""
    db_path = tmp_path / "msgstore.db"
    conn = _create_base_msgstore(db_path, True)
    conn.execute(
        "INSERT INTO sticker_audio_media (message_row_id, duration_seconds, mimetype, file_path, transferred) "
        "VALUES (55, 2, 'audio/ogg; codecs=opus', 'Media/WhatsApp Stickers/STK-AUDIO-0055.opus', 1)"
    )
    conn.commit()

    rows = [{"msg_id": 55, "media_type": "sticker"}]
    _hydrate_sticker_audio(rows, "android", conn)
    assert rows[0]["has_sticker_audio"] == 1
    assert rows[0]["sticker_audio_path"] == "Media/WhatsApp Stickers/STK-AUDIO-0055.opus"
    assert rows[0]["sticker_audio_duration"] == 2
    assert rows[0]["sticker_audio_mime"] == "audio/ogg; codecs=opus"
    conn.close()


def test_viewer_hydrate_sticker_audio_without_file_path(tmp_path: Path):
    """Android sticker_audio_media rows with NULL file_path still mark has_sticker_audio=1."""
    db_path = tmp_path / "msgstore.db"
    conn = _create_base_msgstore(db_path, True)
    conn.execute(
        "INSERT INTO sticker_audio_media (message_row_id, duration_seconds, mimetype, file_path, transferred) "
        "VALUES (56, 10, 'audio/ogg; codecs=opus', NULL, 0)"
    )
    conn.commit()

    rows = [{"msg_id": 56, "media_type": "sticker"}]
    _hydrate_sticker_audio(rows, "android", conn)
    assert rows[0]["has_sticker_audio"] == 1
    assert "sticker_audio_path" not in rows[0]
    assert rows[0]["sticker_audio_duration"] == 10
    assert rows[0]["sticker_audio_mime"] == "audio/ogg; codecs=opus"
    conn.close()


def test_revoke_deletes_sticker_audio_media(tmp_path: Path):
    """Revoking an audio sticker message removes its sticker_audio_media row."""
    db_path = tmp_path / "msgstore.db"
    conn = _create_base_msgstore(db_path, True)
    logger = logging.getLogger("test_audio_stickers_revoke")

    wmi = _build_audio_sticker_wmi(
        "15550101@s.whatsapp.net",
        "STK_REVOKE_001",
        1750000400,
        134,
        True,
        "Media/WhatsApp Stickers/STK-REVOKE-0001.webp",
    )
    bin_path = tmp_path / "messages.bin"
    bin_path.write_bytes(_wrap_history_sync(wmi, "15550101@s.whatsapp.net", 1))
    apply_messages_bin(conn, str(bin_path), logger, {}, {}, {})
    assert conn.execute("SELECT COUNT(*) FROM sticker_audio_media").fetchone()[0] == 1

    # Replay a revoke stub (messageStubType=1 -> message_type=7) for the same key_id
    key_msg = (
        build_field(1, 2, b"15550101@s.whatsapp.net")
        + build_field(2, 0, 0)
        + build_field(3, 2, b"STK_REVOKE_001")
    )
    revoke_wmi = build_field(1, 2, key_msg) + build_field(3, 0, 1750000450) + build_field(24, 0, 1)
    revoke_bin = tmp_path / "revoke.bin"
    revoke_bin.write_bytes(_wrap_history_sync(revoke_wmi, "15550101@s.whatsapp.net", 2))
    apply_messages_bin(conn, str(revoke_bin), logger, {}, {}, {})

    assert conn.execute("SELECT COUNT(*) FROM sticker_audio_media").fetchone()[0] == 0
    conn.close()


def test_deferred_edit_reparents_sticker_audio_media(tmp_path: Path):
    """Deferred edit re-parenting moves sticker_audio_media to the new message_row_id."""
    db_path = tmp_path / "msgstore.db"
    conn = _create_base_msgstore(db_path, True)
    logger = logging.getLogger("test_audio_stickers_reparent")

    # Insert original audio sticker message with a verified on-disk file_path
    orig_wmi = _build_audio_sticker_wmi(
        "15550101@s.whatsapp.net",
        "STK_ORIG_001",
        1750000500,
        134,
        True,
        "Media/WhatsApp Stickers/STK-ORIG-0001.webp",
    )
    orig_bin = tmp_path / "orig.bin"
    orig_bin.write_bytes(_wrap_history_sync(orig_wmi, "15550101@s.whatsapp.net", 1))
    apply_messages_bin(conn, str(orig_bin), logger, {}, {}, {})
    old_id, chat_id = conn.execute(
        "SELECT _id, chat_row_id FROM message WHERE key_id = 'STK_ORIG_001'"
    ).fetchone()
    conn.execute(
        "UPDATE sticker_audio_media SET file_path = ?, transferred = 1 WHERE message_row_id = ?",
        ("Media/WhatsApp Stickers/STK-ORIG-AUDIO.opus", old_id),
    )
    # Simulate base message replaced/removed while existing_row_ids tracks old_id for re-parenting
    conn.execute("DELETE FROM message WHERE _id = ?", (old_id,))
    conn.commit()

    target_msg_cols = [
        "chat_row_id",
        "from_me",
        "key_id",
        "sender_jid_row_id",
        "timestamp",
        "message_type",
        "text_data",
        "starred",
        "status",
    ]
    ctx = ReplayContext(
        conn=conn,
        cur=conn.cursor(),
        logger=logger,
        jid_cache={},
        schema_cache={},
        key_cache={},
        key_ts_cache={},
        existing_row_ids={"STK_ORIG_001": old_id},
        existing_media_paths={},
        has_vcard_table=False,
        has_message_text_table=False,
        has_message_thumbnail_table=False,
        has_mms_thumbnail_metadata=False,
        has_media_hash_thumbnail=False,
        has_quoted_media_table=False,
        has_quoted_text_table=False,
        has_quoted_loc_table=False,
        has_quoted_vcard_table=False,
        target_msg_cols=target_msg_cols,
        sql_insert_msg=(
            f"INSERT INTO message ({', '.join(target_msg_cols)}) "
            f"VALUES ({', '.join('?' for _ in target_msg_cols)})"
        ),
        target_media_cols=[],
        sql_insert_media=None,
        pending_add_ons=[
            PendingAddOn(
                add_on_type="edit",
                target_key_id="STK_ORIG_001",
                msg={
                    "key_id": "STK_EDIT_001",
                    "message_type": 20,
                    "protocol_info": {"type": 14, "target_key_id": "STK_ORIG_001"},
                },
                sender_jid_row_id=0,
                from_me=0,
                timestamp=1750000600000,
                key_id="STK_EDIT_001",
                chat_row_id=chat_id,
            )
        ],
    )
    run_deferred_pass_and_finalize(ctx, 0)

    new_row = conn.execute("SELECT _id FROM message WHERE key_id = 'STK_EDIT_001'").fetchone()
    assert new_row is not None
    new_id = new_row[0]
    assert new_id != old_id
    sa_row = conn.execute("SELECT message_row_id, file_path FROM sticker_audio_media").fetchone()
    assert sa_row is not None
    assert sa_row[0] == new_id
    assert sa_row[1] == "Media/WhatsApp Stickers/STK-ORIG-AUDIO.opus"
    conn.close()


def test_build_sticker_audio_query_limit_one(tmp_path: Path):
    """build_sticker_audio_query(limit=1) returns 1 row instead of 0."""
    db_path = tmp_path / "msgstore.db"
    conn = _create_base_msgstore(db_path, True)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net')"
    )
    cur.execute("INSERT INTO chat (_id, jid_row_id, subject) VALUES (1, 1, NULL)")
    cur.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, sender_jid_row_id, timestamp, message_type) "
        "VALUES (10, 1, 0, 'STK_L1', 0, 1750000300000, 20), (11, 1, 0, 'STK_L2', 0, 1750000301000, 20)"
    )
    cur.execute(
        "INSERT INTO sticker_audio_media (message_row_id, duration_seconds, mimetype, file_path, transferred) "
        "VALUES (10, 2, 'audio/ogg; codecs=opus', 'Media/WhatsApp Stickers/A1.opus', 1), "
        "(11, 3, 'audio/ogg; codecs=opus', 'Media/WhatsApp Stickers/A2.opus', 1)"
    )
    conn.commit()

    sa_query = android_handler.build_sticker_audio_query(1, None, True, True, False)
    rows = cur.execute(sa_query).fetchall()
    assert len(rows) == 1
    conn.close()


def test_static_export_bundles_and_rewrites_sticker_audio_path(tmp_path: Path):
    """_prepare_row_for_export bundles sticker_audio_path when include_media=True and clears it when False."""
    audio_file = tmp_path / "STK-AUDIO-0077.opus"
    audio_file.write_bytes(b"OggS-synthetic")
    fake_ctx = SimpleNamespace(
        resolve_media_path=lambda raw: audio_file if "STK-AUDIO-0077.opus" in raw else None
    )
    row = {
        "msg_id": 77,
        "media_type": "sticker",
        "timestamp_ms": 1767225600000,  # 2026-01-01 UTC
        "from_me": 0,
        "sticker_audio_path": "Contacts/Alice/STK-AUDIO-0077.opus",
        "sticker_audio_duration": 3,
    }

    opts_with_media = ExportOptions(
        chat_id="15550101",
        chat_type="contact",
        export_format="html",
        include_media=True,
        include_videos=False,
        start_ms=None,
        end_ms=None,
    )
    media_map: dict[Path, str] = {}
    used_arc_paths: set[str] = set()
    prepared = _prepare_row_for_export(
        cast(ViewerContext, fake_ctx),
        row,
        opts_with_media,
        media_map,
        used_arc_paths,
    )
    assert prepared["sticker_audio_path"] == "media/2026/Received/STK-AUDIO-0077.opus"
    assert media_map[audio_file] == "media/2026/Received/STK-AUDIO-0077.opus"

    opts_no_media = ExportOptions(
        chat_id="15550101",
        chat_type="contact",
        export_format="html",
        include_media=False,
        include_videos=False,
        start_ms=None,
        end_ms=None,
    )
    prepared_omitted = _prepare_row_for_export(
        cast(ViewerContext, fake_ctx),
        row,
        opts_no_media,
        {},
        set(),
    )
    assert prepared_omitted["sticker_audio_path"] is None
