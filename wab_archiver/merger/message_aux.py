"""Auxiliary message table upserts (media, receipts, link previews, quoted messages) and ReplayContext."""

from __future__ import annotations

import base64
import logging
import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .add_ons import PendingAddOn
from .jid_chat import get_table_columns, resolve_or_create_jid
from .wmi_context import is_valid_jid_string

if TYPE_CHECKING:
    from ..preservation.incremental import IncrementalPreservationBatch


@dataclass(slots=True)
class ReplayContext:
    """Shared per-batch state passed across Pass 1 auxiliary upserts and Pass 2 deferred resolution."""

    conn: sqlite3.Connection
    cur: sqlite3.Cursor
    logger: logging.Logger
    jid_cache: dict[str, int] | None
    schema_cache: dict[str, set[str]] | None
    key_cache: dict[str, int]
    key_ts_cache: dict[str, int]
    existing_row_ids: dict[str, int]
    existing_media_paths: dict[str, str]
    has_vcard_table: bool
    has_message_text_table: bool
    has_message_thumbnail_table: bool
    has_mms_thumbnail_metadata: bool
    has_media_hash_thumbnail: bool
    has_quoted_media_table: bool
    has_quoted_text_table: bool
    has_quoted_loc_table: bool
    has_quoted_vcard_table: bool
    target_msg_cols: list[str]
    sql_insert_msg: str
    target_media_cols: list[str]
    sql_insert_media: str | None
    pending_add_ons: list[PendingAddOn] = field(default_factory=list)
    pending_quotes: list[tuple[int, str]] = field(default_factory=list)
    chats_to_unhide: set[int] = field(default_factory=set)
    max_ts_per_chat: dict[int, int] = field(default_factory=dict)
    output_root: str | None = None
    preservation_batch: IncrementalPreservationBatch | None = None
    pre_edit_texts: dict[str, str] | None = None


def _upsert_user_receipts(
    cur: sqlite3.Cursor,
    conn: sqlite3.Connection,
    msg_row_id: int,
    user_receipts: list[dict],
    fallback_jid_row_id: int | None,
    schema_cache: dict[str, set[str]] | None,
    jid_cache: dict[str, int] | None,
    logger: logging.Logger,
) -> None:
    """Update existing receipt_user rows or insert clean ones without UNIQUE collisions."""
    ru_cols = get_table_columns(conn, "receipt_user", schema_cache)
    if not ru_cols:
        return
    for ur in user_receipts:
        ur_jid = ur.get("user_jid", "")
        if ur_jid and not is_valid_jid_string(ur_jid):
            continue
        if ur_jid:
            try:
                ur_jid_id = resolve_or_create_jid(conn, ur_jid, logger, jid_cache)
            except ValueError:
                continue
        else:
            if fallback_jid_row_id is None:
                continue
            ur_jid_id = fallback_jid_row_id
        cur.execute(
            """
            UPDATE receipt_user
            SET receipt_timestamp = COALESCE(?, receipt_timestamp),
                read_timestamp = COALESCE(?, read_timestamp),
                played_timestamp = COALESCE(?, played_timestamp)
            WHERE message_row_id = ? AND receipt_user_jid_row_id = ?
            """,
            (
                ur.get("receipt_timestamp"),
                ur.get("read_timestamp"),
                ur.get("played_timestamp"),
                msg_row_id,
                ur_jid_id,
            ),
        )
        if cur.rowcount == 0:
            cur.execute(
                "INSERT INTO receipt_user (message_row_id, receipt_user_jid_row_id, receipt_timestamp, read_timestamp, played_timestamp) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    msg_row_id,
                    ur_jid_id,
                    ur.get("receipt_timestamp"),
                    ur.get("read_timestamp"),
                    ur.get("played_timestamp"),
                ),
            )


def _upsert_message_media(
    cur: sqlite3.Cursor,
    msg_row_id: int,
    media_row_map: dict[str, object],
    target_media_cols: list[str],
    sql_insert_media: str,
) -> None:
    """Update an existing message_media row in place or insert when absent."""
    update_cols = [c for c in target_media_cols if c != "message_row_id"]
    if update_cols:
        set_clauses: list[str] = []
        update_vals: list[object] = []
        for col in update_cols:
            val = media_row_map[col]
            if col in ("file_path", "file_hash", "media_name", "message_url", "mime_type"):
                set_clauses.append(f"{col} = COALESCE(NULLIF(?, ''), {col})")
            elif col == "file_size":
                set_clauses.append(f"{col} = COALESCE(NULLIF(?, 0), {col})")
            else:
                set_clauses.append(f"{col} = ?")
            update_vals.append(val)
        update_vals.append(msg_row_id)
        cur.execute(
            f"UPDATE message_media SET {', '.join(set_clauses)} WHERE message_row_id = ?",
            update_vals,
        )
        if cur.rowcount > 0:
            return
    else:
        existing = cur.execute(
            "SELECT 1 FROM message_media WHERE message_row_id = ?",
            (msg_row_id,),
        ).fetchone()
        if existing is not None:
            return
    cur.execute(sql_insert_media, [media_row_map[c] for c in target_media_cols])


def upsert_sticker_audio_media(
    cur: sqlite3.Cursor,
    conn: sqlite3.Connection,
    msg_row_id: int,
    sticker_audio_info: dict,
    schema_cache: dict[str, set[str]] | None,
) -> None:
    """Update an existing sticker_audio_media row or insert a new one without clobbering file_path."""
    sam_cols = get_table_columns(conn, "sticker_audio_media", schema_cache)
    if not sam_cols:
        return
    row_map: dict[str, object] = {
        "message_row_id": msg_row_id,
        "url": sticker_audio_info.get("url"),
        "direct_path": sticker_audio_info.get("direct_path"),
        "media_key": sticker_audio_info.get("media_key"),
        "media_key_timestamp": sticker_audio_info.get("media_key_timestamp"),
        "file_sha256": sticker_audio_info.get("file_sha256"),
        "file_enc_sha256": sticker_audio_info.get("file_enc_sha256"),
        "file_length": sticker_audio_info.get("file_length"),
        "duration_seconds": sticker_audio_info.get("duration_seconds"),
        "mimetype": sticker_audio_info.get("mimetype"),
        "waveform": sticker_audio_info.get("waveform"),
        "streaming_sidecar": sticker_audio_info.get("streaming_sidecar"),
    }
    valid_cols = [c for c in row_map if c in sam_cols]
    update_cols = [c for c in valid_cols if c != "message_row_id"]
    if update_cols:
        set_clauses: list[str] = []
        update_vals: list[object] = []
        for col in update_cols:
            val = row_map[col]
            if col in ("url", "direct_path", "mimetype"):
                set_clauses.append(f"{col} = COALESCE(NULLIF(?, ''), {col})")
            elif col in ("file_length", "duration_seconds", "media_key_timestamp"):
                set_clauses.append(f"{col} = COALESCE(NULLIF(?, 0), {col})")
            else:
                set_clauses.append(f"{col} = COALESCE(?, {col})")
            update_vals.append(val)
        update_vals.append(msg_row_id)
        cur.execute(
            f"UPDATE sticker_audio_media SET {', '.join(set_clauses)} WHERE message_row_id = ?",
            update_vals,
        )
        if cur.rowcount > 0:
            return
    if "transferred" in sam_cols and "transferred" not in row_map:
        row_map["transferred"] = 0
        valid_cols.append("transferred")
    cur.execute(
        f"INSERT INTO sticker_audio_media ({', '.join(valid_cols)}) "
        f"VALUES ({', '.join('?' for _ in valid_cols)})",
        [row_map[c] for c in valid_cols],
    )


def insert_link_preview_and_quoted_records(
    ctx: ReplayContext,
    msg: dict,
    msg_row_id: int,
    chat_row_id: int,
    is_group: bool,
) -> None:
    """Insert link preview, thumbnail, and message_quoted + rich auxiliary records for a new message."""
    conn = ctx.conn
    cur = ctx.cur
    logger = ctx.logger
    jid_cache = ctx.jid_cache
    schema_cache = ctx.schema_cache
    key_ts_cache = ctx.key_ts_cache
    pending_quotes = ctx.pending_quotes
    has_message_text_table = ctx.has_message_text_table
    has_message_thumbnail_table = ctx.has_message_thumbnail_table
    has_mms_thumbnail_metadata = ctx.has_mms_thumbnail_metadata
    has_media_hash_thumbnail = ctx.has_media_hash_thumbnail
    has_quoted_media_table = ctx.has_quoted_media_table
    has_quoted_text_table = ctx.has_quoted_text_table
    has_quoted_loc_table = ctx.has_quoted_loc_table
    has_quoted_vcard_table = ctx.has_quoted_vcard_table

    # Insert link preview records
    if msg.get("link_preview_info") and msg_row_id:
        lp = msg["link_preview_info"]
        if has_message_text_table:
            try:
                cur.execute(
                    """
                    INSERT OR REPLACE INTO message_text
                        (message_row_id, description, page_title, url, preview_type)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        msg_row_id,
                        lp.get("description"),
                        lp.get("title"),
                        lp.get("url"),
                        lp.get("preview_type", 0),
                    ),
                )
            except sqlite3.OperationalError:
                pass
        if has_mms_thumbnail_metadata and lp.get("thumbnail_direct_path"):
            m_key = lp.get("media_key")
            m_ts = lp.get("media_key_timestamp") or 0
            t_w = lp.get("thumbnail_width") or 0
            t_h = lp.get("thumbnail_height") or 0
            enc_hash_b64 = (
                base64.b64encode(lp["thumbnail_enc_sha256"]).decode("ascii")
                if lp.get("thumbnail_enc_sha256")
                else None
            )
            hash_b64 = (
                base64.b64encode(lp["thumbnail_sha256"]).decode("ascii")
                if lp.get("thumbnail_sha256")
                else None
            )
            try:
                cur.execute(
                    """
                    INSERT OR IGNORE INTO mms_thumbnail_metadata
                        (message_row_id, direct_path, media_key, media_key_timestamp, enc_thumb_hash, thumb_hash, thumb_width, thumb_height, transferred)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        msg_row_id,
                        lp["thumbnail_direct_path"],
                        m_key,
                        m_ts,
                        enc_hash_b64,
                        hash_b64,
                        t_w,
                        t_h,
                    ),
                )
            except sqlite3.OperationalError:
                pass
        if has_message_thumbnail_table and lp.get("thumbnail"):
            try:
                cur.execute(
                    "INSERT OR REPLACE INTO message_thumbnail (message_row_id, thumbnail) VALUES (?, ?)",
                    (msg_row_id, lp["thumbnail"]),
                )
            except sqlite3.OperationalError:
                pass

    # Insert message_quoted record and rich auxiliary tables
    if msg.get("quoted_info") and msg_row_id:
        qi = msg["quoted_info"]
        has_quote_payload = bool(
            qi.get("stanza_id")
            or qi.get("quoted_text")
            or qi.get("participant")
            or qi.get("thumbnail")
        )
        quoted_cols = get_table_columns(conn, "message_quoted", schema_cache)
        if has_quote_payload and quoted_cols:
            q_part = qi.get("participant", "")
            if is_group and q_part and qi.get("from_me") != 1:
                try:
                    q_sender_id = resolve_or_create_jid(conn, q_part, logger, jid_cache)
                except (ValueError, Exception):
                    q_sender_id = 0
            else:
                q_sender_id = 0
            q_stanza_id = qi.get("stanza_id") or msg.get("key_id", "") or ""
            quoted_ts = key_ts_cache.get(q_stanza_id, 0)
            q_from_me = qi.get("from_me", 0)
            target_mid = None
            if q_stanza_id:
                cur.execute(
                    "SELECT timestamp, from_me, sender_jid_row_id, _id FROM message WHERE key_id = ?",
                    (q_stanza_id,),
                )
                t_row = cur.fetchone()
                has_edit_tbl = bool(get_table_columns(conn, "message_edit_info", schema_cache))
                if not (t_row and t_row[0]) and has_edit_tbl:
                    cur.execute(
                        """
                        SELECT m.timestamp, m.from_me, m.sender_jid_row_id, m._id
                        FROM message m
                        JOIN message_edit_info mei ON mei.message_row_id = m._id
                        WHERE mei.original_key_id = ?
                        LIMIT 1
                        """,
                        (q_stanza_id,),
                    )
                    t_row = cur.fetchone()
                if t_row and t_row[0]:
                    quoted_ts = int(t_row[0])
                    key_ts_cache[q_stanza_id] = quoted_ts
                    if t_row[1] is not None:
                        q_from_me = int(t_row[1])
                    if q_from_me == 1:
                        q_sender_id = 0
                    elif t_row[2] is not None:
                        q_sender_id = int(t_row[2])
                    target_mid = int(t_row[3])
                else:
                    pending_quotes.append((msg_row_id, q_stanza_id))
            q_row_map = {
                "message_row_id": msg_row_id,
                "chat_row_id": chat_row_id,
                "parent_message_chat_row_id": chat_row_id,
                "text_data": qi.get("quoted_text", ""),
                "from_me": q_from_me,
                "sender_jid_row_id": q_sender_id,
                "key_id": q_stanza_id,
                "timestamp": quoted_ts,
                "message_type": qi.get("message_type", 0),
            }
            valid_q_cols = [c for c in q_row_map if c in quoted_cols]
            cur.execute(
                f"INSERT INTO message_quoted ({', '.join(valid_q_cols)}) VALUES ({', '.join('?' for _ in valid_q_cols)})",
                [q_row_map[c] for c in valid_q_cols],
            )

            q_msg_type = qi.get("message_type", 0)
            # Quoted location auxiliary table
            if has_quoted_loc_table and qi.get("location_info"):
                qli = qi["location_info"]
                ql_cols = get_table_columns(conn, "message_quoted_location", schema_cache)
                ql_map = {
                    "message_row_id": msg_row_id,
                    "latitude": qli.get("latitude", 0.0),
                    "longitude": qli.get("longitude", 0.0),
                    "place_name": qli.get("place_name"),
                    "place_address": qli.get("place_address"),
                    "url": qli.get("url"),
                    "thumbnail": qli.get("thumbnail"),
                }
                valid_ql = [c for c in ql_map if c in ql_cols]
                cur.execute(
                    f"INSERT OR REPLACE INTO message_quoted_location ({', '.join(valid_ql)}) VALUES ({', '.join('?' for _ in valid_ql)})",
                    [ql_map[c] for c in valid_ql],
                )

            # Quoted vcard auxiliary table
            if has_quoted_vcard_table and qi.get("vcard"):
                cur.execute(
                    "INSERT OR REPLACE INTO message_quoted_vcard (message_row_id, vcard) VALUES (?, ?)",
                    (msg_row_id, qi["vcard"]),
                )

            # Quoted text thumbnail table
            if q_msg_type == 0 and has_quoted_text_table and qi.get("thumbnail"):
                cur.execute(
                    "INSERT OR REPLACE INTO message_quoted_text (message_row_id, thumbnail) VALUES (?, ?)",
                    (msg_row_id, qi["thumbnail"]),
                )

            # Quoted media table (images, videos, audio, documents, stickers)
            if has_quoted_media_table and (
                qi.get("media_info")
                or qi.get("thumbnail")
                or q_msg_type in (1, 2, 3, 9, 20, 26, 42, 43)
            ):
                q_thumb = qi.get("thumbnail")
                # Inherit thumbnail from target message if available in DB
                if not q_thumb and target_mid:
                    if has_message_thumbnail_table:
                        cur.execute(
                            "SELECT thumbnail FROM message_thumbnail WHERE message_row_id = ?",
                            (target_mid,),
                        )
                        mt_row = cur.fetchone()
                        if mt_row and mt_row[0]:
                            q_thumb = mt_row[0]
                    if not q_thumb and has_media_hash_thumbnail:
                        cur.execute(
                            """
                            SELECT mht.thumbnail
                            FROM message_media mm
                            JOIN media_hash_thumbnail mht ON mht.media_hash = mm.file_hash
                            WHERE mm.message_row_id = ? AND mht.thumbnail IS NOT NULL
                            LIMIT 1
                            """,
                            (target_mid,),
                        )
                        mht_row = cur.fetchone()
                        if mht_row and mht_row[0]:
                            q_thumb = mht_row[0]

                q_med = qi.get("media_info") or {}
                raw_q_hash = q_med.get("file_sha256")
                q_hash_b64 = (
                    base64.b64encode(raw_q_hash).decode("ascii")
                    if isinstance(raw_q_hash, bytes) and raw_q_hash
                    else None
                )
                raw_q_enc = q_med.get("file_enc_sha256")
                q_enc_b64 = (
                    base64.b64encode(raw_q_enc).decode("ascii")
                    if isinstance(raw_q_enc, bytes) and raw_q_enc
                    else None
                )
                mqm_cols = get_table_columns(conn, "message_quoted_media", schema_cache)
                mqm_map = {
                    "message_row_id": msg_row_id,
                    "thumbnail": q_thumb,
                    "mime_type": q_med.get("mime_type"),
                    "file_length": q_med.get("file_size") or 0,
                    "file_size": q_med.get("file_size") or 0,
                    "media_key": q_med.get("media_key"),
                    "direct_path": q_med.get("direct_path"),
                    "message_url": q_med.get("message_url"),
                    "file_hash": q_hash_b64,
                    "enc_file_hash": q_enc_b64,
                    "media_duration": q_med.get("media_duration") or 0,
                    "width": q_med.get("width") or 0,
                    "height": q_med.get("height") or 0,
                    "media_name": q_med.get("media_name"),
                }
                valid_mqm = [c for c in mqm_map if c in mqm_cols]
                cur.execute(
                    f"INSERT OR REPLACE INTO message_quoted_media ({', '.join(valid_mqm)}) VALUES ({', '.join('?' for _ in valid_mqm)})",
                    [mqm_map[c] for c in valid_mqm],
                )

        for m_tbl, m_key in (
            ("message_mentions", "mentioned_jids"),
            ("message_quoted_mentions", "quoted_mentioned_jids"),
        ):
            if m_tbl == "message_quoted_mentions" and not has_quote_payload:
                continue
            m_jids = qi.get(m_key) or []
            if not m_jids:
                continue
            m_cols = get_table_columns(conn, m_tbl, schema_cache)
            if {"message_row_id", "jid_row_id"}.issubset(m_cols):
                for mj in m_jids:
                    if not is_valid_jid_string(mj):
                        continue
                    try:
                        mj_id = resolve_or_create_jid(conn, mj, logger, jid_cache)
                    except (ValueError, Exception):
                        continue
                    existing_m = cur.execute(
                        f"SELECT 1 FROM {m_tbl} WHERE message_row_id = ? AND jid_row_id = ? LIMIT 1",
                        (msg_row_id, mj_id),
                    ).fetchone()
                    if not existing_m:
                        cur.execute(
                            f"INSERT INTO {m_tbl} (message_row_id, jid_row_id) VALUES (?, ?)",
                            (msg_row_id, mj_id),
                        )
