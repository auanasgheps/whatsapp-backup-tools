"""Call summary statistics queries for Android and iOS."""

from __future__ import annotations

import sqlite3
from typing import Any

from ...db_cache import _find_ios_call_history_db
from ._common import duration_summary, table_columns, table_exists


def _empty_calls_summary(available: bool) -> dict[str, Any]:
    return {
        "available": available,
        "total": 0,
        "voice_count": 0,
        "video_count": 0,
        "total_duration_s": 0,
        "missed_count": 0,
        "voice_duration_s": 0,
        "voice_avg_s": 0,
        "voice_median_s": 0,
        "video_duration_s": 0,
        "video_avg_s": 0,
        "video_median_s": 0,
    }


def _finalize_calls_summary(
    row: sqlite3.Row,
    voice_durs: list[int],
    video_durs: list[int],
) -> dict[str, Any]:
    vs = duration_summary(voice_durs)
    vds = duration_summary(video_durs)
    return {
        "available": True,
        "total": int(row["total"] or 0),
        "voice_count": int(row["voice_count"] or 0),
        "video_count": int(row["video_count"] or 0),
        "total_duration_s": int(row["total_duration_s"] or 0),
        "missed_count": int(row["missed_count"] or 0),
        "voice_duration_s": vs["duration_s"],
        "voice_avg_s": vs["avg_s"],
        "voice_median_s": vs["median_s"],
        "video_duration_s": vds["duration_s"],
        "video_avg_s": vds["avg_s"],
        "video_median_s": vds["median_s"],
    }


def _query_ios_calls_summary(
    ctx: Any, chat_jids: list[str] | None, excluded_jids: list[str] | None
) -> dict[str, Any]:
    """Query global or per-chat call summary from CallHistory.sqlite if available."""
    if not ctx.wa_db_path:
        return _empty_calls_summary(False)
    call_db = _find_ios_call_history_db(ctx.wa_db_path, ctx.output_root)
    if not call_db:
        return _empty_calls_summary(False)

    c_conn = sqlite3.connect(f"file:{call_db.resolve().as_posix()}?mode=ro", uri=True)
    c_conn.row_factory = sqlite3.Row
    try:
        if not table_exists(c_conn, "ZWAAGGREGATECALLEVENT"):
            return _empty_calls_summary(False)
        cols = table_columns(c_conn, "ZWAAGGREGATECALLEVENT")
        dur_expr = "COALESCE(ZTOTALDURATION, 0)" if "ZTOTALDURATION" in cols else "0"
        vid_expr = "COALESCE(ZISVIDEO, 0)" if "ZISVIDEO" in cols else "0"
        out_expr = "COALESCE(ZOUTCOME, 0)" if "ZOUTCOME" in cols else "0"

        where_sql = ""
        params: list[Any] = []
        if chat_jids is not None:
            if not chat_jids or "ZADDRESS" not in cols:
                return _empty_calls_summary(True)
            placeholders = ",".join("?" for _ in chat_jids)
            where_sql = f"WHERE ZADDRESS IN ({placeholders})"
            params.extend(chat_jids)
        elif excluded_jids and "ZADDRESS" in cols:
            placeholders = ",".join("?" for _ in excluded_jids)
            where_sql = f"WHERE (ZADDRESS IS NULL OR ZADDRESS NOT IN ({placeholders}))"
            params.extend(excluded_jids)

        row = c_conn.execute(
            f"""
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN {vid_expr} = 0 THEN 1 ELSE 0 END), 0) AS voice_count,
                COALESCE(SUM(CASE WHEN {vid_expr} != 0 THEN 1 ELSE 0 END), 0) AS video_count,
                COALESCE(SUM({dur_expr}), 0) AS total_duration_s,
                COALESCE(SUM(CASE WHEN {out_expr} IN (1, 3, 4) THEN 1 ELSE 0 END), 0) AS missed_count
            FROM ZWAAGGREGATECALLEVENT
            {where_sql}
            """,
            params,
        ).fetchone()
        voice_durs: list[int] = []
        video_durs: list[int] = []
        if (
            chat_jids is not None
            and int(row["total_duration_s"] or 0) > 0
            and "ZTOTALDURATION" in cols
        ):
            dur_where = f"{where_sql} AND {dur_expr} > 0" if where_sql else f"WHERE {dur_expr} > 0"
            for dr in c_conn.execute(
                f"SELECT {vid_expr} AS is_vid, {dur_expr} AS dur FROM ZWAAGGREGATECALLEVENT {dur_where}",
                params,
            ).fetchall():
                if int(dr["is_vid"] or 0) == 0:
                    voice_durs.append(int(dr["dur"]))
                else:
                    video_durs.append(int(dr["dur"]))
        return _finalize_calls_summary(row, voice_durs, video_durs)
    except sqlite3.OperationalError:
        return _empty_calls_summary(False)
    finally:
        c_conn.close()


def _query_android_calls_summary(
    conn: sqlite3.Connection, chat_row_ids: list[int] | None, include_archived: bool
) -> dict[str, Any]:
    """Query global or per-chat call summary from Android call_log table."""
    if not table_exists(conn, "call_log"):
        return _empty_calls_summary(False)
    cols = table_columns(conn, "call_log")
    vid_expr = "COALESCE(cl.video_call, 0)" if "video_call" in cols else "0"
    dur_expr = "COALESCE(cl.duration, 0)" if "duration" in cols else "0"
    res_expr = "COALESCE(cl.call_result, 0)" if "call_result" in cols else "0"

    where_sql = ""
    params: list[Any] = []
    if chat_row_ids is not None:
        if not chat_row_ids or "jid_row_id" not in cols:
            return _empty_calls_summary(True)
        placeholders = ",".join("?" for _ in chat_row_ids)
        where_sql = f"""
            WHERE cl.jid_row_id IN (
                SELECT c.jid_row_id FROM chat c WHERE c._id IN ({placeholders})
            )
        """
        params.extend(chat_row_ids)
    elif (
        not include_archived and "jid_row_id" in cols and "archived" in table_columns(conn, "chat")
    ):
        where_sql = """
            WHERE (
                cl.jid_row_id IS NULL
                OR cl.jid_row_id NOT IN (
                    SELECT c.jid_row_id FROM chat c
                    WHERE COALESCE(c.archived, 0) != 0 AND c.jid_row_id IS NOT NULL
                )
            )
        """

    row = conn.execute(
        f"""
        SELECT
            COUNT(*) AS total,
            COALESCE(SUM(CASE WHEN {vid_expr} = 0 THEN 1 ELSE 0 END), 0) AS voice_count,
            COALESCE(SUM(CASE WHEN {vid_expr} != 0 THEN 1 ELSE 0 END), 0) AS video_count,
            COALESCE(SUM({dur_expr}), 0) AS total_duration_s,
            COALESCE(SUM(CASE WHEN {res_expr} IN (2, 4) THEN 1 ELSE 0 END), 0) AS missed_count
        FROM call_log cl
        {where_sql}
        """,
        params,
    ).fetchone()
    voice_durs: list[int] = []
    video_durs: list[int] = []
    if chat_row_ids is not None and int(row["total_duration_s"] or 0) > 0 and "duration" in cols:
        dur_where = f"{where_sql} AND {dur_expr} > 0" if where_sql else f"WHERE {dur_expr} > 0"
        for dr in conn.execute(
            f"SELECT {vid_expr} AS is_vid, {dur_expr} AS dur FROM call_log cl {dur_where}",
            params,
        ).fetchall():
            if int(dr["is_vid"] or 0) == 0:
                voice_durs.append(int(dr["dur"]))
            else:
                video_durs.append(int(dr["dur"]))
    return _finalize_calls_summary(row, voice_durs, video_durs)
