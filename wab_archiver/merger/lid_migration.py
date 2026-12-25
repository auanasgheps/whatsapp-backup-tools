"""Post-merge LID identity migration for restored WhatsApp Android backups."""

from __future__ import annotations

import logging
import sqlite3


def migrate_restored_backup_to_lid(conn: sqlite3.Connection, logger: logging.Logger) -> None:
    """
    Vendor-aligned post-restore LID migration (RestoredBackupLidMigrationHelper).
    Links phone chats with account_jid_row_id from jid_map and consolidates
    any duplicate split shadow LID chats back into primary phone chats.
    """
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jid_map'")
    if not cur.fetchone():
        return
    cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat'")
    if not cur.fetchone():
        return

    chat_cols = {r[1] for r in cur.execute("PRAGMA table_info(chat)").fetchall()}
    has_account_jid = "account_jid_row_id" in chat_cols
    has_hidden = "hidden" in chat_cols

    # Step A: Link phone chats to their LID in account_jid_row_id.
    # Resolve deterministically in Python so multi-row jid_map entries or pre-existing
    # holders never violate UNIQUE(chat.account_jid_row_id).
    if has_account_jid:
        claimed_lids = {
            int(r[0])
            for r in cur.execute(
                "SELECT account_jid_row_id FROM chat "
                "WHERE account_jid_row_id IS NOT NULL AND account_jid_row_id != 0"
            ).fetchall()
        }
        candidates = cur.execute(
            """
            SELECT c._id, jm.lid_row_id
            FROM chat c
            JOIN jid_map jm ON jm.jid_row_id = c.jid_row_id
            WHERE c.account_jid_row_id IS NULL OR c.account_jid_row_id = 0
            ORDER BY c._id ASC, jm.lid_row_id ASC
            """
        ).fetchall()
        assigned_chats: set[int] = set()
        updated_count = 0
        for chat_id, lid_row_id in candidates:
            cid = int(chat_id)
            lid = int(lid_row_id)
            if cid in assigned_chats or lid in claimed_lids:
                continue
            cur.execute(
                "UPDATE chat SET account_jid_row_id = ? WHERE _id = ?",
                (lid, cid),
            )
            claimed_lids.add(lid)
            assigned_chats.add(cid)
            updated_count += 1
        if updated_count > 0:
            logger.debug(f"Updated account_jid_row_id for {updated_count} chat(s) from jid_map")

    # Step B: Identify and consolidate duplicate split chats (phone chat + LID chat)
    query = """
        SELECT c_phone._id, c_lid._id, jm.lid_row_id
        FROM chat c_phone
        JOIN jid_map jm ON c_phone.jid_row_id = jm.jid_row_id
        JOIN chat c_lid ON c_lid.jid_row_id = jm.lid_row_id
        WHERE c_phone._id != c_lid._id
    """
    dup_pairs = cur.execute(query).fetchall()
    if dup_pairs:
        logger.debug(f"Consolidating {len(dup_pairs)} split phone/LID chat pairs...")
        for phone_chat_id, lid_chat_id, lid_row_id in dup_pairs:
            cur.execute(
                "UPDATE message SET chat_row_id = ? WHERE chat_row_id = ?",
                (phone_chat_id, lid_chat_id),
            )
            msgs_moved = cur.rowcount

            if msgs_moved > 0:
                try:
                    cur.execute(
                        "UPDATE message_media SET chat_row_id = ? WHERE chat_row_id = ?",
                        (phone_chat_id, lid_chat_id),
                    )
                except sqlite3.OperationalError:
                    pass

                try:
                    cur.execute(
                        "UPDATE message_quoted SET chat_row_id = ?, parent_message_chat_row_id = ? WHERE chat_row_id = ?",
                        (phone_chat_id, phone_chat_id, lid_chat_id),
                    )
                except sqlite3.OperationalError:
                    pass

                try:
                    cur.execute(
                        "UPDATE message_add_on SET chat_row_id = ? WHERE chat_row_id = ?",
                        (phone_chat_id, lid_chat_id),
                    )
                except sqlite3.OperationalError:
                    pass

                try:
                    cur.execute(
                        "UPDATE message_location SET chat_row_id = ? WHERE chat_row_id = ?",
                        (phone_chat_id, lid_chat_id),
                    )
                except sqlite3.OperationalError:
                    pass

            if has_hidden:
                cur.execute("UPDATE chat SET hidden = 0 WHERE _id = ?", (phone_chat_id,))
                cur.execute("UPDATE chat SET hidden = 1 WHERE _id = ?", (lid_chat_id,))
            if has_account_jid:
                # Release lid_row_id from the shadow LID chat if it held it, then link
                # phone_chat_id only if no other chat already owns account_jid_row_id.
                cur.execute(
                    "UPDATE chat SET account_jid_row_id = NULL WHERE _id = ? AND account_jid_row_id = ?",
                    (lid_chat_id, lid_row_id),
                )
                holder = cur.execute(
                    "SELECT _id FROM chat WHERE account_jid_row_id = ? AND _id != ? LIMIT 1",
                    (lid_row_id, phone_chat_id),
                ).fetchone()
                if holder is None:
                    cur.execute(
                        "UPDATE chat SET account_jid_row_id = ? WHERE _id = ?",
                        (lid_row_id, phone_chat_id),
                    )
                else:
                    logger.debug(
                        f"Skipping account_jid_row_id={lid_row_id} update on chat {phone_chat_id}: "
                        f"already assigned to chat {holder[0]}."
                    )

            if "sort_timestamp" in chat_cols:
                cur.execute(
                    """
                    UPDATE chat
                    SET sort_timestamp = MAX(
                        COALESCE(sort_timestamp, 0),
                        COALESCE((SELECT sort_timestamp FROM chat WHERE _id = ?), 0),
                        COALESCE((SELECT MAX(timestamp) FROM message WHERE chat_row_id = ?), 0)
                    )
                    WHERE _id = ?
                    """,
                    (lid_chat_id, phone_chat_id, phone_chat_id),
                )

            if "display_message_row_id" in chat_cols:
                cur.execute(
                    """
                    UPDATE chat
                    SET display_message_row_id = (
                        SELECT _id FROM message
                        WHERE chat_row_id = ? AND message_type NOT IN (25, 67, 74, 79)
                        ORDER BY timestamp DESC, _id DESC LIMIT 1
                    )
                    WHERE _id = ?
                    """,
                    (phone_chat_id, phone_chat_id),
                )
            if "last_message_row_id" in chat_cols:
                cur.execute(
                    """
                    UPDATE chat
                    SET last_message_row_id = (
                        SELECT _id FROM message
                        WHERE chat_row_id = ?
                        ORDER BY timestamp DESC, _id DESC LIMIT 1
                    )
                    WHERE _id = ?
                    """,
                    (phone_chat_id, phone_chat_id),
                )

            if msgs_moved > 0:
                logger.debug(
                    f"Consolidated chat pair (phone_chat={phone_chat_id}, lid_chat={lid_chat_id}): moved {msgs_moved} messages."
                )

    # Step C: Consolidate any duplicate chats sharing the same natural user and server
    dup_query = """
        SELECT c1._id, c2._id, c1.jid_row_id, c2.jid_row_id
        FROM chat c1
        JOIN jid j1 ON c1.jid_row_id = j1._id
        JOIN chat c2 ON c1._id < c2._id
        JOIN jid j2 ON c2.jid_row_id = j2._id
        WHERE j1.user = j2.user AND j1.server = j2.server
        ORDER BY c1._id ASC, c2._id ASC
    """
    dup_chats = cur.execute(dup_query).fetchall()
    if dup_chats:
        logger.debug(f"Consolidating {len(dup_chats)} duplicate natural chat pairs...")
        for c1_id, c2_id, _j1, _j2 in dup_chats:
            cur.execute(
                "UPDATE message SET chat_row_id = ? WHERE chat_row_id = ?",
                (c1_id, c2_id),
            )
            msgs_moved = cur.rowcount

            if msgs_moved > 0:
                try:
                    cur.execute(
                        "UPDATE message_media SET chat_row_id = ? WHERE chat_row_id = ?",
                        (c1_id, c2_id),
                    )
                except sqlite3.OperationalError:
                    pass

                try:
                    cur.execute(
                        "UPDATE message_quoted SET chat_row_id = ?, parent_message_chat_row_id = ? WHERE chat_row_id = ?",
                        (c1_id, c1_id, c2_id),
                    )
                except sqlite3.OperationalError:
                    pass

                try:
                    cur.execute(
                        "UPDATE message_add_on SET chat_row_id = ? WHERE chat_row_id = ?",
                        (c1_id, c2_id),
                    )
                except sqlite3.OperationalError:
                    pass

                try:
                    cur.execute(
                        "UPDATE message_location SET chat_row_id = ? WHERE chat_row_id = ?",
                        (c1_id, c2_id),
                    )
                except sqlite3.OperationalError:
                    pass

            if has_hidden:
                cur.execute("UPDATE chat SET hidden = 0 WHERE _id = ?", (c1_id,))
                cur.execute("UPDATE chat SET hidden = 1 WHERE _id = ?", (c2_id,))

            if "sort_timestamp" in chat_cols:
                cur.execute(
                    """
                    UPDATE chat
                    SET sort_timestamp = MAX(
                        COALESCE(sort_timestamp, 0),
                        COALESCE((SELECT sort_timestamp FROM chat WHERE _id = ?), 0),
                        COALESCE((SELECT MAX(timestamp) FROM message WHERE chat_row_id = ?), 0)
                    )
                    WHERE _id = ?
                    """,
                    (c2_id, c1_id, c1_id),
                )

            if "display_message_row_id" in chat_cols:
                cur.execute(
                    """
                    UPDATE chat
                    SET display_message_row_id = (
                        SELECT _id FROM message
                        WHERE chat_row_id = ? AND message_type NOT IN (25, 67, 74, 79)
                        ORDER BY timestamp DESC, _id DESC LIMIT 1
                    )
                    WHERE _id = ?
                    """,
                    (c1_id, c1_id),
                )
            if "last_message_row_id" in chat_cols:
                cur.execute(
                    """
                    UPDATE chat
                    SET last_message_row_id = (
                        SELECT _id FROM message
                        WHERE chat_row_id = ?
                        ORDER BY timestamp DESC, _id DESC LIMIT 1
                    )
                    WHERE _id = ?
                    """,
                    (c1_id, c1_id),
                )

            if msgs_moved > 0:
                logger.debug(
                    f"Consolidated natural duplicate chat pair (base_chat={c1_id}, dup_chat={c2_id}): moved {msgs_moved} messages."
                )

    # Step D: Re-point any companion sender JIDs in message to canonical primary JID
    try:
        cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='message'")
        if cur.fetchone():
            msg_cols = {r[1] for r in cur.execute("PRAGMA table_info(message)").fetchall()}
            jid_cols = {r[1] for r in cur.execute("PRAGMA table_info(jid)").fetchall()}
            if "sender_jid_row_id" in msg_cols and "user" in jid_cols and "server" in jid_cols:
                has_dev = "device" in jid_cols
                has_raw = "raw_string" in jid_cols

                dev_cond = "j_comp.device > 0" if has_dev else "0"
                raw_cond = "j_comp.raw_string LIKE '%.%:%@%'" if has_raw else "0"
                comp_filter = f"({dev_cond} OR {raw_cond})"

                pri_dev_cond = "(j_pri.device IS NULL OR j_pri.device = 0)" if has_dev else "1"
                pri_raw_cond = (
                    "(j_pri.raw_string = j_pri.user || '@' || j_pri.server OR j_pri.raw_string IS NULL OR j_pri.raw_string = '')"
                    if has_raw
                    else "1"
                )

                cur.execute("DROP TABLE IF EXISTS _comp_to_pri")
                cur.execute(f"""
                    CREATE TEMP TABLE _comp_to_pri AS
                    SELECT j_comp._id AS comp_id, MIN(j_pri._id) AS pri_id
                    FROM jid j_comp
                    JOIN jid j_pri ON j_pri.user = j_comp.user AND j_pri.server = j_comp.server
                    WHERE {comp_filter}
                      AND {pri_dev_cond}
                      AND {pri_raw_cond}
                      AND j_comp._id != j_pri._id
                    GROUP BY j_comp._id
                """)
                cur.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS _idx_comp_to_pri ON _comp_to_pri(comp_id)"
                )

                cur.execute("SELECT 1 FROM _comp_to_pri LIMIT 1")
                if cur.fetchone():
                    cur.execute("""
                        UPDATE message
                        SET sender_jid_row_id = (
                            SELECT pri_id FROM _comp_to_pri WHERE comp_id = message.sender_jid_row_id
                        )
                        WHERE sender_jid_row_id IN (SELECT comp_id FROM _comp_to_pri)
                    """)
                    try:
                        cur.execute("""
                            UPDATE message_add_on
                            SET sender_jid_row_id = (
                                SELECT pri_id FROM _comp_to_pri WHERE comp_id = message_add_on.sender_jid_row_id
                            )
                            WHERE sender_jid_row_id IN (SELECT comp_id FROM _comp_to_pri)
                        """)
                    except sqlite3.OperationalError:
                        pass
                    try:
                        cur.execute("""
                            UPDATE receipt_user
                            SET receipt_user_jid_row_id = (
                                SELECT pri_id FROM _comp_to_pri WHERE comp_id = receipt_user.receipt_user_jid_row_id
                            )
                            WHERE receipt_user_jid_row_id IN (SELECT comp_id FROM _comp_to_pri)
                        """)
                    except sqlite3.OperationalError:
                        pass
                    if cur.rowcount > 0:
                        logger.debug(
                            "Re-pointed message, add-on, and receipt sender JIDs from companion devices to primary canonical JIDs."
                        )
                cur.execute("DROP TABLE IF EXISTS _comp_to_pri")
    except sqlite3.OperationalError:
        pass

    conn.commit()
