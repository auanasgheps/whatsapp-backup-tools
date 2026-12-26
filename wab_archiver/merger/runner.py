"""Incremental backup folder orchestration, sequence application, and merge lifecycle."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import zipfile

from shared import db

from .archive_io import (
    _collect_declared_header_files,
    resolve_e2e_key,
    unpack_increment_archive,
    validate_increment_sequence,
)
from .deletions import apply_message_deletions
from .entities import (
    _entity_delete_sort_key,
    _entity_file_sort_key,
    apply_entity_deletions,
    apply_entity_modifications,
    prescan_jid_id_map,
)
from .jid_chat import get_table_columns
from .lid_migration import migrate_restored_backup_to_lid
from .message_replay import apply_messages_bin
from .wmi_context import sanitize_jid_string


def apply_sequences(
    conn: sqlite3.Connection, sequences_json_path: str, logger: logging.Logger
) -> int:
    """Update SQLITE_SEQUENCE table with sequence snapshots from an increment."""
    with open(sequences_json_path, encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, dict):
        items = data.get("sequences", [])
    elif isinstance(data, list):
        items = data
    else:
        return 0

    cur = conn.cursor()
    updated = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        val = item.get("value", item.get("seq"))
        if not name or val is None:
            continue
        cur.execute("UPDATE SQLITE_SEQUENCE SET seq = MAX(seq, ?) WHERE name = ?", (val, name))
        if cur.rowcount == 0:
            cur.execute("INSERT INTO SQLITE_SEQUENCE (name, seq) VALUES (?, ?)", (name, val))
        updated += 1
    return updated


def _validate_header_telemetry(
    inc_dir: str,
    header: dict,
    stats: dict,
    logger: logging.Logger,
) -> None:
    """Validate extracted files and applied counts against header.json, logging any drift."""
    if not isinstance(header, dict) or not header:
        return

    declared = _collect_declared_header_files(header)
    missing = [fn for fn in declared if not os.path.isfile(os.path.join(inc_dir, fn))]
    if missing:
        stats["missing_declared_files"] = missing
        logger.warning(
            "Increment '%s' is missing %d file(s) declared in header.json: %s",
            os.path.basename(inc_dir),
            len(missing),
            missing,
        )

    raw_hdr = header.get("header")
    hdr_obj = raw_hdr if isinstance(raw_hdr, dict) else {}

    expected_updated = header.get("messages_updated")
    if expected_updated is None:
        expected_updated = hdr_obj.get("messages_updated")
    if isinstance(expected_updated, int) and expected_updated >= 0:
        stats["header_expected_updated"] = expected_updated
        actual_inserted = stats.get("messages_inserted", 0)
        if actual_inserted < expected_updated:
            logger.warning(
                "Increment '%s' header.json declared %d updated message(s), applied %d.",
                os.path.basename(inc_dir),
                expected_updated,
                actual_inserted,
            )

    expected_deleted = header.get("messages_deleted")
    if expected_deleted is None:
        expected_deleted = hdr_obj.get("messages_deleted")
    if isinstance(expected_deleted, int) and expected_deleted >= 0:
        stats["header_expected_deleted"] = expected_deleted
        actual_deleted = stats.get("messages_deleted", 0)
        if actual_deleted < expected_deleted:
            logger.warning(
                "Increment '%s' header.json declared %d deleted message(s), applied %d.",
                os.path.basename(inc_dir),
                expected_deleted,
                actual_deleted,
            )


def apply_increment_folder(
    conn: sqlite3.Connection,
    inc_dir: str,
    logger: logging.Logger,
    jid_cache: dict[str, int] | None,
    chat_cache: dict[int, int] | None,
    schema_cache: dict[str, set[str]] | None,
    jid_id_map: dict[int, int],
    phone_base_seq: int | None,
    output_root: str | None,
    pre_edit_texts: dict[str, str] | None = None,
) -> dict:
    """Apply an unpacked increment directory onto the active SQLite database.

    Enforces the strict 6-step DAG execution pipeline:
    - Step 1: Auxiliary Entity Deletions (reverse FK dependency order) with pre-scanned JID mapping
    - Step 2: Auxiliary Entity Updates (forward FK dependency order) with foreign pointer quarantine
    - Step 3: Protobuf Message Delta Ingestion (messages.bin with Two-Pass Add-On Staging & revoke preservation)
    - Step 4: Defensive Message Deletions (4-gate verification with deleted-chat awareness, intra-increment sequence drift mapping, entity protection, incremental preservation)
    - Step 5: Autoincrement Sequence Roll-Forward (align sequence ceilings after message replay & deletions)
    - Step 6: Chat Message Pointer Sanitization & header.json telemetry validation
    """
    header_path = os.path.join(inc_dir, "header.json")
    header = {}
    if os.path.isfile(header_path):
        with open(header_path, encoding="utf-8") as f:
            header = json.load(f)

    # Extract backup creation timestamp defensively from header.json (flat or nested)
    raw_header_obj = header.get("header")
    header_obj = raw_header_obj if isinstance(raw_header_obj, dict) else {}
    backup_timestamp = (
        header.get("creation_date")
        if header.get("creation_date") is not None
        else header_obj.get("creation_date")
    )
    if isinstance(backup_timestamp, (int, float)):
        backup_timestamp = int(backup_timestamp)
    else:
        backup_timestamp = None

    # Inspect sequence ceiling for message table from sequences.json before deletions
    raw_seq_name = header.get("sequences")
    seq_name = raw_seq_name if isinstance(raw_seq_name, str) else "sequences.json"
    seq_path = os.path.join(inc_dir, seq_name)
    max_msg_seq = None
    if os.path.isfile(seq_path):
        try:
            with open(seq_path, encoding="utf-8") as sf:
                seq_data = json.load(sf)
            seq_items = (
                seq_data.get("sequences", [])
                if isinstance(seq_data, dict)
                else (seq_data if isinstance(seq_data, list) else [])
            )
            for item in seq_items:
                if isinstance(item, dict) and item.get("name") == "message":
                    val = item.get("value", item.get("seq"))
                    if val is not None:
                        max_msg_seq = int(val)
                        break
        except Exception as ex:
            logger.warning("Could not read message sequence ceiling from %s: %s", seq_path, ex)

    stats = {
        "entity_modified": 0,
        "entity_deleted": 0,
        "messages_deleted": 0,
        "messages_inserted": 0,
        "sequences_updated": 0,
        "messages_preserved": 0,
        "calls_preserved": 0,
    }

    preservation_batch = None
    if output_root is not None:
        from ..preservation.incremental import IncrementalPreservationBatch

        preservation_batch = IncrementalPreservationBatch()

    with conn:
        # Step 0: Ensure essential performance indices exist for delta processing and pointer sanitization
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_message_key_id ON message(key_id)")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_message_chat_ts ON message(chat_row_id, timestamp)"
            )
        except sqlite3.OperationalError:
            pass

        # Step 1: Pre-scan jid_modified_*.json so jid_id_map is ready, then apply entity deletions
        # in reverse FK dependency order (matching vendor LX/OKw; delete-before-modify).
        mod_files = [
            fn for fn in os.listdir(inc_dir) if "_modified_" in fn and fn.endswith(".json")
        ]
        for mf in sorted(mod_files, key=_entity_file_sort_key):
            if mf.split("_modified_")[0] == "jid":
                prescan_jid_id_map(conn, os.path.join(inc_dir, mf), jid_id_map)

        deleted_chat_ids: set[int] = set()
        deleted_chat_meta: dict[int, dict] = {}
        deleted_call_participants: dict[int, list[dict]] = {}
        deleted_group_members: dict[int, list[dict]] = {}
        del_files = [fn for fn in os.listdir(inc_dir) if "_deleted_" in fn and fn.endswith(".json")]
        for df in sorted(del_files, key=_entity_delete_sort_key):
            table_name = df.split("_deleted_")[0]
            stats["entity_deleted"] += apply_entity_deletions(
                conn,
                table_name,
                os.path.join(inc_dir, df),
                logger,
                jid_id_map,
                deleted_chat_ids if table_name == "chat" else None,
                deleted_chat_meta if table_name == "chat" else None,
                output_root,
                preservation_batch,
                deleted_call_participants,
                deleted_group_members,
            )

        # Step 2: Auxiliary entity modifications sorted by forward foreign key dependency (DAG)
        for mf in sorted(mod_files, key=_entity_file_sort_key):
            table_name = mf.split("_modified_")[0]
            stats["entity_modified"] += apply_entity_modifications(
                conn, table_name, os.path.join(inc_dir, mf), logger, jid_id_map
            )

        # Capture baseline sequence before message replay to map intra-increment deletions
        if phone_base_seq is not None:
            inc_base_seq = phone_base_seq
        else:
            cur = conn.cursor()
            cur.execute("SELECT seq FROM SQLITE_SEQUENCE WHERE name = 'message'")
            seq_row = cur.fetchone()
            if seq_row and seq_row[0] is not None:
                inc_base_seq = int(seq_row[0])
            else:
                cur.execute("SELECT MAX(_id) FROM message")
                row = cur.fetchone()
                inc_base_seq = int(row[0]) if row and row[0] is not None else 0

        # Step 3: Protobuf message replay (replay messages and add-ons before processing deletions)
        messages_bin_path = os.path.join(inc_dir, "messages.bin")
        if os.path.isfile(messages_bin_path):
            stats["messages_inserted"] += apply_messages_bin(
                conn,
                messages_bin_path,
                logger,
                jid_cache,
                chat_cache,
                schema_cache,
                output_root,
                preservation_batch,
                pre_edit_texts,
            )

        # Step 4: Defensive message deletions (resolve intra-increment sequence drift, entity protection, incremental preservation)
        del_msg_files = [
            fn
            for fn in os.listdir(inc_dir)
            if fn.startswith("deletedMessages_") and fn.endswith(".json")
        ]
        raw_dmf = header.get("deleted_message_ids_files")
        if not raw_dmf and isinstance(header.get("deleted_messages"), dict):
            raw_dmf = header["deleted_messages"].get("deleted_message_ids_files")
        if isinstance(raw_dmf, list):
            for dmf in raw_dmf:
                if dmf not in del_msg_files:
                    del_msg_files.append(dmf)
        for df in sorted(del_msg_files):
            df_path = os.path.join(inc_dir, df)
            if os.path.isfile(df_path):
                stats["messages_deleted"] += apply_message_deletions(
                    conn,
                    df_path,
                    logger,
                    schema_cache,
                    backup_timestamp,
                    max_msg_seq,
                    inc_base_seq,
                    messages_bin_path,
                    output_root,
                    deleted_chat_ids,
                    deleted_chat_meta,
                    preservation_batch,
                    pre_edit_texts,
                )

        # Step 4b: Preserve any remaining messages belonging to deleted chats that were not listed in deletedMessages_*.json
        if output_root is not None and preservation_batch is not None and deleted_chat_ids:
            from .. import preservation

            dc_list = sorted(deleted_chat_ids)
            dc_ph = ", ".join("?" for _ in dc_list)
            orphan_ids = [
                int(mid)
                for (mid,) in conn.execute(
                    f"SELECT _id FROM message WHERE chat_row_id IN ({dc_ph})", dc_list
                ).fetchall()
            ]
            if orphan_ids:
                preservation_batch.message_rows.extend(
                    preservation.extract_incremental_messages(
                        conn,
                        orphan_ids,
                        output_root,
                        logger,
                        "chat_deleted",
                        deleted_chat_meta,
                        None,
                        pre_edit_texts,
                    )
                )

        # Step 5: Sequence roll-forward (align sequence ceilings after message replay & deletions)
        raw_seq_name = header.get("sequences")
        seq_name = raw_seq_name if isinstance(raw_seq_name, str) else "sequences.json"
        seq_path = os.path.join(inc_dir, seq_name)
        if os.path.isfile(seq_path):
            stats["sequences_updated"] += apply_sequences(conn, seq_path, logger)

        # Step 6: Sanitize chat message pointers to prevent referencing foreign or invalid messages
        chat_cols = get_table_columns(conn, "chat", schema_cache)
        if "display_message_row_id" in chat_cols:
            cur = conn.cursor()
            cur.execute(
                """
                UPDATE chat
                SET display_message_row_id = (
                    SELECT _id FROM message
                    WHERE chat_row_id = chat._id
                      AND message_type NOT IN (25, 67, 74, 79)
                    ORDER BY timestamp DESC, _id DESC LIMIT 1
                )
                WHERE display_message_row_id IS NULL
                   OR NOT EXISTS (
                      SELECT 1 FROM message m
                      WHERE m._id = chat.display_message_row_id
                        AND m.chat_row_id = chat._id
                  )
                """
            )
        if "last_message_row_id" in chat_cols:
            cur = conn.cursor()
            cur.execute(
                """
                UPDATE chat
                SET last_message_row_id = (
                    SELECT _id FROM message
                    WHERE chat_row_id = chat._id
                    ORDER BY timestamp DESC, _id DESC LIMIT 1
                )
                WHERE last_message_row_id IS NULL
                   OR NOT EXISTS (
                      SELECT 1 FROM message m
                      WHERE m._id = chat.last_message_row_id
                        AND m.chat_row_id = chat._id
                  )
                """
            )

    # Flush buffered incremental preservation only after the increment's SQLite transaction commits
    if output_root is not None and preservation_batch is not None:
        from .. import preservation

        msg_pres, call_pres = preservation.flush_incremental_preservation(
            output_root, preservation_batch, logger
        )
        stats["messages_preserved"] = msg_pres
        stats["calls_preserved"] = call_pres

    _validate_header_telemetry(inc_dir, header, stats, logger)
    return stats


def merge_increments(
    base_db_path: str,
    increment_paths: list[str],
    e2e_key: object,
    output_db_path: str,
    staging_dir: str,
    logger: logging.Logger,
    output_root: str | None,
) -> int:
    """Merge a base decrypted database and a sequence of increment archives into output_db_path.

    Maintains a persistent jid_id_map across all increment folders in the merge session
    to prevent cross-increment surrogate ID divergence.
    Returns the total count of messages inserted across all increments.
    """
    os.makedirs(os.path.dirname(os.path.abspath(output_db_path)), exist_ok=True)
    os.makedirs(staging_dir, exist_ok=True)

    increment_paths = validate_increment_sequence(increment_paths, logger)
    if not increment_paths:
        return 0

    staging_output_path = output_db_path + ".merging"
    db.backup_sqlite_db(base_db_path, staging_output_path)

    total_inserted = 0
    total_deleted = 0
    total_preserved_msgs = 0
    total_preserved_calls = 0
    pre_edit_texts: dict[str, str] = {}

    has_encrypted = any(not zipfile.is_zipfile(p) for p in increment_paths)
    key_obj = resolve_e2e_key(e2e_key, logger) if has_encrypted else e2e_key
    jid_cache: dict[str, int] = {}
    chat_cache: dict[int, int] = {}
    schema_cache: dict[str, set[str]] = {}

    conn = sqlite3.connect(staging_output_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA cache_size = -64000")
        conn.execute("PRAGMA mmap_size = 268435456")

        base_check = conn.execute("PRAGMA quick_check").fetchone()
        if base_check is None or base_check[0] != "ok":
            raise RuntimeError(
                f"Base database integrity check failed before merging increments: {base_check}"
            )

        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_message_key_id ON message(key_id)")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_message_add_on_parent ON message_add_on(parent_message_row_id, message_add_on_type)"
            )
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_message_chat_ts ON message(chat_row_id, timestamp)"
            )
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jid_user_server ON jid(user, server)")
        except sqlite3.OperationalError:
            pass

        # Pre-warm JID and chat caches upfront to avoid N+1 queries during delta folding
        cur = conn.cursor()
        jid_cols = {r[1] for r in cur.execute("PRAGMA table_info(jid)").fetchall()}
        has_raw_string = "raw_string" in jid_cols
        has_server = "server" in jid_cols
        has_device = "device" in jid_cols
        if has_server and has_raw_string and has_device:
            jid_sql = (
                "SELECT user, server, _id, raw_string, device FROM jid "
                "ORDER BY "
                "CASE WHEN (raw_string = user || '@' || server OR raw_string IS NULL OR raw_string = '') AND (device IS NULL OR device = 0) THEN 0 "
                "     WHEN device IS NULL OR device = 0 THEN 1 ELSE 2 END, "
                "_id ASC"
            )
        elif has_server and has_raw_string:
            jid_sql = "SELECT user, server, _id, raw_string, 0 FROM jid ORDER BY _id ASC"
        elif has_server:
            jid_sql = "SELECT user, server, _id, '', 0 FROM jid ORDER BY _id ASC"
        elif has_raw_string:
            jid_sql = "SELECT user, '', _id, raw_string, 0 FROM jid ORDER BY _id ASC"
        else:
            jid_sql = "SELECT user, '', _id, '', 0 FROM jid ORDER BY _id ASC"
        for r in cur.execute(jid_sql).fetchall():
            u, s, jid_id, raw_str, _dev = r[0], r[1], r[2], r[3], r[4]
            canonical_key = f"{u}@{s}" if s else str(u)
            if canonical_key not in jid_cache:
                jid_cache[canonical_key] = jid_id
            if u not in jid_cache:
                jid_cache[u] = jid_id
            if raw_str and raw_str not in jid_cache:
                jid_cache[raw_str] = jid_id

        # Map companion device raw strings to canonical primary JID
        for raw_k in list(jid_cache.keys()):
            sanitized = sanitize_jid_string(raw_k)
            if sanitized in jid_cache:
                jid_cache[raw_k] = jid_cache[sanitized]

        chat_cols = {r[1] for r in cur.execute("PRAGMA table_info(chat)").fetchall()}
        has_hidden = "hidden" in chat_cols
        has_jid_map = False
        try:
            cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jid_map'")
            has_jid_map = cur.fetchone() is not None
        except sqlite3.OperationalError:
            pass

        if "jid_row_id" in chat_cols:
            # First cache visible chats (hidden = 0 or NULL)
            c_sql = (
                "SELECT jid_row_id, _id FROM chat WHERE hidden = 0 OR hidden IS NULL"
                if has_hidden
                else "SELECT jid_row_id, _id FROM chat"
            )
            for r in cur.execute(c_sql).fetchall():
                chat_cache[r[0]] = r[1]

            # If jid_map is available, map lid_row_id directly to the visible phone chat
            if has_jid_map:
                jm_sql = (
                    """
                    SELECT jm.lid_row_id, c._id
                    FROM chat c
                    JOIN jid_map jm ON c.jid_row_id = jm.jid_row_id
                    WHERE c.hidden = 0 OR c.hidden IS NULL
                    """
                    if has_hidden
                    else """
                    SELECT jm.lid_row_id, c._id
                    FROM chat c
                    JOIN jid_map jm ON c.jid_row_id = jm.jid_row_id
                    """
                )
                for r in cur.execute(jm_sql).fetchall():
                    chat_cache[r[0]] = r[1]

        jid_id_map: dict[int, int] = {}
        phone_msg_seq = None
        try:
            cur.execute("SELECT seq FROM SQLITE_SEQUENCE WHERE name = 'message'")
            seq_r = cur.fetchone()
            if seq_r and seq_r[0] is not None:
                phone_msg_seq = int(seq_r[0])
        except sqlite3.OperationalError:
            pass
        if phone_msg_seq is None:
            cur.execute("SELECT MAX(_id) FROM message")
            max_r = cur.fetchone()
            phone_msg_seq = int(max_r[0]) if max_r and max_r[0] is not None else 0

        for idx, inc_path in enumerate(increment_paths):
            logger.info(
                f"Merging incremental backup [{idx + 1}/{len(increment_paths)}]: {os.path.basename(inc_path)}"
            )
            work_dir = os.path.join(staging_dir, f"unpacked_inc_{idx}")
            unpack_increment_archive(inc_path, key_obj, work_dir, logger)

            stats = apply_increment_folder(
                conn,
                work_dir,
                logger,
                jid_cache,
                chat_cache,
                schema_cache,
                jid_id_map,
                phone_msg_seq,
                output_root,
                pre_edit_texts,
            )
            inc_seq_path = os.path.join(work_dir, "sequences.json")
            if os.path.isfile(inc_seq_path):
                try:
                    with open(inc_seq_path, encoding="utf-8") as sf:
                        s_data = json.load(sf)
                    s_items = (
                        s_data.get("sequences", [])
                        if isinstance(s_data, dict)
                        else (s_data if isinstance(s_data, list) else [])
                    )
                    for s_it in s_items:
                        if isinstance(s_it, dict) and s_it.get("name") == "message":
                            v = s_it.get("value", s_it.get("seq"))
                            if v is not None:
                                phone_msg_seq = int(v)
                                break
                except Exception:
                    pass
            total_inserted += stats["messages_inserted"]
            total_deleted += stats["messages_deleted"]
            total_preserved_msgs += stats["messages_preserved"]
            total_preserved_calls += stats["calls_preserved"]
            pres_suffix = ""
            if stats["messages_preserved"] or stats["calls_preserved"]:
                pres_suffix = (
                    f", preserved {stats['messages_preserved']} msg(s) / "
                    f"{stats['calls_preserved']} call(s)"
                )
            logger.info(
                f"Increment {os.path.basename(inc_path)} applied: "
                f"+{stats['messages_inserted']} inserted, "
                f"-{stats['messages_deleted']} deleted, "
                f"{stats['entity_modified']} entities modified{pres_suffix}."
            )

        # Step 6: Post-restore LID migration, matching vendor RestoredBackupLidMigrationHelper
        migrate_restored_backup_to_lid(conn, logger)

        # Step 6b: Post-merge shadow chat and phantom message cleanup
        try:
            has_mm = bool(
                cur.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_media'"
                ).fetchone()
            )
            tables_to_check = [
                ("message_media", "message_row_id"),
                ("audio_data", "message_row_id"),
                ("message_vcard", "message_row_id"),
                ("message_location", "message_row_id"),
                ("message_text", "message_row_id"),
                ("message_thumbnail", "message_row_id"),
                ("message_add_on", "parent_message_row_id"),
                ("receipt_user", "message_row_id"),
                ("message_system", "message_row_id"),
                ("message_revoked", "message_row_id"),
                ("message_edit_info", "message_row_id"),
            ]
            del_clauses = ["message_type = 0", "(text_data IS NULL OR TRIM(text_data) = '')"]
            for tbl, col in tables_to_check:
                if bool(
                    cur.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
                    ).fetchone()
                ):
                    del_clauses.append(
                        f"NOT EXISTS (SELECT 1 FROM {tbl} t WHERE t.{col} = message._id)"
                    )
            cur.execute(f"DELETE FROM message WHERE {' AND '.join(del_clauses)}")
            deleted_phantoms = cur.rowcount
            if deleted_phantoms > 0:
                logger.info(
                    f"Purged {deleted_phantoms} phantom empty message(s) from message table."
                )

            chat_cols = {r[1] for r in cur.execute("PRAGMA table_info('chat')").fetchall()}
            if "hidden" in chat_cols:
                subj_clause = (
                    "AND (subject IS NULL OR subject = '')" if "subject" in chat_cols else ""
                )
                mm_clause = (
                    "OR EXISTS (SELECT 1 FROM message_media mm WHERE mm.message_row_id = m._id)"
                    if has_mm
                    else ""
                )
                cur.execute(
                    f"""
                    UPDATE chat
                    SET hidden = 1
                    WHERE (hidden = 0 OR hidden IS NULL)
                      {subj_clause}
                      AND jid_row_id NOT IN (
                          SELECT _id FROM jid WHERE server = 'g.us' OR raw_string LIKE '%@g.us'
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM message m
                          WHERE m.chat_row_id = chat._id
                            AND (
                                (m.message_type = 0 AND m.text_data IS NOT NULL AND TRIM(m.text_data) != '')
                                OR m.message_type IN (1, 2, 3, 4, 5, 9, 13, 14, 15, 16, 20, 25, 28, 42, 43, 64, 66, 81, 82)
                                {mm_clause}
                            )
                      )
                    """
                )
                if "display_message_row_id" in chat_cols:
                    cur.execute(
                        f"""
                        UPDATE chat
                        SET display_message_row_id = NULL
                        WHERE hidden = 1
                          AND display_message_row_id IS NOT NULL
                          {subj_clause}
                          AND jid_row_id NOT IN (
                              SELECT _id FROM jid WHERE server = 'g.us' OR raw_string LIKE '%@g.us'
                          )
                          AND NOT EXISTS (
                              SELECT 1 FROM message m
                              WHERE m.chat_row_id = chat._id
                                AND (
                                    (m.message_type = 0 AND m.text_data IS NOT NULL AND TRIM(m.text_data) != '')
                                    OR m.message_type IN (1, 2, 3, 4, 5, 9, 13, 14, 15, 16, 20, 25, 28, 42, 43, 64, 66, 81, 82)
                                    {mm_clause}
                                )
                          )
                        """
                    )
        except sqlite3.OperationalError:
            pass

        # Step 7: Rebuild database indexes after all increments are applied, matching vendor MessageStoreBackupUtils/reindex
        logger.info("Rebuilding database indexes...")
        conn.execute("REINDEX")

        # Commit all pending transactions before changing PRAGMA synchronous
        conn.commit()

        # Checkpoint WAL, restore synchronous mode and execute quick integrity check
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA synchronous = NORMAL")
        integrity = conn.execute("PRAGMA quick_check").fetchone()
        if integrity is None or integrity[0] != "ok":
            raise RuntimeError(
                f"Database integrity check failed after merging increments: {integrity}"
            )

        conn.close()
        db.safe_replace_sqlite_db(staging_output_path, output_db_path)
    except BaseException:
        with contextlib.suppress(Exception):
            conn.close()
        db.clean_sqlite_files(staging_output_path)
        raise

    # Invalidate viewer recent messages cache if archive database exists in output directory
    out_parent = os.path.dirname(os.path.abspath(output_db_path))
    for check_dir in (out_parent, os.path.dirname(out_parent)):
        for cand_name in ("archive.db", ".wa_media_archiver.db"):
            cand_path = os.path.join(check_dir, cand_name)
            if os.path.isfile(cand_path):
                try:
                    with sqlite3.connect(cand_path) as a_conn:
                        a_conn.execute("DELETE FROM recent_messages")
                        a_conn.execute("DELETE FROM reactions_cache")
                        a_conn.commit()
                    logger.debug(f"Invalidated viewer message cache in {cand_path}")
                except Exception:
                    pass

    pres_summary = ""
    if total_preserved_msgs or total_preserved_calls:
        pres_summary = (
            f", preserved {total_preserved_msgs} msg(s) / {total_preserved_calls} call(s)"
        )
    logger.info(
        f"Incremental merging complete: {len(increment_paths)} increment(s) folded into {output_db_path} "
        f"(+{total_inserted} inserted, -{total_deleted} deleted{pres_summary})."
    )
    return total_inserted
