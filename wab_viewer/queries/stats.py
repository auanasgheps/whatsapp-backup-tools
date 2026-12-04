"""Cross-platform statistics SQL queries for Global and Per-Chat dashboards."""

from __future__ import annotations

import sqlite3
import statistics
from datetime import datetime
from typing import Any

from ..db_cache import _find_ios_call_history_db
from .communities import _get_community_graph
from .group_members import _group_members_android, _group_members_ios
from .sql_builder import (
    _clean_user_sql,
    _ios_chat_filter,
    _resolve_android_chat_filter,
    _resolve_android_chat_row_ids,
)

_APPLE_EPOCH_OFFSET_S = 978307200
_CONVERSATION_GAP_MS = 6 * 3600 * 1000  # 6 hours

_ANDROID_MEDIA_CASE = """
CASE
    WHEN m.message_type = 15 THEN 'deleted'
    WHEN m.message_type IN (42, 43, 82, 83) THEN 'view_once'
    WHEN m.message_type = 1 THEN 'image'
    WHEN m.message_type = 3 THEN 'video'
    WHEN m.message_type = 2 THEN 'audio'
    WHEN m.message_type = 9 THEN 'document'
    WHEN m.message_type = 20 THEN 'sticker'
    WHEN m.message_type = 13 THEN 'gif'
    WHEN m.message_type IN (5, 16) THEN 'location'
    WHEN m.message_type = 4 THEN 'vcard'
    WHEN m.message_type = 66 THEN 'poll'
    ELSE 'text'
END
"""

_IOS_MEDIA_CASE = """
CASE
    WHEN m.ZMESSAGETYPE = 14 THEN 'deleted'
    WHEN m.ZMESSAGETYPE IN (38, 39) THEN 'view_once'
    WHEN m.ZMESSAGETYPE = 1 THEN 'image'
    WHEN m.ZMESSAGETYPE = 2 THEN 'video'
    WHEN m.ZMESSAGETYPE = 3 THEN 'audio'
    WHEN m.ZMESSAGETYPE = 8 THEN 'document'
    WHEN m.ZMESSAGETYPE = 15 THEN 'sticker'
    WHEN m.ZMESSAGETYPE = 11 THEN 'gif'
    WHEN m.ZMESSAGETYPE IN (5, 16) THEN 'location'
    WHEN m.ZMESSAGETYPE = 4 THEN 'vcard'
    WHEN m.ZMESSAGETYPE = 46 THEN 'poll'
    ELSE 'text'
END
"""


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _compute_streak_and_peak(
    day_counts: list[tuple[str, int]],
) -> tuple[int, dict[str, Any] | None]:
    """Compute longest consecutive daily streak and single busiest day from sorted (YYYY-MM-DD, count) rows."""
    if not day_counts:
        return 0, None
    best_streak = 0
    cur_streak = 0
    prev_ord: int | None = None
    peak_day: str = day_counts[0][0]
    peak_cnt: int = -1

    for day_str, cnt in day_counts:
        if cnt > peak_cnt:
            peak_cnt = cnt
            peak_day = day_str
        try:
            d_ord = datetime.strptime(day_str, "%Y-%m-%d").date().toordinal()
        except ValueError:
            continue
        if prev_ord is not None and d_ord == prev_ord + 1:
            cur_streak += 1
        else:
            cur_streak = 1
        if cur_streak > best_streak:
            best_streak = cur_streak
        prev_ord = d_ord

    return best_streak, {"date": peak_day, "count": peak_cnt}


def _compute_heatmap(rows: list[sqlite3.Row]) -> list[list[int]]:
    """Build a 7x24 matrix [Mon=0..Sun=6][0..23] from (dow_sun0, hour, cnt) rows."""
    grid = [[0] * 24 for _ in range(7)]
    for r in rows:
        sun0 = int(r["dow"])
        mon0 = (sun0 - 1) % 7
        hr = int(r["hr"])
        if 0 <= mon0 < 7 and 0 <= hr < 24:
            grid[mon0][hr] += int(r["cnt"])
    return grid


def _count_words(text: str | None) -> int:
    if not text:
        return 0
    return len(text.split())


def _duration_summary(durs: list[int]) -> dict[str, int]:
    return {
        "duration_s": sum(durs),
        "avg_s": round(sum(durs) / len(durs)) if durs else 0,
        "median_s": round(statistics.median(durs)) if durs else 0,
    }


def _query_ios_calls_summary(
    ctx: Any, chat_jids: list[str] | None, excluded_jids: list[str] | None
) -> dict[str, Any]:
    """Query global or per-chat call summary from CallHistory.sqlite if available."""
    empty = {
        "available": False,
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
    if not ctx.wa_db_path:
        return empty
    call_db = _find_ios_call_history_db(ctx.wa_db_path, ctx.output_root)
    if not call_db:
        return empty

    c_conn = sqlite3.connect(f"file:{call_db.resolve().as_posix()}?mode=ro", uri=True)
    c_conn.row_factory = sqlite3.Row
    try:
        if not _table_exists(c_conn, "ZWAAGGREGATECALLEVENT"):
            return empty
        cols = _table_columns(c_conn, "ZWAAGGREGATECALLEVENT")
        dur_expr = "COALESCE(ZTOTALDURATION, 0)" if "ZTOTALDURATION" in cols else "0"
        vid_expr = "COALESCE(ZISVIDEO, 0)" if "ZISVIDEO" in cols else "0"
        out_expr = "COALESCE(ZOUTCOME, 0)" if "ZOUTCOME" in cols else "0"

        where_sql = ""
        params: list[Any] = []
        if chat_jids is not None:
            if not chat_jids or "ZADDRESS" not in cols:
                return {**empty, "available": True}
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
        vs = _duration_summary(voice_durs)
        vds = _duration_summary(video_durs)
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
    except sqlite3.OperationalError:
        return empty
    finally:
        c_conn.close()


def _query_android_calls_summary(
    conn: sqlite3.Connection, chat_row_ids: list[int] | None, include_archived: bool
) -> dict[str, Any]:
    """Query global or per-chat call summary from Android call_log table."""
    empty = {
        "available": False,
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
    if not _table_exists(conn, "call_log"):
        return empty
    cols = _table_columns(conn, "call_log")
    vid_expr = "COALESCE(cl.video_call, 0)" if "video_call" in cols else "0"
    dur_expr = "COALESCE(cl.duration, 0)" if "duration" in cols else "0"
    res_expr = "COALESCE(cl.call_result, 0)" if "call_result" in cols else "0"

    where_sql = ""
    params: list[Any] = []
    if chat_row_ids is not None:
        if not chat_row_ids or "jid_row_id" not in cols:
            return {**empty, "available": True}
        placeholders = ",".join("?" for _ in chat_row_ids)
        where_sql = f"""
            WHERE cl.jid_row_id IN (
                SELECT c.jid_row_id FROM chat c WHERE c._id IN ({placeholders})
            )
        """
        params.extend(chat_row_ids)
    elif (
        not include_archived and "jid_row_id" in cols and "archived" in _table_columns(conn, "chat")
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
    vs = _duration_summary(voice_durs)
    vds = _duration_summary(video_durs)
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


def _android_archived_predicate(conn: sqlite3.Connection, include_archived: bool) -> str:
    if include_archived:
        return "1=1"
    cols = _table_columns(conn, "chat")
    if "archived" in cols:
        return "COALESCE(c.archived, 0) = 0"
    return "1=1"


def _ios_archived_predicate(conn: sqlite3.Connection, include_archived: bool) -> str:
    if include_archived:
        return "1=1"
    cols = _table_columns(conn, "ZWACHATSESSION")
    if "ZARCHIVED" in cols:
        return "COALESCE(cs.ZARCHIVED, 0) = 0"
    return "1=1"


def _android_chat_id_expr() -> str:
    return f"""
    CASE
        WHEN c.subject IS NOT NULL THEN CAST(c._id AS TEXT)
        ELSE COALESCE(
            {_clean_user_sql("j_real.user")},
            {_clean_user_sql("j_chat.user")},
            CAST(c._id AS TEXT)
        )
    END
    """


def _android_chat_name_expr() -> str:
    return """
    COALESCE(
        NULLIF(grp.subject, ''),
        NULLIF(grp.folder, ''),
        NULLIF(c.subject, ''),
        NULLIF(con.display_name, ''),
        NULLIF(con.folder, ''),
        CASE WHEN COALESCE(j_real.user, j_chat.user) IS NOT NULL
             THEN '+' || COALESCE(j_real.user, j_chat.user) END,
        'Chat #' || c._id
    )
    """


def _android_sender_name_expr() -> str:
    return """
    COALESCE(
        NULLIF(con_s.display_name, ''),
        NULLIF(con_s.folder, ''),
        CASE WHEN COALESCE(j2.user, j.user) IS NOT NULL
             THEN '+' || COALESCE(j2.user, j.user) END,
        'Unknown'
    )
    """


def query_global_overview(
    ctx: Any, conn: sqlite3.Connection, include_archived: bool
) -> dict[str, Any]:
    """Query Tier 1 global KPIs: message counts, chat counts, date span, and call totals."""
    if ctx.source_type == "android":
        arch_pred = _android_archived_predicate(conn, include_archived)
        chat_cols = _table_columns(conn, "chat")
        arch_col = "COALESCE(c.archived, 0)" if "archived" in chat_cols else "0"
        hidden_pred = "COALESCE(c.hidden, 0) = 0" if "hidden" in chat_cols else "1=1"
        msg_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_messages,
                COALESCE(SUM(CASE WHEN c.subject IS NULL THEN 1 ELSE 0 END), 0) AS dm_messages,
                COALESCE(SUM(CASE WHEN c.subject IS NOT NULL THEN 1 ELSE 0 END), 0) AS group_messages,
                COALESCE(SUM(CASE WHEN m.message_type IN (1, 2, 3, 9, 13, 20) THEN 1 ELSE 0 END), 0) AS media_files,
                MIN(CASE WHEN m.timestamp > 0 THEN m.timestamp END) AS min_ts_ms,
                MAX(m.timestamp) AS max_ts_ms
            FROM message m
            JOIN chat c ON c._id = m.chat_row_id
            WHERE {hidden_pred} AND {arch_pred} AND m.message_type != 7
            """
        ).fetchone()
        chat_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_chats,
                COALESCE(SUM(CASE WHEN c.subject IS NULL THEN 1 ELSE 0 END), 0) AS dm_chats,
                COALESCE(SUM(CASE WHEN c.subject IS NOT NULL THEN 1 ELSE 0 END), 0) AS group_chats,
                COALESCE(SUM(CASE WHEN {arch_col} != 0 THEN 1 ELSE 0 END), 0) AS archived_chats
            FROM chat c
            WHERE {hidden_pred} AND {arch_pred}
            """
        ).fetchone()
        calls = _query_android_calls_summary(conn, None, include_archived)
    else:
        arch_pred = _ios_archived_predicate(conn, include_archived)
        cs_cols = _table_columns(conn, "ZWACHATSESSION")
        arch_col = "COALESCE(cs.ZARCHIVED, 0)" if "ZARCHIVED" in cs_cols else "0"
        is_grp_expr = (
            "COALESCE(cs.ZSESSIONTYPE, 0) = 1"
            if "ZSESSIONTYPE" in cs_cols
            else "cs.ZCONTACTJID LIKE '%@g.us'"
        )
        msg_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_messages,
                COALESCE(SUM(CASE WHEN NOT ({is_grp_expr}) THEN 1 ELSE 0 END), 0) AS dm_messages,
                COALESCE(SUM(CASE WHEN ({is_grp_expr}) THEN 1 ELSE 0 END), 0) AS group_messages,
                COALESCE(SUM(CASE WHEN m.ZMESSAGETYPE IN (1, 2, 3, 8, 11, 15) THEN 1 ELSE 0 END), 0) AS media_files,
                CAST(MIN(CASE WHEN m.ZMESSAGEDATE > 0 THEN (m.ZMESSAGEDATE + {_APPLE_EPOCH_OFFSET_S}) * 1000 END) AS INTEGER) AS min_ts_ms,
                CAST(MAX((m.ZMESSAGEDATE + {_APPLE_EPOCH_OFFSET_S}) * 1000) AS INTEGER) AS max_ts_ms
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
        if not include_archived and "ZARCHIVED" in cs_cols:
            excluded_jids = [
                r[0]
                for r in conn.execute(
                    "SELECT ZCONTACTJID FROM ZWACHATSESSION "
                    "WHERE COALESCE(ZARCHIVED, 0) != 0 AND ZCONTACTJID IS NOT NULL"
                ).fetchall()
            ]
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


def query_global_activity(
    ctx: Any, conn: sqlite3.Connection, include_archived: bool
) -> dict[str, Any]:
    """Query Tier 2 global activity: yearly volume and top chats by messages, span, and participants."""
    if ctx.source_type == "android":
        arch_pred = _android_archived_predicate(conn, include_archived)
        chat_cols = _table_columns(conn, "chat")
        hidden_pred = "COALESCE(c.hidden, 0) = 0" if "hidden" in chat_cols else "1=1"
        name_expr = _android_chat_name_expr()

        yearly_rows = conn.execute(
            f"""
            SELECT
                strftime('%Y', m.timestamp / 1000, 'unixepoch', 'localtime') AS yr,
                COALESCE(SUM(CASE WHEN c.subject IS NULL THEN 1 ELSE 0 END), 0) AS dm_count,
                COALESCE(SUM(CASE WHEN c.subject IS NOT NULL THEN 1 ELSE 0 END), 0) AS group_count
            FROM message m
            JOIN chat c ON c._id = m.chat_row_id
            WHERE {hidden_pred} AND {arch_pred} AND m.timestamp > 0 AND m.message_type != 7
            GROUP BY yr
            ORDER BY yr ASC
            """
        ).fetchall()

        chat_group_key = f"CASE WHEN c.subject IS NOT NULL THEN 'g:' || c._id ELSE 'c:' || ({_android_chat_id_expr()}) END"
        per_chat_cte = f"""
            WITH per_chat AS (
                SELECT
                    m.chat_row_id,
                    COUNT(*) AS cnt,
                    SUM(CASE WHEN m.timestamp > 0 THEN 1 ELSE 0 END) AS cnt_pos,
                    MIN(CASE WHEN m.timestamp > 0 THEN m.timestamp END) AS first_ts_ms,
                    MAX(CASE WHEN m.timestamp > 0 THEN m.timestamp END) AS last_ts_ms
                FROM message m
                JOIN chat c ON c._id = m.chat_row_id
                WHERE {hidden_pred} AND {arch_pred} AND m.message_type != 7
                GROUP BY m.chat_row_id
            )
        """
        top_msg_rows = conn.execute(
            f"""
            {per_chat_cte}
            SELECT
                {_android_chat_id_expr()} AS chat_id,
                CASE WHEN c.subject IS NOT NULL THEN 'group' ELSE 'contact' END AS chat_type,
                MAX({name_expr}) AS name,
                SUM(pc.cnt) AS cnt
            FROM per_chat pc
            JOIN chat c ON c._id = pc.chat_row_id
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = c.jid_row_id
            LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id
            LEFT JOIN arch.groups grp ON grp.chat_row_id = CAST(c._id AS TEXT)
            LEFT JOIN arch.contacts con ON con.number = {_clean_user_sql("COALESCE(j_real.user, j_chat.user)")}
            GROUP BY {chat_group_key}
            ORDER BY cnt DESC
            LIMIT 10
            """
        ).fetchall()

        top_span_candidates = conn.execute(
            f"""
            {per_chat_cte}
            SELECT
                {_android_chat_id_expr()} AS chat_id,
                CASE WHEN c.subject IS NOT NULL THEN 'group' ELSE 'contact' END AS chat_type,
                MAX({name_expr}) AS name,
                MIN(pc.first_ts_ms) AS first_ts_ms,
                MAX(pc.last_ts_ms) AS last_ts_ms,
                GROUP_CONCAT(pc.chat_row_id) AS raw_ids
            FROM per_chat pc
            JOIN chat c ON c._id = pc.chat_row_id
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = c.jid_row_id
            LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id
            LEFT JOIN arch.groups grp ON grp.chat_row_id = CAST(c._id AS TEXT)
            LEFT JOIN arch.contacts con ON con.number = {_clean_user_sql("COALESCE(j_real.user, j_chat.user)")}
            WHERE pc.cnt_pos > 0
            GROUP BY {chat_group_key}
            HAVING SUM(pc.cnt_pos) >= 2
            ORDER BY (MAX(pc.last_ts_ms) - MIN(pc.first_ts_ms)) DESC
            LIMIT 10
            """
        ).fetchall()

        raw_to_group: dict[int, str] = {}
        all_span_raw_ids: list[int] = []
        for cand in top_span_candidates:
            for part in (cand["raw_ids"] or "").split(","):
                if part:
                    rid = int(part)
                    raw_to_group[rid] = f"{cand['chat_type']}:{cand['chat_id']}"
                    all_span_raw_ids.append(rid)

        active_days_by_key: dict[str, set[str]] = {}
        if all_span_raw_ids:
            ph = ",".join("?" for _ in all_span_raw_ids)
            day_rows = conn.execute(
                f"""
                SELECT
                    m.chat_row_id,
                    date(m.timestamp / 1000, 'unixepoch', 'localtime') AS d
                FROM message m
                WHERE m.chat_row_id IN ({ph}) AND m.timestamp > 0 AND m.message_type != 7
                GROUP BY m.chat_row_id, d
                """,
                all_span_raw_ids,
            ).fetchall()
            for dr in day_rows:
                gkey = raw_to_group.get(dr["chat_row_id"])
                if gkey and dr["d"]:
                    active_days_by_key.setdefault(gkey, set()).add(dr["d"])

        top_span_rows = [
            {
                "chat_id": cand["chat_id"],
                "chat_type": cand["chat_type"],
                "name": cand["name"],
                "first_ts_ms": cand["first_ts_ms"],
                "last_ts_ms": cand["last_ts_ms"],
                "active_days": len(
                    active_days_by_key.get(f"{cand['chat_type']}:{cand['chat_id']}", ())
                ),
            }
            for cand in top_span_candidates
        ]

        largest_groups: list[dict[str, Any]] = []
        largest_groups_no_communities: list[dict[str, Any]] = []
        if _table_exists(conn, "group_participant_user"):
            raw_grp_rows = conn.execute(
                f"""
                SELECT
                    c._id AS raw_chat_id,
                    c.jid_row_id,
                    CAST(c._id AS TEXT) AS chat_id,
                    COALESCE(NULLIF(grp.subject, ''), NULLIF(grp.folder, ''), NULLIF(c.subject, ''), 'Group #' || c._id) AS name,
                    COUNT(DISTINCT gpu.user_jid_row_id) AS participant_count
                FROM chat c
                JOIN group_participant_user gpu ON gpu.group_jid_row_id = c.jid_row_id
                LEFT JOIN arch.groups grp ON grp.chat_row_id = CAST(c._id AS TEXT)
                WHERE c.subject IS NOT NULL AND {hidden_pred} AND {arch_pred}
                GROUP BY c._id
                ORDER BY participant_count DESC
                """
            ).fetchall()

            lid_map = {
                int(r["lid_row_id"]): int(r["jid_row_id"])
                for r in conn.execute(
                    "SELECT lid_row_id, jid_row_id FROM _jid_map_resolved"
                ).fetchall()
            }
            participants_by_gid: dict[int, set[int]] = {}
            has_me_by_gid: set[int] = set()
            for pr in conn.execute(
                f"""
                SELECT
                    gpu.group_jid_row_id,
                    gpu.user_jid_row_id,
                    CASE WHEN j.raw_string = 'lid_me' THEN 1 ELSE 0 END AS is_me
                FROM group_participant_user gpu
                JOIN chat c ON c.jid_row_id = gpu.group_jid_row_id
                LEFT JOIN jid j ON j._id = gpu.user_jid_row_id
                WHERE c.subject IS NOT NULL AND {hidden_pred} AND {arch_pred}
                """
            ).fetchall():
                gid = int(pr["group_jid_row_id"])
                if pr["is_me"]:
                    has_me_by_gid.add(gid)
                else:
                    uid = int(pr["user_jid_row_id"])
                    participants_by_gid.setdefault(gid, set()).add(lid_map.get(uid, uid))

            active_by_chat: dict[int, set[int | str]] = {}
            gid_by_chat = {int(r["raw_chat_id"]): int(r["jid_row_id"]) for r in raw_grp_rows}
            for mr in conn.execute(
                f"""
                SELECT
                    m.chat_row_id,
                    m.sender_jid_row_id,
                    COALESCE(m.from_me, 0) AS from_me
                FROM message m
                JOIN chat c ON c._id = m.chat_row_id
                WHERE c.subject IS NOT NULL AND {hidden_pred} AND {arch_pred} AND m.message_type != 7
                GROUP BY m.chat_row_id, m.sender_jid_row_id, COALESCE(m.from_me, 0)
                """
            ).fetchall():
                cid = int(mr["chat_row_id"])
                gid = gid_by_chat.get(cid)
                if gid is None:
                    continue
                if mr["from_me"] and gid in has_me_by_gid:
                    active_by_chat.setdefault(cid, set()).add("__me__")
                if mr["sender_jid_row_id"] is not None:
                    sid = int(mr["sender_jid_row_id"])
                    canon = lid_map.get(sid, sid)
                    if canon in participants_by_gid.get(gid, ()):
                        active_by_chat.setdefault(cid, set()).add(canon)

            grp_rows = [
                {
                    "chat_id": r["chat_id"],
                    "name": r["name"],
                    "participant_count": r["participant_count"],
                    "active_count": len(active_by_chat.get(int(r["raw_chat_id"]), ())),
                }
                for r in raw_grp_rows
            ]
            largest_groups, largest_groups_no_communities = _build_largest_groups(
                ctx, conn, grp_rows
            )
    else:
        arch_pred = _ios_archived_predicate(conn, include_archived)
        cs_cols = _table_columns(conn, "ZWACHATSESSION")
        is_grp_expr = (
            "COALESCE(cs.ZSESSIONTYPE, 0) = 1"
            if "ZSESSIONTYPE" in cs_cols
            else "cs.ZCONTACTJID LIKE '%@g.us'"
        )
        ts_expr = f"(m.ZMESSAGEDATE + {_APPLE_EPOCH_OFFSET_S})"
        name_expr = (
            "COALESCE(NULLIF(cs.ZPARTNERNAME, ''), NULLIF(ic.full_name, ''), cs.ZCONTACTJID)"
        )

        yearly_rows = conn.execute(
            f"""
            SELECT
                strftime('%Y', {ts_expr}, 'unixepoch', 'localtime') AS yr,
                COALESCE(SUM(CASE WHEN NOT ({is_grp_expr}) THEN 1 ELSE 0 END), 0) AS dm_count,
                COALESCE(SUM(CASE WHEN ({is_grp_expr}) THEN 1 ELSE 0 END), 0) AS group_count
            FROM ZWAMESSAGE m
            JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
            WHERE {arch_pred} AND m.ZMESSAGEDATE > 0 AND m.ZMESSAGETYPE != 6
            GROUP BY yr
            ORDER BY yr ASC
            """
        ).fetchall()

        top_msg_rows = conn.execute(
            f"""
            SELECT
                CAST(cs.Z_PK AS TEXT) AS chat_id,
                CASE WHEN ({is_grp_expr}) THEN 'group' ELSE 'contact' END AS chat_type,
                {name_expr} AS name,
                COUNT(*) AS cnt
            FROM ZWAMESSAGE m
            JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
            LEFT JOIN _ios_contacts ic ON ic.jid = cs.ZCONTACTJID
            WHERE {arch_pred} AND m.ZMESSAGETYPE != 6
            GROUP BY cs.Z_PK
            ORDER BY cnt DESC
            LIMIT 10
            """
        ).fetchall()

        top_span_rows = conn.execute(
            f"""
            SELECT
                CAST(cs.Z_PK AS TEXT) AS chat_id,
                CASE WHEN ({is_grp_expr}) THEN 'group' ELSE 'contact' END AS chat_type,
                {name_expr} AS name,
                CAST(MIN({ts_expr} * 1000) AS INTEGER) AS first_ts_ms,
                CAST(MAX({ts_expr} * 1000) AS INTEGER) AS last_ts_ms,
                COUNT(DISTINCT date({ts_expr}, 'unixepoch', 'localtime')) AS active_days
            FROM ZWAMESSAGE m
            JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
            LEFT JOIN _ios_contacts ic ON ic.jid = cs.ZCONTACTJID
            WHERE {arch_pred} AND m.ZMESSAGEDATE > 0 AND m.ZMESSAGETYPE != 6
            GROUP BY cs.Z_PK
            HAVING COUNT(*) >= 2
            ORDER BY (MAX({ts_expr}) - MIN({ts_expr})) DESC
            LIMIT 10
            """
        ).fetchall()

        largest_groups = []
        largest_groups_no_communities = []
        if _table_exists(conn, "ZWAGROUPMEMBER"):
            gm_cols = _table_columns(conn, "ZWAGROUPMEMBER")
            active_gm_pred = "gm.ZISACTIVE = 1" if "ZISACTIVE" in gm_cols else "1=1"
            raw_grp_rows = conn.execute(
                f"""
                SELECT
                    cs.Z_PK AS raw_chat_id,
                    CAST(cs.Z_PK AS TEXT) AS chat_id,
                    COALESCE(NULLIF(cs.ZPARTNERNAME, ''), cs.ZCONTACTJID) AS name,
                    COUNT(DISTINCT gm.ZMEMBERJID) AS participant_count
                FROM ZWACHATSESSION cs
                JOIN ZWAGROUPMEMBER gm ON gm.ZCHATSESSION = cs.Z_PK AND {active_gm_pred}
                WHERE ({is_grp_expr}) AND {arch_pred}
                GROUP BY cs.Z_PK
                ORDER BY participant_count DESC
                """
            ).fetchall()

            gm_pk_to_jid: dict[tuple[int, int], str] = {}
            gm_jids_by_cs: dict[int, set[str]] = {}
            for gmr in conn.execute(
                f"""
                SELECT gm.ZCHATSESSION, gm.Z_PK, gm.ZMEMBERJID
                FROM ZWAGROUPMEMBER gm
                JOIN ZWACHATSESSION cs ON cs.Z_PK = gm.ZCHATSESSION
                WHERE ({is_grp_expr}) AND {arch_pred} AND {active_gm_pred}
                  AND gm.ZMEMBERJID IS NOT NULL
                """
            ).fetchall():
                cs_pk = int(gmr["ZCHATSESSION"])
                mjid = gmr["ZMEMBERJID"]
                gm_pk_to_jid[(cs_pk, int(gmr["Z_PK"]))] = mjid
                gm_jids_by_cs.setdefault(cs_pk, set()).add(mjid)

            active_jids_by_cs: dict[int, set[str]] = {}
            for mr in conn.execute(
                f"""
                SELECT m.ZCHATSESSION, m.ZGROUPMEMBER, m.ZFROMJID
                FROM ZWAMESSAGE m
                JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
                WHERE ({is_grp_expr}) AND {arch_pred} AND m.ZMESSAGETYPE != 6
                GROUP BY m.ZCHATSESSION, m.ZGROUPMEMBER, m.ZFROMJID
                """
            ).fetchall():
                cs_pk = int(mr["ZCHATSESSION"])
                valid = gm_jids_by_cs.get(cs_pk)
                if not valid:
                    continue
                if mr["ZGROUPMEMBER"] is not None:
                    mjid = gm_pk_to_jid.get((cs_pk, int(mr["ZGROUPMEMBER"])))
                    if mjid and mjid in valid:
                        active_jids_by_cs.setdefault(cs_pk, set()).add(mjid)
                if mr["ZFROMJID"] and mr["ZFROMJID"] in valid:
                    active_jids_by_cs.setdefault(cs_pk, set()).add(mr["ZFROMJID"])

            grp_rows = [
                {
                    "chat_id": r["chat_id"],
                    "name": r["name"],
                    "participant_count": r["participant_count"],
                    "active_count": len(active_jids_by_cs.get(int(r["raw_chat_id"]), ())),
                }
                for r in raw_grp_rows
            ]
            largest_groups, largest_groups_no_communities = _build_largest_groups(
                ctx, conn, grp_rows
            )

    return {
        "yearly": [
            {
                "year": r["yr"],
                "dm_count": int(r["dm_count"] or 0),
                "group_count": int(r["group_count"] or 0),
            }
            for r in yearly_rows
            if r["yr"]
        ],
        "top_chats_messages": [
            {
                "chat_id": r["chat_id"],
                "chat_type": r["chat_type"],
                "name": r["name"],
                "count": int(r["cnt"] or 0),
            }
            for r in top_msg_rows
        ],
        "top_chats_span": [
            {
                "chat_id": r["chat_id"],
                "chat_type": r["chat_type"],
                "name": r["name"],
                "first_ts_ms": int(r["first_ts_ms"] or 0),
                "last_ts_ms": int(r["last_ts_ms"] or 0),
                "span_days": max(
                    0, int(((r["last_ts_ms"] or 0) - (r["first_ts_ms"] or 0)) // 86400000)
                ),
                "active_days": int(r["active_days"] or 0),
            }
            for r in top_span_rows
        ],
        "largest_groups": largest_groups,
        "largest_groups_no_communities": largest_groups_no_communities,
    }


def _build_largest_groups(
    ctx: Any, conn: sqlite3.Connection, grp_rows: list[sqlite3.Row]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split ranked group rows into top-10 lists with and without Communities."""
    graph = _get_community_graph(conn, ctx)
    group_types = graph["group_types_by_chat_id"] if graph else {}
    all_groups = [
        {
            "chat_id": r["chat_id"],
            "name": r["name"],
            "participant_count": int(r["participant_count"] or 0),
            "active_count": int(r["active_count"] or 0),
            "is_community": group_types.get(r["chat_id"], 0) > 0,
        }
        for r in grp_rows
    ]
    return all_groups[:10], [g for g in all_groups if not g["is_community"]][:10]


def query_global_users(
    ctx: Any, conn: sqlite3.Connection, include_archived: bool
) -> dict[str, Any]:
    """Query Tier 3 cross-group active users (canonical JIDs) and top 1:1 contacts."""
    if ctx.source_type == "android":
        arch_pred = _android_archived_predicate(conn, include_archived)
        chat_cols = _table_columns(conn, "chat")
        hidden_pred = "COALESCE(c.hidden, 0) = 0" if "hidden" in chat_cols else "1=1"
        sender_expr = _android_sender_name_expr()

        group_user_rows = conn.execute(
            f"""
            WITH sg AS (
                SELECT
                    m.sender_jid_row_id,
                    m.chat_row_id,
                    COUNT(*) AS cnt
                FROM message m
                JOIN chat c ON c._id = m.chat_row_id
                WHERE c.subject IS NOT NULL AND {hidden_pred} AND {arch_pred}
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
                WHERE c.subject IS NULL AND {hidden_pred} AND {arch_pred} AND m.message_type != 7
                GROUP BY m.chat_row_id
            )
            SELECT
                {_android_chat_id_expr()} AS chat_id,
                MAX({_android_chat_name_expr()}) AS name,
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
        arch_pred = _ios_archived_predicate(conn, include_archived)
        cs_cols = _table_columns(conn, "ZWACHATSESSION")
        is_grp_expr = (
            "COALESCE(cs.ZSESSIONTYPE, 0) = 1"
            if "ZSESSIONTYPE" in cs_cols
            else "cs.ZCONTACTJID LIKE '%@g.us'"
        )
        sender_jid_expr = (
            "COALESCE(gm.ZMEMBERJID, CASE WHEN m.ZFROMJID NOT LIKE '%@g.us' THEN m.ZFROMJID END)"
        )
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
                COALESCE(NULLIF(cs.ZPARTNERNAME, ''), NULLIF(ic.full_name, ''), cs.ZCONTACTJID) AS name,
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


def query_global_storage(
    ctx: Any, conn: sqlite3.Connection, include_archived: bool
) -> dict[str, Any]:
    """Query Tier 3 global storage breakdown by media type, heaviest chats, files, and dedup savings."""
    if ctx.source_type == "android":
        arch_pred = _android_archived_predicate(conn, include_archived)
        chat_cols = _table_columns(conn, "chat")
        hidden_pred = "COALESCE(c.hidden, 0) = 0" if "hidden" in chat_cols else "1=1"
        mm_cols = (
            _table_columns(conn, "message_media") if _table_exists(conn, "message_media") else set()
        )
        size_expr = "COALESCE(mm.file_size, 0)" if "file_size" in mm_cols else "0"
        name_expr = _android_chat_name_expr()

        type_rows = conn.execute(
            f"""
            SELECT
                {_ANDROID_MEDIA_CASE} AS media_type,
                COUNT(*) AS cnt,
                COALESCE(SUM({size_expr}), 0) AS logical_bytes
            FROM message m
            JOIN chat c ON c._id = m.chat_row_id
            JOIN message_media mm ON mm.message_row_id = m._id
            WHERE {hidden_pred} AND {arch_pred}
              AND m.message_type IN (1, 2, 3, 9, 13, 20)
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
                      AND m.message_type IN (1, 2, 3, 9, 13, 20)
                      {extra_pred}
                    GROUP BY m.chat_row_id
                    ORDER BY {order_col} DESC
                    LIMIT 20
                )
                SELECT
                    {_android_chat_id_expr()} AS chat_id,
                    CASE WHEN c.subject IS NOT NULL THEN 'group' ELSE 'contact' END AS chat_type,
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
              AND m.message_type IN (1, 2, 3, 9, 13, 20)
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
                    {_ANDROID_MEDIA_CASE} AS media_type,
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
                {_android_chat_id_expr()} AS chat_id,
                CASE WHEN c.subject IS NOT NULL THEN 'group' ELSE 'contact' END AS chat_type,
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
        has_arch_copies = (
            conn.execute(
                "SELECT 1 FROM arch.sqlite_master WHERE type='table' AND name='archive_copies'"
            ).fetchone()
            is not None
        )
        if has_arch_copies and "file_path" in mm_cols:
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
                      AND m.message_type IN (1, 2, 3, 9, 13, 20)
                )
                """
            ).fetchone()
            missing_files = int(m_row["missing_files"] or 0)
            archived_bytes = int(m_row["archived_bytes"] or 0)
    else:
        arch_pred = _ios_archived_predicate(conn, include_archived)
        cs_cols = _table_columns(conn, "ZWACHATSESSION")
        is_grp_expr = (
            "COALESCE(cs.ZSESSIONTYPE, 0) = 1"
            if "ZSESSIONTYPE" in cs_cols
            else "cs.ZCONTACTJID LIKE '%@g.us'"
        )
        mi_cols = (
            _table_columns(conn, "ZWAMEDIAITEM") if _table_exists(conn, "ZWAMEDIAITEM") else set()
        )
        size_expr = "COALESCE(mi.ZFILESIZE, 0)" if "ZFILESIZE" in mi_cols else "0"
        title_expr = "mi.ZTITLE" if "ZTITLE" in mi_cols else "mi.ZMEDIALOCALPATH"
        ts_expr = f"CAST((m.ZMESSAGEDATE + {_APPLE_EPOCH_OFFSET_S}) * 1000 AS INTEGER)"
        name_expr = (
            "COALESCE(NULLIF(cs.ZPARTNERNAME, ''), NULLIF(ic.full_name, ''), cs.ZCONTACTJID)"
        )

        type_rows = conn.execute(
            f"""
            SELECT
                {_IOS_MEDIA_CASE} AS media_type,
                COUNT(*) AS cnt,
                COALESCE(SUM({size_expr}), 0) AS logical_bytes
            FROM ZWAMESSAGE m
            JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
            JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            WHERE {arch_pred} AND m.ZMESSAGETYPE IN (1, 2, 3, 8, 11, 15)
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
                  AND m.ZMESSAGETYPE IN (1, 2, 3, 8, 11, 15)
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
              AND m.ZMESSAGETYPE IN (1, 2, 3, 8, 11, 15)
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
                {_IOS_MEDIA_CASE} AS media_type,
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
        archived_bytes = None
        has_arch_copies = (
            conn.execute(
                "SELECT 1 FROM arch.sqlite_master WHERE type='table' AND name='archive_copies'"
            ).fetchone()
            is not None
        )
        if has_arch_copies and "ZMEDIALOCALPATH" in mi_cols:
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
                      AND m.ZMESSAGETYPE IN (1, 2, 3, 8, 11, 15)
                )
                """
            ).fetchone()
            missing_files = int(m_row["missing_files"] or 0)
            archived_bytes = int(m_row["archived_bytes"] or 0)

    dedup = {
        "logical_bytes": 0,
        "unique_bytes": 0,
        "saved_bytes": 0,
        "unique_files": 0,
        "total_references": 0,
    }
    try:
        arch_conn = sqlite3.connect(str(ctx.archive_db_path), timeout=5.0)
        arch_conn.row_factory = sqlite3.Row
        try:
            if _table_exists(arch_conn, "files") and _table_exists(arch_conn, "archive_copies"):
                f_cols = _table_columns(arch_conn, "files")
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

    def _fmt_chat_dist(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        return [
            {
                "chat_id": r["chat_id"],
                "chat_type": r["chat_type"],
                "name": r["name"],
                "file_count": int(r["file_count"] or 0),
                "bytes": int(r["bytes"] or 0),
            }
            for r in rows
        ]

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
        "heaviest_chats": _fmt_chat_dist(dist_size_rows[:10]),
        "media_distribution": {
            "total_bytes": expected_bytes,
            "total_count": total_media_count,
            "chat_count": dist_chat_count,
            "by_size": _fmt_chat_dist(dist_size_rows),
            "by_count": _fmt_chat_dist(dist_count_rows),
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


_PARTICIPATION_WINDOWS: tuple[tuple[str, int | None], ...] = (
    ("all", None),
    ("12m", 365 * 86400 * 1000),
    ("3m", 90 * 86400 * 1000),
    ("1m", 30 * 86400 * 1000),
)


def _android_group_participation(
    conn: sqlite3.Connection,
    chat_id: str,
    chat_pred: str,
    chat_params: list[Any],
    members: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute active vs total current members across time windows for an Android group chat."""
    ref_row = conn.execute(
        "SELECT MAX(timestamp) AS max_ts FROM message WHERE timestamp > 0"
    ).fetchone()
    ref_ts_ms = int(ref_row["max_ts"] or 0) if ref_row else 0

    sender_rows = conn.execute(
        f"""
        SELECT
            CASE WHEN m.from_me = 1 THEN '__me__'
                 ELSE COALESCE(j2.user, j.user, CAST(m.sender_jid_row_id AS TEXT))
            END AS sender_key,
            MAX(COALESCE(m.timestamp, 0)) AS last_ts_ms
        FROM message m
        LEFT JOIN jid j ON j._id = m.sender_jid_row_id
        LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = m.sender_jid_row_id
        LEFT JOIN jid j2 ON j2._id = jm.jid_row_id
        WHERE {chat_pred} AND m.message_type != 7
          AND (m.from_me = 1 OR m.sender_jid_row_id IS NOT NULL)
        GROUP BY sender_key
        """,
        chat_params,
    ).fetchall()
    sender_last_ts = {
        r["sender_key"]: int(r["last_ts_ms"] or 0) for r in sender_rows if r["sender_key"]
    }

    jid_cols = _table_columns(conn, "jid") if _table_exists(conn, "jid") else set()
    has_raw_string = "raw_string" in jid_cols
    roster_keys: set[str] = set()

    if _table_exists(conn, "group_participant_user"):
        try:
            me_expr = "j_user.raw_string = 'lid_me'" if has_raw_string else "0"
            gpu_rows = conn.execute(
                f"""
                SELECT DISTINCT
                    CASE WHEN {me_expr} THEN '__me__'
                         ELSE COALESCE(j_phone.user, j_user.user, CAST(gpu.user_jid_row_id AS TEXT))
                    END AS member_key
                FROM group_participant_user gpu
                JOIN chat c ON c._id = CAST(? AS INTEGER)
                JOIN jid j_user ON j_user._id = gpu.user_jid_row_id
                LEFT JOIN _jid_map_resolved jm_phone ON jm_phone.lid_row_id = gpu.user_jid_row_id
                LEFT JOIN jid j_phone ON j_phone._id = jm_phone.jid_row_id
                WHERE gpu.group_jid_row_id = c.jid_row_id
                """,
                (chat_id,),
            ).fetchall()
            roster_keys = {r["member_key"] for r in gpu_rows if r["member_key"]}
        except sqlite3.OperationalError as e:
            if "no such table" not in str(e).lower() and "no such column" not in str(e).lower():
                raise

    if not roster_keys and _table_exists(conn, "group_participants"):
        try:
            join_gp_jid = (
                "j_gp.raw_string = gp.jid"
                if has_raw_string
                else "j_gp.user = NULLIF(SUBSTR(gp.jid, 1, INSTR(gp.jid || '@', '@') - 1), '')"
            )
            gjid_pred = (
                "gp.gjid = (SELECT j.raw_string FROM jid j WHERE j._id = c.jid_row_id)"
                if has_raw_string
                else "1=1"
            )
            gp_rows = conn.execute(
                f"""
                SELECT DISTINCT
                    COALESCE(
                        j_phone.user,
                        NULLIF(SUBSTR(gp.jid, 1, INSTR(gp.jid || '@', '@') - 1), ''),
                        gp.jid
                    ) AS member_key
                FROM group_participants gp
                JOIN chat c ON c._id = CAST(? AS INTEGER)
                LEFT JOIN jid j_gp ON {join_gp_jid}
                LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = j_gp._id
                LEFT JOIN jid j_phone ON j_phone._id = jm.jid_row_id
                WHERE {gjid_pred} AND gp.jid != ''
                """,
                (chat_id,),
            ).fetchall()
            roster_keys = {r["member_key"] for r in gp_rows if r["member_key"]}
        except sqlite3.OperationalError as e:
            if "no such table" not in str(e).lower() and "no such column" not in str(e).lower():
                raise

    total = (len(members) if members else len(roster_keys)) if roster_keys else len(sender_last_ts)
    windows: dict[str, int] = {}
    for key, delta_ms in _PARTICIPATION_WINDOWS:
        if delta_ms is None:
            active_keys = set(sender_last_ts.keys())
        elif ref_ts_ms <= 0:
            active_keys = set()
        else:
            cutoff_ms = ref_ts_ms - delta_ms
            active_keys = {k for k, ts in sender_last_ts.items() if ts >= cutoff_ms}
        matched = len(active_keys & roster_keys) if roster_keys else len(active_keys)
        windows[key] = min(matched, total)

    return {
        "active_members": windows["all"],
        "total_members": total,
        "windows": windows,
    }


def _ios_group_participation(
    conn: sqlite3.Connection,
    chat_id: str,
    chat_pred: str,
    chat_params: list[Any],
    members: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute active vs total current members across time windows for an iOS group chat."""
    ref_row = conn.execute(
        f"SELECT CAST(MAX((ZMESSAGEDATE + {_APPLE_EPOCH_OFFSET_S}) * 1000) AS INTEGER) AS max_ts "
        "FROM ZWAMESSAGE WHERE ZMESSAGEDATE > 0"
    ).fetchone()
    ref_ts_ms = int(ref_row["max_ts"] or 0) if ref_row else 0

    roster_rows: list[sqlite3.Row] = []
    if _table_exists(conn, "ZWAGROUPMEMBER"):
        gm_cols = _table_columns(conn, "ZWAGROUPMEMBER")
        has_active = "ZISACTIVE" in gm_cols
        roster_sql = """
            SELECT
                gm.Z_PK AS pk,
                gm.ZMEMBERJID AS member_jid,
                COALESCE(
                    NULLIF(ic.phone_number, ''),
                    NULLIF(SUBSTR(gm.ZMEMBERJID, 1, INSTR(gm.ZMEMBERJID || '@', '@') - 1), ''),
                    gm.ZMEMBERJID
                ) AS canonical_key
            FROM ZWAGROUPMEMBER gm
            LEFT JOIN _ios_contacts ic ON ic.jid = gm.ZMEMBERJID
            WHERE gm.ZCHATSESSION = CAST(? AS INTEGER)
              {active_filter}
              AND gm.ZMEMBERJID IS NOT NULL
              AND gm.ZMEMBERJID != ''
        """
        if has_active:
            roster_rows = conn.execute(
                roster_sql.format(active_filter="AND gm.ZISACTIVE = 1"), (chat_id,)
            ).fetchall()
        if not roster_rows:
            roster_rows = conn.execute(roster_sql.format(active_filter=""), (chat_id,)).fetchall()

    sender_jid_expr = (
        "COALESCE(gm.ZMEMBERJID, CASE WHEN m.ZFROMJID NOT LIKE '%@g.us' THEN m.ZFROMJID END)"
    )
    msg_rows = conn.execute(
        f"""
        SELECT
            m.ZISFROMME AS is_from_me,
            m.ZGROUPMEMBER AS gm_pk,
            {sender_jid_expr} AS sender_jid,
            COALESCE(
                NULLIF(ic.phone_number, ''),
                NULLIF(SUBSTR({sender_jid_expr}, 1, INSTR({sender_jid_expr} || '@', '@') - 1), ''),
                {sender_jid_expr}
            ) AS canonical_key,
            CAST(MAX(CASE WHEN m.ZMESSAGEDATE > 0 THEN (m.ZMESSAGEDATE + {_APPLE_EPOCH_OFFSET_S}) * 1000 ELSE 0 END) AS INTEGER) AS last_ts_ms
        FROM ZWAMESSAGE m
        LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
        LEFT JOIN _ios_contacts ic ON ic.jid = {sender_jid_expr}
        WHERE {chat_pred} AND m.ZMESSAGETYPE != 6
          AND (m.ZISFROMME = 1 OR m.ZGROUPMEMBER IS NOT NULL OR (m.ZFROMJID IS NOT NULL AND m.ZFROMJID NOT LIKE '%@g.us'))
        GROUP BY m.ZISFROMME, m.ZGROUPMEMBER, sender_jid, canonical_key
        """,
        chat_params,
    ).fetchall()

    if roster_rows:
        seen_roster_keys = {
            (r["canonical_key"] or r["member_jid"])
            for r in roster_rows
            if (r["canonical_key"] or r["member_jid"])
        }
        total = len(members) if members else len(seen_roster_keys)
        windows: dict[str, int] = {}
        for key, delta_ms in _PARTICIPATION_WINDOWS:
            if delta_ms is None:
                filtered_msgs = msg_rows
            elif ref_ts_ms <= 0:
                filtered_msgs = []
            else:
                cutoff_ms = ref_ts_ms - delta_ms
                filtered_msgs = [r for r in msg_rows if int(r["last_ts_ms"] or 0) >= cutoff_ms]

            active_gm_pks = {r["gm_pk"] for r in filtered_msgs if r["gm_pk"] is not None}
            active_sender_jids = {r["sender_jid"] for r in filtered_msgs if r["sender_jid"]}
            active_canonical_keys = {
                r["canonical_key"] for r in filtered_msgs if r["canonical_key"]
            }

            active_roster_keys = {
                (r["canonical_key"] or r["member_jid"])
                for r in roster_rows
                if (r["canonical_key"] or r["member_jid"])
                and (
                    r["pk"] in active_gm_pks
                    or r["member_jid"] in active_sender_jids
                    or r["canonical_key"] in active_canonical_keys
                )
            }
            windows[key] = min(len(active_roster_keys), total)

        return {
            "active_members": windows["all"],
            "total_members": total,
            "windows": windows,
        }

    sender_last_ts: dict[str, int] = {}
    for r in msg_rows:
        s_key = "__me__" if int(r["is_from_me"] or 0) == 1 else r["canonical_key"]
        if not s_key:
            continue
        ts = int(r["last_ts_ms"] or 0)
        if ts >= sender_last_ts.get(s_key, 0):
            sender_last_ts[s_key] = ts

    total = len(sender_last_ts)
    windows = {}
    for key, delta_ms in _PARTICIPATION_WINDOWS:
        if delta_ms is None:
            windows[key] = total
        elif ref_ts_ms <= 0:
            windows[key] = 0
        else:
            cutoff_ms = ref_ts_ms - delta_ms
            windows[key] = sum(1 for ts in sender_last_ts.values() if ts >= cutoff_ms)

    return {
        "active_members": windows["all"],
        "total_members": total,
        "windows": windows,
    }


def query_chat_overview(
    ctx: Any, conn: sqlite3.Connection, chat_id: str, chat_type: str
) -> dict[str, Any]:
    """Query Tier 1/2 per-chat overview: KPIs, media mix, calls, and 1:1 balance or group leaders."""
    if ctx.source_type == "android":
        row_ids = _resolve_android_chat_row_ids(
            conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
        )
        chat_pred, chat_params = _resolve_android_chat_filter(
            conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
        )
        if not row_ids:
            return {"empty": True}
        mm_cols = (
            _table_columns(conn, "message_media") if _table_exists(conn, "message_media") else set()
        )
        dur_expr = "COALESCE(mm.media_duration, 0)" if "media_duration" in mm_cols else "0"

        agg = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_messages,
                COUNT(DISTINCT CASE WHEN m.timestamp > 0 THEN date(m.timestamp / 1000, 'unixepoch', 'localtime') END) AS active_days,
                MIN(CASE WHEN m.timestamp > 0 THEN m.timestamp END) AS first_ts_ms,
                MAX(m.timestamp) AS last_ts_ms,
                COALESCE(SUM(CASE WHEN m.message_type = 15 THEN 1 ELSE 0 END), 0) AS deleted_count,
                COALESCE(SUM(CASE WHEN m.message_type = 2 THEN {dur_expr} ELSE 0 END), 0) AS voice_duration_s
            FROM message m
            LEFT JOIN message_media mm ON mm.message_row_id = m._id
            WHERE {chat_pred} AND m.message_type != 7
            """,
            chat_params,
        ).fetchone()

        mix_rows = conn.execute(
            f"""
            SELECT {_ANDROID_MEDIA_CASE} AS media_type, COUNT(*) AS cnt
            FROM message m
            WHERE {chat_pred} AND m.message_type != 7
            GROUP BY media_type
            ORDER BY cnt DESC
            """,
            chat_params,
        ).fetchall()

        calls = _query_android_calls_summary(conn, row_ids, True)

        voice_durs: list[int] = []
        you_voice_durs: list[int] = []
        them_voice_durs: list[int] = []
        if "media_duration" in mm_cols and int(agg["voice_duration_s"] or 0) > 0:
            for r in conn.execute(
                f"""
                SELECT m.from_me, mm.media_duration
                FROM message m
                JOIN message_media mm ON mm.message_row_id = m._id
                WHERE {chat_pred} AND m.message_type = 2 AND mm.media_duration > 0
                """,
                chat_params,
            ).fetchall():
                dur = int(r[1])
                voice_durs.append(dur)
                if int(r[0] or 0) == 1:
                    you_voice_durs.append(dur)
                else:
                    them_voice_durs.append(dur)

        balance = None
        most_active_users: list[dict[str, Any]] = []
        participation = None
        top_replied_users: list[dict[str, Any]] = []
        polls_count = 0

        if chat_type == "contact":
            bal_rows = conn.execute(
                f"""
                SELECT m.from_me, m.text_data
                FROM message m
                WHERE {chat_pred} AND m.message_type != 7
                """,
                chat_params,
            ).fetchall()
            you_cnt, them_cnt, you_text_cnt, them_text_cnt, you_words, them_words = (
                0,
                0,
                0,
                0,
                0,
                0,
            )
            for r in bal_rows:
                w = _count_words(r["text_data"])
                if r["from_me"] == 1:
                    you_cnt += 1
                    if w > 0:
                        you_text_cnt += 1
                        you_words += w
                else:
                    them_cnt += 1
                    if w > 0:
                        them_text_cnt += 1
                        them_words += w
            balance = {
                "you_count": you_cnt,
                "them_count": them_cnt,
                "you_avg_words": round(you_words / you_text_cnt, 1) if you_text_cnt else 0.0,
                "them_avg_words": round(them_words / them_text_cnt, 1) if them_text_cnt else 0.0,
            }
        else:
            sender_expr = _android_sender_name_expr()
            total_non_svc = int(agg["total_messages"] or 0)
            top_rows = conn.execute(
                f"""
                SELECT
                    CASE WHEN m.from_me = 1 THEN 'You' ELSE {sender_expr} END AS name,
                    COUNT(*) AS cnt
                FROM message m
                LEFT JOIN jid j ON j._id = m.sender_jid_row_id
                LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = m.sender_jid_row_id
                LEFT JOIN jid j2 ON j2._id = jm.jid_row_id
                LEFT JOIN _contacts_resolved con_s ON con_s.clean_number = {_clean_user_sql("COALESCE(j2.user, j.user)")}
                WHERE {chat_pred} AND m.message_type != 7
                  AND (m.from_me = 1 OR m.sender_jid_row_id IS NOT NULL)
                GROUP BY CASE WHEN m.from_me = 1 THEN '__me__' ELSE COALESCE(j2.user, j.user, CAST(m.sender_jid_row_id AS TEXT)) END
                ORDER BY cnt DESC
                LIMIT 15
                """,
                chat_params,
            ).fetchall()
            most_active_users = [
                {
                    "name": r["name"],
                    "count": int(r["cnt"]),
                    "pct": round((int(r["cnt"]) / total_non_svc) * 100, 1)
                    if total_non_svc
                    else 0.0,
                }
                for r in top_rows
            ]
            members = _group_members_android(conn, chat_id)
            participation = _android_group_participation(
                conn, chat_id, chat_pred, chat_params, members
            )
            if _table_exists(conn, "message_quoted"):
                rep_rows = conn.execute(
                    f"""
                    SELECT
                        CASE WHEN mq.from_me = 1 THEN 'You' ELSE {sender_expr} END AS name,
                        COUNT(*) AS cnt
                    FROM message_quoted mq
                    JOIN message m ON m._id = mq.message_row_id
                    LEFT JOIN jid j ON j._id = mq.sender_jid_row_id
                    LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = mq.sender_jid_row_id
                    LEFT JOIN jid j2 ON j2._id = jm.jid_row_id
                    LEFT JOIN _contacts_resolved con_s ON con_s.clean_number = {_clean_user_sql("COALESCE(j2.user, j.user)")}
                    WHERE {chat_pred}
                    GROUP BY CASE WHEN mq.from_me = 1 THEN '__me__' ELSE COALESCE(j2.user, j.user, CAST(mq.sender_jid_row_id AS TEXT)) END
                    ORDER BY cnt DESC
                    LIMIT 5
                    """,
                    chat_params,
                ).fetchall()
                top_replied_users = [{"name": r["name"], "count": int(r["cnt"])} for r in rep_rows]
            if _table_exists(conn, "message_poll"):
                p_row = conn.execute(
                    f"""
                    SELECT COUNT(*) AS cnt
                    FROM message_poll mp
                    JOIN message m ON m._id = mp.message_row_id
                    WHERE {chat_pred}
                    """,
                    chat_params,
                ).fetchone()
                polls_count = int(p_row["cnt"] or 0)
    else:
        chat_pred, chat_params = _ios_chat_filter(chat_id)
        mi_cols = (
            _table_columns(conn, "ZWAMEDIAITEM") if _table_exists(conn, "ZWAMEDIAITEM") else set()
        )
        dur_expr = "COALESCE(mi.ZMOVIEDURATION, 0)" if "ZMOVIEDURATION" in mi_cols else "0"
        ts_expr = f"(m.ZMESSAGEDATE + {_APPLE_EPOCH_OFFSET_S})"

        agg = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_messages,
                COUNT(DISTINCT CASE WHEN m.ZMESSAGEDATE > 0 THEN date({ts_expr}, 'unixepoch', 'localtime') END) AS active_days,
                CAST(MIN(CASE WHEN m.ZMESSAGEDATE > 0 THEN {ts_expr} * 1000 END) AS INTEGER) AS first_ts_ms,
                CAST(MAX({ts_expr} * 1000) AS INTEGER) AS last_ts_ms,
                COALESCE(SUM(CASE WHEN m.ZMESSAGETYPE = 14 THEN 1 ELSE 0 END), 0) AS deleted_count,
                COALESCE(SUM(CASE WHEN m.ZMESSAGETYPE = 3 THEN {dur_expr} ELSE 0 END), 0) AS voice_duration_s
            FROM ZWAMESSAGE m
            LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            WHERE {chat_pred} AND m.ZMESSAGETYPE != 6
            """,
            chat_params,
        ).fetchone()

        mix_rows = conn.execute(
            f"""
            SELECT {_IOS_MEDIA_CASE} AS media_type, COUNT(*) AS cnt
            FROM ZWAMESSAGE m
            WHERE {chat_pred} AND m.ZMESSAGETYPE != 6
            GROUP BY media_type
            ORDER BY cnt DESC
            """,
            chat_params,
        ).fetchall()

        jid_row = conn.execute(
            "SELECT ZCONTACTJID FROM ZWACHATSESSION WHERE Z_PK = CAST(? AS INTEGER)",
            (chat_id,),
        ).fetchone()
        chat_jids = [jid_row["ZCONTACTJID"]] if jid_row and jid_row["ZCONTACTJID"] else []
        calls = _query_ios_calls_summary(ctx, chat_jids, None)

        voice_durs = []
        you_voice_durs = []
        them_voice_durs = []
        if "ZMOVIEDURATION" in mi_cols and int(agg["voice_duration_s"] or 0) > 0:
            for r in conn.execute(
                f"""
                SELECT m.ZISFROMME, mi.ZMOVIEDURATION
                FROM ZWAMESSAGE m
                JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
                WHERE {chat_pred} AND m.ZMESSAGETYPE = 3 AND mi.ZMOVIEDURATION > 0
                """,
                chat_params,
            ).fetchall():
                dur = int(r[1])
                voice_durs.append(dur)
                if int(r[0] or 0) == 1:
                    you_voice_durs.append(dur)
                else:
                    them_voice_durs.append(dur)

        balance = None
        most_active_users = []
        participation = None
        top_replied_users = []
        polls_count = 0

        if chat_type == "contact":
            bal_rows = conn.execute(
                f"SELECT m.ZISFROMME, m.ZTEXT FROM ZWAMESSAGE m WHERE {chat_pred} AND m.ZMESSAGETYPE != 6",
                chat_params,
            ).fetchall()
            you_cnt, them_cnt, you_text_cnt, them_text_cnt, you_words, them_words = (
                0,
                0,
                0,
                0,
                0,
                0,
            )
            for r in bal_rows:
                w = _count_words(r["ZTEXT"])
                if r["ZISFROMME"] == 1:
                    you_cnt += 1
                    if w > 0:
                        you_text_cnt += 1
                        you_words += w
                else:
                    them_cnt += 1
                    if w > 0:
                        them_text_cnt += 1
                        them_words += w
            balance = {
                "you_count": you_cnt,
                "them_count": them_cnt,
                "you_avg_words": round(you_words / you_text_cnt, 1) if you_text_cnt else 0.0,
                "them_avg_words": round(them_words / them_text_cnt, 1) if them_text_cnt else 0.0,
            }
        else:
            total_non_svc = int(agg["total_messages"] or 0)
            top_rows = conn.execute(
                f"""
                SELECT
                    CASE
                        WHEN m.ZISFROMME = 1 THEN 'You'
                        ELSE COALESCE(NULLIF(ic.full_name, ''), NULLIF(ic.phone_number, ''), gm.ZMEMBERJID, m.ZFROMJID, 'Unknown')
                    END AS name,
                    COUNT(*) AS cnt
                FROM ZWAMESSAGE m
                LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
                LEFT JOIN _ios_contacts ic ON ic.jid = COALESCE(gm.ZMEMBERJID, CASE WHEN m.ZFROMJID NOT LIKE '%@g.us' THEN m.ZFROMJID END)
                WHERE {chat_pred} AND m.ZMESSAGETYPE != 6
                  AND (m.ZISFROMME = 1 OR m.ZGROUPMEMBER IS NOT NULL OR (m.ZFROMJID IS NOT NULL AND m.ZFROMJID NOT LIKE '%@g.us'))
                GROUP BY CASE
                    WHEN m.ZISFROMME = 1 THEN '__me__'
                    ELSE COALESCE(
                        NULLIF(ic.phone_number, ''),
                        NULLIF(SUBSTR(COALESCE(gm.ZMEMBERJID, CASE WHEN m.ZFROMJID NOT LIKE '%@g.us' THEN m.ZFROMJID END), 1, INSTR(COALESCE(gm.ZMEMBERJID, CASE WHEN m.ZFROMJID NOT LIKE '%@g.us' THEN m.ZFROMJID END) || '@', '@') - 1), ''),
                        COALESCE(gm.ZMEMBERJID, m.ZFROMJID, 'unknown')
                    )
                END
                ORDER BY cnt DESC
                LIMIT 15
                """,
                chat_params,
            ).fetchall()
            most_active_users = [
                {
                    "name": r["name"],
                    "count": int(r["cnt"]),
                    "pct": round((int(r["cnt"]) / total_non_svc) * 100, 1)
                    if total_non_svc
                    else 0.0,
                }
                for r in top_rows
            ]
            members = _group_members_ios(conn, chat_id)
            participation = _ios_group_participation(conn, chat_id, chat_pred, chat_params, members)
            polls_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM ZWAMESSAGE m WHERE {chat_pred} AND m.ZMESSAGETYPE = 46",
                chat_params,
            ).fetchone()
            polls_count = int(polls_row["cnt"] or 0)

    preserved_count = 0
    non_revoked_preserved = 0
    if ctx.preserved_db_path and ctx.preserved_db_path.exists():
        try:
            p_conn = sqlite3.connect(
                f"file:{ctx.preserved_db_path.resolve().as_posix()}?mode=ro", uri=True
            )
            p_conn.row_factory = sqlite3.Row
            try:
                if _table_exists(p_conn, "preserved_messages"):
                    p_cols = _table_columns(p_conn, "preserved_messages")
                    if "preservation_reason" in p_cols:
                        p_row = p_conn.execute(
                            """
                            SELECT
                                COUNT(*) AS total_preserved,
                                COALESCE(SUM(
                                    CASE
                                        WHEN COALESCE(preservation_reason, '') NOT IN ('revoked_by_sender', 'revoked_by_admin')
                                        THEN 1 ELSE 0
                                    END
                                ), 0) AS non_revoked_preserved
                            FROM preserved_messages
                            WHERE chat_id = ? AND chat_type = ?
                            """,
                            (str(chat_id), chat_type),
                        ).fetchone()
                    else:
                        p_row = p_conn.execute(
                            """
                            SELECT
                                COUNT(*) AS total_preserved,
                                COUNT(*) AS non_revoked_preserved
                            FROM preserved_messages
                            WHERE chat_id = ? AND chat_type = ?
                            """,
                            (str(chat_id), chat_type),
                        ).fetchone()
                    if p_row:
                        preserved_count = int(p_row["total_preserved"] or 0)
                        non_revoked_preserved = int(p_row["non_revoked_preserved"] or 0)
            finally:
                p_conn.close()
        except sqlite3.OperationalError:
            pass

    revoked_in_db = int(agg["deleted_count"] or 0)
    deleted_total = max(revoked_in_db + non_revoked_preserved, preserved_count)

    voice_avg_s = round(sum(voice_durs) / len(voice_durs)) if voice_durs else 0
    voice_median_s = round(statistics.median(voice_durs)) if voice_durs else 0

    def _voice_side(durs: list[int]) -> dict[str, int]:
        return {
            "count": len(durs),
            "total_s": sum(durs),
            "avg_s": round(sum(durs) / len(durs)) if durs else 0,
            "median_s": round(statistics.median(durs)) if durs else 0,
        }

    voice_breakdown = (
        {"you": _voice_side(you_voice_durs), "them": _voice_side(them_voice_durs)}
        if chat_type == "contact" and voice_durs
        else None
    )

    return {
        "total_messages": int(agg["total_messages"] or 0),
        "active_days": int(agg["active_days"] or 0),
        "first_ts_ms": agg["first_ts_ms"],
        "last_ts_ms": agg["last_ts_ms"],
        "deleted_count": deleted_total,
        "preserved_count": preserved_count,
        "voice_duration_s": int(agg["voice_duration_s"] or 0),
        "voice_avg_s": voice_avg_s,
        "voice_median_s": voice_median_s,
        "voice_breakdown": voice_breakdown,
        "media_mix": [
            {"media_type": r["media_type"], "count": int(r["cnt"] or 0)} for r in mix_rows
        ],
        "calls": calls,
        "balance": balance,
        "most_active_users": most_active_users,
        "participation": participation,
        "top_replied_users": top_replied_users,
        "polls_count": polls_count,
    }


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
        ts_sec_expr = f"(m.ZMESSAGEDATE + {_APPLE_EPOCH_OFFSET_S})"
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

    longest_streak, peak_day = _compute_streak_and_peak(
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
            if prev_ts is None or (ts - prev_ts) >= _CONVERSATION_GAP_MS:
                if r["from_me"] == 1:
                    you_starts += 1
                else:
                    them_starts += 1
            prev_ts = ts
        starters = {"you_starts": you_starts, "them_starts": them_starts, "gap_hours": 6}

    return {
        "monthly": [{"month": r["ym"], "count": int(r["cnt"])} for r in monthly_rows if r["ym"]],
        "heatmap": _compute_heatmap(hm_rows),
        "longest_streak_days": longest_streak,
        "peak_day": peak_day,
        "starters": starters,
    }


def query_chat_storage(
    ctx: Any, conn: sqlite3.Connection, chat_id: str, chat_type: str
) -> dict[str, Any]:
    """Query Tier 3 per-chat storage breakdown by media type and top group contributors."""
    if ctx.source_type == "android":
        row_ids = _resolve_android_chat_row_ids(
            conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
        )
        chat_pred, chat_params = _resolve_android_chat_filter(
            conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
        )
        if not row_ids or not _table_exists(conn, "message_media"):
            return {
                "total_bytes": 0,
                "expected_bytes": 0,
                "archived_bytes": None,
                "total_files": 0,
                "missing_files": 0,
                "by_media_type": [],
                "top_contributors": [],
            }
        mm_cols = _table_columns(conn, "message_media")
        size_expr = "COALESCE(mm.file_size, 0)" if "file_size" in mm_cols else "0"
        type_rows = conn.execute(
            f"""
            SELECT {_ANDROID_MEDIA_CASE} AS media_type, COUNT(*) AS cnt, COALESCE(SUM({size_expr}), 0) AS bytes
            FROM message m
            JOIN message_media mm ON mm.message_row_id = m._id
            WHERE {chat_pred} AND m.message_type IN (1, 2, 3, 9, 13, 20)
            GROUP BY media_type
            ORDER BY bytes DESC
            """,
            chat_params,
        ).fetchall()
        missing_files = 0
        archived_bytes: int | None = None
        has_arch_copies = (
            conn.execute(
                "SELECT 1 FROM arch.sqlite_master WHERE type='table' AND name='archive_copies'"
            ).fetchone()
            is not None
        )
        if has_arch_copies and "file_path" in mm_cols:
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
                    COALESCE(SUM(CASE WHEN (
                        mm.file_path IS NULL
                        OR mm.file_path = ''
                        OR NOT {path_exists_sql}
                    ) THEN 1 ELSE 0 END), 0) AS missing_files,
                    COALESCE(SUM(CASE WHEN (
                        mm.file_path IS NOT NULL
                        AND mm.file_path != ''
                        AND {path_exists_sql}
                    ) THEN {size_expr} ELSE 0 END), 0) AS archived_bytes
                FROM message m
                LEFT JOIN message_media mm ON mm.message_row_id = m._id
                WHERE {chat_pred} AND m.message_type IN (1, 2, 3, 9, 13, 20)
                """,
                chat_params,
            ).fetchone()
            missing_files = int(m_row["missing_files"] or 0)
            archived_bytes = int(m_row["archived_bytes"] or 0)
        top_contributors: list[dict[str, Any]] = []
        if chat_type == "group":
            sender_expr = _android_sender_name_expr()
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
                WHERE {chat_pred} AND m.message_type IN (1, 2, 3, 9, 13, 20)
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
    else:
        chat_pred, chat_params = _ios_chat_filter(chat_id)
        if not _table_exists(conn, "ZWAMEDIAITEM"):
            return {
                "total_bytes": 0,
                "expected_bytes": 0,
                "archived_bytes": None,
                "total_files": 0,
                "missing_files": 0,
                "by_media_type": [],
                "top_contributors": [],
            }
        mi_cols = _table_columns(conn, "ZWAMEDIAITEM")
        size_expr = "COALESCE(mi.ZFILESIZE, 0)" if "ZFILESIZE" in mi_cols else "0"
        type_rows = conn.execute(
            f"""
            SELECT {_IOS_MEDIA_CASE} AS media_type, COUNT(*) AS cnt, COALESCE(SUM({size_expr}), 0) AS bytes
            FROM ZWAMESSAGE m
            JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            WHERE {chat_pred} AND m.ZMESSAGETYPE IN (1, 2, 3, 8, 11, 15)
            GROUP BY media_type
            ORDER BY bytes DESC
            """,
            chat_params,
        ).fetchall()
        missing_files = 0
        archived_bytes = None
        has_arch_copies = (
            conn.execute(
                "SELECT 1 FROM arch.sqlite_master WHERE type='table' AND name='archive_copies'"
            ).fetchone()
            is not None
        )
        if has_arch_copies and "ZMEDIALOCALPATH" in mi_cols:
            m_row = conn.execute(
                f"""
                SELECT
                    COALESCE(SUM(CASE WHEN (
                        mi.ZMEDIALOCALPATH IS NULL
                        OR mi.ZMEDIALOCALPATH = ''
                        OR NOT EXISTS (
                            SELECT 1 FROM arch.archive_copies ac
                            WHERE ac.original_path = 'Message/' || mi.ZMEDIALOCALPATH
                        )
                    ) THEN 1 ELSE 0 END), 0) AS missing_files,
                    COALESCE(SUM(CASE WHEN (
                        mi.ZMEDIALOCALPATH IS NOT NULL
                        AND mi.ZMEDIALOCALPATH != ''
                        AND EXISTS (
                            SELECT 1 FROM arch.archive_copies ac
                            WHERE ac.original_path = 'Message/' || mi.ZMEDIALOCALPATH
                        )
                    ) THEN {size_expr} ELSE 0 END), 0) AS archived_bytes
                FROM ZWAMESSAGE m
                LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
                WHERE {chat_pred} AND m.ZMESSAGETYPE IN (1, 2, 3, 8, 11, 15)
                """,
                chat_params,
            ).fetchone()
            missing_files = int(m_row["missing_files"] or 0)
            archived_bytes = int(m_row["archived_bytes"] or 0)
        top_contributors = []
        if chat_type == "group":
            contrib_rows = conn.execute(
                f"""
                SELECT
                    CASE
                        WHEN m.ZISFROMME = 1 THEN 'You'
                        ELSE COALESCE(NULLIF(ic.full_name, ''), NULLIF(ic.phone_number, ''), m.ZFROMJID, 'Unknown')
                    END AS name,
                    COUNT(*) AS file_count,
                    COALESCE(SUM({size_expr}), 0) AS bytes
                FROM ZWAMESSAGE m
                JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
                LEFT JOIN _ios_contacts ic ON ic.jid = m.ZFROMJID
                WHERE {chat_pred} AND m.ZMESSAGETYPE IN (1, 2, 3, 8, 11, 15)
                GROUP BY CASE WHEN m.ZISFROMME = 1 THEN '__me__' ELSE COALESCE(m.ZFROMJID, 'unknown') END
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

    total_bytes = sum(int(r["bytes"] or 0) for r in type_rows)
    total_files = sum(int(r["cnt"] or 0) for r in type_rows)
    return {
        "total_bytes": total_bytes,
        "expected_bytes": total_bytes,
        "archived_bytes": archived_bytes,
        "total_files": total_files,
        "missing_files": missing_files,
        "by_media_type": [
            {
                "media_type": r["media_type"],
                "count": int(r["cnt"] or 0),
                "bytes": int(r["bytes"] or 0),
            }
            for r in type_rows
        ],
        "top_contributors": top_contributors,
    }
