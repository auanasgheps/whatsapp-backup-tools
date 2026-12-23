"""Per-chat overview KPIs, media mix, voice breakdown, and group participation."""

from __future__ import annotations

import contextlib
import sqlite3
import statistics
from pathlib import Path
from typing import Any

from shared.db import open_readonly_sqlite

from ..group_members import _group_members_android, _group_members_ios
from ..sql_builder import (
    _clean_user_sql,
    _ios_chat_filter,
    _resolve_android_chat_filter,
    _resolve_android_chat_row_ids,
)
from ._common import (
    APPLE_EPOCH_OFFSET_S,
    PARTICIPATION_WINDOWS,
    collect_voice_durations,
    compute_conversation_balance,
    compute_participation_windows,
    table_columns,
    table_exists,
)
from ._dialects import (
    ANDROID_MEDIA_CASE,
    IOS_MEDIA_CASE,
    android_sender_name_expr,
    ios_sender_jid_expr,
)
from .calls import _query_android_calls_summary, _query_ios_calls_summary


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

    jid_cols = table_columns(conn, "jid") if table_exists(conn, "jid") else set()
    has_raw_string = "raw_string" in jid_cols
    roster_keys: set[str] = set()

    if table_exists(conn, "group_participant_user"):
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

    if not roster_keys and table_exists(conn, "group_participants"):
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
    return compute_participation_windows(sender_last_ts, roster_keys, ref_ts_ms, total)


def _ios_group_participation(
    conn: sqlite3.Connection,
    chat_id: str,
    chat_pred: str,
    chat_params: list[Any],
    members: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute active vs total current members across time windows for an iOS group chat."""
    ref_row = conn.execute(
        f"SELECT CAST(MAX((ZMESSAGEDATE + {APPLE_EPOCH_OFFSET_S}) * 1000) AS INTEGER) AS max_ts "
        "FROM ZWAMESSAGE WHERE ZMESSAGEDATE > 0"
    ).fetchone()
    ref_ts_ms = int(ref_row["max_ts"] or 0) if ref_row else 0

    roster_rows: list[sqlite3.Row] = []
    if table_exists(conn, "ZWAGROUPMEMBER"):
        gm_cols = table_columns(conn, "ZWAGROUPMEMBER")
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

    sender_jid_expr = ios_sender_jid_expr()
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
            CAST(MAX(CASE WHEN m.ZMESSAGEDATE > 0 THEN (m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET_S}) * 1000 ELSE 0 END) AS INTEGER) AS last_ts_ms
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
        for key, delta_ms in PARTICIPATION_WINDOWS:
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

    return compute_participation_windows(sender_last_ts, set(), ref_ts_ms, len(sender_last_ts))


def _query_preserved_counts(
    preserved_db_path: Path | None, chat_id: str, chat_type: str
) -> tuple[int, int]:
    preserved_count = 0
    non_revoked_preserved = 0
    if not preserved_db_path or not preserved_db_path.exists():
        return preserved_count, non_revoked_preserved
    try:
        with contextlib.closing(open_readonly_sqlite(preserved_db_path)) as p_conn:
            p_conn.row_factory = sqlite3.Row
            if table_exists(p_conn, "preserved_messages"):
                p_cols = table_columns(p_conn, "preserved_messages")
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
    except sqlite3.OperationalError:
        pass
    return preserved_count, non_revoked_preserved


def _query_android_chat_overview(
    ctx: Any, conn: sqlite3.Connection, chat_id: str, chat_type: str
) -> dict[str, Any] | None:
    row_ids = _resolve_android_chat_row_ids(
        conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
    )
    chat_pred, chat_params = _resolve_android_chat_filter(
        conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
    )
    if not row_ids:
        return None
    has_mm = table_exists(conn, "message_media")
    mm_cols = table_columns(conn, "message_media") if has_mm else set()
    mm_join = "LEFT JOIN message_media mm ON mm.message_row_id = m._id" if has_mm else ""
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
        {mm_join}
        WHERE {chat_pred} AND m.message_type != 7
        """,
        chat_params,
    ).fetchone()

    mix_rows = conn.execute(
        f"""
        SELECT {ANDROID_MEDIA_CASE} AS media_type, COUNT(*) AS cnt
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
        dur_rows = conn.execute(
            f"""
            SELECT m.from_me, mm.media_duration
            FROM message m
            JOIN message_media mm ON mm.message_row_id = m._id
            WHERE {chat_pred} AND m.message_type = 2 AND mm.media_duration > 0
            """,
            chat_params,
        ).fetchall()
        voice_durs, you_voice_durs, them_voice_durs = collect_voice_durations(dur_rows)

    balance = None
    most_active_users: list[dict[str, Any]] = []
    participation = None
    top_replied_users: list[dict[str, Any]] = []
    polls_count = 0

    if chat_type == "contact":
        bal_cur = conn.execute(
            f"SELECT m.from_me, m.text_data FROM message m WHERE {chat_pred} AND m.message_type != 7",
            chat_params,
        )
        balance = compute_conversation_balance(bal_cur)
    else:
        sender_expr = android_sender_name_expr()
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
                "pct": round((int(r["cnt"]) / total_non_svc) * 100, 1) if total_non_svc else 0.0,
            }
            for r in top_rows
        ]
        members = _group_members_android(conn, chat_id)
        participation = _android_group_participation(conn, chat_id, chat_pred, chat_params, members)
        if table_exists(conn, "message_quoted"):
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
        if table_exists(conn, "message_poll"):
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

    return {
        "agg": agg,
        "mix_rows": mix_rows,
        "calls": calls,
        "voice_durs": voice_durs,
        "you_voice_durs": you_voice_durs,
        "them_voice_durs": them_voice_durs,
        "balance": balance,
        "most_active_users": most_active_users,
        "participation": participation,
        "top_replied_users": top_replied_users,
        "polls_count": polls_count,
    }


def _query_ios_chat_overview(
    ctx: Any, conn: sqlite3.Connection, chat_id: str, chat_type: str
) -> dict[str, Any]:
    chat_pred, chat_params = _ios_chat_filter(chat_id)
    has_mi = table_exists(conn, "ZWAMEDIAITEM")
    mi_cols = table_columns(conn, "ZWAMEDIAITEM") if has_mi else set()
    mi_join = "LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM" if has_mi else ""
    dur_expr = "COALESCE(mi.ZMOVIEDURATION, 0)" if "ZMOVIEDURATION" in mi_cols else "0"
    ts_expr = f"(m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET_S})"

    agg = conn.execute(
        f"""
        SELECT
            COUNT(*) AS total_messages,
            COUNT(DISTINCT CASE WHEN m.ZMESSAGEDATE > 0 THEN date({ts_expr}, 'unixepoch', 'localtime') END) AS active_days,
            CAST(MIN(CASE WHEN m.ZMESSAGEDATE > 0 THEN {ts_expr} * 1000 END) AS INTEGER) AS first_ts_ms,
            CAST(MAX(CASE WHEN m.ZMESSAGEDATE > 0 THEN {ts_expr} * 1000 END) AS INTEGER) AS last_ts_ms,
            COALESCE(SUM(CASE WHEN m.ZMESSAGETYPE = 14 THEN 1 ELSE 0 END), 0) AS deleted_count,
            COALESCE(SUM(CASE WHEN m.ZMESSAGETYPE = 3 THEN {dur_expr} ELSE 0 END), 0) AS voice_duration_s
        FROM ZWAMESSAGE m
        {mi_join}
        WHERE {chat_pred} AND m.ZMESSAGETYPE != 6
        """,
        chat_params,
    ).fetchone()

    mix_rows = conn.execute(
        f"""
        SELECT {IOS_MEDIA_CASE} AS media_type, COUNT(*) AS cnt
        FROM ZWAMESSAGE m
        WHERE {chat_pred} AND m.ZMESSAGETYPE != 6
        GROUP BY media_type
        ORDER BY cnt DESC
        """,
        chat_params,
    ).fetchall()

    cs_cols = table_columns(conn, "ZWACHATSESSION")
    ident_col = ", ZCONTACTIDENTIFIER" if "ZCONTACTIDENTIFIER" in cs_cols else ""
    jid_row = conn.execute(
        f"SELECT ZCONTACTJID{ident_col} FROM ZWACHATSESSION WHERE Z_PK = CAST(? AS INTEGER)",
        (chat_id,),
    ).fetchone()
    chat_jids = list(dict.fromkeys(v for v in jid_row if v)) if jid_row else []
    calls = _query_ios_calls_summary(ctx, chat_jids, None)

    voice_durs: list[int] = []
    you_voice_durs: list[int] = []
    them_voice_durs: list[int] = []
    if "ZMOVIEDURATION" in mi_cols and int(agg["voice_duration_s"] or 0) > 0:
        dur_rows = conn.execute(
            f"""
            SELECT m.ZISFROMME, mi.ZMOVIEDURATION
            FROM ZWAMESSAGE m
            JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
            WHERE {chat_pred} AND m.ZMESSAGETYPE = 3 AND mi.ZMOVIEDURATION > 0
            """,
            chat_params,
        ).fetchall()
        voice_durs, you_voice_durs, them_voice_durs = collect_voice_durations(dur_rows)

    balance = None
    most_active_users: list[dict[str, Any]] = []
    participation = None
    polls_count = 0

    if chat_type == "contact":
        bal_cur = conn.execute(
            f"SELECT m.ZISFROMME, m.ZTEXT FROM ZWAMESSAGE m WHERE {chat_pred} AND m.ZMESSAGETYPE != 6",
            chat_params,
        )
        balance = compute_conversation_balance(bal_cur)
    else:
        total_non_svc = int(agg["total_messages"] or 0)
        sender_jid = ios_sender_jid_expr()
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
            LEFT JOIN _ios_contacts ic ON ic.jid = {sender_jid}
            WHERE {chat_pred} AND m.ZMESSAGETYPE != 6
              AND (m.ZISFROMME = 1 OR m.ZGROUPMEMBER IS NOT NULL OR (m.ZFROMJID IS NOT NULL AND m.ZFROMJID NOT LIKE '%@g.us'))
            GROUP BY CASE
                WHEN m.ZISFROMME = 1 THEN '__me__'
                ELSE COALESCE(
                    NULLIF(ic.phone_number, ''),
                    NULLIF(SUBSTR({sender_jid}, 1, INSTR({sender_jid} || '@', '@') - 1), ''),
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
                "pct": round((int(r["cnt"]) / total_non_svc) * 100, 1) if total_non_svc else 0.0,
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

    return {
        "agg": agg,
        "mix_rows": mix_rows,
        "calls": calls,
        "voice_durs": voice_durs,
        "you_voice_durs": you_voice_durs,
        "them_voice_durs": them_voice_durs,
        "balance": balance,
        "most_active_users": most_active_users,
        "participation": participation,
        "top_replied_users": [],
        "polls_count": polls_count,
    }


def _voice_side(durs: list[int]) -> dict[str, int]:
    return {
        "count": len(durs),
        "total_s": sum(durs),
        "avg_s": round(sum(durs) / len(durs)) if durs else 0,
        "median_s": round(statistics.median(durs)) if durs else 0,
    }


def query_chat_overview(
    ctx: Any, conn: sqlite3.Connection, chat_id: str, chat_type: str
) -> dict[str, Any]:
    """Query Tier 1/2 per-chat overview: KPIs, media mix, calls, and 1:1 balance or group leaders."""
    if ctx.source_type == "android":
        raw = _query_android_chat_overview(ctx, conn, chat_id, chat_type)
        if raw is None:
            return {"empty": True}
    else:
        raw = _query_ios_chat_overview(ctx, conn, chat_id, chat_type)

    agg = raw["agg"]
    voice_durs = raw["voice_durs"]
    preserved_count, non_revoked_preserved = _query_preserved_counts(
        ctx.preserved_db_path, chat_id, chat_type
    )
    revoked_in_db = int(agg["deleted_count"] or 0)
    deleted_total = max(revoked_in_db + non_revoked_preserved, preserved_count)

    voice_avg_s = round(sum(voice_durs) / len(voice_durs)) if voice_durs else 0
    voice_median_s = round(statistics.median(voice_durs)) if voice_durs else 0
    voice_breakdown = (
        {
            "you": _voice_side(raw["you_voice_durs"]),
            "them": _voice_side(raw["them_voice_durs"]),
        }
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
            {"media_type": r["media_type"], "count": int(r["cnt"] or 0)} for r in raw["mix_rows"]
        ],
        "calls": raw["calls"],
        "balance": raw["balance"],
        "most_active_users": raw["most_active_users"],
        "participation": raw["participation"],
        "top_replied_users": raw["top_replied_users"],
        "polls_count": raw["polls_count"],
    }
