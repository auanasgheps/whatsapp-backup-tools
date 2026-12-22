"""Global overview KPIs and active user/contact queries."""

from __future__ import annotations

import sqlite3
from typing import Any

from ..sql_builder import _clean_user_sql
from ._common import APPLE_EPOCH_OFFSET_S, table_columns
from ._dialects import (
    ANDROID_MEDIA_TYPES,
    IOS_MEDIA_TYPES,
    android_archived_predicate,
    android_chat_id_expr,
    android_chat_name_expr,
    android_is_group_expr,
    android_sender_name_expr,
    ios_archived_col_name,
    ios_archived_predicate,
    ios_chat_name_expr,
    ios_is_group_expr,
    ios_sender_jid_expr,
)
from .calls import _query_android_calls_summary, _query_ios_calls_summary


def query_global_overview(
    ctx: Any, conn: sqlite3.Connection, include_archived: bool
) -> dict[str, Any]:
    """Query Tier 1 global KPIs: message counts, chat counts, date span, and call totals."""
    if ctx.source_type == "android":
        arch_pred = android_archived_predicate(conn, include_archived)
        chat_cols = table_columns(conn, "chat")
        jid_cols = table_columns(conn, "jid")
        is_grp_expr = android_is_group_expr(jid_cols, "c", "j_chat")
        arch_col = "COALESCE(c.archived, 0)" if "archived" in chat_cols else "0"
        hidden_pred = "COALESCE(c.hidden, 0) = 0" if "hidden" in chat_cols else "1=1"
        msg_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_messages,
                COALESCE(SUM(CASE WHEN NOT {is_grp_expr} THEN 1 ELSE 0 END), 0) AS dm_messages,
                COALESCE(SUM(CASE WHEN {is_grp_expr} THEN 1 ELSE 0 END), 0) AS group_messages,
                COALESCE(SUM(CASE WHEN m.message_type IN {ANDROID_MEDIA_TYPES} THEN 1 ELSE 0 END), 0) AS media_files,
                MIN(CASE WHEN m.timestamp > 0 THEN m.timestamp END) AS min_ts_ms,
                MAX(m.timestamp) AS max_ts_ms
            FROM message m
            JOIN chat c ON c._id = m.chat_row_id
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            WHERE {hidden_pred} AND {arch_pred} AND m.message_type != 7
            """
        ).fetchone()
        chat_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_chats,
                COALESCE(SUM(CASE WHEN NOT {is_grp_expr} THEN 1 ELSE 0 END), 0) AS dm_chats,
                COALESCE(SUM(CASE WHEN {is_grp_expr} THEN 1 ELSE 0 END), 0) AS group_chats,
                COALESCE(SUM(CASE WHEN {arch_col} != 0 THEN 1 ELSE 0 END), 0) AS archived_chats
            FROM chat c
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            WHERE {hidden_pred} AND {arch_pred}
            """
        ).fetchone()
        calls = _query_android_calls_summary(conn, None, include_archived)
    else:
        arch_pred = ios_archived_predicate(conn, include_archived)
        cs_cols = table_columns(conn, "ZWACHATSESSION")
        arch_col_name = ios_archived_col_name(conn)
        arch_col = f"COALESCE(cs.{arch_col_name}, 0)" if arch_col_name else "0"
        is_grp_expr = ios_is_group_expr(cs_cols)
        msg_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_messages,
                COALESCE(SUM(CASE WHEN NOT ({is_grp_expr}) THEN 1 ELSE 0 END), 0) AS dm_messages,
                COALESCE(SUM(CASE WHEN ({is_grp_expr}) THEN 1 ELSE 0 END), 0) AS group_messages,
                COALESCE(SUM(CASE WHEN m.ZMESSAGETYPE IN {IOS_MEDIA_TYPES} THEN 1 ELSE 0 END), 0) AS media_files,
                CAST(MIN(CASE WHEN m.ZMESSAGEDATE > 0 THEN (m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET_S}) * 1000 END) AS INTEGER) AS min_ts_ms,
                CAST(MAX(CASE WHEN m.ZMESSAGEDATE > 0 THEN (m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET_S}) * 1000 END) AS INTEGER) AS max_ts_ms
            FROM ZWAMESSAGE m
            JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
            WHERE {arch_pred} AND m.ZMESSAGETYPE != 6
            """
        ).fetchone()
        chat_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_chats,
                COALESCE(SUM(CASE WHEN NOT ({is_grp_expr}) THEN 1 ELSE 0 END), 0) AS dm_chats,
                COALESCE(SUM(CASE WHEN ({is_grp_expr}) THEN 1 ELSE 0 END), 0) AS group_chats,
                COALESCE(SUM(CASE WHEN {arch_col} != 0 THEN 1 ELSE 0 END), 0) AS archived_chats
            FROM ZWACHATSESSION cs
            WHERE {arch_pred}
            """
        ).fetchone()
        excluded_jids: list[str] | None = None
        if not include_archived and arch_col_name:
            ident_sel = ", ZCONTACTIDENTIFIER" if "ZCONTACTIDENTIFIER" in cs_cols else ""
            excluded_list: list[str] = []
            for r in conn.execute(
                f"SELECT ZCONTACTJID{ident_sel} FROM ZWACHATSESSION "
                f"WHERE COALESCE({arch_col_name}, 0) != 0"
            ).fetchall():
                for val in r:
                    if val:
                        excluded_list.append(val)
            excluded_jids = excluded_list
        calls = _query_ios_calls_summary(ctx, None, excluded_jids)

    return {
        "total_messages": int(msg_row["total_messages"] or 0),
        "dm_messages": int(msg_row["dm_messages"] or 0),
        "group_messages": int(msg_row["group_messages"] or 0),
        "min_ts_ms": msg_row["min_ts_ms"],
        "max_ts_ms": msg_row["max_ts_ms"],
        "total_chats": int(chat_row["total_chats"] or 0),
        "dm_chats": int(chat_row["dm_chats"] or 0),
        "group_chats": int(chat_row["group_chats"] or 0),
        "archived_chats": int(chat_row["archived_chats"] or 0),
        "media_files": int(msg_row["media_files"] or 0),
        "calls": calls,
    }


def query_global_users(
    ctx: Any, conn: sqlite3.Connection, include_archived: bool
) -> dict[str, Any]:
    """Query Tier 3 cross-group active users (canonical JIDs) and top 1:1 contacts."""
    if ctx.source_type == "android":
        arch_pred = android_archived_predicate(conn, include_archived)
        chat_cols = table_columns(conn, "chat")
        jid_cols = table_columns(conn, "jid")
        is_grp_expr = android_is_group_expr(jid_cols, "c", "j_chat")
        hidden_pred = "COALESCE(c.hidden, 0) = 0" if "hidden" in chat_cols else "1=1"
        sender_expr = android_sender_name_expr()

        group_user_rows = conn.execute(
            f"""
            WITH sg AS (
                SELECT
                    m.sender_jid_row_id,
                    m.chat_row_id,
                    COUNT(*) AS cnt
                FROM message m
                JOIN chat c ON c._id = m.chat_row_id
                LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
                WHERE {is_grp_expr} AND {hidden_pred} AND {arch_pred}
                  AND m.message_type != 7 AND COALESCE(m.from_me, 0) = 0
                  AND m.sender_jid_row_id IS NOT NULL
                GROUP BY m.sender_jid_row_id, m.chat_row_id
            )
            SELECT
                {sender_expr} AS name,
                COALESCE(j2.user, j.user, CAST(sg.sender_jid_row_id AS TEXT)) AS canonical_id,
                COUNT(DISTINCT sg.chat_row_id) AS group_count,
                SUM(sg.cnt) AS message_count
            FROM sg
            LEFT JOIN jid j ON j._id = sg.sender_jid_row_id
            LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = sg.sender_jid_row_id
            LEFT JOIN jid j2 ON j2._id = jm.jid_row_id
            LEFT JOIN _contacts_resolved con_s ON con_s.clean_number = {_clean_user_sql("COALESCE(j2.user, j.user)")}
            GROUP BY canonical_id
            ORDER BY message_count DESC
            LIMIT 15
            """
        ).fetchall()

        dm_rows = conn.execute(
            f"""
            WITH dm_agg AS (
                SELECT
                    m.chat_row_id,
                    COUNT(*) AS cnt,
                    COALESCE(SUM(CASE WHEN m.from_me = 1 THEN 1 ELSE 0 END), 0) AS sent_cnt,
                    COALESCE(SUM(CASE WHEN m.from_me = 0 THEN 1 ELSE 0 END), 0) AS recv_cnt
                FROM message m
                JOIN chat c ON c._id = m.chat_row_id
                LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
                WHERE NOT {is_grp_expr} AND {hidden_pred} AND {arch_pred} AND m.message_type != 7
                GROUP BY m.chat_row_id
            )
            SELECT
                {android_chat_id_expr(is_grp_expr)} AS chat_id,
                MAX({android_chat_name_expr()}) AS name,
                SUM(da.cnt) AS message_count,
                SUM(da.sent_cnt) AS sent_count,
                SUM(da.recv_cnt) AS received_count
            FROM dm_agg da
            JOIN chat c ON c._id = da.chat_row_id
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = c.jid_row_id
            LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id
            LEFT JOIN arch.groups grp ON grp.chat_row_id = CAST(c._id AS TEXT)
            LEFT JOIN arch.contacts con ON con.number = {_clean_user_sql("COALESCE(j_real.user, j_chat.user)")}
            GROUP BY chat_id
            ORDER BY message_count DESC
            LIMIT 15
            """
        ).fetchall()
    else:
        arch_pred = ios_archived_predicate(conn, include_archived)
        cs_cols = table_columns(conn, "ZWACHATSESSION")
        is_grp_expr = ios_is_group_expr(cs_cols)
        sender_jid_expr = ios_sender_jid_expr()
        canonical_sender_expr = f"""
            COALESCE(
                NULLIF(ic.phone_number, ''),
                NULLIF(SUBSTR({sender_jid_expr}, 1, INSTR({sender_jid_expr} || '@', '@') - 1), ''),
                {sender_jid_expr},
                'unknown'
            )
        """
        group_user_rows = conn.execute(
            f"""
            SELECT
                MAX(COALESCE(NULLIF(ic.full_name, ''), NULLIF(ic.phone_number, ''), {sender_jid_expr}, 'Unknown')) AS name,
                {canonical_sender_expr} AS canonical_id,
                COUNT(DISTINCT m.ZCHATSESSION) AS group_count,
                COUNT(*) AS message_count
            FROM ZWAMESSAGE m
            JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
            LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
            LEFT JOIN _ios_contacts ic ON ic.jid = {sender_jid_expr}
            WHERE ({is_grp_expr}) AND {arch_pred} AND m.ZMESSAGETYPE != 6
              AND COALESCE(m.ZISFROMME, 0) = 0
              AND ({sender_jid_expr} IS NOT NULL)
            GROUP BY canonical_id
            ORDER BY message_count DESC
            LIMIT 15
            """
        ).fetchall()

        dm_rows = conn.execute(
            f"""
            SELECT
                CAST(cs.Z_PK AS TEXT) AS chat_id,
                {ios_chat_name_expr()} AS name,
                COUNT(*) AS message_count,
                COALESCE(SUM(CASE WHEN m.ZISFROMME = 1 THEN 1 ELSE 0 END), 0) AS sent_count,
                COALESCE(SUM(CASE WHEN m.ZISFROMME = 0 THEN 1 ELSE 0 END), 0) AS received_count
            FROM ZWAMESSAGE m
            JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
            LEFT JOIN _ios_contacts ic ON ic.jid = cs.ZCONTACTJID
            WHERE NOT ({is_grp_expr}) AND {arch_pred} AND m.ZMESSAGETYPE != 6
            GROUP BY cs.Z_PK
            ORDER BY message_count DESC
            LIMIT 15
            """
        ).fetchall()

    return {
        "most_active_group_users": [
            {
                "name": r["name"],
                "canonical_id": r["canonical_id"],
                "group_count": int(r["group_count"] or 0),
                "message_count": int(r["message_count"] or 0),
            }
            for r in group_user_rows
        ],
        "most_active_contacts": [
            {
                "chat_id": r["chat_id"],
                "name": r["name"],
                "message_count": int(r["message_count"] or 0),
                "sent_count": int(r["sent_count"] or 0),
                "received_count": int(r["received_count"] or 0),
            }
            for r in dm_rows
        ],
    }
