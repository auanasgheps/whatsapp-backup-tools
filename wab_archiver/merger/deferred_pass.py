"""Pass 2 deferred resolution of out-of-order add-ons, quotes, chat unhiding, and sort timestamps."""

from __future__ import annotations

import base64
import contextlib
import sqlite3

from .add_ons import (
    apply_embedded_reactions,
    apply_location_record,
    apply_pin_in_chat,
    apply_protocol_record,
    apply_reaction_record,
)
from .jid_chat import find_message_row_id, get_table_columns, resolve_or_create_jid
from .message_aux import ReplayContext, _upsert_user_receipts, upsert_sticker_audio_media
from .polls import apply_embedded_poll_votes, apply_poll_creation, apply_poll_vote


def run_deferred_pass_and_finalize(ctx: ReplayContext, inserted: int) -> int:
    """Resolve deferred add-ons and quotes, unhide active chats, and refresh sort_timestamp."""
    conn = ctx.conn
    cur = ctx.cur
    logger = ctx.logger
    jid_cache = ctx.jid_cache
    schema_cache = ctx.schema_cache
    key_cache = ctx.key_cache
    key_ts_cache = ctx.key_ts_cache
    existing_row_ids = ctx.existing_row_ids
    existing_media_paths = ctx.existing_media_paths
    pending_add_ons = ctx.pending_add_ons
    pending_quotes = ctx.pending_quotes
    chats_to_unhide = ctx.chats_to_unhide
    max_ts_per_chat = ctx.max_ts_per_chat
    has_vcard_table = ctx.has_vcard_table
    has_message_text_table = ctx.has_message_text_table
    has_message_thumbnail_table = ctx.has_message_thumbnail_table
    has_media_hash_thumbnail = ctx.has_media_hash_thumbnail
    has_quoted_media_table = ctx.has_quoted_media_table
    target_msg_cols = ctx.target_msg_cols
    sql_insert_msg = ctx.sql_insert_msg
    target_media_cols = ctx.target_media_cols
    sql_insert_media = ctx.sql_insert_media

    if pending_add_ons:
        # Pass 2: Deferred resolution of unlinked add-ons now that all base messages are indexed
        pending_add_ons.sort(key=lambda p: p.timestamp)
        pass2_recovered = 0
        pass2_orphans = 0
        for pending in pending_add_ons:
            applied = False
            if pending.add_on_type == "reaction":
                applied = apply_reaction_record(
                    conn,
                    pending.msg["reaction_info"],
                    pending.sender_jid_row_id,
                    pending.from_me,
                    pending.timestamp,
                    key_cache,
                    schema_cache,
                    logger,
                    pending.key_id,
                    pending.chat_row_id,
                )
            elif pending.add_on_type == "embedded_reactions":
                p_id = key_cache.get(pending.target_key_id) or find_message_row_id(
                    conn, pending.target_key_id, key_cache
                )
                if p_id:
                    p_remote_jid = pending.msg.get("remote_jid", "")
                    p_is_group = bool(
                        p_remote_jid.endswith("@g.us")
                        or p_remote_jid.endswith("@temp")
                        or ("@" in p_remote_jid and p_remote_jid.split("@", 1)[1] == "g.us")
                    )
                    applied = bool(
                        apply_embedded_reactions(
                            conn,
                            p_id,
                            pending.chat_row_id,
                            p_is_group,
                            pending.msg.get("embedded_reactions", []),
                            schema_cache,
                            logger,
                            jid_cache,
                        )
                    )
            elif pending.add_on_type == "pin":
                applied = apply_pin_in_chat(
                    conn,
                    pending.msg["pin_info"],
                    pending.sender_jid_row_id,
                    pending.from_me,
                    pending.timestamp,
                    key_cache,
                    schema_cache,
                    logger,
                    pending.key_id,
                    pending.chat_row_id,
                )
            elif pending.add_on_type == "poll_vote":
                applied = apply_poll_vote(
                    conn,
                    pending.msg["poll_vote_info"],
                    pending.sender_jid_row_id,
                    pending.from_me,
                    pending.timestamp,
                    key_cache,
                    schema_cache,
                    logger,
                    pending.key_id,
                    pending.chat_row_id,
                )
            elif pending.add_on_type in ("edit", "revoke"):
                applied = apply_protocol_record(
                    conn,
                    pending.msg,
                    pending.sender_jid_row_id,
                    pending.from_me,
                    pending.timestamp,
                    key_cache,
                    schema_cache,
                    logger,
                    pending.chat_row_id,
                    jid_cache,
                    ctx.output_root,
                    ctx.preservation_batch,
                    ctx.pre_edit_texts,
                )
                if not applied and pending.add_on_type == "edit":
                    fb_key_id = pending.key_id or pending.msg.get("key_id", "")
                    existing_m_id = (
                        find_message_row_id(conn, fb_key_id, key_cache) if fb_key_id else None
                    )
                    if existing_m_id is None:
                        msg_item = pending.msg
                        fb_chat_id = pending.chat_row_id
                        fb_from_me = pending.from_me
                        fb_sender_id = pending.sender_jid_row_id
                        fb_ts = pending.timestamp
                        fb_mtype = msg_item.get("message_type", 0)
                        fb_text = msg_item.get("text_data")
                        fb_starred = msg_item.get("starred", 0)
                        fb_status = msg_item.get("status", 0)

                        fb_row_map = {
                            "chat_row_id": fb_chat_id,
                            "from_me": fb_from_me,
                            "key_id": fb_key_id,
                            "sender_jid_row_id": fb_sender_id,
                            "timestamp": fb_ts,
                            "message_type": fb_mtype,
                            "text_data": fb_text,
                            "starred": fb_starred,
                            "status": fb_status,
                        }
                        cur.execute(
                            sql_insert_msg,
                            [fb_row_map[c] for c in target_msg_cols],
                        )
                        m_id = cur.lastrowid
                        if m_id:
                            if fb_key_id:
                                key_cache[fb_key_id] = m_id
                                key_ts_cache[fb_key_id] = fb_ts
                            if pending.target_key_id:
                                key_cache[pending.target_key_id] = m_id
                                key_ts_cache[pending.target_key_id] = fb_ts

                            old_id = existing_row_ids.get(fb_key_id) or existing_row_ids.get(
                                pending.target_key_id
                            )
                            if old_id and old_id != m_id:
                                try:
                                    if not msg_item.get("quoted_info"):
                                        cur.execute(
                                            "UPDATE message_quoted SET message_row_id = ? WHERE message_row_id = ?",
                                            (m_id, old_id),
                                        )
                                    else:
                                        cur.execute(
                                            "DELETE FROM message_quoted WHERE message_row_id = ?",
                                            (old_id,),
                                        )
                                except sqlite3.OperationalError:
                                    pass
                                for tbl, col in [
                                    ("message_quoted_media", "message_row_id"),
                                    ("message_quoted_text", "message_row_id"),
                                    ("message_mentions", "message_row_id"),
                                    ("message_quoted_mentions", "message_row_id"),
                                    ("message_media", "message_row_id"),
                                    ("audio_data", "message_row_id"),
                                    ("sticker_audio_media", "message_row_id"),
                                    ("receipt_user", "message_row_id"),
                                    ("message_view_once_media", "message_row_id"),
                                    ("message_secret", "message_row_id"),
                                    ("message_add_on", "parent_message_row_id"),
                                    ("message_association", "message_row_id"),
                                    ("message_association", "parent_message_row_id"),
                                    ("message_location", "message_row_id"),
                                    ("message_vcard", "message_row_id"),
                                    ("message_text", "message_row_id"),
                                    ("message_thumbnail", "message_row_id"),
                                ]:
                                    try:
                                        cur.execute(
                                            f"UPDATE {tbl} SET {col} = ? WHERE {col} = ?",
                                            (m_id, old_id),
                                        )
                                    except sqlite3.OperationalError:
                                        pass

                            edit_cols = get_table_columns(conn, "message_edit_info", schema_cache)
                            if edit_cols:
                                cur.execute(
                                    "INSERT OR REPLACE INTO message_edit_info (message_row_id, original_key_id, edited_timestamp, sender_timestamp) VALUES (?, ?, ?, ?)",
                                    (
                                        m_id,
                                        pending.target_key_id,
                                        fb_ts,
                                        fb_ts,
                                    ),
                                )
                            add_on_cols = get_table_columns(conn, "message_add_on", schema_cache)
                            if add_on_cols:
                                a_map = {
                                    "parent_message_row_id": m_id,
                                    "from_me": fb_from_me,
                                    "sender_jid_row_id": fb_sender_id,
                                    "status": 0,
                                    "message_add_on_type": 74,
                                    "timestamp": fb_ts,
                                    "key_id": pending.target_key_id or fb_key_id,
                                    "chat_row_id": fb_chat_id,
                                }
                                v_cols = [c for c in a_map if c in add_on_cols]
                                cur.execute(
                                    f"INSERT INTO message_add_on ({', '.join(v_cols)}) VALUES ({', '.join('?' for _ in v_cols)})",
                                    [a_map[c] for c in v_cols],
                                )

                            if msg_item.get("user_receipts"):
                                fb_chat_jid_row = cur.execute(
                                    "SELECT jid_row_id FROM chat WHERE _id = ?",
                                    (fb_chat_id,),
                                ).fetchone()
                                fb_chat_jid_id: int | None = (
                                    int(fb_chat_jid_row[0])
                                    if fb_chat_jid_row and fb_chat_jid_row[0] is not None
                                    else None
                                )
                                if fb_chat_jid_id is None and msg_item.get("remote_jid"):
                                    with contextlib.suppress(ValueError):
                                        fb_chat_jid_id = resolve_or_create_jid(
                                            conn, msg_item["remote_jid"], logger, jid_cache
                                        )
                                _upsert_user_receipts(
                                    cur,
                                    conn,
                                    m_id,
                                    msg_item["user_receipts"],
                                    fb_chat_jid_id,
                                    schema_cache,
                                    jid_cache,
                                    logger,
                                )

                            if msg_item.get("media_info") and sql_insert_media:
                                media = msg_item["media_info"]
                                f_hash_str = (
                                    base64.b64encode(media["file_sha256"]).decode("ascii")
                                    if media.get("file_sha256")
                                    else None
                                )
                                f_path = (
                                    msg_item.get("local_path")
                                    or existing_media_paths.get(fb_key_id)
                                    or (media.get("file_path") if media else None)
                                )
                                if (
                                    not f_path
                                    and media.get("media_type") == "document"
                                    and media.get("media_name")
                                ):
                                    f_path = f"Media/WhatsApp Documents/{media['media_name']}"
                                media_row_map = {
                                    "message_row_id": m_id,
                                    "chat_row_id": fb_chat_id,
                                    "file_path": f_path,
                                    "file_size": media.get("file_size"),
                                    "media_name": fb_text or media.get("media_name"),
                                    "message_url": media.get("message_url"),
                                    "mime_type": media.get("mime_type"),
                                    "file_hash": f_hash_str,
                                    "transferred": 1,
                                }
                                cur.execute(
                                    sql_insert_media,
                                    [media_row_map[c] for c in target_media_cols],
                                )
                            elif msg_item.get("local_path") and sql_insert_media:
                                media_row_map = {
                                    "message_row_id": m_id,
                                    "chat_row_id": fb_chat_id,
                                    "file_path": msg_item["local_path"],
                                    "file_size": 0,
                                    "media_name": fb_text,
                                    "message_url": "",
                                    "mime_type": (
                                        "image/jpeg"
                                        if fb_mtype == 1
                                        else "application/octet-stream"
                                    ),
                                    "file_hash": None,
                                    "transferred": 1,
                                }
                                cur.execute(
                                    sql_insert_media,
                                    [media_row_map[c] for c in target_media_cols],
                                )

                            if msg_item.get("sticker_audio_info"):
                                upsert_sticker_audio_media(
                                    cur,
                                    conn,
                                    m_id,
                                    msg_item["sticker_audio_info"],
                                    schema_cache,
                                )

                            if msg_item.get("location_info"):
                                apply_location_record(
                                    conn, m_id, msg_item["location_info"], schema_cache, logger
                                )

                            if msg_item.get("vcard") and has_vcard_table:
                                cur.execute(
                                    "INSERT INTO message_vcard (message_row_id, vcard) VALUES (?, ?)",
                                    (m_id, msg_item["vcard"]),
                                )

                            if msg_item.get("poll_info"):
                                p_rem_jid = msg_item.get("remote_jid", "")
                                p_is_grp = bool(p_rem_jid.endswith("@g.us"))
                                apply_poll_creation(
                                    conn,
                                    m_id,
                                    msg_item["poll_info"],
                                    schema_cache,
                                    logger,
                                    fb_chat_id,
                                    p_is_grp,
                                    jid_cache,
                                )

                            if msg_item.get("link_preview_info"):
                                lp = msg_item["link_preview_info"]
                                if has_message_text_table:
                                    try:
                                        cur.execute(
                                            "INSERT OR REPLACE INTO message_text (message_row_id, description, page_title, url, preview_type) VALUES (?, ?, ?, ?, ?)",
                                            (
                                                m_id,
                                                lp.get("description"),
                                                lp.get("title"),
                                                lp.get("url"),
                                                lp.get("preview_type", 0),
                                            ),
                                        )
                                    except sqlite3.OperationalError:
                                        pass
                                if has_message_thumbnail_table and lp.get("thumbnail"):
                                    try:
                                        cur.execute(
                                            "INSERT OR REPLACE INTO message_thumbnail (message_row_id, thumbnail) VALUES (?, ?)",
                                            (m_id, lp["thumbnail"]),
                                        )
                                    except sqlite3.OperationalError:
                                        pass

                            if msg_item.get("quoted_info"):
                                q_cols = get_table_columns(conn, "message_quoted", schema_cache)
                                if q_cols:
                                    f_qi = msg_item["quoted_info"]
                                    f_q_part = f_qi.get("participant", "")
                                    f_q_sender_id = 0
                                    rem_jid = msg_item.get("remote_jid", "")
                                    is_g = bool(rem_jid.endswith("@g.us"))
                                    if is_g and f_q_part and f_qi.get("from_me") != 1:
                                        try:
                                            f_q_sender_id = resolve_or_create_jid(
                                                conn, f_q_part, logger, jid_cache
                                            )
                                        except (ValueError, Exception):
                                            f_q_sender_id = 0
                                    f_q_stanza = f_qi.get("stanza_id") or ""
                                    f_q_ts = key_ts_cache.get(f_q_stanza, 0)
                                    f_q_fm = f_qi.get("from_me", 0)
                                    if f_q_stanza and not f_q_ts:
                                        cur.execute(
                                            "SELECT timestamp, from_me, sender_jid_row_id FROM message WHERE key_id = ?",
                                            (f_q_stanza,),
                                        )
                                        f_tr = cur.fetchone()
                                        if f_tr and f_tr[0]:
                                            f_q_ts = int(f_tr[0])
                                            f_q_fm = int(f_tr[1] or 0)
                                            f_q_sender_id = (
                                                0
                                                if f_q_fm == 1
                                                else (int(f_tr[2]) if f_tr[2] is not None else 0)
                                            )
                                    f_q_map = {
                                        "message_row_id": m_id,
                                        "chat_row_id": fb_chat_id,
                                        "parent_message_chat_row_id": fb_chat_id,
                                        "text_data": f_qi.get("quoted_text", ""),
                                        "from_me": f_q_fm,
                                        "sender_jid_row_id": f_q_sender_id,
                                        "key_id": f_q_stanza,
                                        "timestamp": f_q_ts,
                                        "message_type": f_qi.get("message_type", 0),
                                    }
                                    v_qc = [c for c in f_q_map if c in q_cols]
                                    cur.execute(
                                        f"INSERT OR REPLACE INTO message_quoted ({', '.join(v_qc)}) VALUES ({', '.join('?' for _ in v_qc)})",
                                        [f_q_map[c] for c in v_qc],
                                    )
                                    if f_qi.get("thumbnail"):
                                        f_q_type = f_qi.get("message_type", 0)
                                        f_mqt_cols = get_table_columns(
                                            conn, "message_quoted_text", schema_cache
                                        )
                                        if f_q_type == 0 and f_mqt_cols:
                                            cur.execute(
                                                "INSERT OR REPLACE INTO message_quoted_text (message_row_id, thumbnail) VALUES (?, ?)",
                                                (m_id, f_qi["thumbnail"]),
                                            )
                                        else:
                                            f_mqm_cols = get_table_columns(
                                                conn, "message_quoted_media", schema_cache
                                            )
                                            if f_mqm_cols:
                                                cur.execute(
                                                    "INSERT OR REPLACE INTO message_quoted_media (message_row_id, thumbnail) VALUES (?, ?)",
                                                    (m_id, f_qi["thumbnail"]),
                                                )

                            if msg_item.get("embedded_poll_votes"):
                                rem_jid = msg_item.get("remote_jid", "")
                                is_g = bool(rem_jid.endswith("@g.us"))
                                apply_embedded_poll_votes(
                                    conn,
                                    m_id,
                                    msg_item["embedded_poll_votes"],
                                    schema_cache,
                                    logger,
                                    fb_chat_id,
                                    is_g,
                                    jid_cache,
                                )

                            if msg_item.get("embedded_reactions"):
                                rem_jid = msg_item.get("remote_jid", "")
                                is_g = bool(rem_jid.endswith("@g.us"))
                                apply_embedded_reactions(
                                    conn,
                                    m_id,
                                    fb_chat_id,
                                    is_g,
                                    msg_item["embedded_reactions"],
                                    schema_cache,
                                    logger,
                                    jid_cache,
                                )

                            if fb_chat_id is not None and fb_ts >= max_ts_per_chat.get(
                                fb_chat_id, 0
                            ):
                                max_ts_per_chat[fb_chat_id] = fb_ts
                            if fb_chat_id is not None:
                                chats_to_unhide.add(fb_chat_id)

                            applied = True

            if applied:
                pass2_recovered += 1
                if pending.add_on_type in ("edit", "revoke"):
                    inserted += 1
            else:
                pass2_orphans += 1
                logger.debug(
                    f"Target message '{pending.target_key_id}' for {pending.add_on_type} "
                    f"not found in database; orphan add-on discarded."
                )

        if pass2_recovered > 0:
            logger.debug(
                f"Two-pass add-on staging resolved {pass2_recovered} out-of-order add-on(s) "
                f"({pass2_orphans} unresolvable orphan(s))."
            )

    if pending_quotes:
        recovered_quotes = 0
        for q_msg_id, q_stanza_id in pending_quotes:
            q_ts = key_ts_cache.get(q_stanza_id, 0)
            q_fm = 0
            q_s_id = 0
            target_mid = None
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
                q_ts = int(t_row[0])
                key_ts_cache[q_stanza_id] = q_ts
                q_fm = int(t_row[1] or 0)
                q_s_id = 0 if q_fm == 1 else (int(t_row[2]) if t_row[2] is not None else 0)
                if len(t_row) > 3 and t_row[3] is not None:
                    target_mid = int(t_row[3])
            if q_ts:
                cur.execute(
                    "UPDATE message_quoted SET timestamp = ?, from_me = ?, sender_jid_row_id = ? WHERE message_row_id = ?",
                    (q_ts, q_fm, q_s_id, q_msg_id),
                )
                recovered_quotes += 1
                if target_mid and has_quoted_media_table:
                    cur.execute(
                        "SELECT thumbnail FROM message_quoted_media WHERE message_row_id = ?",
                        (q_msg_id,),
                    )
                    mqm_row = cur.fetchone()
                    if mqm_row and mqm_row[0] is None:
                        inherited_thumb = None
                        if has_message_thumbnail_table:
                            cur.execute(
                                "SELECT thumbnail FROM message_thumbnail WHERE message_row_id = ?",
                                (target_mid,),
                            )
                            mt_row = cur.fetchone()
                            if mt_row and mt_row[0]:
                                inherited_thumb = mt_row[0]
                        if not inherited_thumb and has_media_hash_thumbnail:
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
                                inherited_thumb = mht_row[0]
                        if inherited_thumb:
                            cur.execute(
                                "UPDATE message_quoted_media SET thumbnail = ? WHERE message_row_id = ?",
                                (inherited_thumb, q_msg_id),
                            )
        if recovered_quotes > 0:
            logger.debug(
                f"Two-pass quote reconciliation resolved {recovered_quotes} out-of-order quoted timestamp(s)."
            )

    if chats_to_unhide:
        chat_cols = schema_cache.get("chat") if schema_cache is not None else None
        if chat_cols is None:
            chat_cols = {r[1] for r in cur.execute("PRAGMA table_info(chat)").fetchall()}
            if schema_cache is not None:
                schema_cache["chat"] = chat_cols
        if "hidden" in chat_cols:
            cur.executemany(
                "UPDATE chat SET hidden = 0 WHERE _id = ? AND (hidden IS NULL OR hidden = 1)",
                [(cid,) for cid in chats_to_unhide],
            )

    if max_ts_per_chat:
        chat_cols = schema_cache.get("chat") if schema_cache is not None else None
        if chat_cols is None:
            chat_cols = {r[1] for r in cur.execute("PRAGMA table_info(chat)").fetchall()}
            if schema_cache is not None:
                schema_cache["chat"] = chat_cols
        if "sort_timestamp" in chat_cols:
            cur.executemany(
                "UPDATE chat SET sort_timestamp = MAX(COALESCE(sort_timestamp, 0), ?) WHERE _id = ?",
                [(ts, cid) for cid, ts in max_ts_per_chat.items()],
            )

    return inserted
