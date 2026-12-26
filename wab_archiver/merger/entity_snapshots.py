"""Pre-deletion entity snapshot helpers for chats, group rosters, and call participants."""

from __future__ import annotations

import contextlib
import json
import sqlite3


def _snapshot_deleted_call_participants(
    cur: sqlite3.Cursor,
    where_sql: str,
    params: list[object],
    contacts_map: dict[str, str],
    deleted_call_participants: dict[int, list[dict]],
) -> None:
    """Capture call_log_participant_v2 rows before deletion so call_log preservation retains rosters."""
    tables = {
        r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    p_cols = {r[1] for r in cur.execute("PRAGMA table_info(call_log_participant_v2)").fetchall()}
    if "call_log_row_id" not in p_cols or "jid_row_id" not in p_cols:
        return
    has_jid = "jid" in tables
    jid_cols = (
        {r[1] for r in cur.execute("PRAGMA table_info(jid)").fetchall()} if has_jid else set()
    )
    if has_jid and "raw_string" in jid_cols and "server" in jid_cols:
        jid_expr = "COALESCE(j.raw_string, CASE WHEN j.server IS NOT NULL THEN j.user || '@' || j.server ELSE j.user END)"
    elif has_jid and "raw_string" in jid_cols:
        jid_expr = "COALESCE(j.raw_string, j.user)"
    elif has_jid and "server" in jid_cols:
        jid_expr = "CASE WHEN j.server IS NOT NULL THEN j.user || '@' || j.server ELSE j.user END"
    elif has_jid:
        jid_expr = "j.user"
    else:
        jid_expr = "NULL"

    user_expr = "j.user" if has_jid else "NULL"
    res_expr = "p.call_result" if "call_result" in p_cols else "0"
    jid_join = "LEFT JOIN jid j ON j._id = p.jid_row_id" if has_jid else ""
    sql = f"""
        SELECT p.call_log_row_id, {jid_expr}, {user_expr}, {res_expr}
        FROM call_log_participant_v2 p
        {jid_join}
        WHERE p.rowid IN (SELECT rowid FROM call_log_participant_v2 WHERE {where_sql})
    """
    with contextlib.suppress(sqlite3.OperationalError):
        for cid, p_jid, p_user, p_res in cur.execute(sql, params).fetchall():
            if cid is None:
                continue
            resolved_jid = p_jid or (f"{p_user}@s.whatsapp.net" if p_user else "")
            resolved_phone = f"+{p_user}" if p_user else ""
            resolved_name = contacts_map.get(str(p_user), "") if p_user else ""
            deleted_call_participants.setdefault(int(cid), []).append(
                {
                    "jid": resolved_jid,
                    "phone": resolved_phone,
                    "name": resolved_name,
                    "call_result": int(p_res or 0),
                }
            )


def _snapshot_deleted_group_members(
    cur: sqlite3.Cursor,
    table_name: str,
    where_sql: str,
    params: list[object],
    contacts_map: dict[str, str],
    deleted_group_members: dict[int, list[dict]],
) -> None:
    """Capture group participant rows before deletion so deleted groups retain members_json."""
    tables = {
        r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "jid" not in tables:
        return
    t_cols = {r[1] for r in cur.execute(f"PRAGMA table_info({table_name})").fetchall()}
    jid_cols = {r[1] for r in cur.execute("PRAGMA table_info(jid)").fetchall()}
    if "raw_string" in jid_cols and "server" in jid_cols:
        jid_expr = "COALESCE(j.raw_string, CASE WHEN j.server IS NOT NULL THEN j.user || '@' || j.server ELSE j.user END)"
    elif "raw_string" in jid_cols:
        jid_expr = "COALESCE(j.raw_string, j.user)"
    elif "server" in jid_cols:
        jid_expr = "CASE WHEN j.server IS NOT NULL THEN j.user || '@' || j.server ELSE j.user END"
    else:
        jid_expr = "j.user"

    if table_name == "group_participant_user":
        if "group_jid_row_id" not in t_cols or "user_jid_row_id" not in t_cols:
            return
        gjid_col = "gp.group_jid_row_id"
        ujid_col = "gp.user_jid_row_id"
        rank_expr = "gp.rank" if "rank" in t_cols else "0"
    elif table_name == "group_participants":
        gjid_col = (
            "gp.group_jid_row_id"
            if "group_jid_row_id" in t_cols
            else ("gp.gjid" if "gjid" in t_cols else None)
        )
        ujid_col = "gp.jid_row_id" if "jid_row_id" in t_cols else None
        if not gjid_col or not ujid_col:
            return
        rank_expr = "gp.admin" if "admin" in t_cols else "0"
    else:
        return

    sql = f"""
        SELECT {gjid_col}, {jid_expr}, j.user, {rank_expr}
        FROM {table_name} gp
        JOIN jid j ON j._id = {ujid_col}
        WHERE gp.rowid IN (SELECT rowid FROM {table_name} WHERE {where_sql})
    """
    with contextlib.suppress(sqlite3.OperationalError):
        for gjid, m_jid, m_user, m_rank in cur.execute(sql, params).fetchall():
            if gjid is None:
                continue
            try:
                gjid_int = int(gjid)
            except (TypeError, ValueError):
                continue
            resolved_jid = m_jid or (f"{m_user}@s.whatsapp.net" if m_user else "")
            resolved_phone = f"+{m_user}" if m_user else ""
            resolved_name = contacts_map.get(str(m_user), "") if m_user else ""
            deleted_group_members.setdefault(gjid_int, []).append(
                {
                    "jid": resolved_jid,
                    "phone": resolved_phone,
                    "name": resolved_name,
                    "rank": int(m_rank or 0),
                }
            )


def _snapshot_deleted_chats(
    cur: sqlite3.Cursor,
    chat_ids: list[int],
    chat_cols: set[str],
    deleted_chat_meta: dict[int, dict],
    contacts_map: dict[str, str] | None = None,
    deleted_group_members: dict[int, list[dict]] | None = None,
) -> None:
    """Capture resolved chat identity, metadata, and group member rosters before deleting chat rows."""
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
        chat_meta: dict[str, object] = {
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
        if r[2] == "group" and r[8] is not None:
            gjid_int = int(r[8])
            live_members: dict[int, list[dict]] = {}
            c_map = contacts_map or {}
            if "group_participant_user" in tables:
                _snapshot_deleted_group_members(
                    cur,
                    "group_participant_user",
                    "group_jid_row_id = ?",
                    [gjid_int],
                    c_map,
                    live_members,
                )
            elif "group_participants" in tables:
                gp_cols = {
                    c[1] for c in cur.execute("PRAGMA table_info(group_participants)").fetchall()
                }
                g_col = "group_jid_row_id" if "group_jid_row_id" in gp_cols else "gjid"
                _snapshot_deleted_group_members(
                    cur,
                    "group_participants",
                    f"{g_col} = ?",
                    [gjid_int],
                    c_map,
                    live_members,
                )
            combined: list[dict] = []
            seen_m: set[tuple[str, str]] = set()
            for m in live_members.get(gjid_int, []) + (
                deleted_group_members.get(gjid_int, []) if deleted_group_members else []
            ):
                m_key = (str(m.get("jid") or ""), str(m.get("phone") or ""))
                if m_key in seen_m:
                    continue
                seen_m.add(m_key)
                combined.append(m)
            if combined:
                chat_meta["_chat_members_json"] = json.dumps(
                    combined, ensure_ascii=False, separators=(",", ":")
                )
        deleted_chat_meta[int(r[0])] = chat_meta
