"""Global statistics query for chats stored in preserved_messages.db."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from ..sql_builder import _clean_user_sql
from ._common import table_columns, table_exists
from ._dialects import (
    android_chat_id_expr,
    android_is_group_expr,
    ios_archived_col_name,
    ios_is_group_expr,
)

if TYPE_CHECKING:
    from ...context import ViewerContext


def _load_archive_name_maps(
    archive_conn: sqlite3.Connection,
) -> tuple[dict[str, str], dict[str, str]]:
    """Batch-load group and contact display names from the archive database."""
    group_names: dict[str, str] = {}
    if table_exists(archive_conn, "groups"):
        for row in archive_conn.execute(
            "SELECT chat_row_id, subject, folder FROM groups"
        ).fetchall():
            name = (row["subject"] or "").strip() or (row["folder"] or "").strip()
            if name:
                group_names[str(row["chat_row_id"])] = name

    contact_names: dict[str, str] = {}
    if table_exists(archive_conn, "contacts"):
        for row in archive_conn.execute(
            "SELECT number, display_name, folder FROM contacts"
        ).fetchall():
            name = (row["display_name"] or "").strip() or (row["folder"] or "").strip()
            if name:
                contact_names[str(row["number"])] = name

    return group_names, contact_names


def _load_live_chat_maps(
    ctx: ViewerContext, conn: sqlite3.Connection | None
) -> tuple[dict[tuple[str, str], bool], dict[tuple[str, str], str]]:
    """Batch-load live archived status and fallback display names from the WhatsApp DB."""
    live_archived: dict[tuple[str, str], bool] = {}
    live_names: dict[tuple[str, str], str] = {}
    if conn is None or ctx.source_type is None:
        return live_archived, live_names

    if ctx.source_type == "android":
        chat_cols = table_columns(conn, "chat")
        jid_cols = table_columns(conn, "jid")
        is_grp_expr = android_is_group_expr(jid_cols, "c", "j_chat")
        arch_expr = "COALESCE(c.archived, 0)" if "archived" in chat_cols else "0"
        clean_num = _clean_user_sql("COALESCE(j_real.user, j_chat.user)")
        rows = conn.execute(
            f"""
            SELECT
                {android_chat_id_expr(is_grp_expr)} AS chat_id,
                CASE WHEN {is_grp_expr} THEN 'group' ELSE 'contact' END AS chat_type,
                {arch_expr} AS is_archived,
                COALESCE(
                    NULLIF(c.subject, ''),
                    NULLIF(con_s.display_name, ''),
                    NULLIF(con_s.folder, '')
                ) AS live_name
            FROM chat c
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = c.jid_row_id
            LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id
            LEFT JOIN _contacts_resolved con_s ON con_s.clean_number = {clean_num}
            """
        ).fetchall()
    else:
        cs_cols = table_columns(conn, "ZWACHATSESSION")
        arch_col = ios_archived_col_name(conn)
        arch_expr = f"COALESCE(cs.{arch_col}, 0)" if arch_col else "0"
        is_grp_expr = ios_is_group_expr(cs_cols)
        rows = conn.execute(
            f"""
            SELECT
                CAST(cs.Z_PK AS TEXT) AS chat_id,
                CASE WHEN ({is_grp_expr}) THEN 'group' ELSE 'contact' END AS chat_type,
                {arch_expr} AS is_archived,
                COALESCE(NULLIF(cs.ZPARTNERNAME, ''), NULLIF(ic.full_name, '')) AS live_name
            FROM ZWACHATSESSION cs
            LEFT JOIN _ios_contacts ic ON ic.jid = cs.ZCONTACTJID
            """
        ).fetchall()

    for row in rows:
        key = (str(row["chat_id"]), str(row["chat_type"]))
        live_archived[key] = live_archived.get(key, False) or bool(row["is_archived"])
        live_name = (row["live_name"] or "").strip()
        if live_name and key not in live_names:
            live_names[key] = live_name

    return live_archived, live_names


def _resolve_chat_name(
    chat_id: str,
    chat_type: str,
    subject: str | None,
    group_names: dict[str, str],
    contact_names: dict[str, str],
    live_names: dict[tuple[str, str], str],
) -> str:
    """Resolve a human-readable display name for a preserved chat."""
    if chat_type == "group":
        if chat_id in group_names:
            return group_names[chat_id]
        if (chat_id, chat_type) in live_names:
            return live_names[(chat_id, chat_type)]
        if subject and subject.strip():
            return subject.strip()
        return chat_id

    if chat_id in contact_names:
        return contact_names[chat_id]
    if (chat_id, chat_type) in live_names:
        return live_names[(chat_id, chat_type)]
    if chat_id == "0":
        return "WhatsApp"
    return chat_id if chat_id.startswith("+") else f"+{chat_id}"


def query_global_preserved(
    ctx: ViewerContext, conn: sqlite3.Connection | None, include_archived: bool
) -> dict[str, Any]:
    """Query all chats that have preserved messages from `preserved_chats`."""
    pres_conn = ctx.get_preserved()
    if pres_conn is None or not table_exists(pres_conn, "preserved_chats"):
        return {
            "available": False,
            "total_chats": 0,
            "total_messages": 0,
            "chats": [],
        }

    pres_cols = table_columns(pres_conn, "preserved_chats")
    select_cols = ["chat_id", "chat_type", "msg_count", "newest_ts"]
    if "subject" in pres_cols:
        select_cols.append("subject")
    if "oldest_ts" in pres_cols:
        select_cols.append("oldest_ts")
    if "is_archived" in pres_cols:
        select_cols.append("is_archived")

    rows = pres_conn.execute(
        f"""
        SELECT {", ".join(select_cols)}
        FROM preserved_chats
        WHERE COALESCE(msg_count, 0) > 0
        ORDER BY msg_count DESC, newest_ts DESC
        """
    ).fetchall()

    group_names, contact_names = _load_archive_name_maps(ctx.get_archive())
    live_archived, live_names = _load_live_chat_maps(ctx, conn)

    chats: list[dict[str, Any]] = []
    total_messages = 0
    for row in rows:
        chat_id = str(row["chat_id"])
        chat_type = str(row["chat_type"])
        pres_archived = bool(row["is_archived"]) if "is_archived" in pres_cols else False
        is_archived = live_archived.get((chat_id, chat_type), pres_archived)
        if not include_archived and is_archived:
            continue

        msg_count = int(row["msg_count"] or 0)
        subject = row["subject"] if "subject" in pres_cols else None
        oldest_ts = row["oldest_ts"] if "oldest_ts" in pres_cols else None
        newest_ts = row["newest_ts"]

        total_messages += msg_count
        chats.append(
            {
                "chat_id": chat_id,
                "chat_type": chat_type,
                "name": _resolve_chat_name(
                    chat_id, chat_type, subject, group_names, contact_names, live_names
                ),
                "msg_count": msg_count,
                "oldest_ts_ms": int(oldest_ts) if oldest_ts is not None else None,
                "newest_ts_ms": int(newest_ts) if newest_ts is not None else None,
                "is_archived": is_archived,
            }
        )

    return {
        "available": True,
        "total_chats": len(chats),
        "total_messages": total_messages,
        "chats": chats,
    }
