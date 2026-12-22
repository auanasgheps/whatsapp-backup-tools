"""Global storage breakdown, media distribution, largest files, and dedup savings."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ..sql_builder import _clean_user_sql
from ._common import (
    APPLE_EPOCH_OFFSET_S,
    format_chat_dist,
    has_archive_copies,
    table_columns,
    table_exists,
)
from ._dialects import (
    ANDROID_MEDIA_CASE,
    ANDROID_MEDIA_TYPES,
    IOS_MEDIA_CASE,
    IOS_MEDIA_TYPES,
    android_archived_predicate,
    android_chat_id_expr,
    android_chat_name_expr,
    android_is_group_expr,
    ios_archived_predicate,
    ios_chat_name_expr,
    ios_is_group_expr,
)


def _query_dedup_savings(archive_db_path: Path) -> dict[str, int]:
    dedup = {
        "logical_bytes": 0,
        "unique_bytes": 0,
        "saved_bytes": 0,
        "unique_files": 0,
        "total_references": 0,
    }
    try:
        arch_conn = sqlite3.connect(str(archive_db_path), timeout=5.0)
        arch_conn.row_factory = sqlite3.Row
        try:
            if table_exists(arch_conn, "files") and table_exists(arch_conn, "archive_copies"):
                f_cols = table_columns(arch_conn, "files")
                if "size" in f_cols:
                    d_row = arch_conn.execute(
                        """
                        SELECT
                            COUNT(*) AS total_refs,
                            COUNT(DISTINCT f.md5) AS unique_files,
                            COALESCE(SUM(f.size), 0) AS logical_bytes
                        FROM archive_copies ac
                        JOIN files f ON f.original_path = ac.original_path
                        """
                    ).fetchone()
                    u_row = arch_conn.execute(
                        """
                        SELECT COALESCE(SUM(sz), 0) AS unique_bytes
                        FROM (SELECT MAX(COALESCE(size, 0)) AS sz FROM files GROUP BY md5)
                        """
                    ).fetchone()
                    logical_b = int(d_row["logical_bytes"] or 0)
                    unique_b = int(u_row["unique_bytes"] or 0)
                    dedup = {
                        "logical_bytes": logical_b,
                        "unique_bytes": unique_b,
                        "saved_bytes": max(0, logical_b - unique_b),
                        "unique_files": int(d_row["unique_files"] or 0),
                        "total_references": int(d_row["total_refs"] or 0),
                    }
        finally:
            arch_conn.close()
    except sqlite3.OperationalError:
        pass
    return dedup


def _query_android_global_storage(
    conn: sqlite3.Connection, include_archived: bool
) -> tuple[
    list[sqlite3.Row], list[sqlite3.Row], list[sqlite3.Row], int, list[sqlite3.Row], int, int | None
]:
    arch_pred = android_archived_predicate(conn, include_archived)
    chat_cols = table_columns(conn, "chat")
    jid_cols = table_columns(conn, "jid")
    is_grp_expr = android_is_group_expr(jid_cols, "c", "j_chat")
    hidden_pred = "COALESCE(c.hidden, 0) = 0" if "hidden" in chat_cols else "1=1"
    mm_cols = table_columns(conn, "message_media") if table_exists(conn, "message_media") else set()
    size_expr = "COALESCE(mm.file_size, 0)" if "file_size" in mm_cols else "0"
    name_expr = android_chat_name_expr()

    type_rows = conn.execute(
        f"""
        SELECT
            {ANDROID_MEDIA_CASE} AS media_type,
            COUNT(*) AS cnt,
            COALESCE(SUM({size_expr}), 0) AS logical_bytes
        FROM message m
        JOIN chat c ON c._id = m.chat_row_id
        JOIN message_media mm ON mm.message_row_id = m._id
        WHERE {hidden_pred} AND {arch_pred}
          AND m.message_type IN {ANDROID_MEDIA_TYPES}
        GROUP BY media_type
        ORDER BY logical_bytes DESC
        """
    ).fetchall()

    def _android_media_dist(order_col: str, extra_pred: str) -> list[sqlite3.Row]:
        return conn.execute(
            f"""
            WITH chat_agg AS (
                SELECT
                    m.chat_row_id,
                    COUNT(*) AS file_count,
                    COALESCE(SUM({size_expr}), 0) AS bytes
                FROM message m
                JOIN chat c ON c._id = m.chat_row_id
                JOIN message_media mm ON mm.message_row_id = m._id
                WHERE {hidden_pred} AND {arch_pred}
                  AND m.message_type IN {ANDROID_MEDIA_TYPES}
                  {extra_pred}
                GROUP BY m.chat_row_id
                ORDER BY {order_col} DESC
                LIMIT 20
            )
            SELECT
                {android_chat_id_expr(is_grp_expr)} AS chat_id,
                CASE WHEN {is_grp_expr} THEN 'group' ELSE 'contact' END AS chat_type,
                {name_expr} AS name,
                ca.file_count,
                ca.bytes
            FROM chat_agg ca
            JOIN chat c ON c._id = ca.chat_row_id
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = c.jid_row_id
            LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id
            LEFT JOIN arch.groups grp ON grp.chat_row_id = CAST(c._id AS TEXT)
            LEFT JOIN arch.contacts con ON con.number = {_clean_user_sql("COALESCE(j_real.user, j_chat.user)")}
            ORDER BY {order_col} DESC
            """
        ).fetchall()

    dist_size_rows = _android_media_dist("bytes", f"AND {size_expr} > 0")
    dist_count_rows = _android_media_dist("file_count", "")
    dist_chat_count_row = conn.execute(
        f"""
        SELECT COUNT(DISTINCT m.chat_row_id) AS cnt
        FROM message m
        JOIN chat c ON c._id = m.chat_row_id
        JOIN message_media mm ON mm.message_row_id = m._id
        WHERE {hidden_pred} AND {arch_pred}
          AND m.message_type IN {ANDROID_MEDIA_TYPES}
        """
    ).fetchone()
    dist_chat_count = int(dist_chat_count_row["cnt"] or 0) if dist_chat_count_row else 0

    media_name_col = "mm.media_name" if "media_name" in mm_cols else "mm.file_path"
    file_rows = conn.execute(
        f"""
        WITH top_files AS (
            SELECT
                m.chat_row_id,
                m._id AS msg_id,
                m.timestamp AS timestamp_ms,
                {ANDROID_MEDIA_CASE} AS media_type,
                COALESCE(NULLIF({media_name_col}, ''), mm.file_path, 'Media #' || m._id) AS filename,
                {size_expr} AS bytes
            FROM message m
            JOIN chat c ON c._id = m.chat_row_id
            JOIN message_media mm ON mm.message_row_id = m._id
            WHERE {hidden_pred} AND {arch_pred} AND {size_expr} > 0
            ORDER BY bytes DESC
            LIMIT 15
        )
        SELECT
            {android_chat_id_expr(is_grp_expr)} AS chat_id,
            CASE WHEN {is_grp_expr} THEN 'group' ELSE 'contact' END AS chat_type,
            {name_expr} AS chat_name,
            tf.msg_id,
            tf.timestamp_ms,
            tf.media_type,
            tf.filename,
            tf.bytes
        FROM top_files tf
        JOIN chat c ON c._id = tf.chat_row_id
        LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
        LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = c.jid_row_id
        LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id
        LEFT JOIN arch.groups grp ON grp.chat_row_id = CAST(c._id AS TEXT)
        LEFT JOIN arch.contacts con ON con.number = {_clean_user_sql("COALESCE(j_real.user, j_chat.user)")}
        ORDER BY tf.bytes DESC
        """
    ).fetchall()

    missing_files = 0
    archived_bytes: int | None = None
    if has_archive_copies(conn) and "file_path" in mm_cols:
        norm_path = "REPLACE(mm.file_path, '\\', '/')"
        path_exists_sql = f"""
            EXISTS (
                SELECT 1 FROM arch.archive_copies ac
                WHERE ac.original_path IN (mm.file_path, {norm_path}, 'WhatsApp/' || {norm_path})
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
                JOIN chat c ON c._id = m.chat_row_id
                LEFT JOIN message_media mm ON mm.message_row_id = m._id
                WHERE {hidden_pred} AND {arch_pred}
                  AND m.message_type IN {ANDROID_MEDIA_TYPES}
            )
            """
        ).fetchone()
        missing_files = int(m_row["missing_files"] or 0)
        archived_bytes = int(m_row["archived_bytes"] or 0)

    return (
        type_rows,
        dist_size_rows,
        dist_count_rows,
        dist_chat_count,
        file_rows,
        missing_files,
        archived_bytes,
    )


def _query_ios_global_storage(
    conn: sqlite3.Connection, include_archived: bool
) -> tuple[
    list[sqlite3.Row], list[sqlite3.Row], list[sqlite3.Row], int, list[sqlite3.Row], int, int | None
]:
    arch_pred = ios_archived_predicate(conn, include_archived)
    cs_cols = table_columns(conn, "ZWACHATSESSION")
    is_grp_expr = ios_is_group_expr(cs_cols)
    mi_cols = table_columns(conn, "ZWAMEDIAITEM") if table_exists(conn, "ZWAMEDIAITEM") else set()
    size_expr = "COALESCE(mi.ZFILESIZE, 0)" if "ZFILESIZE" in mi_cols else "0"
    title_expr = "mi.ZTITLE" if "ZTITLE" in mi_cols else "mi.ZMEDIALOCALPATH"
    ts_expr = f"CAST((m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET_S}) * 1000 AS INTEGER)"
    name_expr = ios_chat_name_expr()

    type_rows = conn.execute(
        f"""
        SELECT
            {IOS_MEDIA_CASE} AS media_type,
            COUNT(*) AS cnt,
            COALESCE(SUM({size_expr}), 0) AS logical_bytes
        FROM ZWAMESSAGE m
        JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
        JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
        WHERE {arch_pred} AND m.ZMESSAGETYPE IN {IOS_MEDIA_TYPES}
        GROUP BY media_type
        ORDER BY logical_bytes DESC
        """
    ).fetchall()

    def _ios_media_dist(order_col: str, extra_pred: str) -> list[sqlite3.Row]:
        return conn.execute(
            f"""
            SELECT
                CAST(cs.Z_PK AS TEXT) AS chat_id,
                CASE WHEN ({is_grp_expr}) THEN 'group' ELSE 'contact' END AS chat_type,
                {name_expr} AS name,
                COUNT(*) AS file_count,
                COALESCE(SUM({size_expr}), 0) AS bytes
            FROM ZWAMESSAGE m
            JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
            JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            LEFT JOIN _ios_contacts ic ON ic.jid = cs.ZCONTACTJID
            WHERE {arch_pred}
              AND m.ZMESSAGETYPE IN {IOS_MEDIA_TYPES}
              {extra_pred}
            GROUP BY cs.Z_PK
            ORDER BY {order_col} DESC
            LIMIT 20
            """
        ).fetchall()

    dist_size_rows = _ios_media_dist("bytes", f"AND {size_expr} > 0")
    dist_count_rows = _ios_media_dist("file_count", "")
    dist_chat_count_row = conn.execute(
        f"""
        SELECT COUNT(DISTINCT m.ZCHATSESSION) AS cnt
        FROM ZWAMESSAGE m
        JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
        JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
        WHERE {arch_pred}
          AND m.ZMESSAGETYPE IN {IOS_MEDIA_TYPES}
        """
    ).fetchone()
    dist_chat_count = int(dist_chat_count_row["cnt"] or 0) if dist_chat_count_row else 0

    file_rows = conn.execute(
        f"""
        SELECT
            CAST(cs.Z_PK AS TEXT) AS chat_id,
            CASE WHEN ({is_grp_expr}) THEN 'group' ELSE 'contact' END AS chat_type,
            {name_expr} AS chat_name,
            m.Z_PK AS msg_id,
            {ts_expr} AS timestamp_ms,
            {IOS_MEDIA_CASE} AS media_type,
            COALESCE(NULLIF({title_expr}, ''), mi.ZMEDIALOCALPATH, 'Media #' || m.Z_PK) AS filename,
            {size_expr} AS bytes
        FROM ZWAMESSAGE m
        JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
        JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
        LEFT JOIN _ios_contacts ic ON ic.jid = cs.ZCONTACTJID
        WHERE {arch_pred} AND {size_expr} > 0
        ORDER BY bytes DESC
        LIMIT 15
        """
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
                        )
                    ) THEN 1 ELSE 0 END AS has_copy
                FROM ZWAMESSAGE m
                JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
                LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
                WHERE {arch_pred}
                  AND m.ZMESSAGETYPE IN {IOS_MEDIA_TYPES}
            )
            """
        ).fetchone()
        missing_files = int(m_row["missing_files"] or 0)
        archived_bytes = int(m_row["archived_bytes"] or 0)

    return (
        type_rows,
        dist_size_rows,
        dist_count_rows,
        dist_chat_count,
        file_rows,
        missing_files,
        archived_bytes,
    )


def query_global_storage(
    ctx: Any, conn: sqlite3.Connection, include_archived: bool
) -> dict[str, Any]:
    """Query Tier 3 global storage breakdown by media type, heaviest chats, files, and dedup savings."""
    if ctx.source_type == "android":
        (
            type_rows,
            dist_size_rows,
            dist_count_rows,
            dist_chat_count,
            file_rows,
            missing_files,
            archived_bytes,
        ) = _query_android_global_storage(conn, include_archived)
    else:
        (
            type_rows,
            dist_size_rows,
            dist_count_rows,
            dist_chat_count,
            file_rows,
            missing_files,
            archived_bytes,
        ) = _query_ios_global_storage(conn, include_archived)

    dedup = _query_dedup_savings(ctx.archive_db_path)
    expected_bytes = sum(int(r["logical_bytes"] or 0) for r in type_rows)
    total_media_count = sum(int(r["cnt"] or 0) for r in type_rows)

    return {
        "by_media_type": [
            {
                "media_type": r["media_type"],
                "count": int(r["cnt"] or 0),
                "logical_bytes": int(r["logical_bytes"] or 0),
            }
            for r in type_rows
        ],
        "heaviest_chats": format_chat_dist(dist_size_rows[:10]),
        "media_distribution": {
            "total_bytes": expected_bytes,
            "total_count": total_media_count,
            "chat_count": dist_chat_count,
            "by_size": format_chat_dist(dist_size_rows),
            "by_count": format_chat_dist(dist_count_rows),
        },
        "heaviest_files": [
            {
                "chat_id": r["chat_id"],
                "chat_type": r["chat_type"],
                "chat_name": r["chat_name"],
                "msg_id": int(r["msg_id"]),
                "timestamp_ms": int(r["timestamp_ms"] or 0),
                "media_type": r["media_type"],
                "filename": r["filename"],
                "bytes": int(r["bytes"] or 0),
            }
            for r in file_rows
        ],
        "dedup": dedup,
        "missing_files": missing_files,
        "archived_bytes": archived_bytes,
        "expected_bytes": expected_bytes,
    }
