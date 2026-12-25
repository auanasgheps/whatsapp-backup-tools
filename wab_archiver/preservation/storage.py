"""Preserved message and call persistence and orchestration (preserved_messages.db)."""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
from datetime import UTC, datetime

from ._common import (
    PreservationResult,
    _has_preserved_content,
    check_preserved_db_health,
    open_preservation_db,
    verify_account_match,
)
from .android_diff import diff_and_extract_android
from .calls_diff import diff_and_extract_android_calls, diff_and_extract_ios_calls
from .ios_diff import diff_and_extract_ios


def record_preserved_messages(
    pres_conn: sqlite3.Connection, rows: list[dict], platform: str, logger: logging.Logger
) -> PreservationResult:
    """
    Bulk insert extracted rows into preserved_messages, update preserved_chats,
    and log an entry in preservation_runs within an atomic transaction.
    Returns PreservationResult(messages, chats).
    """
    if not rows:
        return PreservationResult(messages=0, chats=0)

    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    insert_sql = """
        INSERT OR IGNORE INTO preserved_messages (
            chat_id, chat_jid, chat_type, stanza_id, msg_id, timestamp_ms,
            sender, sender_jid, sender_phone, from_me, text_body, original_text_body,
            media_type, media_name, archive_path, original_path, vcard_data,
            media_width, media_height, media_duration, media_size, is_view_once,
            latitude, longitude, location_name, location_address, location_url,
            live_location_share_duration, poll_data, quoted_text, quoted_sender,
            quoted_ts, quoted_stanza_id, quoted_parent_type, reactions, is_edited,
            edited_ts, is_starred, is_pinned, pin_expiry_ts, action_type,
            participant_name, service_metadata, mentions, waveform,
            is_forwarded, is_frequently_forwarded, is_broadcast, album_id,
            quoted_thumbnail, view_once_state,
            preserved_at, preservation_reason, source_platform
        ) VALUES (
            :chat_id, :chat_jid, :chat_type, :stanza_id, :msg_id, :timestamp_ms,
            :sender, :sender_jid, :sender_phone, :from_me, :text_body, :original_text_body,
            :media_type, :media_name, :archive_path, :original_path, :vcard_data,
            :media_width, :media_height, :media_duration, :media_size, :is_view_once,
            :latitude, :longitude, :location_name, :location_address, :location_url,
            :live_location_share_duration, :poll_data, :quoted_text, :quoted_sender,
            :quoted_ts, :quoted_stanza_id, :quoted_parent_type, :reactions, :is_edited,
            :edited_ts, :is_starred, :is_pinned, :pin_expiry_ts, :action_type,
            :participant_name, :service_metadata, :mentions, :waveform,
            :is_forwarded, :is_frequently_forwarded, :is_broadcast, :album_id,
            :quoted_thumbnail, :view_once_state,
            :preserved_at, :preservation_reason, :source_platform
        )
    """

    cursor = pres_conn.cursor()
    cursor.execute("BEGIN IMMEDIATE")
    try:
        new_rows = []
        seen_keys = set()
        unique_candidates = []
        for r in rows:
            key = (str(r["chat_id"]), str(r["stanza_id"]))
            if key not in seen_keys:
                seen_keys.add(key)
                unique_candidates.append(r)

        cursor.execute("""
            CREATE TEMP TABLE IF NOT EXISTS _cand_keys (
                chat_id TEXT NOT NULL,
                stanza_id TEXT NOT NULL,
                PRIMARY KEY (chat_id, stanza_id)
            ) WITHOUT ROWID
        """)
        cursor.execute("DELETE FROM _cand_keys")
        cursor.executemany(
            "INSERT INTO _cand_keys (chat_id, stanza_id) VALUES (?, ?)",
            [(str(r["chat_id"]), str(r["stanza_id"])) for r in unique_candidates],
        )
        existing_records = cursor.execute("""
            SELECT p.chat_id, p.stanza_id, p.text_body, p.original_text_body, p.reactions, p.poll_data
            FROM preserved_messages p
            JOIN _cand_keys k ON p.chat_id = k.chat_id AND p.stanza_id = k.stanza_id
        """).fetchall()
        existing_map = {
            (row[0], row[1]): (row[2], row[3], row[4], row[5]) for row in existing_records
        }
        cursor.execute("DROP TABLE IF EXISTS _cand_keys")

        for r in unique_candidates:
            if r.get("preservation_reason") in (
                "revoked_by_sender",
                "revoked_by_admin",
            ) and not _has_preserved_content(r):
                continue
            key = (str(r["chat_id"]), str(r["stanza_id"]))
            exists = existing_map.get(key)
            if not exists:
                normalized = {
                    "chat_id": str(r["chat_id"]),
                    "chat_jid": r.get("chat_jid"),
                    "chat_type": r.get("chat_type", "contact"),
                    "stanza_id": str(r["stanza_id"]),
                    "msg_id": int(r.get("msg_id", 0)),
                    "timestamp_ms": int(r.get("timestamp_ms", 0)),
                    "sender": r.get("sender") or "",
                    "sender_jid": r.get("sender_jid"),
                    "sender_phone": r.get("sender_phone"),
                    "from_me": int(r.get("from_me", 0)),
                    "text_body": r.get("text_body") if r.get("text_body") is not None else "",
                    "original_text_body": r.get("original_text_body"),
                    "media_type": r.get("media_type") or "text",
                    "media_name": r.get("media_name"),
                    "archive_path": r.get("archive_path"),
                    "original_path": r.get("original_path"),
                    "vcard_data": r.get("vcard_data"),
                    "media_width": r.get("media_width"),
                    "media_height": r.get("media_height"),
                    "media_duration": r.get("media_duration"),
                    "media_size": r.get("media_size"),
                    "is_view_once": int(r.get("is_view_once", 0)),
                    "latitude": r.get("latitude"),
                    "longitude": r.get("longitude"),
                    "location_name": r.get("location_name"),
                    "location_address": r.get("location_address"),
                    "location_url": r.get("location_url"),
                    "live_location_share_duration": r.get("live_location_share_duration"),
                    "poll_data": r.get("poll_data"),
                    "quoted_text": r.get("quoted_text") or "",
                    "quoted_sender": r.get("quoted_sender") or "",
                    "quoted_ts": int(r.get("quoted_ts", 0) or 0),
                    "quoted_stanza_id": r.get("quoted_stanza_id"),
                    "quoted_parent_type": r.get("quoted_parent_type"),
                    "reactions": r.get("reactions"),
                    "is_edited": int(r.get("is_edited", 0)),
                    "edited_ts": r.get("edited_ts"),
                    "is_starred": int(r.get("is_starred", 0)),
                    "is_pinned": int(r.get("is_pinned", 0)),
                    "pin_expiry_ts": r.get("pin_expiry_ts"),
                    "action_type": r.get("action_type"),
                    "participant_name": r.get("participant_name") or "",
                    "service_metadata": r.get("service_metadata"),
                    "mentions": r.get("mentions"),
                    "waveform": bytes(r["waveform"]) if r.get("waveform") else None,
                    "is_forwarded": int(r.get("is_forwarded", 0) or 0),
                    "is_frequently_forwarded": int(r.get("is_frequently_forwarded", 0) or 0),
                    "is_broadcast": int(r.get("is_broadcast", 0) or 0),
                    "album_id": r.get("album_id"),
                    "quoted_thumbnail": (
                        bytes(r["quoted_thumbnail"]) if r.get("quoted_thumbnail") else None
                    ),
                    "view_once_state": int(r.get("view_once_state", 0) or 0),
                    "preserved_at": r.get("preserved_at") or now_iso,
                    "preservation_reason": r.get("preservation_reason") or "deleted_on_phone",
                    "source_platform": r.get("source_platform") or platform,
                    "_chat_subject": r.get("_chat_subject") or r.get("chat_subject"),
                    "_chat_description": r.get("_chat_description") or r.get("chat_description"),
                    "_chat_created_ts": r.get("_chat_created_ts") or r.get("chat_created_ts"),
                    "_chat_creator_jid": r.get("_chat_creator_jid") or r.get("chat_creator_jid"),
                    "_chat_members_json": r.get("_chat_members_json") or r.get("chat_members_json"),
                    "_chat_ephemeral_duration": int(
                        r.get("_chat_ephemeral_duration") or r.get("chat_ephemeral_duration") or 0
                    ),
                    "_chat_is_archived": int(
                        r.get("_chat_is_archived") or r.get("chat_is_archived") or 0
                    ),
                }
                new_rows.append(normalized)
            else:
                prev_text, prev_orig, prev_rx, prev_poll = (
                    exists[0],
                    exists[1],
                    exists[2],
                    exists[3],
                )
                if r.get("is_edited") == 1 and prev_text != r.get("text_body") and not prev_orig:
                    pres_conn.execute(
                        """UPDATE preserved_messages
                           SET original_text_body = ?, text_body = ?, is_edited = 1, edited_ts = ?
                           WHERE chat_id = ? AND stanza_id = ?""",
                        (prev_text, r.get("text_body"), r.get("edited_ts"), key[0], key[1]),
                    )
                if r.get("reactions") and not prev_rx:
                    pres_conn.execute(
                        "UPDATE preserved_messages SET reactions = ? WHERE chat_id = ? AND stanza_id = ?",
                        (r["reactions"], key[0], key[1]),
                    )
                if r.get("poll_data") and not prev_poll:
                    pres_conn.execute(
                        "UPDATE preserved_messages SET poll_data = ? WHERE chat_id = ? AND stanza_id = ?",
                        (r["poll_data"], key[0], key[1]),
                    )

        if new_rows:
            insert_rows = [
                {k: v for k, v in row.items() if not k.startswith("_chat_")} for row in new_rows
            ]
            cursor.executemany(insert_sql, insert_rows)
            newly_inserted = len(new_rows)
            affected_chats = {(r["chat_id"], r["chat_type"]) for r in new_rows}
            for chat_id, chat_type in affected_chats:
                stat = pres_conn.execute(
                    """
                    SELECT MIN(timestamp_ms), MAX(timestamp_ms), COUNT(*)
                    FROM preserved_messages
                    WHERE chat_id = ? AND chat_type = ?
                """,
                    (chat_id, chat_type),
                ).fetchone()
                if stat and stat[2] is not None and stat[2] > 0:
                    oldest_ts, newest_ts, msg_count = stat[0], stat[1], stat[2]
                    chat_sample = next(
                        (
                            r
                            for r in new_rows
                            if r["chat_id"] == chat_id and r["chat_type"] == chat_type
                        ),
                        {},
                    )
                    cursor.execute(
                        """
                        INSERT INTO preserved_chats (
                            chat_id, chat_type, chat_jid, subject, description,
                            created_ts, creator_jid, oldest_ts, newest_ts, msg_count, members_json,
                            ephemeral_duration, is_archived
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(chat_id, chat_type) DO UPDATE SET
                            chat_jid = COALESCE(excluded.chat_jid, preserved_chats.chat_jid),
                            subject = COALESCE(excluded.subject, preserved_chats.subject),
                            description = COALESCE(excluded.description, preserved_chats.description),
                            created_ts = COALESCE(excluded.created_ts, preserved_chats.created_ts),
                            creator_jid = COALESCE(excluded.creator_jid, preserved_chats.creator_jid),
                            oldest_ts = excluded.oldest_ts,
                            newest_ts = excluded.newest_ts,
                            msg_count = excluded.msg_count,
                            members_json = COALESCE(excluded.members_json, preserved_chats.members_json),
                            ephemeral_duration = CASE
                                WHEN excluded.ephemeral_duration > 0 THEN excluded.ephemeral_duration
                                ELSE preserved_chats.ephemeral_duration
                            END,
                            is_archived = MAX(preserved_chats.is_archived, excluded.is_archived)
                    """,
                        (
                            chat_id,
                            chat_type,
                            chat_sample.get("chat_jid"),
                            chat_sample.get("_chat_subject"),
                            chat_sample.get("_chat_description"),
                            chat_sample.get("_chat_created_ts"),
                            chat_sample.get("_chat_creator_jid"),
                            oldest_ts,
                            newest_ts,
                            msg_count,
                            chat_sample.get("_chat_members_json"),
                            chat_sample.get("_chat_ephemeral_duration", 0),
                            chat_sample.get("_chat_is_archived", 0),
                        ),
                    )
        else:
            newly_inserted = 0
            affected_chats = set()

        cursor.execute(
            """
            INSERT INTO preservation_runs (
                run_at, source_platform, messages_preserved, chats_affected, calls_preserved, notes
            ) VALUES (?, ?, ?, ?, ?, ?)
        """,
            (
                now_iso,
                platform,
                newly_inserted,
                len(affected_chats),
                0,
                f"Evaluated {len(rows)} candidates.",
            ),
        )
        pres_conn.commit()
        pres_conn.execute("PRAGMA optimize")
        pres_conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        check_preserved_db_health(pres_conn, logger)
        logger.info(
            f"Preservation complete: {newly_inserted} new message(s) preserved across "
            f"{len(affected_chats)} chat(s)."
        )
        return PreservationResult(messages=newly_inserted, chats=len(affected_chats))
    except Exception as e:
        pres_conn.rollback()
        logger.error(f"Failed to record preserved messages ({e}); rolled back.")
        raise


def record_preserved_calls(
    pres_conn: sqlite3.Connection,
    calls: list[dict],
    platform: str,
    logger: logging.Logger,
) -> int:
    """Bulk insert preserved calls into preserved_calls within an atomic transaction."""
    if not calls:
        return 0

    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    insert_sql = """
        INSERT OR IGNORE INTO preserved_calls (
            call_id, chat_id, chat_jid, caller_jid, caller_name,
            from_me, timestamp_ms, duration_seconds, is_video,
            call_result, is_group_call, participants, bytes_transferred,
            preserved_at, source_platform
        ) VALUES (
            :call_id, :chat_id, :chat_jid, :caller_jid, :caller_name,
            :from_me, :timestamp_ms, :duration_seconds, :is_video,
            :call_result, :is_group_call, :participants, :bytes_transferred,
            :preserved_at, :source_platform
        )
    """
    cursor = pres_conn.cursor()
    cursor.execute("BEGIN IMMEDIATE")
    try:
        new_calls = []
        seen_call_ids = set()
        unique_calls = []
        for c in calls:
            call_id = str(c["call_id"])
            if call_id not in seen_call_ids:
                seen_call_ids.add(call_id)
                unique_calls.append(c)

        existing_call_ids = set()
        all_cids = list(seen_call_ids)
        for i in range(0, len(all_cids), 900):
            chunk = all_cids[i : i + 900]
            ph = ",".join("?" * len(chunk))
            found = {
                r[0]
                for r in cursor.execute(
                    f"SELECT call_id FROM preserved_calls WHERE call_id IN ({ph})", chunk
                ).fetchall()
            }
            existing_call_ids.update(found)

        for c in unique_calls:
            call_id = str(c["call_id"])
            if call_id not in existing_call_ids:
                new_calls.append(
                    {
                        "call_id": call_id,
                        "chat_id": c.get("chat_id"),
                        "chat_jid": c.get("chat_jid"),
                        "caller_jid": c.get("caller_jid"),
                        "caller_name": c.get("caller_name"),
                        "from_me": int(c.get("from_me", 0)),
                        "timestamp_ms": int(c.get("timestamp_ms", 0)),
                        "duration_seconds": int(c.get("duration_seconds", 0)),
                        "is_video": int(c.get("is_video", 0)),
                        "call_result": int(c.get("call_result", 0)),
                        "is_group_call": int(c.get("is_group_call", 0)),
                        "participants": c.get("participants"),
                        "bytes_transferred": c.get("bytes_transferred"),
                        "preserved_at": c.get("preserved_at") or now_iso,
                        "source_platform": c.get("source_platform") or platform,
                    }
                )

        if new_calls:
            cursor.executemany(insert_sql, new_calls)
            newly_inserted = len(new_calls)
        else:
            newly_inserted = 0

        cursor.execute(
            """
            INSERT INTO preservation_runs (
                run_at, source_platform, messages_preserved, chats_affected, calls_preserved, notes
            ) VALUES (?, ?, ?, ?, ?, ?)
        """,
            (
                now_iso,
                platform,
                0,
                0,
                newly_inserted,
                f"Evaluated {len(calls)} call candidate(s).",
            ),
        )
        pres_conn.commit()
        pres_conn.execute("PRAGMA optimize")
        pres_conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        check_preserved_db_health(pres_conn, logger)
        logger.debug(f"Preservation complete: {newly_inserted} new call(s) preserved.")
        return newly_inserted
    except Exception as e:
        pres_conn.rollback()
        logger.error(f"Failed to record preserved calls ({e}); rolled back.")
        raise


def preserve_deleted_messages(
    old_db_path: str,
    new_db_path: str,
    output_root: str,
    archive_db_path: str,
    platform: str,
    logger: logging.Logger,
) -> PreservationResult:
    """
    High-level orchestrator: verifies account match, diffs old and new databases,
    and commits any deleted/revoked messages to preserved_messages.db.
    Returns PreservationResult(messages, chats).
    """
    if not os.path.isfile(old_db_path):
        logger.debug(f"Previous database not found at {old_db_path}; skipping preservation.")
        return PreservationResult(messages=0, chats=0)

    if not os.path.isfile(new_db_path):
        logger.error(f"Incoming database not found at {new_db_path}; cannot run preservation.")
        return PreservationResult(messages=0, chats=0)

    if not verify_account_match(old_db_path, new_db_path, platform, logger):
        return PreservationResult(messages=0, chats=0)

    from .. import archive_db

    with contextlib.closing(archive_db.open_archive_db(output_root)):
        pass

    logger.info("Checking for deleted or revoked messages against previous database snapshot...")
    extracted_calls: list[dict] = []
    if platform == "android":
        extracted = diff_and_extract_android(old_db_path, new_db_path, archive_db_path, logger)
        extracted_calls = diff_and_extract_android_calls(
            old_db_path, new_db_path, archive_db_path, logger
        )
    elif platform == "ios":
        extracted = diff_and_extract_ios(old_db_path, new_db_path, archive_db_path, logger)
        extracted_calls = diff_and_extract_ios_calls(
            old_db_path, new_db_path, archive_db_path, logger
        )
    else:
        logger.warning(f"Unsupported platform '{platform}' for preservation diff; skipping.")
        return PreservationResult(messages=0, chats=0)

    if not extracted:
        logger.info(
            "No deleted or revoked messages detected (0 messages preserved across 0 chats)."
        )
        if not extracted_calls:
            return PreservationResult(messages=0, chats=0)

    with contextlib.closing(open_preservation_db(output_root)) as pres_conn:
        res = (
            record_preserved_messages(pres_conn, extracted, platform, logger)
            if extracted
            else PreservationResult(messages=0, chats=0)
        )
        if extracted_calls:
            record_preserved_calls(pres_conn, extracted_calls, platform, logger)
        return res
