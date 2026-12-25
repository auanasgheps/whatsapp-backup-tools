"""JID, chat, message row lookup, and cached table-column helpers for incremental merge."""

from __future__ import annotations

import logging
import re
import sqlite3

from .wmi_context import is_valid_jid_string, sanitize_jid_string


def get_table_columns(
    conn: sqlite3.Connection,
    table_name: str,
    schema_cache: dict[str, set[str]] | None,
) -> set[str]:
    """Retrieve column set for a table, using schema_cache when available."""
    if schema_cache is not None and table_name in schema_cache:
        return schema_cache[table_name]
    cur = conn.cursor()
    cols = {r[1] for r in cur.execute(f"PRAGMA table_info({table_name})").fetchall()}
    if schema_cache is not None:
        schema_cache[table_name] = cols
    return cols


def find_message_row_id(
    conn: sqlite3.Connection,
    key_id: str,
    key_cache: dict[str, int],
) -> int | None:
    """Find message._id by key_id, using key_cache for O(1) repeated lookups."""
    if not key_id:
        return None
    if key_id in key_cache:
        return key_cache[key_id]
    cur = conn.cursor()
    cur.execute("SELECT _id FROM message WHERE key_id = ?", (key_id,))
    row = cur.fetchone()
    if row is not None:
        row_id = int(row[0])
        key_cache[key_id] = row_id
        return row_id
    return None


def resolve_or_create_jid(
    conn: sqlite3.Connection,
    jid_str: str,
    logger: logging.Logger,
    jid_cache: dict[str, int] | None,
) -> int:
    """Resolve a JID string to its jid._id primary key, creating it if absent."""
    if not is_valid_jid_string(jid_str) and jid_str != "0":
        logger.warning(f"Rejected invalid WhatsApp JID: {repr(jid_str)[:50]}")
        raise ValueError(f"Invalid WhatsApp JID: {repr(jid_str)[:50]}")

    canonical_jid = sanitize_jid_string(jid_str)
    if jid_cache is not None:
        if canonical_jid in jid_cache:
            return jid_cache[canonical_jid]
        if jid_str in jid_cache:
            return jid_cache[jid_str]

    if "@" in canonical_jid:
        user, server = canonical_jid.split("@", 1)
    else:
        user, server = canonical_jid, "s.whatsapp.net"
        canonical_jid = f"{user}@{server}"

    cur = conn.cursor()
    cols = {r[1] for r in cur.execute("PRAGMA table_info(jid)").fetchall()}
    has_device = "device" in cols
    has_raw_string = "raw_string" in cols
    if has_device and has_raw_string:
        cur.execute(
            "SELECT _id FROM jid WHERE user = ? AND server = ? "
            "ORDER BY "
            "CASE WHEN (raw_string = user || '@' || server OR raw_string IS NULL OR raw_string = '') AND (device IS NULL OR device = 0) THEN 0 "
            "     WHEN device IS NULL OR device = 0 THEN 1 ELSE 2 END, "
            "_id ASC LIMIT 1",
            (user, server),
        )
    elif has_device:
        cur.execute(
            "SELECT _id FROM jid WHERE user = ? AND server = ? "
            "ORDER BY CASE WHEN device IS NULL OR device = 0 THEN 0 ELSE 1 END, _id ASC LIMIT 1",
            (user, server),
        )
    else:
        cur.execute(
            "SELECT _id FROM jid WHERE user = ? AND server = ? ORDER BY _id ASC LIMIT 1",
            (user, server),
        )
    row = cur.fetchone()
    if row is not None:
        jid_id = int(row[0])
        if jid_cache is not None:
            jid_cache[canonical_jid] = jid_id
            jid_cache[jid_str] = jid_id
            jid_cache[user] = jid_id
        return jid_id

    insert_cols = ["user", "server"]
    vals = [user, server]
    if "raw_string" in cols:
        insert_cols.append("raw_string")
        vals.append(canonical_jid)
    if "device" in cols:
        insert_cols.append("device")
        vals.append(0)

    sql = (
        f"INSERT INTO jid ({', '.join(insert_cols)}) VALUES ({', '.join('?' for _ in insert_cols)})"
    )
    cur.execute(sql, vals)
    assert cur.lastrowid is not None
    jid_id = int(cur.lastrowid)
    if jid_cache is not None:
        jid_cache[canonical_jid] = jid_id
        jid_cache[jid_str] = jid_id
        jid_cache[user] = jid_id
    return jid_id


def resolve_or_create_chat(
    conn: sqlite3.Connection,
    jid_row_id: int,
    logger: logging.Logger,
    chat_cache: dict[int, int] | None,
) -> int:
    """Resolve a chat row for a jid_row_id, preferring primary phone chats over shadow LID chats."""
    if chat_cache is not None and jid_row_id in chat_cache:
        return chat_cache[jid_row_id]

    cur = conn.cursor()
    cols = {r[1] for r in cur.execute("PRAGMA table_info(chat)").fetchall()}
    has_account_jid = "account_jid_row_id" in cols
    has_hidden = "hidden" in cols

    cur.execute("SELECT user, server FROM jid WHERE _id = ?", (jid_row_id,))
    jid_row = cur.fetchone()
    jid_user, jid_server = (jid_row[0], jid_row[1]) if jid_row else ("", "")

    has_jid_map = False
    try:
        cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jid_map'")
        has_jid_map = cur.fetchone() is not None
    except sqlite3.OperationalError:
        pass

    c_order = (
        "ORDER BY CASE WHEN c.hidden = 0 THEN 0 ELSE 1 END, c._id ASC"
        if has_hidden
        else "ORDER BY c._id ASC"
    )
    chat_order = (
        "ORDER BY CASE WHEN hidden = 0 THEN 0 ELSE 1 END, _id ASC"
        if has_hidden
        else "ORDER BY _id ASC"
    )

    chat_id = None

    if jid_server == "lid":
        # 1. Incoming JID is a LID. Check if jid_map maps this LID to an existing phone chat.
        if has_jid_map:
            cur.execute(
                f"""
                SELECT c._id FROM chat c
                JOIN jid_map jm ON c.jid_row_id = jm.jid_row_id
                WHERE jm.lid_row_id = ?
                {c_order}
                LIMIT 1
                """,
                (jid_row_id,),
            )
            match = cur.fetchone()
            if match is not None:
                chat_id = int(match[0])
                if has_hidden:
                    cur.execute("UPDATE chat SET hidden = 0 WHERE _id = ?", (chat_id,))
                if has_account_jid:
                    cur.execute(
                        "UPDATE chat SET account_jid_row_id = ? WHERE _id = ? AND (account_jid_row_id IS NULL OR account_jid_row_id = 0)",
                        (jid_row_id, chat_id),
                    )

        # 2. Check if a chat already has account_jid_row_id pointing to this LID
        if chat_id is None and has_account_jid:
            cur.execute(
                f"SELECT _id FROM chat WHERE account_jid_row_id = ? {chat_order} LIMIT 1",
                (jid_row_id,),
            )
            match = cur.fetchone()
            if match is not None:
                chat_id = int(match[0])

        # 3. Check lid_display_name matching to an existing chat with phone JID
        if chat_id is None:
            try:
                cur.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lid_display_name'"
                )
                if cur.fetchone() is not None:
                    cur.execute(
                        "SELECT display_name FROM lid_display_name WHERE lid_row_id = ? AND display_name IS NOT NULL",
                        (jid_row_id,),
                    )
                    ldn_row = cur.fetchone()
                    if ldn_row and ldn_row[0]:
                        clean_digits = re.sub(r"\D", "", ldn_row[0])
                        if clean_digits and len(clean_digits) >= 8:
                            cur.execute(
                                f"SELECT c._id FROM chat c JOIN jid j ON j._id = c.jid_row_id "
                                f"WHERE (j.user = ? OR j.user LIKE ?) "
                                f"{c_order} LIMIT 1",
                                (clean_digits, f"%{clean_digits}"),
                            )
                            match = cur.fetchone()
                            if match is not None:
                                chat_id = int(match[0])
                                if has_account_jid:
                                    cur.execute(
                                        "UPDATE chat SET account_jid_row_id = ? WHERE _id = ? AND (account_jid_row_id IS NULL OR account_jid_row_id = 0)",
                                        (jid_row_id, chat_id),
                                    )
            except sqlite3.OperationalError:
                pass

        # 4. If no phone chat found, check direct match on chat.jid_row_id = LID or same natural LID user
        if chat_id is None:
            cur.execute(
                f"""
                SELECT c._id FROM chat c
                JOIN jid j ON c.jid_row_id = j._id
                WHERE (c.jid_row_id = ? OR (j.user = ? AND j.server = 'lid'))
                {c_order} LIMIT 1
                """,
                (jid_row_id, jid_user),
            )
            match = cur.fetchone()
            if match is not None:
                chat_id = int(match[0])

    else:
        # Incoming JID is phone JID or group JID or other
        # 1. Direct match on chat.jid_row_id
        cur.execute("SELECT _id FROM chat WHERE jid_row_id = ? LIMIT 1", (jid_row_id,))
        match = cur.fetchone()
        if match is not None:
            chat_id = int(match[0])

        # 2. Natural identity match: check if chat exists for (user, server)
        if chat_id is None and jid_user and jid_server:
            cur.execute(
                f"""
                SELECT c._id FROM chat c
                JOIN jid j ON c.jid_row_id = j._id
                WHERE j.user = ? AND j.server = ?
                {c_order}
                LIMIT 1
                """,
                (jid_user, jid_server),
            )
            match = cur.fetchone()
            if match is not None:
                chat_id = int(match[0])

        # 3. If phone JID, check if chat exists mapped via jid_map to account_jid_row_id or shadow chat
        if chat_id is None and jid_server == "s.whatsapp.net" and has_jid_map:
            jm_condition = (
                "(c.account_jid_row_id = jm.lid_row_id OR c.jid_row_id = jm.lid_row_id)"
                if has_account_jid
                else "c.jid_row_id = jm.lid_row_id"
            )
            cur.execute(
                f"""
                SELECT c._id FROM chat c
                JOIN jid_map jm ON {jm_condition}
                WHERE jm.jid_row_id = ?
                {c_order}
                LIMIT 1
                """,
                (jid_row_id,),
            )
            match = cur.fetchone()
            if match is not None:
                chat_id = int(match[0])

    # 5. If still no chat found, insert a new chat row
    if chat_id is None:
        if has_hidden:
            cur.execute("INSERT INTO chat (jid_row_id, hidden) VALUES (?, 0)", (jid_row_id,))
        else:
            cur.execute("INSERT INTO chat (jid_row_id) VALUES (?)", (jid_row_id,))
        assert cur.lastrowid is not None
        chat_id = int(cur.lastrowid)

    if chat_cache is not None:
        chat_cache[jid_row_id] = chat_id
    return chat_id
