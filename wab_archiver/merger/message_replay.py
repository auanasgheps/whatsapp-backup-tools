"""Primary messages.bin replay loop (Pass 1 upsert + delegation to auxiliary & Pass 2 helpers)."""

from __future__ import annotations

import base64
import logging
import sqlite3
from typing import TYPE_CHECKING

from .add_ons import (
    PendingAddOn,
    _build_admin_revoke_meta,
    apply_embedded_reactions,
    apply_location_record,
    apply_pin_in_chat,
    apply_protocol_record,
    apply_reaction_record,
)

if TYPE_CHECKING:
    from ..preservation.incremental import IncrementalPreservationBatch
from .deferred_pass import run_deferred_pass_and_finalize
from .jid_chat import (
    find_message_row_id,
    get_table_columns,
    resolve_or_create_chat,
    resolve_or_create_jid,
)
from .message_aux import (
    ReplayContext,
    _upsert_message_media,
    _upsert_user_receipts,
    insert_link_preview_and_quoted_records,
    upsert_sticker_audio_media,
)
from .polls import apply_poll_creation, apply_poll_vote
from .wmi_decoder import read_delimited_messages_bin


def apply_messages_bin(
    conn: sqlite3.Connection,
    messages_bin_path: str,
    logger: logging.Logger,
    jid_cache: dict[str, int] | None,
    chat_cache: dict[int, int] | None,
    schema_cache: dict[str, set[str]] | None,
    output_root: str | None = None,
    preservation_batch: IncrementalPreservationBatch | None = None,
    pre_edit_texts: dict[str, str] | None = None,
) -> int:
    """Parse messages.bin and replay records into SQLite message, message_media, message_quoted, and add-ons."""
    messages = read_delimited_messages_bin(messages_bin_path)
    if not messages:
        return 0

    cur = conn.cursor()
    if schema_cache is not None and "message" in schema_cache:
        msg_cols = schema_cache["message"]
    else:
        msg_cols = {r[1] for r in cur.execute("PRAGMA table_info(message)").fetchall()}
        if schema_cache is not None:
            schema_cache["message"] = msg_cols

    if schema_cache is not None and "message_media" in schema_cache:
        media_cols = schema_cache["message_media"]
    else:
        media_cols = {r[1] for r in cur.execute("PRAGMA table_info(message_media)").fetchall()}
        if schema_cache is not None:
            schema_cache["message_media"] = media_cols

    if schema_cache is not None and "message_vcard" in schema_cache:
        has_vcard_table = bool(schema_cache["message_vcard"])
    else:
        has_vcard_table = bool(
            cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_vcard'"
            ).fetchone()
        )
        if schema_cache is not None:
            schema_cache["message_vcard"] = {"exists"} if has_vcard_table else set()

    if schema_cache is not None and "message_text" in schema_cache:
        has_message_text_table = bool(schema_cache["message_text"])
    else:
        has_message_text_table = bool(
            cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_text'"
            ).fetchone()
        )
        if schema_cache is not None:
            schema_cache["message_text"] = {"exists"} if has_message_text_table else set()

    if schema_cache is not None and "message_thumbnail" in schema_cache:
        has_message_thumbnail_table = bool(schema_cache["message_thumbnail"])
    else:
        has_message_thumbnail_table = bool(
            cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_thumbnail'"
            ).fetchone()
        )
        if schema_cache is not None:
            schema_cache["message_thumbnail"] = {"exists"} if has_message_thumbnail_table else set()

    if schema_cache is not None and "message_view_once_media" in schema_cache:
        has_view_once_table = bool(schema_cache["message_view_once_media"])
    else:
        has_view_once_table = bool(
            cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_view_once_media'"
            ).fetchone()
        )
        if schema_cache is not None:
            schema_cache["message_view_once_media"] = {"exists"} if has_view_once_table else set()

    if schema_cache is not None and "message_system" in schema_cache:
        has_message_system_table = bool(schema_cache["message_system"])
    else:
        has_message_system_table = bool(
            cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_system'"
            ).fetchone()
        )
        if schema_cache is not None:
            schema_cache["message_system"] = {"exists"} if has_message_system_table else set()

    if schema_cache is not None and "message_revoked" in schema_cache:
        has_message_revoked_table = bool(schema_cache["message_revoked"])
    else:
        has_message_revoked_table = bool(
            cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_revoked'"
            ).fetchone()
        )
        if schema_cache is not None:
            schema_cache["message_revoked"] = {"exists"} if has_message_revoked_table else set()

    has_audio_data_table = bool(get_table_columns(conn, "audio_data", schema_cache))
    has_mms_thumbnail_metadata = bool(
        get_table_columns(conn, "mms_thumbnail_metadata", schema_cache)
    )
    has_quoted_loc_table = bool(get_table_columns(conn, "message_quoted_location", schema_cache))
    has_quoted_vcard_table = bool(get_table_columns(conn, "message_quoted_vcard", schema_cache))
    has_quoted_media_table = bool(get_table_columns(conn, "message_quoted_media", schema_cache))
    has_quoted_text_table = bool(get_table_columns(conn, "message_quoted_text", schema_cache))
    has_media_hash_thumbnail = bool(get_table_columns(conn, "media_hash_thumbnail", schema_cache))

    # Defensive lookup of existing messages to preserve surrogate IDs, natural keys, and thumbnails
    existing_messages: dict[str, tuple[int, int, int]] = {}  # key_id -> (_id, status, starred)
    existing_row_ids: dict[str, int] = {}
    existing_media_paths: dict[str, str] = {}
    if "key_id" in msg_cols:
        all_key_ids = [msg["key_id"] for msg in messages if msg.get("key_id")]
        chunk_size = 500
        for i in range(0, len(all_key_ids), chunk_size):
            chunk = all_key_ids[i : i + chunk_size]
            placeholders = ", ".join("?" for _ in chunk)
            try:
                for r_id, k_id, st, star in cur.execute(
                    f"SELECT _id, key_id, status, starred FROM message WHERE key_id IN ({placeholders})",
                    chunk,
                ).fetchall():
                    existing_messages[k_id] = (r_id, st or 0, star or 0)
                    existing_row_ids[k_id] = r_id
            except sqlite3.OperationalError:
                pass

            if media_cols and "file_path" in (
                get_table_columns(conn, "message_media", schema_cache) or set()
            ):
                old_chunk_ids = [existing_row_ids[k] for k in chunk if k in existing_row_ids]
                if old_chunk_ids:
                    id_placeholders = ", ".join("?" for _ in old_chunk_ids)
                    try:
                        for k_id, f_path in cur.execute(
                            f"""
                            SELECT m.key_id, mm.file_path
                            FROM message m
                            JOIN message_media mm ON mm.message_row_id = m._id
                            WHERE m._id IN ({id_placeholders}) AND mm.file_path IS NOT NULL AND mm.file_path != ''
                            """,
                            old_chunk_ids,
                        ).fetchall():
                            existing_media_paths[k_id] = f_path
                    except sqlite3.OperationalError:
                        pass

    # Pre-compute static message insert statement
    static_msg_keys = [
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
    target_msg_cols = [c for c in static_msg_keys if c in msg_cols]
    msg_placeholders = ", ".join("?" for _ in target_msg_cols)
    sql_insert_msg = (
        f"INSERT INTO message ({', '.join(target_msg_cols)}) VALUES ({msg_placeholders})"
    )

    # Pre-compute static media insert statement if media table exists
    sql_insert_msg_with_id = (
        f"INSERT INTO message (_id, {', '.join(target_msg_cols)}) "
        f"VALUES (?, {', '.join('?' for _ in target_msg_cols)})"
        if "_id" in msg_cols
        else None
    )
    sql_insert_media = None
    target_media_cols: list[str] = []
    if media_cols:
        static_media_keys = [
            "message_row_id",
            "chat_row_id",
            "file_path",
            "file_size",
            "media_name",
            "message_url",
            "mime_type",
            "file_hash",
            "transferred",
        ]
        target_media_cols = [c for c in static_media_keys if c in media_cols]
        m_placeholders = ", ".join("?" for _ in target_media_cols)
        sql_insert_media = (
            f"INSERT INTO message_media ({', '.join(target_media_cols)}) VALUES ({m_placeholders})"
        )

    inserted = 0
    key_cache: dict[str, int] = {}
    key_ts_cache: dict[str, int] = {}
    pending_add_ons: list[PendingAddOn] = []
    pending_quotes: list[tuple[int, str]] = []
    max_ts_per_chat: dict[int, int] = {}
    chats_to_unhide: set[int] = set()
    replay_ctx = ReplayContext(
        conn=conn,
        cur=cur,
        logger=logger,
        jid_cache=jid_cache,
        schema_cache=schema_cache,
        key_cache=key_cache,
        key_ts_cache=key_ts_cache,
        existing_row_ids=existing_row_ids,
        existing_media_paths=existing_media_paths,
        has_vcard_table=has_vcard_table,
        has_message_text_table=has_message_text_table,
        has_message_thumbnail_table=has_message_thumbnail_table,
        has_mms_thumbnail_metadata=has_mms_thumbnail_metadata,
        has_media_hash_thumbnail=has_media_hash_thumbnail,
        has_quoted_media_table=has_quoted_media_table,
        has_quoted_text_table=has_quoted_text_table,
        has_quoted_loc_table=has_quoted_loc_table,
        has_quoted_vcard_table=has_quoted_vcard_table,
        target_msg_cols=target_msg_cols,
        sql_insert_msg=sql_insert_msg,
        target_media_cols=target_media_cols,
        sql_insert_media=sql_insert_media,
        pending_add_ons=pending_add_ons,
        pending_quotes=pending_quotes,
        chats_to_unhide=chats_to_unhide,
        max_ts_per_chat=max_ts_per_chat,
        output_root=output_root,
        preservation_batch=preservation_batch,
        pre_edit_texts=pre_edit_texts,
    )
    for msg in messages:
        remote_jid = msg["remote_jid"]
        if not remote_jid or not msg.get("has_content", True):
            continue

        is_group = bool(
            remote_jid.endswith("@g.us")
            or remote_jid.endswith("@temp")
            or ("@" in remote_jid and remote_jid.split("@", 1)[1] == "g.us")
        )

        is_stub = msg.get("stub_type") is not None
        is_revoked = msg["message_type"] in (15, 64)
        is_add_on = bool(
            msg.get("reaction_info")
            or msg.get("pin_info")
            or msg.get("poll_vote_info")
            or msg.get("revoke_info")
            or msg.get("edit_info")
            or msg["message_type"] in (25, 67, 74, 79)
        )
        is_conversational = bool(
            msg["message_type"] != 7
            and not is_revoked
            and (
                (msg.get("text_data") and msg["text_data"].strip())
                or msg.get("media_info")
                or msg.get("vcard")
                or msg.get("location_info")
                or msg.get("poll_info")
                or msg.get("link_preview_info")
            )
        )

        if not is_conversational and not is_stub and not is_add_on and not is_revoked:
            # Control / empty / status frame without conversational message or system stub.
            # If user receipts are present on an existing message, attach them without inserting a blank message.
            if msg.get("user_receipts") and msg.get("key_id"):
                existing_id = key_cache.get(msg["key_id"]) or find_message_row_id(
                    conn, msg["key_id"], key_cache
                )
                if existing_id:
                    try:
                        fallback_jid_id: int | None = resolve_or_create_jid(
                            conn, remote_jid, logger, jid_cache
                        )
                    except ValueError:
                        fallback_jid_id = None
                    _upsert_user_receipts(
                        cur,
                        conn,
                        existing_id,
                        msg["user_receipts"],
                        fallback_jid_id,
                        schema_cache,
                        jid_cache,
                        logger,
                    )
            if msg.get("from_me") and msg.get("status", 0) > 0 and msg.get("key_id"):
                existing_id = key_cache.get(msg["key_id"]) or find_message_row_id(
                    conn, msg["key_id"], key_cache
                )
                if existing_id:
                    cur.execute(
                        "UPDATE message SET status = MAX(status, ?) WHERE _id = ?",
                        (msg["status"], existing_id),
                    )
            continue

        chat_jid_row_id = resolve_or_create_jid(conn, remote_jid, logger, jid_cache)
        chat_row_id = resolve_or_create_chat(conn, chat_jid_row_id, logger, chat_cache)

        if is_conversational or is_group or is_revoked:
            chats_to_unhide.add(chat_row_id)

        # Resolve sender: In Android WhatsApp, 1-on-1 messages always have sender_jid_row_id = 0
        if not is_group or msg["from_me"] == 1:
            sender_jid_row_id = 0
        elif msg.get("participant"):
            try:
                sender_jid_row_id = resolve_or_create_jid(
                    conn, msg["participant"], logger, jid_cache
                )
            except (ValueError, Exception):
                sender_jid_row_id = 0
        else:
            sender_jid_row_id = 0

        # For add-ons (reactions, pins, poll votes, edits, revokes):
        # 1-on-1 and outgoing messages have sender_jid_row_id = -1
        if not is_group or msg["from_me"] == 1:
            add_on_sender_id = -1
        elif msg.get("participant"):
            try:
                add_on_sender_id = resolve_or_create_jid(
                    conn, msg["participant"], logger, jid_cache
                )
            except (ValueError, Exception):
                add_on_sender_id = -1
        else:
            add_on_sender_id = -1

        # Standalone reaction message: apply add-on directly without inserting phantom message row
        if msg.get("reaction_info"):
            applied = apply_reaction_record(
                conn,
                msg["reaction_info"],
                add_on_sender_id,
                msg["from_me"],
                msg["timestamp"],
                key_cache,
                schema_cache,
                logger,
                msg.get("key_id", ""),
                chat_row_id,
            )
            if not applied and msg["reaction_info"].get("target_key_id"):
                pending_add_ons.append(
                    PendingAddOn(
                        add_on_type="reaction",
                        target_key_id=msg["reaction_info"]["target_key_id"],
                        msg=msg,
                        sender_jid_row_id=add_on_sender_id,
                        from_me=msg["from_me"],
                        timestamp=msg["timestamp"],
                        key_id=msg.get("key_id", ""),
                        chat_row_id=chat_row_id,
                    )
                )
            inserted += 1
            continue

        # Standalone pin message: apply add-on directly without inserting phantom message row
        if msg.get("pin_info"):
            applied = apply_pin_in_chat(
                conn,
                msg["pin_info"],
                add_on_sender_id,
                msg["from_me"],
                msg["timestamp"],
                key_cache,
                schema_cache,
                logger,
                msg.get("key_id", ""),
                chat_row_id,
            )
            if not applied and msg["pin_info"].get("target_key_id"):
                pending_add_ons.append(
                    PendingAddOn(
                        add_on_type="pin",
                        target_key_id=msg["pin_info"]["target_key_id"],
                        msg=msg,
                        sender_jid_row_id=add_on_sender_id,
                        from_me=msg["from_me"],
                        timestamp=msg["timestamp"],
                        key_id=msg.get("key_id", ""),
                        chat_row_id=chat_row_id,
                    )
                )
            inserted += 1
            continue

        # Standalone poll vote message: apply add-on directly without inserting phantom message row
        if msg.get("poll_vote_info"):
            applied = apply_poll_vote(
                conn,
                msg["poll_vote_info"],
                add_on_sender_id,
                msg["from_me"],
                msg["timestamp"],
                key_cache,
                schema_cache,
                logger,
                msg.get("key_id", ""),
                chat_row_id,
            )
            if not applied and msg["poll_vote_info"].get("poll_key_id"):
                pending_add_ons.append(
                    PendingAddOn(
                        add_on_type="poll_vote",
                        target_key_id=msg["poll_vote_info"]["poll_key_id"],
                        msg=msg,
                        sender_jid_row_id=add_on_sender_id,
                        from_me=msg["from_me"],
                        timestamp=msg["timestamp"],
                        key_id=msg.get("key_id", ""),
                        chat_row_id=chat_row_id,
                    )
                )
            inserted += 1
            continue

        # Standalone edit protocol message: apply edit directly without inserting phantom message row
        if msg.get("edit_info"):
            applied = apply_protocol_record(
                conn,
                msg,
                add_on_sender_id,
                msg["from_me"],
                msg["timestamp"],
                key_cache,
                schema_cache,
                logger,
                chat_row_id,
                jid_cache,
                output_root,
                preservation_batch,
                pre_edit_texts,
            )
            if not applied:
                target_k = msg["edit_info"].get("target_key_id", "")
                if target_k:
                    pending_add_ons.append(
                        PendingAddOn(
                            add_on_type="edit",
                            target_key_id=target_k,
                            msg=msg,
                            sender_jid_row_id=add_on_sender_id,
                            from_me=msg["from_me"],
                            timestamp=msg["timestamp"],
                            key_id=msg.get("key_id", ""),
                            chat_row_id=chat_row_id,
                        )
                    )
            else:
                inserted += 1
            continue

        # Standalone protocol revoke message: apply revoke directly without inserting phantom message row
        if msg.get("revoke_info") and msg["revoke_info"].get("target_key_id"):
            applied = apply_protocol_record(
                conn,
                msg,
                add_on_sender_id,
                msg["from_me"],
                msg["timestamp"],
                key_cache,
                schema_cache,
                logger,
                chat_row_id,
                jid_cache,
                output_root,
                preservation_batch,
                pre_edit_texts,
            )
            if not applied:
                target_k = msg["revoke_info"].get("target_key_id", "")
                if target_k:
                    pending_add_ons.append(
                        PendingAddOn(
                            add_on_type="revoke",
                            target_key_id=target_k,
                            msg=msg,
                            sender_jid_row_id=add_on_sender_id,
                            from_me=msg["from_me"],
                            timestamp=msg["timestamp"],
                            key_id=msg.get("key_id", ""),
                            chat_row_id=chat_row_id,
                        )
                    )
            else:
                inserted += 1
            continue

        msg_key = msg.get("key_id")
        # --- Case A: Existing message update (Defensive, Non-Destructive) ---
        if msg_key and msg_key in existing_messages:
            msg_row_id, old_st, old_star = existing_messages[msg_key]
            inserted += 1
            if is_revoked and output_root is not None:
                from .. import preservation

                is_admin_revoke = msg["message_type"] == 64
                revoke_reason = "revoked_by_admin" if is_admin_revoke else "revoked_by_sender"
                revoke_meta = (
                    _build_admin_revoke_meta(conn, msg, sender_jid_row_id, msg["timestamp"])
                    if is_admin_revoke
                    else None
                )
                rows = preservation.extract_incremental_messages(
                    conn,
                    [msg_row_id],
                    output_root,
                    logger,
                    revoke_reason,
                    None,
                    revoke_meta,
                    pre_edit_texts,
                )
                if preservation_batch is not None:
                    preservation_batch.message_rows.extend(rows)
                elif rows:
                    preservation.flush_incremental_preservation(
                        output_root,
                        preservation.IncrementalPreservationBatch(message_rows=rows),
                        logger,
                    )
            new_st = max(old_st, msg.get("status", 0))
            new_star = max(old_star, msg.get("starred", 0))
            update_clauses = ["status = ?", "starred = ?"]
            update_params = [new_st, new_star]

            new_text = msg.get("text_data")
            if new_text is not None and new_text.strip():
                if not is_revoked and pre_edit_texts is not None and msg_key not in pre_edit_texts:
                    old_text_row = cur.execute(
                        "SELECT text_data FROM message WHERE _id = ?", (msg_row_id,)
                    ).fetchone()
                    if (
                        old_text_row
                        and isinstance(old_text_row[0], str)
                        and old_text_row[0].strip()
                        and old_text_row[0] != new_text
                    ):
                        pre_edit_texts[msg_key] = old_text_row[0]
                update_clauses.append("text_data = ?")
                update_params.append(new_text)

            new_type = msg.get("message_type")
            if new_type is not None and new_type != 0:
                update_clauses.append("message_type = ?")
                update_params.append(new_type)

            update_params.append(msg_row_id)
            cur.execute(
                f"UPDATE message SET {', '.join(update_clauses)} WHERE _id = ?",
                update_params,
            )

            if is_revoked:
                revoked_mtype = 64 if msg["message_type"] == 64 else 15
                admin_jid_id = sender_jid_row_id if revoked_mtype == 64 else 0
                cur.execute(
                    "UPDATE message SET message_type = ? WHERE _id = ?", (revoked_mtype, msg_row_id)
                )
                if has_message_revoked_table:
                    try:
                        cur.execute(
                            "INSERT OR REPLACE INTO message_revoked (message_row_id, revoked_key_id, admin_jid_row_id, revoke_timestamp) VALUES (?, ?, ?, ?)",
                            (msg_row_id, msg_key, admin_jid_id, msg["timestamp"]),
                        )
                    except sqlite3.OperationalError:
                        pass
                try:
                    cur.execute("DELETE FROM message_media WHERE message_row_id = ?", (msg_row_id,))
                except sqlite3.OperationalError:
                    pass
                try:
                    cur.execute("DELETE FROM audio_data WHERE message_row_id = ?", (msg_row_id,))
                except sqlite3.OperationalError:
                    pass
                try:
                    cur.execute(
                        "DELETE FROM sticker_audio_media WHERE message_row_id = ?", (msg_row_id,)
                    )
                except sqlite3.OperationalError:
                    pass

            # Apply poll creation metadata
            if msg.get("poll_info"):
                apply_poll_creation(
                    conn,
                    msg_row_id,
                    msg["poll_info"],
                    schema_cache,
                    logger,
                    chat_row_id,
                    is_group,
                    jid_cache,
                )

            # Update media record if present
            if msg.get("media_info") and sql_insert_media:
                media = msg["media_info"]
                file_path = existing_media_paths.get(msg_key) or msg.get("local_path")
                raw_hash = media.get("file_sha256")
                file_hash_str = (
                    base64.b64encode(raw_hash).decode("ascii")
                    if isinstance(raw_hash, bytes) and raw_hash
                    else None
                )
                media_row_map = {
                    "message_row_id": msg_row_id,
                    "chat_row_id": chat_row_id,
                    "file_path": file_path,
                    "file_size": media["file_size"],
                    "media_name": media["media_name"],
                    "message_url": media["message_url"],
                    "mime_type": media["mime_type"],
                    "file_hash": file_hash_str,
                    "transferred": 1,
                }
                _upsert_message_media(
                    cur, msg_row_id, media_row_map, target_media_cols, sql_insert_media
                )
                if has_audio_data_table and media.get("waveform"):
                    try:
                        cur.execute(
                            "INSERT OR REPLACE INTO audio_data (message_row_id, waveform) VALUES (?, ?)",
                            (msg_row_id, media["waveform"]),
                        )
                    except sqlite3.OperationalError:
                        pass

            if msg.get("sticker_audio_info"):
                upsert_sticker_audio_media(
                    cur, conn, msg_row_id, msg["sticker_audio_info"], schema_cache
                )

            # Update location record if present
            if msg.get("location_info"):
                apply_location_record(conn, msg_row_id, msg["location_info"], schema_cache, logger)
                if has_message_thumbnail_table and msg["location_info"].get("thumbnail"):
                    try:
                        cur.execute(
                            "INSERT OR REPLACE INTO message_thumbnail (message_row_id, thumbnail) VALUES (?, ?)",
                            (msg_row_id, msg["location_info"]["thumbnail"]),
                        )
                    except sqlite3.OperationalError:
                        pass

            # Update link preview records if present
            if msg.get("link_preview_info"):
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

        # --- Case B: New message insertion ---
        else:
            if not msg_key and "chat_row_id" in msg_cols:
                cur.execute(
                    "DELETE FROM message WHERE chat_row_id = ? AND timestamp = ? AND from_me = ?",
                    (chat_row_id, msg["timestamp"], msg["from_me"]),
                )

            row_map = {
                "chat_row_id": chat_row_id,
                "from_me": msg["from_me"],
                "key_id": msg["key_id"],
                "sender_jid_row_id": sender_jid_row_id,
                "timestamp": msg["timestamp"],
                "message_type": msg["message_type"],
                "text_data": msg["text_data"],
                "starred": msg["starred"],
                "status": msg["status"],
            }
            order_id = msg.get("order_id")
            if (
                sql_insert_msg_with_id is not None
                and isinstance(order_id, int)
                and order_id > 0
                and cur.execute("SELECT 1 FROM message WHERE _id = ?", (order_id,)).fetchone()
                is None
            ):
                cur.execute(
                    sql_insert_msg_with_id,
                    [order_id] + [row_map[c] for c in target_msg_cols],
                )
            else:
                cur.execute(sql_insert_msg, [row_map[c] for c in target_msg_cols])
            assert cur.lastrowid is not None
            msg_row_id = cur.lastrowid
            inserted += 1
            if msg_key:
                existing_messages[msg_key] = (msg_row_id, msg["status"], msg["starred"])
                existing_row_ids[msg_key] = msg_row_id

            if is_revoked:
                if has_message_revoked_table and msg_row_id and msg.get("key_id"):
                    try:
                        cur.execute(
                            "INSERT OR REPLACE INTO message_revoked (message_row_id, revoked_key_id, admin_jid_row_id, revoke_timestamp) VALUES (?, ?, 0, ?)",
                            (msg_row_id, msg["key_id"], msg["timestamp"]),
                        )
                    except sqlite3.OperationalError:
                        pass
                if msg_row_id:
                    try:
                        cur.execute(
                            "DELETE FROM message_media WHERE message_row_id = ?", (msg_row_id,)
                        )
                    except sqlite3.OperationalError:
                        pass
                    try:
                        cur.execute(
                            "DELETE FROM audio_data WHERE message_row_id = ?", (msg_row_id,)
                        )
                    except sqlite3.OperationalError:
                        pass
            elif is_stub and has_message_system_table and msg_row_id and msg["message_type"] == 7:
                try:
                    stub_action = int(msg["stub_type"])
                    cur.execute(
                        "INSERT OR REPLACE INTO message_system (message_row_id, action_type) VALUES (?, ?)",
                        (msg_row_id, stub_action),
                    )
                    subj_text = (msg.get("text_data") or "").strip()
                    if is_group and stub_action in (1, 11, 122) and subj_text:
                        cur.execute(
                            "UPDATE chat SET subject = ? WHERE _id = ? AND (subject IS NULL OR subject = '')",
                            (subj_text, chat_row_id),
                        )
                except sqlite3.OperationalError:
                    pass

            # Apply poll creation metadata
            if msg.get("poll_info") and msg_row_id:
                apply_poll_creation(
                    conn,
                    msg_row_id,
                    msg["poll_info"],
                    schema_cache,
                    logger,
                    chat_row_id,
                    is_group,
                    jid_cache,
                )

            # Insert media record
            if msg.get("media_info") and sql_insert_media and msg_row_id:
                media = msg["media_info"]
                file_path = msg.get("local_path")
                raw_hash = media.get("file_sha256")
                file_hash_str = (
                    base64.b64encode(raw_hash).decode("ascii")
                    if isinstance(raw_hash, bytes) and raw_hash
                    else None
                )
                media_row_map = {
                    "message_row_id": msg_row_id,
                    "chat_row_id": chat_row_id,
                    "file_path": file_path,
                    "file_size": media["file_size"],
                    "media_name": media["media_name"],
                    "message_url": media["message_url"],
                    "mime_type": media["mime_type"],
                    "file_hash": file_hash_str,
                    "transferred": 1,
                }
                cur.execute(sql_insert_media, [media_row_map[c] for c in target_media_cols])
                if has_audio_data_table and media.get("waveform"):
                    try:
                        cur.execute(
                            "INSERT OR REPLACE INTO audio_data (message_row_id, waveform) VALUES (?, ?)",
                            (msg_row_id, media["waveform"]),
                        )
                    except sqlite3.OperationalError:
                        pass

            if msg.get("sticker_audio_info") and msg_row_id:
                upsert_sticker_audio_media(
                    cur, conn, msg_row_id, msg["sticker_audio_info"], schema_cache
                )

            # Insert location record
            if msg.get("location_info") and msg_row_id:
                apply_location_record(conn, msg_row_id, msg["location_info"], schema_cache, logger)
                if has_message_thumbnail_table and msg["location_info"].get("thumbnail"):
                    try:
                        cur.execute(
                            "INSERT OR REPLACE INTO message_thumbnail (message_row_id, thumbnail) VALUES (?, ?)",
                            (msg_row_id, msg["location_info"]["thumbnail"]),
                        )
                    except sqlite3.OperationalError:
                        pass

            # Insert vcard record
            if msg.get("vcard") and has_vcard_table and msg_row_id:
                cur.execute(
                    "INSERT INTO message_vcard (message_row_id, vcard) VALUES (?, ?)",
                    (msg_row_id, msg["vcard"]),
                )

            # Insert view-once record
            if msg.get("is_view_once") and has_view_once_table and msg_row_id:
                try:
                    cur.execute(
                        "INSERT OR REPLACE INTO message_view_once_media (message_row_id, state) VALUES (?, ?)",
                        (msg_row_id, 2 if msg.get("from_me") else 1),
                    )
                except sqlite3.OperationalError:
                    pass

            insert_link_preview_and_quoted_records(
                replay_ctx, msg, msg_row_id, chat_row_id, is_group
            )

        # Insert user receipts if present
        if msg.get("user_receipts") and msg_row_id:
            _upsert_user_receipts(
                cur,
                conn,
                msg_row_id,
                msg["user_receipts"],
                chat_jid_row_id,
                schema_cache,
                jid_cache,
                logger,
            )

        # Apply embedded reactions from WMI Tag 41 if present
        if msg.get("embedded_reactions") and msg_row_id:
            apply_embedded_reactions(
                conn,
                msg_row_id,
                chat_row_id,
                is_group,
                msg["embedded_reactions"],
                schema_cache,
                logger,
                jid_cache,
            )
        elif msg.get("embedded_reactions") and msg.get("key_id"):
            parent_id = key_cache.get(msg["key_id"]) or find_message_row_id(
                conn, msg["key_id"], key_cache
            )
            if parent_id:
                apply_embedded_reactions(
                    conn,
                    parent_id,
                    chat_row_id,
                    is_group,
                    msg["embedded_reactions"],
                    schema_cache,
                    logger,
                    jid_cache,
                )
            else:
                pending_add_ons.append(
                    PendingAddOn(
                        add_on_type="embedded_reactions",
                        target_key_id=msg["key_id"],
                        msg=msg,
                        sender_jid_row_id=None,
                        from_me=msg["from_me"],
                        timestamp=msg["timestamp"],
                        key_id=msg.get("key_id", ""),
                        chat_row_id=chat_row_id,
                    )
                )

    return run_deferred_pass_and_finalize(replay_ctx, inserted)
