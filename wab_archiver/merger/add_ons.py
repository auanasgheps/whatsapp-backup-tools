"""Reactions, pins, locations, and protocol record replay (edits, revokes, ephemeral)."""

from __future__ import annotations

import base64
import logging
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .jid_chat import find_message_row_id, get_table_columns, resolve_or_create_jid
from .polls import apply_embedded_poll_votes
from .wmi_context import ReactionRecord as ReactionRecord

if TYPE_CHECKING:
    from ..preservation.incremental import IncrementalPreservationBatch


@dataclass(slots=True)
class PendingAddOn:
    add_on_type: str
    target_key_id: str
    msg: dict
    sender_jid_row_id: int | None
    from_me: int
    timestamp: int
    key_id: str
    chat_row_id: int | None


def get_reaction_add_on_type(
    conn: sqlite3.Connection,
    schema_cache: dict[str, Any] | None,
) -> int:
    """Introspect host schema to find native message_add_on_type for reactions (56 or 1)."""
    if schema_cache is not None and "_reaction_add_on_type" in schema_cache:
        return schema_cache["_reaction_add_on_type"]

    detected = 1
    try:
        row = conn.execute(
            """
            SELECT ao.message_add_on_type
            FROM message_add_on ao
            JOIN message_add_on_reaction r ON r.message_add_on_row_id = ao._id
            WHERE ao.message_add_on_type IS NOT NULL
            LIMIT 1
            """
        ).fetchone()
        if row and row[0] is not None:
            detected = int(row[0])
        else:
            props_row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'props'"
            ).fetchone()
            if props_row:
                ver_row = conn.execute(
                    "SELECT 1 FROM props WHERE key = 'msgtore_db_schema_version' LIMIT 1"
                ).fetchone()
                if ver_row:
                    detected = 56
    except sqlite3.OperationalError:
        detected = 1

    if schema_cache is not None:
        schema_cache["_reaction_add_on_type"] = detected
    return detected


def apply_reaction_record(
    conn: sqlite3.Connection,
    reaction_info: dict,
    sender_jid_row_id: int | None,
    from_me: int,
    timestamp: int,
    key_cache: dict[str, int],
    schema_cache: dict[str, set[str]] | None,
    logger: logging.Logger,
    key_id: str,
    chat_row_id: int | None,
) -> bool:
    """Apply a reaction message add-on to the database, ensuring key_id satisfies NOT NULL constraints. Returns True if applied, False otherwise."""
    target_key_id = reaction_info.get("target_key_id", "")
    if not target_key_id:
        return False
    parent_row_id = find_message_row_id(conn, target_key_id, key_cache)
    if parent_row_id is None:
        logger.debug(f"Target message '{target_key_id}' for reaction not found in cache/database.")
        return False

    add_on_cols = get_table_columns(conn, "message_add_on", schema_cache)
    if not add_on_cols:
        return False

    target_type = get_reaction_add_on_type(conn, schema_cache)
    cur = conn.cursor()
    emoji = reaction_info.get("emoji", "")
    sender_ts = reaction_info.get("sender_ts", timestamp)

    # Delete any prior reaction or revocation by this sender and from_me on this message
    reaction_cols = get_table_columns(conn, "message_add_on_reaction", schema_cache)
    if reaction_cols:
        cur.execute(
            "DELETE FROM message_add_on_reaction WHERE message_add_on_row_id IN ("
            "SELECT _id FROM message_add_on WHERE parent_message_row_id = ? AND from_me = ? AND sender_jid_row_id IS ? AND message_add_on_type IN (56, 1))",
            (parent_row_id, from_me, sender_jid_row_id),
        )
    cur.execute(
        "DELETE FROM message_add_on WHERE parent_message_row_id = ? AND from_me = ? AND sender_jid_row_id IS ? AND message_add_on_type IN (56, 1)",
        (parent_row_id, from_me, sender_jid_row_id),
    )

    # If reaction is empty string, reaction was revoked/cleared
    if not emoji:
        return True

    row_map = {
        "parent_message_row_id": parent_row_id,
        "from_me": from_me,
        "sender_jid_row_id": sender_jid_row_id,
        "status": 4 if from_me else 17,
        "message_add_on_type": target_type,
        "timestamp": timestamp,
        "key_id": key_id or "",
        "chat_row_id": chat_row_id,
    }
    valid_cols = [c for c in row_map if c in add_on_cols]
    cur.execute(
        f"INSERT INTO message_add_on ({', '.join(valid_cols)}) VALUES ({', '.join('?' for _ in valid_cols)})",
        [row_map[c] for c in valid_cols],
    )
    add_on_id = cur.lastrowid
    if reaction_cols and add_on_id:
        cur.execute(
            "INSERT INTO message_add_on_reaction (message_add_on_row_id, reaction, sender_timestamp) VALUES (?, ?, ?)",
            (add_on_id, emoji, sender_ts),
        )
    return True


def apply_embedded_reactions(
    conn: sqlite3.Connection,
    parent_row_id: int,
    chat_row_id: int | None,
    is_group: bool,
    embedded_reactions: list[ReactionRecord | dict],
    schema_cache: dict[str, Any] | None,
    logger: logging.Logger,
    jid_cache: dict[str, int] | None,
) -> int:
    """Apply embedded reactions from WMI Tag 41 to message_add_on and message_add_on_reaction."""
    add_on_cols = get_table_columns(conn, "message_add_on", schema_cache)
    if not add_on_cols:
        return 0
    reaction_cols = get_table_columns(conn, "message_add_on_reaction", schema_cache)
    target_type = get_reaction_add_on_type(conn, schema_cache)

    applied_count = 0
    cur = conn.cursor()
    for rx in embedded_reactions:
        from_me = int(rx.get("from_me", 0) or rx.get("target_from_me", 0))
        part = rx.get("participant", "")
        if from_me == 1 or not is_group:
            rx_sender_id = -1
        elif part:
            try:
                rx_sender_id = resolve_or_create_jid(conn, part, logger, jid_cache)
            except (ValueError, Exception):
                rx_sender_id = -1
        else:
            rx_sender_id = -1

        emoji = rx.get("emoji", "")
        sender_ts = rx.get("sender_ts", 0)
        rx_key_id = rx.get("reaction_key_id") or rx.get("target_key_id") or ""

        # Clean prior reaction or revocation for this specific reactor and from_me state
        if reaction_cols:
            cur.execute(
                "DELETE FROM message_add_on_reaction WHERE message_add_on_row_id IN ("
                "SELECT _id FROM message_add_on WHERE parent_message_row_id = ? AND from_me = ? AND sender_jid_row_id IS ? AND message_add_on_type IN (56, 1))",
                (parent_row_id, from_me, rx_sender_id),
            )
        cur.execute(
            "DELETE FROM message_add_on WHERE parent_message_row_id = ? AND from_me = ? AND sender_jid_row_id IS ? AND message_add_on_type IN (56, 1)",
            (parent_row_id, from_me, rx_sender_id),
        )

        if not emoji:
            applied_count += 1
            continue

        row_map = {
            "parent_message_row_id": parent_row_id,
            "from_me": from_me,
            "sender_jid_row_id": rx_sender_id,
            "status": 4 if from_me else 17,
            "message_add_on_type": target_type,
            "timestamp": sender_ts,
            "key_id": rx_key_id,
            "chat_row_id": chat_row_id,
        }
        valid_cols = [c for c in row_map if c in add_on_cols]
        cur.execute(
            f"INSERT INTO message_add_on ({', '.join(valid_cols)}) VALUES ({', '.join('?' for _ in valid_cols)})",
            [row_map[c] for c in valid_cols],
        )
        add_on_id = cur.lastrowid
        if reaction_cols and add_on_id:
            cur.execute(
                "INSERT INTO message_add_on_reaction (message_add_on_row_id, reaction, sender_timestamp) VALUES (?, ?, ?)",
                (add_on_id, emoji, sender_ts),
            )
        applied_count += 1

    return applied_count


def apply_pin_in_chat(
    conn: sqlite3.Connection,
    pin_info: dict,
    sender_jid_row_id: int | None,
    from_me: int,
    timestamp: int,
    key_cache: dict[str, int],
    schema_cache: dict[str, set[str]] | None,
    logger: logging.Logger,
    key_id: str,
    chat_row_id: int | None,
) -> bool:
    """Record a pin-in-chat add-on for a message, satisfying message_add_on NOT NULL constraints. Returns True if applied, False otherwise."""
    target_key_id = pin_info.get("target_key_id", "")
    if not target_key_id:
        return False
    parent_row_id = find_message_row_id(conn, target_key_id, key_cache)
    if parent_row_id is None:
        logger.debug(f"Target message '{target_key_id}' for pin not found in cache/database.")
        return False

    add_on_cols = get_table_columns(conn, "message_add_on", schema_cache)
    pin_cols = get_table_columns(conn, "message_add_on_pin_in_chat", schema_cache)
    if not add_on_cols:
        return False

    cur = conn.cursor()
    pin_state = pin_info.get("pin_state", 1)
    sender_ts = pin_info.get("sender_ts", timestamp)

    # Remove existing pin add-on if any
    if pin_cols:
        cur.execute(
            "DELETE FROM message_add_on_pin_in_chat WHERE message_add_on_row_id IN ("
            "SELECT _id FROM message_add_on WHERE parent_message_row_id = ? AND message_add_on_type = 79)",
            (parent_row_id,),
        )
    cur.execute(
        "DELETE FROM message_add_on WHERE parent_message_row_id = ? AND message_add_on_type = 79",
        (parent_row_id,),
    )

    row_map = {
        "parent_message_row_id": parent_row_id,
        "from_me": from_me,
        "sender_jid_row_id": sender_jid_row_id,
        "status": 0,
        "message_add_on_type": 79,
        "timestamp": timestamp,
        "key_id": key_id or "",
        "chat_row_id": chat_row_id,
    }
    valid_cols = [c for c in row_map if c in add_on_cols]
    cur.execute(
        f"INSERT INTO message_add_on ({', '.join(valid_cols)}) VALUES ({', '.join('?' for _ in valid_cols)})",
        [row_map[c] for c in valid_cols],
    )
    add_on_id = cur.lastrowid
    if pin_cols and add_on_id:
        cur.execute(
            "INSERT INTO message_add_on_pin_in_chat (message_add_on_row_id, pin_in_chat_state, sender_timestamp) VALUES (?, ?, ?)",
            (add_on_id, pin_state, sender_ts),
        )
    return True


def apply_location_record(
    conn: sqlite3.Connection,
    msg_row_id: int,
    location_info: dict,
    schema_cache: dict[str, set[str]] | None,
    logger: logging.Logger,
) -> None:
    """Insert location metadata into message_location."""
    loc_cols = get_table_columns(conn, "message_location", schema_cache)
    if not loc_cols:
        return

    cols = ["message_row_id"]
    vals = [msg_row_id]
    if "latitude" in loc_cols:
        cols.append("latitude")
        vals.append(location_info.get("latitude", 0.0))
    if "longitude" in loc_cols:
        cols.append("longitude")
        vals.append(location_info.get("longitude", 0.0))
    if "place_name" in loc_cols:
        cols.append("place_name")
        vals.append(location_info.get("place_name"))
    if "place_address" in loc_cols:
        cols.append("place_address")
        vals.append(location_info.get("place_address"))
    if "url" in loc_cols:
        cols.append("url")
        vals.append(location_info.get("url"))
    if "live_location_share_duration" in loc_cols and "duration" in location_info:
        cols.append("live_location_share_duration")
        vals.append(location_info.get("duration", 0))
    if "live_location_sequence_number" in loc_cols and "sequence_number" in location_info:
        cols.append("live_location_sequence_number")
        vals.append(location_info.get("sequence_number", 0))

    placeholders = ", ".join(["?"] * len(cols))
    col_str = ", ".join(cols)
    cur = conn.cursor()
    cur.execute("DELETE FROM message_location WHERE message_row_id = ?", (msg_row_id,))
    cur.execute(
        f"INSERT INTO message_location ({col_str}) VALUES ({placeholders})",
        tuple(vals),
    )


def _build_admin_revoke_meta(
    conn: sqlite3.Connection,
    msg: dict,
    sender_jid_row_id: int | None,
    timestamp: int,
) -> dict:
    """Resolve admin JID, phone, and timestamp metadata for an admin-revoked message."""
    admin_jid = msg.get("participant") or ""
    admin_phone = ""
    if not admin_jid and sender_jid_row_id and sender_jid_row_id > 0:
        try:
            row = conn.execute(
                "SELECT raw_string, user, server FROM jid WHERE _id = ?",
                (sender_jid_row_id,),
            ).fetchone()
            if row:
                raw_str, user, server = row[0], row[1], row[2]
                admin_jid = raw_str or (f"{user}@{server}" if (user and server) else (user or ""))
                admin_phone = str(user) if user else ""
        except sqlite3.OperationalError:
            pass
    if not admin_phone and admin_jid:
        user_part = admin_jid.split("@", 1)[0]
        user_part = user_part.split(":", 1)[0]
        if user_part.isdigit():
            admin_phone = user_part
    return {
        "admin_jid": admin_jid or None,
        "admin_phone": admin_phone or None,
        "revoke_timestamp": timestamp,
    }


def apply_protocol_record(
    conn: sqlite3.Connection,
    msg: dict,
    sender_jid_row_id: int | None,
    from_me: int,
    timestamp: int,
    key_cache: dict[str, int],
    schema_cache: dict[str, Any] | None,
    logger: logging.Logger,
    chat_row_id: int | None,
    jid_cache: dict[str, int] | None,
    output_root: str | None = None,
    preservation_batch: IncrementalPreservationBatch | None = None,
    pre_edit_texts: dict[str, str] | None = None,
) -> bool:
    """Apply protocol revoke or edit updates to an existing message, recording edit add-ons. Returns True if applied, False otherwise."""
    cur = conn.cursor()
    applied = False

    if msg.get("revoke_info"):
        target_key = msg["revoke_info"].get("target_key_id", "")
        if target_key:
            target_id = find_message_row_id(conn, target_key, key_cache)
            if target_id is not None:
                is_admin_revoke = msg.get("message_type") == 64
                if output_root is not None:
                    from .. import preservation

                    revoke_reason = "revoked_by_admin" if is_admin_revoke else "revoked_by_sender"
                    revoke_meta = (
                        _build_admin_revoke_meta(conn, msg, sender_jid_row_id, timestamp)
                        if is_admin_revoke
                        else None
                    )
                    rows = preservation.extract_incremental_messages(
                        conn,
                        [target_id],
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
                revoked_mtype = 64 if is_admin_revoke else 15
                admin_jid_id = (
                    sender_jid_row_id
                    if (is_admin_revoke and sender_jid_row_id and sender_jid_row_id > 0)
                    else 0
                )
                cur.execute(
                    "UPDATE message SET message_type = ?, text_data = NULL WHERE _id = ?",
                    (revoked_mtype, target_id),
                )
                revoked_cols = get_table_columns(conn, "message_revoked", schema_cache)
                if revoked_cols:
                    try:
                        cur.execute(
                            "INSERT OR REPLACE INTO message_revoked (message_row_id, revoked_key_id, admin_jid_row_id, revoke_timestamp) VALUES (?, ?, ?, ?)",
                            (target_id, target_key, admin_jid_id, timestamp),
                        )
                    except sqlite3.OperationalError:
                        pass
                if get_table_columns(conn, "message_media", schema_cache):
                    cur.execute("DELETE FROM message_media WHERE message_row_id = ?", (target_id,))
                if get_table_columns(conn, "audio_data", schema_cache):
                    cur.execute("DELETE FROM audio_data WHERE message_row_id = ?", (target_id,))
                if get_table_columns(conn, "sticker_audio_media", schema_cache):
                    cur.execute(
                        "DELETE FROM sticker_audio_media WHERE message_row_id = ?", (target_id,)
                    )
                if get_table_columns(conn, "message_text", schema_cache):
                    cur.execute("DELETE FROM message_text WHERE message_row_id = ?", (target_id,))
                if get_table_columns(conn, "message_thumbnail", schema_cache):
                    cur.execute(
                        "DELETE FROM message_thumbnail WHERE message_row_id = ?", (target_id,)
                    )
                if get_table_columns(conn, "message_location", schema_cache):
                    cur.execute(
                        "DELETE FROM message_location WHERE message_row_id = ?", (target_id,)
                    )
                if get_table_columns(conn, "message_vcard", schema_cache):
                    cur.execute("DELETE FROM message_vcard WHERE message_row_id = ?", (target_id,))
                applied = True

    if msg.get("edit_info"):
        target_key = msg["edit_info"].get("target_key_id", "")
        new_text = msg["edit_info"].get("new_text")
        edited_ts = msg["edit_info"].get("edited_ts", timestamp)
        target_id = None
        if target_key:
            target_id = find_message_row_id(conn, target_key, key_cache)
        if target_id is None and msg.get("key_id"):
            target_id = find_message_row_id(conn, msg["key_id"], key_cache)

        if target_id is not None:
            if new_text is not None:
                if pre_edit_texts is not None:
                    eff_key = target_key or msg.get("key_id", "")
                    if eff_key and eff_key not in pre_edit_texts:
                        old_row = cur.execute(
                            "SELECT text_data FROM message WHERE _id = ?", (target_id,)
                        ).fetchone()
                        if (
                            old_row
                            and isinstance(old_row[0], str)
                            and old_row[0].strip()
                            and old_row[0] != new_text
                        ):
                            pre_edit_texts[eff_key] = old_row[0]
                cur.execute(
                    "UPDATE message SET text_data = ? WHERE _id = ?",
                    (new_text, target_id),
                )
            new_mtype = msg.get("message_type") or msg.get("edit_info", {}).get("message_type")
            if new_mtype is not None and new_mtype != 0:
                cur.execute(
                    "UPDATE message SET message_type = ? WHERE _id = ?",
                    (new_mtype, target_id),
                )
            if msg.get("media_info"):
                media = msg["media_info"]
                file_hash_str = None
                raw_hash = media.get("file_sha256")
                if isinstance(raw_hash, bytes) and raw_hash:
                    file_hash_str = base64.b64encode(raw_hash).decode("ascii")
                file_path = msg.get("local_path")
                media_cols = get_table_columns(conn, "message_media", schema_cache)
                if media_cols:
                    existing_mm = cur.execute(
                        "SELECT file_path FROM message_media WHERE message_row_id = ?",
                        (target_id,),
                    ).fetchone()
                    if existing_mm:
                        cur.execute(
                            """
                            UPDATE message_media
                            SET media_name = COALESCE(?, media_name),
                                file_path = CASE WHEN (file_path IS NULL OR file_path = '') THEN COALESCE(?, file_path) ELSE file_path END
                            WHERE message_row_id = ?
                            """,
                            (new_text or media.get("media_name"), file_path, target_id),
                        )
                    else:
                        mm_map = {
                            "message_row_id": target_id,
                            "chat_row_id": chat_row_id,
                            "file_path": file_path,
                            "file_size": media.get("file_size", 0),
                            "media_name": new_text or media.get("media_name"),
                            "message_url": media.get("message_url", ""),
                            "mime_type": media.get("mime_type", "application/octet-stream"),
                            "file_hash": file_hash_str,
                            "transferred": 1,
                        }
                        v_cols = [c for c in mm_map if c in media_cols]
                        cur.execute(
                            f"INSERT INTO message_media ({', '.join(v_cols)}) VALUES ({', '.join('?' for _ in v_cols)})",
                            [mm_map[c] for c in v_cols],
                        )
            edit_cols = get_table_columns(conn, "message_edit_info", schema_cache)
            if edit_cols:
                cur.execute(
                    "INSERT OR REPLACE INTO message_edit_info (message_row_id, original_key_id, edited_timestamp, sender_timestamp) "
                    "VALUES (?, ?, ?, ?)",
                    (target_id, target_key or msg.get("key_id", ""), edited_ts, edited_ts),
                )
            add_on_cols = get_table_columns(conn, "message_add_on", schema_cache)
            if add_on_cols:
                row_map = {
                    "parent_message_row_id": target_id,
                    "from_me": from_me,
                    "sender_jid_row_id": sender_jid_row_id,
                    "status": 0,
                    "message_add_on_type": 74,
                    "timestamp": edited_ts,
                    "key_id": target_key or msg.get("key_id", "") or "",
                    "chat_row_id": chat_row_id,
                }
                valid_cols = [c for c in row_map if c in add_on_cols]
                cur.execute(
                    f"INSERT INTO message_add_on ({', '.join(valid_cols)}) VALUES ({', '.join('?' for _ in valid_cols)})",
                    [row_map[c] for c in valid_cols],
                )
            if msg.get("embedded_poll_votes"):
                rem_jid = msg.get("remote_jid", "")
                is_grp = bool(rem_jid.endswith("@g.us"))
                apply_embedded_poll_votes(
                    conn,
                    target_id,
                    msg["embedded_poll_votes"],
                    schema_cache,
                    logger,
                    chat_row_id,
                    is_grp,
                    jid_cache,
                )
            applied = True

    return applied
