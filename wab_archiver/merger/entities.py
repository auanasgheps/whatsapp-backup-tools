"""Incremental SQLite entity table modifications and deletions replay."""

from __future__ import annotations

import json
import logging
import sqlite3

_ENTITY_TABLE_PRIORITY: dict[str, int] = {
    "props": 10,
    "jid": 20,
    "jid_map": 30,
    "lid_display_name": 40,
    "chat": 50,
    "group_participant_user": 60,
    "group_participants": 61,
    "group_past_participant_user": 62,
    "call_log": 70,
    "call_log_participant_v2": 71,
}

_SUPPORTED_ENTITY_TABLES: frozenset[str] = frozenset(
    {
        "props",
        "jid",
        "chat",
        "jid_map",
        "lid_display_name",
        "group_participant_user",
        "group_participants",
        "group_past_participant_user",
        "call_log",
        "call_log_participant_v2",
    }
)


def _entity_file_sort_key(filename: str) -> tuple[int, str]:
    table = filename.split("_modified_")[0].split("_deleted_")[0]
    return (_ENTITY_TABLE_PRIORITY.get(table, 100), filename)


def _entity_delete_sort_key(filename: str) -> tuple[int, str]:
    """Sort entity deletion files in reverse FK dependency order (children before parents)."""
    table = filename.split("_modified_")[0].split("_deleted_")[0]
    return (-_ENTITY_TABLE_PRIORITY.get(table, 100), filename)


def prescan_jid_id_map(
    conn: sqlite3.Connection,
    modified_json_path: str,
    jid_id_map: dict[int, int],
) -> None:
    """Populate jid_id_map from jid_modified_*.json against existing DB rows before deletions run."""
    with open(modified_json_path, encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, dict):
        if "jid" in data and isinstance(data["jid"], list):
            rows = data["jid"]
        elif "rows" in data and isinstance(data["rows"], list):
            rows = data["rows"]
        else:
            rows = [data]
    elif isinstance(data, list):
        rows = data
    else:
        return

    cur = conn.cursor()
    table_cols = {r[1] for r in cur.execute("PRAGMA table_info(jid)").fetchall()}
    if not table_cols or "user" not in table_cols or "server" not in table_cols:
        return
    has_device = "device" in table_cols

    for row_dict in rows:
        if not isinstance(row_dict, dict):
            continue
        phone_id = row_dict.get("_id")
        raw_u = row_dict.get("user")
        s = row_dict.get("server")
        if phone_id is None or not isinstance(raw_u, str) or not isinstance(s, str):
            continue
        u = raw_u.split(":", 1)[0] if ":" in raw_u else raw_u
        if s in ("s.whatsapp.net", "lid") and "." in u:
            u = u.split(".", 1)[0]
        if has_device:
            existing = cur.execute(
                "SELECT _id FROM jid WHERE user = ? AND server = ? "
                "ORDER BY CASE WHEN device IS NULL OR device = 0 THEN 0 ELSE 1 END, _id ASC LIMIT 1",
                (u, s),
            ).fetchone()
        else:
            existing = cur.execute(
                "SELECT _id FROM jid WHERE user = ? AND server = ? ORDER BY _id ASC LIMIT 1",
                (u, s),
            ).fetchone()
        if existing is not None:
            jid_id_map[int(phone_id)] = int(existing[0])


def apply_entity_modifications(
    conn: sqlite3.Connection,
    table_name: str,
    modified_json_path: str,
    logger: logging.Logger,
    jid_id_map: dict[int, int] | None = None,
) -> int:
    """Upsert modified rows from an entity JSON file into SQLite table."""
    if table_name not in _SUPPORTED_ENTITY_TABLES:
        logger.debug(
            f"EntityTableProcessor: skipping import for unknown/unsupported table '{table_name}'"
        )
        return 0

    with open(modified_json_path, encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, dict):
        if table_name in data and isinstance(data[table_name], list):
            rows = data[table_name]
        elif "rows" in data and isinstance(data["rows"], list):
            rows = data["rows"]
        else:
            rows = [data]
    elif isinstance(data, list):
        rows = data
    else:
        return 0

    cur = conn.cursor()
    col_info = cur.execute(f"PRAGMA table_info({table_name})").fetchall()
    table_cols = {r[1] for r in col_info}
    if not table_cols:
        logger.debug(
            f"Table '{table_name}' does not exist in target database; skipping modification."
        )
        return 0

    pk_cols = [r[1] for r in col_info if r[5] > 0]
    pk_col = pk_cols[0] if len(pk_cols) == 1 else (pk_cols if pk_cols else ["_id"])

    count = 0
    for row_dict in rows:
        if not isinstance(row_dict, dict):
            continue
        filtered = {k: v for k, v in row_dict.items() if k in table_cols}
        if not filtered:
            continue

        if table_name == "props" and "key" in filtered:
            # Props is a key-value entity whose natural identifier is 'key'.
            # Match by 'key' rather than autoincrement '_id' to avoid UNIQUE constraint
            # collisions when phone-local _id sequence numbers diverge from target DB.
            val_cols = [c for c in filtered if c not in ("_id", "key")]
            prop_exists = bool(
                cur.execute("SELECT 1 FROM props WHERE key = ?", (filtered["key"],)).fetchone()
            )
            if prop_exists:
                if val_cols:
                    set_clause = ", ".join(f"{c} = ?" for c in val_cols)
                    params = [filtered[c] for c in val_cols] + [filtered["key"]]
                    cur.execute(f"UPDATE props SET {set_clause} WHERE key = ?", params)
            else:
                insert_cols = ["key"] + val_cols
                placeholders = ", ".join("?" for _ in insert_cols)
                sql = f"INSERT INTO props ({', '.join(insert_cols)}) VALUES ({placeholders})"
                cur.execute(sql, [filtered[c] for c in insert_cols])
            count += 1
            continue

        if table_name == "jid" and "user" in filtered and "server" in filtered:
            raw_u = filtered["user"]
            u = raw_u.split(":", 1)[0] if ":" in raw_u else raw_u
            s = filtered["server"]
            if s in ("s.whatsapp.net", "lid") and "." in u:
                u = u.split(".", 1)[0]
            has_device = "device" in table_cols
            if has_device:
                existing_jid = cur.execute(
                    "SELECT _id FROM jid WHERE user = ? AND server = ? "
                    "ORDER BY CASE WHEN device IS NULL OR device = 0 THEN 0 ELSE 1 END, _id ASC LIMIT 1",
                    (u, s),
                ).fetchone()
            else:
                existing_jid = cur.execute(
                    "SELECT _id FROM jid WHERE user = ? AND server = ? ORDER BY _id ASC LIMIT 1",
                    (u, s),
                ).fetchone()

            if existing_jid is not None:
                jid_pk = existing_jid[0]
                update_cols = [c for c in filtered if c not in ("_id", "user", "server")]
                if update_cols:
                    set_clause = ", ".join(f"{c} = ?" for c in update_cols)
                    params = [filtered[c] for c in update_cols] + [jid_pk]
                    cur.execute(f"UPDATE jid SET {set_clause} WHERE _id = ?", params)
                if jid_id_map is not None and "_id" in filtered:
                    jid_id_map[filtered["_id"]] = jid_pk
            else:
                id_used = (
                    cur.execute(
                        "SELECT 1 FROM jid WHERE _id = ?", (filtered.get("_id"),)
                    ).fetchone()
                    is not None
                    if "_id" in filtered
                    else False
                )
                insert_cols = (
                    [c for c in filtered if c != "_id"] if id_used else sorted(filtered.keys())
                )
                filtered_copy = dict(filtered)
                filtered_copy["user"] = u
                sql = f"INSERT INTO jid ({', '.join(insert_cols)}) VALUES ({', '.join('?' for _ in insert_cols)})"
                cur.execute(sql, [filtered_copy[c] for c in insert_cols])
                new_id = cur.lastrowid
                if jid_id_map is not None and "_id" in filtered and new_id is not None:
                    jid_id_map[filtered["_id"]] = new_id
            count += 1
            continue

        if table_name == "chat" and "jid_row_id" in filtered:
            # Chat is uniquely 1:1 with jid_row_id.
            # Map foreign jid_row_id through jid_id_map if phone IDs diverged.
            raw_jid_id = filtered["jid_row_id"]
            mapped_jid_id = jid_id_map.get(raw_jid_id, raw_jid_id) if jid_id_map else raw_jid_id

            # Priority 1: If mapped_jid_id is a LID, check if jid_map maps to an existing phone chat
            existing_chat = None
            has_hidden_col = "hidden" in table_cols
            c_order = (
                "ORDER BY CASE WHEN c.hidden = 0 THEN 0 ELSE 1 END, c._id ASC"
                if has_hidden_col
                else "ORDER BY c._id ASC"
            )
            try:
                cur.execute(
                    f"""
                    SELECT c._id FROM chat c
                    JOIN jid_map jm ON c.jid_row_id = jm.jid_row_id
                    WHERE jm.lid_row_id = ?
                    {c_order}
                    LIMIT 1
                    """,
                    (mapped_jid_id,),
                )
                existing_chat = cur.fetchone()
            except sqlite3.OperationalError:
                pass

            # Priority 2: Direct match on jid_row_id
            if existing_chat is None:
                existing_chat = cur.execute(
                    "SELECT _id FROM chat WHERE jid_row_id = ?", (mapped_jid_id,)
                ).fetchone()

            # Priority 3: Match on account_jid_row_id
            if existing_chat is None and "account_jid_row_id" in table_cols:
                raw_acct_id = filtered.get("account_jid_row_id")
                mapped_acct_id = (
                    jid_id_map.get(raw_acct_id, raw_acct_id)
                    if (jid_id_map and raw_acct_id)
                    else raw_acct_id
                )
                if mapped_acct_id:
                    existing_chat = cur.execute(
                        "SELECT _id FROM chat WHERE account_jid_row_id = ? OR jid_row_id = ?",
                        (mapped_acct_id, mapped_acct_id),
                    ).fetchone()

            # Priority 4: Match on natural key (user, server)
            if existing_chat is None and mapped_jid_id is not None:
                existing_chat = cur.execute(
                    f"""
                    SELECT c._id FROM chat c
                    JOIN jid j_target ON j_target._id = ?
                    JOIN jid j_exist ON c.jid_row_id = j_exist._id
                    WHERE j_exist.user = j_target.user AND j_exist.server = j_target.server
                    {c_order}
                    LIMIT 1
                    """,
                    (mapped_jid_id,),
                ).fetchone()

            chat_pointer_cols = {
                "display_message_row_id",
                "last_message_row_id",
                "last_read_message_row_id",
                "last_read_receipt_sent_message_row_id",
                "last_message_reaction_row_id",
            }

            if existing_chat is not None:
                chat_id = existing_chat[0]
                update_cols = [
                    c
                    for c in filtered
                    if c not in ("_id", "jid_row_id") and c not in chat_pointer_cols
                ]
                if update_cols:
                    set_clause = ", ".join(
                        "subject = COALESCE(NULLIF(?, ''), subject)"
                        if c == "subject"
                        else f"{c} = ?"
                        for c in update_cols
                    )
                    params = [filtered[c] for c in update_cols] + [chat_id]
                    cur.execute(f"UPDATE chat SET {set_clause} WHERE _id = ?", params)
                # Ensure account_jid_row_id is linked if mapped_jid_id was a LID
                if "account_jid_row_id" in table_cols:
                    cur.execute(
                        "UPDATE chat SET account_jid_row_id = ? WHERE _id = ? AND (account_jid_row_id IS NULL OR account_jid_row_id = 0)",
                        (mapped_jid_id, chat_id),
                    )
            else:
                id_used = (
                    cur.execute(
                        "SELECT 1 FROM chat WHERE _id = ?", (filtered.get("_id"),)
                    ).fetchone()
                    is not None
                    if "_id" in filtered
                    else False
                )
                insert_cols = [
                    c
                    for c in filtered
                    if (c != "_id" if id_used else True) and c not in chat_pointer_cols
                ]
                filtered_copy = dict(filtered)
                filtered_copy["jid_row_id"] = mapped_jid_id
                if "account_jid_row_id" in filtered_copy and jid_id_map:
                    raw_a = filtered_copy["account_jid_row_id"]
                    if raw_a in jid_id_map:
                        filtered_copy["account_jid_row_id"] = jid_id_map[raw_a]
                sql = f"INSERT INTO chat ({', '.join(insert_cols)}) VALUES ({', '.join('?' for _ in insert_cols)})"
                cur.execute(sql, [filtered_copy[c] for c in insert_cols])
            count += 1
            continue

        if table_name == "jid_map" and "lid_row_id" in filtered and "jid_row_id" in filtered:
            raw_lid = filtered["lid_row_id"]
            raw_jid = filtered["jid_row_id"]
            mapped_lid = jid_id_map.get(raw_lid, raw_lid) if jid_id_map else raw_lid
            mapped_jid = jid_id_map.get(raw_jid, raw_jid) if jid_id_map else raw_jid
            filtered_copy = dict(filtered)
            filtered_copy["lid_row_id"] = mapped_lid
            filtered_copy["jid_row_id"] = mapped_jid
            cols_tuple = tuple(sorted(filtered_copy.keys()))
            placeholders = ", ".join("?" for _ in cols_tuple)
            cur.execute(
                f"INSERT OR IGNORE INTO jid_map ({', '.join(cols_tuple)}) VALUES ({placeholders})",
                [filtered_copy[c] for c in cols_tuple],
            )
            count += 1
            continue

        if table_name == "lid_display_name" and "lid_row_id" in filtered:
            raw_lid = filtered["lid_row_id"]
            mapped_lid = jid_id_map.get(raw_lid, raw_lid) if jid_id_map else raw_lid
            filtered_copy = dict(filtered)
            filtered_copy["lid_row_id"] = mapped_lid
            cols_tuple = tuple(sorted(filtered_copy.keys()))
            placeholders = ", ".join("?" for _ in cols_tuple)
            cur.execute(
                f"INSERT OR REPLACE INTO lid_display_name ({', '.join(cols_tuple)}) VALUES ({placeholders})",
                [filtered_copy[c] for c in cols_tuple],
            )
            count += 1
            continue

        if (
            table_name == "group_participant_user"
            and "group_jid_row_id" in filtered
            and "user_jid_row_id" in filtered
        ):
            raw_g = filtered["group_jid_row_id"]
            raw_u = filtered["user_jid_row_id"]
            mapped_g = jid_id_map.get(raw_g, raw_g) if jid_id_map else raw_g
            mapped_u = jid_id_map.get(raw_u, raw_u) if jid_id_map else raw_u
            filtered_copy = dict(filtered)
            filtered_copy["group_jid_row_id"] = mapped_g
            filtered_copy["user_jid_row_id"] = mapped_u

            existing_part = cur.execute(
                "SELECT _id FROM group_participant_user WHERE group_jid_row_id = ? AND user_jid_row_id = ?",
                (mapped_g, mapped_u),
            ).fetchone()

            if existing_part:
                part_id = existing_part[0]
                update_cols = [c for c in filtered_copy if c != "_id"]
                if update_cols:
                    set_clause = ", ".join(f"{c} = ?" for c in update_cols)
                    cur.execute(
                        f"UPDATE group_participant_user SET {set_clause} WHERE _id = ?",
                        [filtered_copy[c] for c in update_cols] + [part_id],
                    )
            else:
                if (
                    "_id" in filtered_copy
                    and cur.execute(
                        "SELECT 1 FROM group_participant_user WHERE _id = ?",
                        (filtered_copy["_id"],),
                    ).fetchone()
                ):
                    del filtered_copy["_id"]
                cols_tuple = tuple(sorted(filtered_copy.keys()))
                placeholders = ", ".join("?" for _ in cols_tuple)
                cur.execute(
                    f"INSERT INTO group_participant_user ({', '.join(cols_tuple)}) VALUES ({placeholders})",
                    [filtered_copy[c] for c in cols_tuple],
                )
            count += 1
            continue

        if (
            table_name == "group_past_participant_user"
            and "group_jid_row_id" in filtered
            and "user_jid_row_id" in filtered
        ):
            raw_g = filtered["group_jid_row_id"]
            raw_u = filtered["user_jid_row_id"]
            mapped_g = jid_id_map.get(raw_g, raw_g) if jid_id_map else raw_g
            mapped_u = jid_id_map.get(raw_u, raw_u) if jid_id_map else raw_u
            filtered_copy = dict(filtered)
            filtered_copy["group_jid_row_id"] = mapped_g
            filtered_copy["user_jid_row_id"] = mapped_u

            existing_past = cur.execute(
                "SELECT _id FROM group_past_participant_user WHERE group_jid_row_id = ? AND user_jid_row_id = ?",
                (mapped_g, mapped_u),
            ).fetchone()

            if existing_past:
                past_id = existing_past[0]
                update_cols = [c for c in filtered_copy if c != "_id"]
                if update_cols:
                    set_clause = ", ".join(f"{c} = ?" for c in update_cols)
                    cur.execute(
                        f"UPDATE group_past_participant_user SET {set_clause} WHERE _id = ?",
                        [filtered_copy[c] for c in update_cols] + [past_id],
                    )
            else:
                if (
                    "_id" in filtered_copy
                    and cur.execute(
                        "SELECT 1 FROM group_past_participant_user WHERE _id = ?",
                        (filtered_copy["_id"],),
                    ).fetchone()
                ):
                    del filtered_copy["_id"]
                cols_tuple = tuple(sorted(filtered_copy.keys()))
                placeholders = ", ".join("?" for _ in cols_tuple)
                cur.execute(
                    f"INSERT INTO group_past_participant_user ({', '.join(cols_tuple)}) VALUES ({placeholders})",
                    [filtered_copy[c] for c in cols_tuple],
                )
            count += 1
            continue

        if table_name == "group_participants":
            filtered_copy = dict(filtered)
            existing_gp = None
            if "group_jid_row_id" in filtered and "jid_row_id" in filtered:
                raw_g = filtered["group_jid_row_id"]
                raw_j = filtered["jid_row_id"]
                mapped_g = jid_id_map.get(raw_g, raw_g) if jid_id_map else raw_g
                mapped_j = jid_id_map.get(raw_j, raw_j) if jid_id_map else raw_j
                filtered_copy["group_jid_row_id"] = mapped_g
                filtered_copy["jid_row_id"] = mapped_j
                existing_gp = cur.execute(
                    "SELECT rowid FROM group_participants WHERE group_jid_row_id = ? AND jid_row_id = ?",
                    (mapped_g, mapped_j),
                ).fetchone()
            elif "gjid" in filtered and "jid" in filtered:
                existing_gp = cur.execute(
                    "SELECT rowid FROM group_participants WHERE gjid = ? AND jid = ?",
                    (filtered["gjid"], filtered["jid"]),
                ).fetchone()

            if existing_gp:
                row_id = existing_gp[0]
                update_cols = [c for c in filtered_copy if c != "_id"]
                if update_cols:
                    set_clause = ", ".join(f"{c} = ?" for c in update_cols)
                    cur.execute(
                        f"UPDATE group_participants SET {set_clause} WHERE rowid = ?",
                        [filtered_copy[c] for c in update_cols] + [row_id],
                    )
            else:
                if (
                    "_id" in filtered_copy
                    and cur.execute(
                        "SELECT 1 FROM group_participants WHERE _id = ?",
                        (filtered_copy["_id"],),
                    ).fetchone()
                ):
                    del filtered_copy["_id"]
                cols_tuple = tuple(sorted(filtered_copy.keys()))
                placeholders = ", ".join("?" for _ in cols_tuple)
                cur.execute(
                    f"INSERT INTO group_participants ({', '.join(cols_tuple)}) VALUES ({placeholders})",
                    [filtered_copy[c] for c in cols_tuple],
                )
            count += 1
            continue

        if table_name == "call_log" and "call_id" in filtered:
            filtered_copy = dict(filtered)
            if "jid_row_id" in filtered_copy and jid_id_map:
                raw_j = filtered_copy["jid_row_id"]
                filtered_copy["jid_row_id"] = jid_id_map.get(raw_j, raw_j)
            if "group_jid_row_id" in filtered_copy and jid_id_map:
                raw_g = filtered_copy["group_jid_row_id"]
                if raw_g and raw_g > 0:
                    filtered_copy["group_jid_row_id"] = jid_id_map.get(raw_g, raw_g)
            if "call_creator_device_jid_row_id" in filtered_copy and jid_id_map:
                raw_d = filtered_copy["call_creator_device_jid_row_id"]
                if raw_d and raw_d > 0:
                    filtered_copy["call_creator_device_jid_row_id"] = jid_id_map.get(raw_d, raw_d)

            existing_call = cur.execute(
                "SELECT _id FROM call_log WHERE call_id = ?",
                (filtered_copy["call_id"],),
            ).fetchone()

            if existing_call:
                call_row_id = existing_call[0]
                update_cols = [c for c in filtered_copy if c != "_id"]
                if update_cols:
                    set_clause = ", ".join(f"{c} = ?" for c in update_cols)
                    cur.execute(
                        f"UPDATE call_log SET {set_clause} WHERE _id = ?",
                        [filtered_copy[c] for c in update_cols] + [call_row_id],
                    )
            else:
                if (
                    "_id" in filtered_copy
                    and cur.execute(
                        "SELECT 1 FROM call_log WHERE _id = ?", (filtered_copy["_id"],)
                    ).fetchone()
                ):
                    del filtered_copy["_id"]
                cols_tuple = tuple(sorted(filtered_copy.keys()))
                placeholders = ", ".join("?" for _ in cols_tuple)
                cur.execute(
                    f"INSERT INTO call_log ({', '.join(cols_tuple)}) VALUES ({placeholders})",
                    [filtered_copy[c] for c in cols_tuple],
                )
            count += 1
            continue

        if (
            table_name == "call_log_participant_v2"
            and "call_log_row_id" in filtered
            and "jid_row_id" in filtered
        ):
            raw_c = filtered["call_log_row_id"]
            raw_j = filtered["jid_row_id"]
            mapped_j = jid_id_map.get(raw_j, raw_j) if jid_id_map else raw_j
            filtered_copy = dict(filtered)
            filtered_copy["jid_row_id"] = mapped_j

            existing_part = cur.execute(
                "SELECT _id FROM call_log_participant_v2 WHERE call_log_row_id = ? AND jid_row_id = ?",
                (raw_c, mapped_j),
            ).fetchone()

            if existing_part:
                part_id = existing_part[0]
                update_cols = [c for c in filtered_copy if c != "_id"]
                if update_cols:
                    set_clause = ", ".join(f"{c} = ?" for c in update_cols)
                    cur.execute(
                        f"UPDATE call_log_participant_v2 SET {set_clause} WHERE _id = ?",
                        [filtered_copy[c] for c in update_cols] + [part_id],
                    )
            else:
                if (
                    "_id" in filtered_copy
                    and cur.execute(
                        "SELECT 1 FROM call_log_participant_v2 WHERE _id = ?",
                        (filtered_copy["_id"],),
                    ).fetchone()
                ):
                    del filtered_copy["_id"]
                cols_tuple = tuple(sorted(filtered_copy.keys()))
                placeholders = ", ".join("?" for _ in cols_tuple)
                cur.execute(
                    f"INSERT INTO call_log_participant_v2 ({', '.join(cols_tuple)}) VALUES ({placeholders})",
                    [filtered_copy[c] for c in cols_tuple],
                )
            count += 1
            continue

        # Check if row has a single primary key and already exists in table
        has_single_pk = isinstance(pk_col, str) and pk_col in filtered
        row_exists = False
        if has_single_pk:
            row_exists = bool(
                cur.execute(
                    f"SELECT 1 FROM {table_name} WHERE {pk_col} = ?", (filtered[pk_col],)
                ).fetchone()
            )

        if row_exists and has_single_pk:
            update_cols = [c for c in filtered if c != pk_col]
            if update_cols:
                set_clause = ", ".join(f"{c} = ?" for c in update_cols)
                params = [filtered[c] for c in update_cols] + [filtered[pk_col]]
                cur.execute(f"UPDATE {table_name} SET {set_clause} WHERE {pk_col} = ?", params)
        else:
            cols_tuple = tuple(sorted(filtered.keys()))
            placeholders = ", ".join("?" for _ in cols_tuple)
            sql = f"INSERT OR REPLACE INTO {table_name} ({', '.join(cols_tuple)}) VALUES ({placeholders})"
            cur.execute(sql, [filtered[c] for c in cols_tuple])

        count += 1

    return count


def _snapshot_deleted_chats(
    cur: sqlite3.Cursor,
    chat_ids: list[int],
    chat_cols: set[str],
    deleted_chat_meta: dict[int, dict],
) -> None:
    """Capture resolved chat identity and metadata before deleting chat rows."""
    if not chat_ids:
        return
    tables = {
        r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    has_jid = "jid" in tables
    has_jid_map = "jid_map" in tables
    jid_cols = (
        {r[1] for r in cur.execute("PRAGMA table_info(jid)").fetchall()} if has_jid else set()
    )
    has_server = "server" in jid_cols
    has_raw = "raw_string" in jid_cols

    if has_jid and has_raw and has_server:
        chat_jid_sql = (
            "COALESCE(j_phone.raw_string, j_chat.raw_string, "
            "CASE WHEN j_phone.server IS NOT NULL THEN j_phone.user || '@' || j_phone.server "
            "WHEN j_chat.server IS NOT NULL THEN j_chat.user || '@' || j_chat.server "
            "ELSE j_chat.user END)"
        )
    elif has_jid and has_raw:
        chat_jid_sql = "COALESCE(j_phone.raw_string, j_chat.raw_string, j_chat.user)"
    elif has_jid and has_server:
        chat_jid_sql = (
            "COALESCE(CASE WHEN j_phone.server IS NOT NULL THEN j_phone.user || '@' || j_phone.server END, "
            "CASE WHEN j_chat.server IS NOT NULL THEN j_chat.user || '@' || j_chat.server ELSE j_chat.user END)"
        )
    elif has_jid:
        chat_jid_sql = "COALESCE(j_phone.user, j_chat.user)"
    else:
        chat_jid_sql = "NULL"

    subj_expr = "c.subject" if "subject" in chat_cols else "NULL"
    group_parts = [f"{subj_expr} IS NOT NULL"]
    if has_jid and has_server:
        group_parts.append("COALESCE(j_chat.server, '') = 'g.us'")
    if has_jid and has_raw:
        group_parts.append("COALESCE(j_chat.raw_string, '') LIKE '%@g.us'")
    is_group_expr = f"({' OR '.join(group_parts)})"

    desc_expr = "c.description" if "description" in chat_cols else "NULL"
    created_expr = "c.created_timestamp" if "created_timestamp" in chat_cols else "NULL"
    gjid_expr = "c.jid_row_id" if "jid_row_id" in chat_cols else "NULL"
    eph_expr = "COALESCE(c.ephemeral_expiration, 0)" if "ephemeral_expiration" in chat_cols else "0"
    arch_expr = "COALESCE(c.archived, 0)" if "archived" in chat_cols else "0"
    creator_expr = (
        "(SELECT j_cr.raw_string FROM jid j_cr WHERE j_cr._id = c.creator_jid_row_id)"
        if ("creator_jid_row_id" in chat_cols and has_jid)
        else "NULL"
    )
    contact_id_expr = (
        "COALESCE(j_phone.user, j_chat.user, CAST(c._id AS TEXT))"
        if has_jid
        else "CAST(c._id AS TEXT)"
    )
    jid_join = "LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id" if has_jid else ""
    jm_join = (
        "LEFT JOIN jid_map jm_chat ON jm_chat.lid_row_id = c.jid_row_id "
        "LEFT JOIN jid j_phone ON j_phone._id = jm_chat.jid_row_id"
        if (has_jid and has_jid_map)
        else "LEFT JOIN (SELECT NULL AS user, NULL AS server, NULL AS raw_string) j_phone ON 0"
    )

    ph = ", ".join("?" for _ in chat_ids)
    rows = cur.execute(
        f"""
        SELECT
            c._id,
            CASE WHEN {is_group_expr} THEN CAST(c._id AS TEXT) ELSE {contact_id_expr} END,
            CASE WHEN {is_group_expr} THEN 'group' ELSE 'contact' END,
            {chat_jid_sql},
            {subj_expr},
            {desc_expr},
            {created_expr},
            {creator_expr},
            {gjid_expr},
            {eph_expr},
            {arch_expr}
        FROM chat c
        {jid_join}
        {jm_join}
        WHERE c._id IN ({ph})
        """,
        chat_ids,
    ).fetchall()
    for r in rows:
        deleted_chat_meta[int(r[0])] = {
            "chat_id": r[1],
            "chat_type": r[2],
            "chat_jid": r[3],
            "_chat_subject": r[4],
            "_chat_description": r[5],
            "_chat_created_ts": r[6],
            "_chat_creator_jid": r[7],
            "_chat_group_jid_id": r[8],
            "_chat_ephemeral_duration": r[9],
            "_chat_is_archived": r[10],
        }


def apply_entity_deletions(
    conn: sqlite3.Connection,
    table_name: str,
    deleted_json_path: str,
    logger: logging.Logger,
    jid_id_map: dict[int, int],
    deleted_chat_ids: set[int] | None = None,
    deleted_chat_meta: dict[int, dict] | None = None,
) -> int:
    """Delete entity records listed in an entity deleted JSON file.

    For 'chat', deletes by mapped natural JID (jid_row_id or account_jid_row_id) translated
    via jid_id_map to prevent surrogate ID drift from destroying unrelated chats.
    When deleted_chat_ids is provided for 'chat', records deleted chat._id values before removal.
    """
    if table_name not in _SUPPORTED_ENTITY_TABLES:
        logger.debug(
            f"EntityTableProcessor: skipping deletions for unknown/unsupported table '{table_name}'"
        )
        return 0

    with open(deleted_json_path, encoding="utf-8") as f:
        data = json.load(f)

    raw_items = data.get("deleted_ids", data) if isinstance(data, dict) else data
    if not isinstance(raw_items, list) or not raw_items:
        return 0

    cur = conn.cursor()
    col_info = cur.execute(f"PRAGMA table_info({table_name})").fetchall()
    if not col_info:
        logger.debug(f"Table '{table_name}' does not exist in target database; skipping deletions.")
        return 0

    col_names = {r[1] for r in col_info}
    pk_col = next((r[1] for r in col_info if r[5] > 0), "_id")
    if table_name == "props" and any(isinstance(x, str) for x in raw_items):
        pk_col = "key"
    if table_name == "call_log" and any(
        isinstance(x, str) and str(x).startswith("call:") for x in raw_items
    ):
        pk_col = "call_id"

    deleted_count = 0
    scalar_ids: list[object] = []
    dict_items: list[dict] = []

    for item in raw_items:
        if (
            table_name == "chat"
            and isinstance(item, dict)
            and ("jid_row_id" in item or "account_jid_row_id" in item)
        ):
            raw_j = item.get("jid_row_id")
            raw_a = item.get("account_jid_row_id")
            mapped_j = jid_id_map.get(raw_j, raw_j) if (jid_id_map and raw_j is not None) else raw_j
            mapped_a = jid_id_map.get(raw_a, raw_a) if (jid_id_map and raw_a is not None) else raw_a
            clauses = []
            params = []
            if mapped_j is not None:
                clauses.append("jid_row_id = ?")
                params.append(mapped_j)
            if mapped_a is not None and "account_jid_row_id" in col_names:
                clauses.append("account_jid_row_id = ?")
                params.append(mapped_a)
            if clauses:
                where_sql = " OR ".join(clauses)
                if deleted_chat_ids is not None or deleted_chat_meta is not None:
                    matched_cids = [
                        int(cid)
                        for (cid,) in cur.execute(
                            f"SELECT _id FROM chat WHERE {where_sql}", params
                        ).fetchall()
                    ]
                    if deleted_chat_ids is not None:
                        deleted_chat_ids.update(matched_cids)
                    if deleted_chat_meta is not None:
                        _snapshot_deleted_chats(cur, matched_cids, col_names, deleted_chat_meta)
                cur.execute(f"DELETE FROM chat WHERE {where_sql}", params)
                deleted_count += cur.rowcount
            continue

        if isinstance(item, dict):
            if pk_col in item and item[pk_col] is not None:
                scalar_ids.append(item[pk_col])
            else:
                dict_items.append(item)
        elif isinstance(item, (int, str)):
            scalar_ids.append(item)

    chunk_size = 500
    for i in range(0, len(scalar_ids), chunk_size):
        chunk = scalar_ids[i : i + chunk_size]
        placeholders = ", ".join("?" for _ in chunk)
        if table_name == "chat" and (deleted_chat_ids is not None or deleted_chat_meta is not None):
            matched_cids = [
                int(cid)
                for (cid,) in cur.execute(
                    f"SELECT _id FROM chat WHERE {pk_col} IN ({placeholders})", chunk
                ).fetchall()
            ]
            if deleted_chat_ids is not None:
                deleted_chat_ids.update(matched_cids)
            if deleted_chat_meta is not None:
                _snapshot_deleted_chats(cur, matched_cids, col_names, deleted_chat_meta)
        cur.execute(f"DELETE FROM {table_name} WHERE {pk_col} IN ({placeholders})", chunk)
        deleted_count += cur.rowcount

    for d_item in dict_items:
        valid_cols = [c for c in d_item if c in col_names]
        if not valid_cols:
            continue
        where_clause = " AND ".join(f"{c} = ?" for c in valid_cols)
        d_params = [d_item[c] for c in valid_cols]
        if table_name == "chat" and (deleted_chat_ids is not None or deleted_chat_meta is not None):
            matched_cids = [
                int(cid)
                for (cid,) in cur.execute(
                    f"SELECT _id FROM chat WHERE {where_clause}", d_params
                ).fetchall()
            ]
            if deleted_chat_ids is not None:
                deleted_chat_ids.update(matched_cids)
            if deleted_chat_meta is not None:
                _snapshot_deleted_chats(cur, matched_cids, col_names, deleted_chat_meta)
        cur.execute(f"DELETE FROM {table_name} WHERE {where_clause}", d_params)
        deleted_count += cur.rowcount

    return deleted_count
