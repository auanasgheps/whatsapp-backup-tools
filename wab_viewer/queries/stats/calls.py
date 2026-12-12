"""Call summary statistics queries for Android and iOS."""

from __future__ import annotations

import sqlite3
from typing import Any

from ...db_cache import _find_ios_call_history_db
from ..calls import _resolve_ios_call_schema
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


def _build_ios_call_jid_predicate(schema: dict[str, Any], jids: list[str]) -> tuple[str, list[Any]]:
    """Build a SQL predicate matching `ZWACDCALLEVENT` rows (`cl`) against a list of JIDs."""
    if not jids:
        return "", []
    ph = ",".join("?" for _ in jids)
    branches: list[str] = []
    params: list[Any] = []

    if schema["has_group_jid"]:
        branches.append(f"COALESCE(cl.ZGROUPJIDSTRING, '') IN ({ph})")
        params.extend(jids)

    non_grp_guard = (
        "(cl.ZGROUPJIDSTRING IS NULL OR cl.ZGROUPJIDSTRING = '') AND "
        if schema["has_group_jid"]
        else ""
    )
    dm_branches: list[str] = []
    if schema["has_participants"] and schema["part_fk"] and schema["part_jid_col"]:
        part_fk = schema["part_fk"]
        part_jid_col = schema["part_jid_col"]
        agg_fk_col = schema["agg_fk_col"]
        if part_fk == "Z1PARTICIPANTS" and agg_fk_col:
            fk_match = f"p.{part_fk} = cl.{agg_fk_col}"
        elif agg_fk_col:
            fk_match = f"(p.{part_fk} = cl.{agg_fk_col} OR p.{part_fk} = cl.Z_PK)"
        else:
            fk_match = f"p.{part_fk} = cl.Z_PK"
        dm_branches.append(
            f"EXISTS (SELECT 1 FROM ZWACDCALLEVENTPARTICIPANT p WHERE {fk_match} AND COALESCE(p.{part_jid_col}, '') IN ({ph}))"
        )
        params.extend(jids)
    if schema["has_creator"]:
        dm_branches.append(f"COALESCE(cl.ZGROUPCALLCREATORUSERJIDSTRING, '') IN ({ph})")
        params.extend(jids)

    if dm_branches:
        branches.append(f"({non_grp_guard}({' OR '.join(dm_branches)}))")

    if not branches:
        return "", []
    return " OR ".join(branches), params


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
        schema = _resolve_ios_call_schema(c_conn)
        if schema is None:
            return _empty_calls_summary(False)

        agg_fk_col = schema["agg_fk_col"]
        has_aggregate = schema["has_aggregate"]
        agg_join = (
            f"LEFT JOIN ZWAAGGREGATECALLEVENT agg ON agg.Z_PK = cl.{agg_fk_col}"
            if has_aggregate
            else ""
        )
        dur_expr = "MAX(COALESCE(cl.ZDURATION, 0), 0)" if schema["has_duration"] else "0"
        vid_expr = "COALESCE(agg.ZVIDEO, 0)" if (has_aggregate and schema["has_video_col"]) else "0"
        dur_zero = "COALESCE(cl.ZDURATION, 0) = 0" if schema["has_duration"] else "1=1"
        inc_cond = (
            "COALESCE(agg.ZINCOMING, 0) = 1"
            if (has_aggregate and schema["has_incoming_col"])
            else "1=1"
        )
        if has_aggregate and schema["has_missed_col"]:
            if schema["has_outcome"]:
                missed_flag = (
                    "(COALESCE(agg.ZMISSED, 0) = 1 OR COALESCE(cl.ZOUTCOME, 0) IN (2, 3, 4))"
                )
            else:
                missed_flag = "COALESCE(agg.ZMISSED, 0) = 1"
        elif schema["has_outcome"]:
            missed_flag = (
                "COALESCE(cl.ZOUTCOME, 0) IN (2, 3, 4)"
                if (has_aggregate and schema["has_incoming_col"])
                else "COALESCE(cl.ZOUTCOME, 0) = 4"
            )
        else:
            missed_flag = "0"
        missed_cond = f"{dur_zero} AND {inc_cond} AND {missed_flag}"

        where_sql = ""
        params: list[Any] = []
        if chat_jids is not None:
            if not chat_jids:
                return _empty_calls_summary(True)
            match_sql, match_params = _build_ios_call_jid_predicate(schema, chat_jids)
            if not match_sql:
                return _empty_calls_summary(True)
            where_sql = f"WHERE ({match_sql})"
            params.extend(match_params)
        elif excluded_jids:
            match_sql, match_params = _build_ios_call_jid_predicate(schema, excluded_jids)
            if match_sql:
                where_sql = f"WHERE NOT COALESCE(({match_sql}), 0)"
                params.extend(match_params)

        row = c_conn.execute(
            f"""
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN {vid_expr} = 0 THEN 1 ELSE 0 END), 0) AS voice_count,
                COALESCE(SUM(CASE WHEN {vid_expr} != 0 THEN 1 ELSE 0 END), 0) AS video_count,
                COALESCE(SUM({dur_expr}), 0) AS total_duration_s,
                COALESCE(SUM(CASE WHEN {missed_cond} THEN 1 ELSE 0 END), 0) AS missed_count
            FROM ZWACDCALLEVENT cl
            {agg_join}
            {where_sql}
            """,
            params,
        ).fetchone()
        voice_durs: list[int] = []
        video_durs: list[int] = []
        if (
            chat_jids is not None
            and int(row["total_duration_s"] or 0) > 0
            and schema["has_duration"]
        ):
            dur_where = f"{where_sql} AND {dur_expr} > 0" if where_sql else f"WHERE {dur_expr} > 0"
            for dr in c_conn.execute(
                f"""
                SELECT {vid_expr} AS is_vid, {dur_expr} AS dur
                FROM ZWACDCALLEVENT cl
                {agg_join}
                {dur_where}
                """,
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
    from_me_expr = "COALESCE(cl.from_me, 0)" if "from_me" in cols else "0"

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
            COALESCE(SUM(CASE WHEN {from_me_expr} = 0 AND {dur_expr} = 0 AND {res_expr} IN (2, 4, 5) THEN 1 ELSE 0 END), 0) AS missed_count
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
