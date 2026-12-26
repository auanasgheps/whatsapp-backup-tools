"""Multi-gate message deletion verification, pre-purge preservation hook, and cascade cleanup."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .jid_chat import get_table_columns
from .wmi_decoder import read_delimited_messages_bin

if TYPE_CHECKING:
    from ..preservation.incremental import IncrementalPreservationBatch


@dataclass(slots=True)
class DeletionAuditRecord:
    msg_id: int
    key_id: str | None
    chat_row_id: int | None
    timestamp: int | None
    verified: bool
    rejection_reason: str | None


CLOCK_SKEW_TOLERANCE_MS = 3_600_000  # 1 hour clock skew tolerance


def verify_message_deletion_candidates(
    conn: sqlite3.Connection,
    candidate_ids: list[int],
    backup_timestamp: int | None,
    max_sequence: int | None,
    logger: logging.Logger,
    schema_cache: dict[str, set[str]] | None,
    intra_mapped_ids: set[int] | None,
    deleted_chat_ids: set[int] | None = None,
) -> tuple[list[int], list[DeletionAuditRecord]]:
    """Verify deletion candidate IDs against message timestamps, sequence ceilings, and stanza keys.

    Gates candidate IDs to prevent accidental message loss from drifted SQLite autoincrement sequences:
    - Gate 1: Causality verification (message timestamp <= backup_timestamp + 1h).
    - Gate 2: Sequence ceiling verification (candidate _id <= max_sequence).
    - Gate 3: Stanza key validation (key_id must be non-empty valid string).
    - Gate 4: Active chat context verification (chat_row_id must reference an existing chat record).
    """
    if not candidate_ids:
        return [], []

    # Defensive normalization: convert epoch seconds to epoch milliseconds if needed
    normalized_backup_ts = backup_timestamp
    if normalized_backup_ts is not None and normalized_backup_ts < 100_000_000_000:
        normalized_backup_ts *= 1000

    msg_cols = get_table_columns(conn, "message", schema_cache)
    has_key_id = "key_id" in msg_cols
    has_timestamp = "timestamp" in msg_cols
    has_chat_row_id = "chat_row_id" in msg_cols

    sel_key = "key_id" if has_key_id else "NULL"
    sel_ts = "timestamp" if has_timestamp else "NULL"
    sel_chat = "chat_row_id" if has_chat_row_id else "NULL"

    chunk_size = 500
    cur = conn.cursor()
    verified_ids: list[int] = []
    audit_records: list[DeletionAuditRecord] = []

    has_chat_table = bool(
        cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat'").fetchone()
    )
    existing_chat_ids: set[int] = set()
    if has_chat_table:
        existing_chat_ids = {r[0] for r in cur.execute("SELECT _id FROM chat").fetchall()}

    for i in range(0, len(candidate_ids), chunk_size):
        chunk = candidate_ids[i : i + chunk_size]
        placeholders = ", ".join("?" for _ in chunk)
        cur.execute(
            f"SELECT _id, {sel_key}, {sel_ts}, {sel_chat} FROM message WHERE _id IN ({placeholders})",
            chunk,
        )
        row_map = {row[0]: row for row in cur.fetchall()}

        for cid in chunk:
            row = row_map.get(cid)
            if row is None:
                audit_records.append(
                    DeletionAuditRecord(
                        msg_id=cid,
                        key_id=None,
                        chat_row_id=None,
                        timestamp=None,
                        verified=False,
                        rejection_reason="ROW_NOT_FOUND",
                    )
                )
                continue

            msg_id, key_id, ts, chat_row_id = row

            # Gate 1: Causality check (timestamp upper-bound)
            if (
                normalized_backup_ts is not None
                and ts is not None
                and ts > (normalized_backup_ts + CLOCK_SKEW_TOLERANCE_MS)
            ):
                logger.debug(
                    "Rejected deletion of message %d (key_id=%s, ts=%d): timestamp exceeds backup creation date %d (Gate 1 Time Paradox)",
                    msg_id,
                    key_id,
                    ts,
                    normalized_backup_ts,
                )
                audit_records.append(
                    DeletionAuditRecord(
                        msg_id=msg_id,
                        key_id=key_id,
                        chat_row_id=chat_row_id,
                        timestamp=ts,
                        verified=False,
                        rejection_reason="TIME_PARADOX",
                    )
                )
                continue

            # Gate 2: Sequence ceiling check
            if max_sequence is not None and msg_id > max_sequence:
                if intra_mapped_ids is not None and msg_id in intra_mapped_ids:
                    pass
                else:
                    logger.debug(
                        "Rejected deletion of message %d (key_id=%s): ID exceeds backup max sequence %d (Gate 2 Sequence Overflow)",
                        msg_id,
                        key_id,
                        max_sequence,
                    )
                    audit_records.append(
                        DeletionAuditRecord(
                            msg_id=msg_id,
                            key_id=key_id,
                            chat_row_id=chat_row_id,
                            timestamp=ts,
                            verified=False,
                            rejection_reason="SEQUENCE_OVERFLOW",
                        )
                    )
                    continue

            # Gate 3: Stanza key integrity
            if has_key_id and (not key_id or not isinstance(key_id, str) or not key_id.strip()):
                logger.debug(
                    "Rejected deletion of message %d: missing or invalid stanza key (Gate 3 Invalid Key)",
                    msg_id,
                )
                audit_records.append(
                    DeletionAuditRecord(
                        msg_id=msg_id,
                        key_id=key_id,
                        chat_row_id=chat_row_id,
                        timestamp=ts,
                        verified=False,
                        rejection_reason="INVALID_KEY",
                    )
                )
                continue

            # Gate 4: Active Chat Context check (allow chats deleted in the current increment)
            if has_chat_table and has_chat_row_id and chat_row_id is not None:
                in_deleted_chat = deleted_chat_ids is not None and chat_row_id in deleted_chat_ids
                if chat_row_id not in existing_chat_ids and not in_deleted_chat:
                    logger.debug(
                        "Rejected deletion of message %d (key_id=%s): references non-existent chat_row_id %d (Gate 4 Orphaned Chat Context)",
                        msg_id,
                        key_id,
                        chat_row_id,
                    )
                    audit_records.append(
                        DeletionAuditRecord(
                            msg_id=msg_id,
                            key_id=key_id,
                            chat_row_id=chat_row_id,
                            timestamp=ts,
                            verified=False,
                            rejection_reason="ORPHANED_CHAT",
                        )
                    )
                    continue

            verified_ids.append(msg_id)
            audit_records.append(
                DeletionAuditRecord(
                    msg_id=msg_id,
                    key_id=key_id,
                    chat_row_id=chat_row_id,
                    timestamp=ts,
                    verified=True,
                    rejection_reason=None,
                )
            )

    rejected_count = len(audit_records) - len(verified_ids)
    if rejected_count > 0:
        logger.debug(
            "Safeguarded %d candidate message deletion(s) via verification gates (%d verified).",
            rejected_count,
            len(verified_ids),
        )

    return verified_ids, audit_records


def apply_message_deletions(
    conn: sqlite3.Connection,
    deleted_json_path: str,
    logger: logging.Logger,
    schema_cache: dict[str, set[str]] | None,
    backup_timestamp: int | None,
    max_sequence: int | None,
    inc_base_seq: int | None,
    messages_bin_path: str | None,
    output_root: str | None,
    deleted_chat_ids: set[int] | None = None,
    deleted_chat_meta: dict[int, dict] | None = None,
    preservation_batch: IncrementalPreservationBatch | None = None,
    pre_edit_texts: dict[str, str] | None = None,
) -> int:
    """Delete messages and auxiliary records in deletedMessages_*.json, resolving intra-increment sequence drift and protecting active entities."""
    with open(deleted_json_path, encoding="utf-8") as f:
        data = json.load(f)

    raw_ids = data.get("deleted_ids", data) if isinstance(data, dict) else data
    if not isinstance(raw_ids, list) or not raw_ids:
        return 0

    candidate_ids = [int(i) for i in raw_ids if isinstance(i, (int, str)) and str(i).isdigit()]
    if not candidate_ids:
        return 0

    cur = conn.cursor()
    inc_messages: list[dict] = []
    active_inc_keys: set[str] = set()
    order_id_to_key: dict[int, str] = {}
    if messages_bin_path and os.path.isfile(messages_bin_path):
        inc_messages = read_delimited_messages_bin(messages_bin_path)
        for m in inc_messages:
            k = m.get("key_id")
            oid = m.get("order_id")
            if oid is not None and k:
                order_id_to_key[oid] = k
            if k and (
                m.get("poll_info")
                or m.get("embedded_poll_votes")
                or m.get("edit_info")
                or m.get("link_preview_info")
                or m.get("embedded_reactions")
            ):
                active_inc_keys.add(k)
            if m.get("edit_info") and m["edit_info"].get("target_key_id"):
                active_inc_keys.add(m["edit_info"]["target_key_id"])
            for rx in m.get("embedded_reactions") or ():
                rx_target = (
                    rx.get("target_key_id")
                    if isinstance(rx, dict)
                    else getattr(rx, "target_key_id", None)
                )
                if rx_target:
                    active_inc_keys.add(rx_target)

    final_candidate_ids: list[int] = []
    intra_mapped_ids: set[int] = set()
    for cid in candidate_ids:
        if cid in order_id_to_key:
            target_k = order_id_to_key[cid]
            if target_k in active_inc_keys:
                logger.debug(
                    "Protected active entity message %d (key_id=%s) from deletion: updated in current increment",
                    cid,
                    target_k,
                )
                continue
            row = cur.execute("SELECT _id FROM message WHERE key_id = ?", (target_k,)).fetchone()
            if row is not None:
                logger.debug(
                    "Mapped intra-increment deletion candidate %d -> local _id %d (key_id=%s)",
                    cid,
                    row[0],
                    target_k,
                )
                final_candidate_ids.append(row[0])
                intra_mapped_ids.add(row[0])
                continue
        elif inc_base_seq is not None and cid > inc_base_seq and inc_messages:
            offset = cid - inc_base_seq - 1
            if 0 <= offset < len(inc_messages):
                target_m = inc_messages[offset]
                target_k = target_m.get("key_id")
                if target_k:
                    if target_k in active_inc_keys:
                        logger.debug(
                            "Protected active entity message %d (key_id=%s) from deletion: updated in current increment",
                            cid,
                            target_k,
                        )
                        continue
                    row = cur.execute(
                        "SELECT _id FROM message WHERE key_id = ?", (target_k,)
                    ).fetchone()
                    if row is not None:
                        logger.debug(
                            "Mapped intra-increment deletion candidate %d -> local _id %d (key_id=%s)",
                            cid,
                            row[0],
                            target_k,
                        )
                        final_candidate_ids.append(row[0])
                        intra_mapped_ids.add(row[0])
                        continue
            final_candidate_ids.append(cid)
        else:
            if active_inc_keys:
                row = cur.execute("SELECT key_id FROM message WHERE _id = ?", (cid,)).fetchone()
                if row is not None and row[0] in active_inc_keys:
                    logger.debug(
                        "Protected active entity message %d (key_id=%s) from deletion: updated in current increment",
                        cid,
                        row[0],
                    )
                    continue
            final_candidate_ids.append(cid)

    if not final_candidate_ids:
        return 0

    verified_ids, audit_records = verify_message_deletion_candidates(
        conn,
        final_candidate_ids,
        backup_timestamp,
        max_sequence,
        logger,
        schema_cache,
        intra_mapped_ids,
        deleted_chat_ids,
    )
    if not verified_ids:
        return 0

    if output_root is not None and verified_ids:
        from .. import preservation

        def _collect_or_flush(
            ids: list[int], reason: str, chat_meta: dict[int, dict] | None
        ) -> None:
            rows = preservation.extract_incremental_messages(
                conn,
                ids,
                output_root,
                logger,
                reason,
                chat_meta,
                None,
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

        if deleted_chat_ids:
            chat_del_ids = [
                rec.msg_id
                for rec in audit_records
                if rec.verified and rec.chat_row_id in deleted_chat_ids
            ]
            phone_del_ids = [
                rec.msg_id
                for rec in audit_records
                if rec.verified and rec.chat_row_id not in deleted_chat_ids
            ]
            if chat_del_ids:
                _collect_or_flush(chat_del_ids, "chat_deleted", deleted_chat_meta)
            if phone_del_ids:
                _collect_or_flush(phone_del_ids, "deleted_on_phone", None)
        else:
            _collect_or_flush(verified_ids, "deleted_on_phone", None)

    cur = conn.cursor()
    total_deleted = 0
    chunk_size = 500

    has_add_on_reaction = bool(get_table_columns(conn, "message_add_on_reaction", schema_cache))
    has_add_on_pin = bool(get_table_columns(conn, "message_add_on_pin_in_chat", schema_cache))
    has_add_on_poll_vote = bool(get_table_columns(conn, "message_add_on_poll_vote", schema_cache))
    has_add_on_poll_opt = bool(
        get_table_columns(conn, "message_add_on_poll_vote_selected_option", schema_cache)
    )
    has_add_on = bool(get_table_columns(conn, "message_add_on", schema_cache))
    has_poll_opt = bool(get_table_columns(conn, "message_poll_option", schema_cache))
    has_poll = bool(get_table_columns(conn, "message_poll", schema_cache))
    has_loc = bool(get_table_columns(conn, "message_location", schema_cache))
    has_vcard = bool(get_table_columns(conn, "message_vcard", schema_cache))
    has_edit = bool(get_table_columns(conn, "message_edit_info", schema_cache))
    has_media = bool(get_table_columns(conn, "message_media", schema_cache))
    has_audio_data = bool(get_table_columns(conn, "audio_data", schema_cache))
    has_sticker_audio_media = bool(get_table_columns(conn, "sticker_audio_media", schema_cache))
    has_quoted = bool(get_table_columns(conn, "message_quoted", schema_cache))
    has_quoted_media = bool(get_table_columns(conn, "message_quoted_media", schema_cache))
    has_quoted_text = bool(get_table_columns(conn, "message_quoted_text", schema_cache))
    has_receipt_user = bool(get_table_columns(conn, "receipt_user", schema_cache))
    has_secret = bool(get_table_columns(conn, "message_secret", schema_cache))
    has_text = bool(get_table_columns(conn, "message_text", schema_cache))
    has_thumb = bool(get_table_columns(conn, "message_thumbnail", schema_cache))
    has_view_once = bool(get_table_columns(conn, "message_view_once_media", schema_cache))
    has_revoked = bool(get_table_columns(conn, "message_revoked", schema_cache))
    has_system = bool(get_table_columns(conn, "message_system", schema_cache))
    has_mms_thumb = bool(get_table_columns(conn, "mms_thumbnail_metadata", schema_cache))
    has_quoted_loc = bool(get_table_columns(conn, "message_quoted_location", schema_cache))
    has_quoted_vcard = bool(get_table_columns(conn, "message_quoted_vcard", schema_cache))
    has_receipt_device = bool(get_table_columns(conn, "receipt_device", schema_cache))
    has_link = bool(get_table_columns(conn, "message_link", schema_cache))
    has_mentions = bool(get_table_columns(conn, "message_mentions", schema_cache))
    has_quoted_mentions = bool(get_table_columns(conn, "message_quoted_mentions", schema_cache))

    for i in range(0, len(verified_ids), chunk_size):
        chunk = verified_ids[i : i + chunk_size]
        placeholders = ", ".join("?" for _ in chunk)

        if has_add_on_reaction and has_add_on:
            cur.execute(
                f"DELETE FROM message_add_on_reaction WHERE message_add_on_row_id IN ("
                f"SELECT _id FROM message_add_on WHERE parent_message_row_id IN ({placeholders}))",
                chunk,
            )
        if has_add_on_pin and has_add_on:
            cur.execute(
                f"DELETE FROM message_add_on_pin_in_chat WHERE message_add_on_row_id IN ("
                f"SELECT _id FROM message_add_on WHERE parent_message_row_id IN ({placeholders}))",
                chunk,
            )
        if has_add_on_poll_opt and has_add_on:
            cur.execute(
                f"DELETE FROM message_add_on_poll_vote_selected_option WHERE message_add_on_row_id IN ("
                f"SELECT _id FROM message_add_on WHERE parent_message_row_id IN ({placeholders}))",
                chunk,
            )
        if has_add_on_poll_vote and has_add_on:
            cur.execute(
                f"DELETE FROM message_add_on_poll_vote WHERE message_add_on_row_id IN ("
                f"SELECT _id FROM message_add_on WHERE parent_message_row_id IN ({placeholders}))",
                chunk,
            )
        if has_add_on:
            cur.execute(
                f"DELETE FROM message_add_on WHERE parent_message_row_id IN ({placeholders})",
                chunk,
            )
        if has_poll_opt:
            cur.execute(
                f"DELETE FROM message_poll_option WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_poll:
            cur.execute(
                f"DELETE FROM message_poll WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_secret:
            cur.execute(
                f"DELETE FROM message_secret WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_loc:
            cur.execute(
                f"DELETE FROM message_location WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_vcard:
            cur.execute(
                f"DELETE FROM message_vcard WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_edit:
            cur.execute(
                f"DELETE FROM message_edit_info WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_media:
            cur.execute(
                f"DELETE FROM message_media WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_audio_data:
            cur.execute(
                f"DELETE FROM audio_data WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_sticker_audio_media:
            cur.execute(
                f"DELETE FROM sticker_audio_media WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_quoted:
            cur.execute(
                f"DELETE FROM message_quoted WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_quoted_media:
            cur.execute(
                f"DELETE FROM message_quoted_media WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_quoted_text:
            cur.execute(
                f"DELETE FROM message_quoted_text WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_receipt_user:
            cur.execute(
                f"DELETE FROM receipt_user WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_text:
            cur.execute(
                f"DELETE FROM message_text WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_thumb:
            cur.execute(
                f"DELETE FROM message_thumbnail WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_view_once:
            cur.execute(
                f"DELETE FROM message_view_once_media WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_revoked:
            cur.execute(
                f"DELETE FROM message_revoked WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_system:
            cur.execute(
                f"DELETE FROM message_system WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_mms_thumb:
            cur.execute(
                f"DELETE FROM mms_thumbnail_metadata WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_quoted_loc:
            cur.execute(
                f"DELETE FROM message_quoted_location WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_quoted_vcard:
            cur.execute(
                f"DELETE FROM message_quoted_vcard WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_receipt_device:
            cur.execute(
                f"DELETE FROM receipt_device WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_link:
            cur.execute(
                f"DELETE FROM message_link WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_mentions:
            cur.execute(
                f"DELETE FROM message_mentions WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_quoted_mentions:
            cur.execute(
                f"DELETE FROM message_quoted_mentions WHERE message_row_id IN ({placeholders})",
                chunk,
            )
        if has_add_on:
            cur.execute(
                f"DELETE FROM message_add_on WHERE parent_message_row_id IN ({placeholders})",
                chunk,
            )

        cur.execute(f"DELETE FROM message WHERE _id IN ({placeholders})", chunk)
        total_deleted += cur.rowcount

    if total_deleted > 0:
        chat_cols = get_table_columns(conn, "chat", schema_cache)
        if "display_message_row_id" in chat_cols:
            cur.execute(
                """
                UPDATE chat
                SET display_message_row_id = (
                    SELECT _id FROM message
                    WHERE chat_row_id = chat._id
                      AND message_type NOT IN (25, 67, 74, 79)
                    ORDER BY timestamp DESC, _id DESC LIMIT 1
                )
                WHERE display_message_row_id IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM message m
                      WHERE m._id = chat.display_message_row_id
                        AND m.chat_row_id = chat._id
                  )
                """
            )
    return total_deleted
