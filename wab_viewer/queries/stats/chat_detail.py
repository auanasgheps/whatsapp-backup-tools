"""Per-chat timeline (monthly, heatmap, streaks, starters) and storage queries."""

from __future__ import annotations

import sqlite3
from typing import Any

from ..sql_builder import (
    _android_original_path_variants,
    _clean_user_sql,
    _ios_chat_filter,
    _resolve_android_chat_filter,
    _resolve_android_chat_row_ids,
)
from ._common import (
    APPLE_EPOCH_OFFSET_S,
    CONVERSATION_GAP_MS,
    build_chat_storage_result,
    compute_heatmap,
    compute_streak_and_peak,
    has_archive_copies,
    table_columns,
    table_exists,
)
from ._dialects import (
    ANDROID_MEDIA_CASE,
    ANDROID_MEDIA_TYPES,
    IOS_MEDIA_CASE,
    IOS_MEDIA_TYPES,
    android_sender_name_expr,
    ios_sender_jid_expr,
)


def query_chat_timeline(
    ctx: Any, conn: sqlite3.Connection, chat_id: str, chat_type: str
) -> dict[str, Any]:
    """Query Tier 2 per-chat timeline: monthly buckets, 7x24 heatmap, streaks, peak day, starters."""
    if ctx.source_type == "android":
        row_ids = _resolve_android_chat_row_ids(
            conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
        )
        chat_pred, chat_params = _resolve_android_chat_filter(
            conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
        )
        if not row_ids:
            return {
                "monthly": [],
                "heatmap": [[0] * 24 for _ in range(7)],
                "longest_streak_days": 0,
                "peak_day": None,
                "starters": None,
            }
        ts_sec_expr = "m.timestamp / 1000"
        ts_ms_col = "m.timestamp"
        from_me_col = "m.from_me"
        where_base = f"{chat_pred} AND m.timestamp > 0 AND m.message_type != 7"
        table_from = "message m"
    else:
        chat_pred, chat_params = _ios_chat_filter(chat_id)
        ts_sec_expr = f"(m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET_S})"
        ts_ms_col = f"CAST(({ts_sec_expr}) * 1000 AS INTEGER)"
        from_me_col = "m.ZISFROMME"
        where_base = f"{chat_pred} AND m.ZMESSAGEDATE > 0 AND m.ZMESSAGETYPE != 6"
        table_from = "ZWAMESSAGE m"

    monthly_rows = conn.execute(
        f"""
        SELECT strftime('%Y-%m', {ts_sec_expr}, 'unixepoch', 'localtime') AS ym, COUNT(*) AS cnt
        FROM {table_from}
        WHERE {where_base}
        GROUP BY ym
        ORDER BY ym ASC
        """,
        chat_params,
    ).fetchall()

    hm_rows = conn.execute(
        f"""
        SELECT
            CAST(strftime('%w', {ts_sec_expr}, 'unixepoch', 'localtime') AS INTEGER) AS dow,
            CAST(strftime('%H', {ts_sec_expr}, 'unixepoch', 'localtime') AS INTEGER) AS hr,
            COUNT(*) AS cnt
        FROM {table_from}
        WHERE {where_base}
        GROUP BY dow, hr
        """,
        chat_params,
    ).fetchall()

    day_rows = conn.execute(
        f"""
        SELECT date({ts_sec_expr}, 'unixepoch', 'localtime') AS d, COUNT(*) AS cnt
        FROM {table_from}
        WHERE {where_base}
        GROUP BY d
        ORDER BY d ASC
        """,
        chat_params,
    ).fetchall()

    longest_streak, peak_day = compute_streak_and_peak(
        [(r["d"], int(r["cnt"])) for r in day_rows if r["d"]]
    )

    starters = None
    if chat_type == "contact":
        ts_rows = conn.execute(
            f"""
            SELECT {ts_ms_col} AS ts_ms, {from_me_col} AS from_me
            FROM {table_from}
            WHERE {where_base}
            ORDER BY ts_ms ASC
            """,
            chat_params,
        ).fetchall()
        you_starts = 0
        them_starts = 0
        prev_ts: int | None = None
        for r in ts_rows:
            ts = int(r["ts_ms"] or 0)
            if prev_ts is None or (ts - prev_ts) >= CONVERSATION_GAP_MS:
                if r["from_me"] == 1:
                    you_starts += 1
                else:
                    them_starts += 1
            prev_ts = ts
        starters = {"you_starts": you_starts, "them_starts": them_starts, "gap_hours": 6}

    return {
        "monthly": [{"month": r["ym"], "count": int(r["cnt"])} for r in monthly_rows if r["ym"]],
        "heatmap": compute_heatmap(hm_rows),
        "longest_streak_days": longest_streak,
        "peak_day": peak_day,
        "starters": starters,
    }


def _empty_chat_storage() -> dict[str, Any]:
    return {
        "total_bytes": 0,
        "expected_bytes": 0,
        "archived_bytes": None,
        "total_files": 0,
        "missing_files": 0,
        "by_media_type": [],
        "top_contributors": [],
    }


def _query_android_chat_storage(
    ctx: Any, conn: sqlite3.Connection, chat_id: str, chat_type: str
) -> dict[str, Any]:
    row_ids = _resolve_android_chat_row_ids(
        conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
    )
    chat_pred, chat_params = _resolve_android_chat_filter(
        conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
    )
    if not row_ids or not table_exists(conn, "message_media"):
        return _empty_chat_storage()

    mm_cols = table_columns(conn, "message_media")
    size_expr = "COALESCE(mm.file_size, 0)" if "file_size" in mm_cols else "0"
    type_rows = conn.execute(
        f"""
        SELECT {ANDROID_MEDIA_CASE} AS media_type, COUNT(*) AS cnt, COALESCE(SUM({size_expr}), 0) AS bytes
        FROM message m
        JOIN message_media mm ON mm.message_row_id = m._id
        WHERE {chat_pred} AND m.message_type IN {ANDROID_MEDIA_TYPES}
        GROUP BY media_type
        ORDER BY bytes DESC
        """,
        chat_params,
    ).fetchall()

    missing_files = 0
    archived_bytes: int | None = None
    if has_archive_copies(conn) and "file_path" in mm_cols:
        path_exists_sql = f"""
            EXISTS (
                SELECT 1 FROM arch.archive_copies ac
                WHERE ac.original_path IN ({_android_original_path_variants("mm.file_path")})
                  AND ac.archive_path IS NOT NULL AND ac.archive_path != ''
            )
        """
        m_row = conn.execute(
            f"""
            SELECT
                COALESCE(SUM(CASE WHEN has_copy = 0 THEN 1 ELSE 0 END), 0) AS missing_files,
                COALESCE(SUM(CASE WHEN has_copy = 1 THEN sz ELSE 0 END), 0) AS archived_bytes
            FROM (
                SELECT
                    {size_expr} AS sz,
                    CASE WHEN (
                        mm.file_path IS NOT NULL
                        AND mm.file_path != ''
                        AND {path_exists_sql}
                    ) THEN 1 ELSE 0 END AS has_copy
                FROM message m
                JOIN message_media mm ON mm.message_row_id = m._id
                WHERE {chat_pred} AND m.message_type IN {ANDROID_MEDIA_TYPES}
            )
            """,
            chat_params,
        ).fetchone()
        missing_files = int(m_row["missing_files"] or 0)
        archived_bytes = int(m_row["archived_bytes"] or 0)

    top_contributors: list[dict[str, Any]] = []
    if chat_type == "group":
        sender_expr = android_sender_name_expr()
        contrib_rows = conn.execute(
            f"""
            SELECT
                CASE WHEN m.from_me = 1 THEN 'You' ELSE {sender_expr} END AS name,
                COUNT(*) AS file_count,
                COALESCE(SUM({size_expr}), 0) AS bytes
            FROM message m
            JOIN message_media mm ON mm.message_row_id = m._id
            LEFT JOIN jid j ON j._id = m.sender_jid_row_id
            LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = m.sender_jid_row_id
            LEFT JOIN jid j2 ON j2._id = jm.jid_row_id
            LEFT JOIN _contacts_resolved con_s ON con_s.clean_number = {_clean_user_sql("COALESCE(j2.user, j.user)")}
            WHERE {chat_pred} AND m.message_type IN {ANDROID_MEDIA_TYPES}
            GROUP BY CASE WHEN m.from_me = 1 THEN '__me__' ELSE COALESCE(j2.user, j.user, CAST(m.sender_jid_row_id AS TEXT)) END
            ORDER BY bytes DESC
            LIMIT 10
            """,
            chat_params,
        ).fetchall()
        top_contributors = [
            {
                "name": r["name"],
                "file_count": int(r["file_count"] or 0),
                "bytes": int(r["bytes"] or 0),
            }
            for r in contrib_rows
        ]

    return build_chat_storage_result(type_rows, missing_files, archived_bytes, top_contributors)


def _query_ios_chat_storage(
    conn: sqlite3.Connection, chat_id: str, chat_type: str
) -> dict[str, Any]:
    chat_pred, chat_params = _ios_chat_filter(chat_id)
    if not table_exists(conn, "ZWAMEDIAITEM"):
        return _empty_chat_storage()

    mi_cols = table_columns(conn, "ZWAMEDIAITEM")
    size_expr = "COALESCE(mi.ZFILESIZE, 0)" if "ZFILESIZE" in mi_cols else "0"
    type_rows = conn.execute(
        f"""
        SELECT {IOS_MEDIA_CASE} AS media_type, COUNT(*) AS cnt, COALESCE(SUM({size_expr}), 0) AS bytes
        FROM ZWAMESSAGE m
        JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
        WHERE {chat_pred} AND m.ZMESSAGETYPE IN {IOS_MEDIA_TYPES}
        GROUP BY media_type
        ORDER BY bytes DESC
        """,
        chat_params,
    ).fetchall()

    missing_files = 0
    archived_bytes: int | None = None
    if has_archive_copies(conn) and "ZMEDIALOCALPATH" in mi_cols:
        m_row = conn.execute(
            f"""
            SELECT
                COALESCE(SUM(CASE WHEN has_copy = 0 THEN 1 ELSE 0 END), 0) AS missing_files,
                COALESCE(SUM(CASE WHEN has_copy = 1 THEN sz ELSE 0 END), 0) AS archived_bytes
            FROM (
                SELECT
                    {size_expr} AS sz,
                    CASE WHEN (
                        mi.ZMEDIALOCALPATH IS NOT NULL
                        AND mi.ZMEDIALOCALPATH != ''
                        AND EXISTS (
                            SELECT 1 FROM arch.archive_copies ac
                            WHERE ac.original_path = 'Message/' || mi.ZMEDIALOCALPATH
                              AND ac.archive_path IS NOT NULL AND ac.archive_path != ''
                        )
                    ) THEN 1 ELSE 0 END AS has_copy
                FROM ZWAMESSAGE m
                JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
                WHERE {chat_pred} AND m.ZMESSAGETYPE IN {IOS_MEDIA_TYPES}
            )
            """,
            chat_params,
        ).fetchone()
        missing_files = int(m_row["missing_files"] or 0)
        archived_bytes = int(m_row["archived_bytes"] or 0)

    top_contributors: list[dict[str, Any]] = []
    if chat_type == "group":
        sender_jid = ios_sender_jid_expr()
        gm_cols = (
            table_columns(conn, "ZWAGROUPMEMBER") if table_exists(conn, "ZWAGROUPMEMBER") else set()
        )
        gm_name_arm = "NULLIF(gm.ZCONTACTNAME, '')," if "ZCONTACTNAME" in gm_cols else ""
        contrib_rows = conn.execute(
            f"""
            SELECT
                CASE
                    WHEN m.ZISFROMME = 1 THEN 'You'
                    ELSE COALESCE(NULLIF(ic.full_name, ''), NULLIF(ic.phone_number, ''), {gm_name_arm} gm.ZMEMBERJID, m.ZFROMJID, 'Unknown')
                END AS name,
                COUNT(*) AS file_count,
                COALESCE(SUM({size_expr}), 0) AS bytes
            FROM ZWAMESSAGE m
            JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
            LEFT JOIN _ios_contacts ic ON ic.jid = {sender_jid}
            WHERE {chat_pred} AND m.ZMESSAGETYPE IN {IOS_MEDIA_TYPES}
            GROUP BY CASE
                WHEN m.ZISFROMME = 1 THEN '__me__'
                ELSE COALESCE(
                    NULLIF(ic.phone_number, ''),
                    NULLIF(SUBSTR({sender_jid}, 1, INSTR({sender_jid} || '@', '@') - 1), ''),
                    COALESCE(gm.ZMEMBERJID, m.ZFROMJID, 'unknown')
                )
            END
            ORDER BY bytes DESC
            LIMIT 10
            """,
            chat_params,
        ).fetchall()
        top_contributors = [
            {
                "name": r["name"],
                "file_count": int(r["file_count"] or 0),
                "bytes": int(r["bytes"] or 0),
            }
            for r in contrib_rows
        ]

    return build_chat_storage_result(type_rows, missing_files, archived_bytes, top_contributors)


def query_chat_storage(
    ctx: Any, conn: sqlite3.Connection, chat_id: str, chat_type: str
) -> dict[str, Any]:
    """Query Tier 3 per-chat storage breakdown by media type and top group contributors."""
    if ctx.source_type == "android":
        return _query_android_chat_storage(ctx, conn, chat_id, chat_type)
    return _query_ios_chat_storage(conn, chat_id, chat_type)
