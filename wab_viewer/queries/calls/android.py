"""Android call-log and in-chat call-bubble SQL queries."""

from __future__ import annotations

import contextlib
import sqlite3

from ...db_cache import _ensure_jid_map_resolved
from ._common import _build_chat_call_bubble, _get_contacts_lookup
from ._dialects import (
    _get_call_log_present_jids,
    _map_android_call_outcome,
    _resolve_android_call_targets,
    _resolve_android_caller_info,
)


def _query_android_calls(
    conn: sqlite3.Connection,
    filter_type: str,
    arch_conn: sqlite3.Connection | None,
    fetch_limit: int | None,
) -> list[dict]:
    """Query voice and video call history from Android msgstore.db."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='call_log'"
    ).fetchone()
    if not has_table:
        return []

    cl_cols = {r[1] for r in conn.execute("PRAGMA table_info(call_log)").fetchall()}
    has_video = "video_call" in cl_cols
    has_duration = "duration" in cl_cols
    has_result = "call_result" in cl_cols
    has_from_me = "from_me" in cl_cols
    has_timestamp = "timestamp" in cl_cols
    has_group = "group_jid_row_id" in cl_cols
    has_jid_row = "jid_row_id" in cl_cols

    _ensure_jid_map_resolved(conn, arch_conn)

    has_chat_table = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat'").fetchone()
    )
    chat_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(chat)").fetchall()}
        if has_chat_table
        else set()
    )
    has_account_jid = "account_jid_row_id" in chat_cols
    has_ldn = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lid_display_name'"
        ).fetchone()
    )

    video_expr = "COALESCE(cl.video_call, 0)" if has_video else "0"
    dur_expr = "COALESCE(cl.duration, 0)" if has_duration else "0"
    result_expr = "COALESCE(cl.call_result, 0)" if has_result else "0"
    from_me_expr = "COALESCE(cl.from_me, 0)" if has_from_me else "0"
    ts_expr = "COALESCE(cl.timestamp, 0)" if has_timestamp else "0"
    is_group_expr = (
        "CASE WHEN cl.group_jid_row_id IS NOT NULL AND cl.group_jid_row_id > 0 THEN 1 ELSE 0 END"
        if has_group
        else "0"
    )
    caller_join = (
        """
        LEFT JOIN jid j_caller ON j_caller._id = cl.jid_row_id
        LEFT JOIN _jid_map_resolved jm_caller ON jm_caller.lid_row_id = cl.jid_row_id
        LEFT JOIN jid j_caller_real ON j_caller_real._id = jm_caller.jid_row_id
        """
        if has_jid_row
        else ""
    )
    chat_joins_parts: list[str] = []
    chat_id_candidates: list[str] = []
    chat_subj_candidates: list[str] = []
    if has_chat_table:
        if has_group:
            chat_joins_parts.append(
                "LEFT JOIN chat c_group ON c_group.jid_row_id = cl.group_jid_row_id"
            )
        if has_jid_row:
            chat_joins_parts.append(
                "LEFT JOIN chat c_direct ON c_direct.jid_row_id = cl.jid_row_id"
            )
            chat_joins_parts.append(
                "LEFT JOIN chat c_canon ON c_canon.jid_row_id = jm_caller.jid_row_id"
            )
            chat_id_candidates.extend(["c_direct._id", "c_canon._id"])
            chat_subj_candidates.extend(["c_direct.subject", "c_canon.subject"])
            if has_account_jid:
                chat_joins_parts.append(
                    "LEFT JOIN chat c_acc ON c_acc.account_jid_row_id = cl.jid_row_id"
                )
                chat_joins_parts.append(
                    "LEFT JOIN chat c_acc_canon ON c_acc_canon.account_jid_row_id = jm_caller.jid_row_id"
                )
                chat_id_candidates.extend(["c_acc._id", "c_acc_canon._id"])
                chat_subj_candidates.extend(["c_acc.subject", "c_acc_canon.subject"])
    chat_join = "\n        ".join(chat_joins_parts)
    if has_chat_table and has_group and chat_id_candidates:
        co_id = ", ".join(chat_id_candidates)
        co_subj = ", ".join(chat_subj_candidates)
        chat_row_id_expr = (
            "CASE WHEN cl.group_jid_row_id IS NOT NULL AND cl.group_jid_row_id > 0 "
            f"THEN c_group._id ELSE COALESCE({co_id}) END"
        )
        chat_subject_expr = (
            "CASE WHEN cl.group_jid_row_id IS NOT NULL AND cl.group_jid_row_id > 0 "
            f"THEN c_group.subject ELSE COALESCE({co_subj}) END"
        )
    elif has_chat_table and chat_id_candidates:
        chat_row_id_expr = f"COALESCE({', '.join(chat_id_candidates)})"
        chat_subject_expr = f"COALESCE({', '.join(chat_subj_candidates)})"
    elif has_chat_table and has_group:
        chat_row_id_expr = "c_group._id"
        chat_subject_expr = "c_group.subject"
    else:
        chat_row_id_expr = "NULL"
        chat_subject_expr = "NULL"

    jid_cols = (
        {row[1] for row in conn.execute("PRAGMA table_info(jid)").fetchall()}
        if has_jid_row
        else set()
    )
    caller_non_lid_expr = (
        "CASE WHEN j_caller.server != 'lid' THEN j_caller.user END"
        if "server" in jid_cols
        else "CASE WHEN COALESCE(j_caller.raw_string, '') NOT LIKE '%@lid' THEN j_caller.user END"
    )
    con_caller_join = (
        f"""
        LEFT JOIN _contacts_resolved con_caller ON con_caller.clean_number = COALESCE(
            j_caller_real.user,
            {caller_non_lid_expr},
            j_caller.user
        )
        """
        if has_jid_row
        else ""
    )
    ldn_caller_join = (
        "LEFT JOIN lid_display_name ldn_caller ON ldn_caller.lid_row_id = cl.jid_row_id"
        if (has_ldn and has_jid_row)
        else ""
    )
    ldn_col = (
        "ldn_caller.display_name AS ldn_display_name,"
        if (has_ldn and has_jid_row)
        else "NULL AS ldn_display_name,"
    )

    where_parts: list[str] = []
    if filter_type == "video" and has_video:
        where_parts.append(f"{video_expr} = 1")
    elif filter_type == "missed" and (has_from_me or has_result):
        missed_conds: list[str] = []
        if has_from_me:
            missed_conds.append(f"{from_me_expr} = 0")
        if has_duration:
            missed_conds.append(f"{dur_expr} = 0")
        if has_result:
            missed_conds.append(f"{result_expr} IN (2, 3, 5)")
        if missed_conds:
            where_parts.append(" AND ".join(missed_conds))
    where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

    limit_sql = f"LIMIT {int(fetch_limit)}" if fetch_limit is not None else ""

    sql = f"""
        SELECT
            cl._id AS call_log_id,
            COALESCE(NULLIF(cl.call_id, ''), 'call_' || cl._id) AS id,
            {from_me_expr} AS from_me,
            {ts_expr} AS timestamp_ms,
            {dur_expr} AS duration,
            {video_expr} AS is_video,
            {result_expr} AS call_result,
            {is_group_expr} AS is_group_call,
            COALESCE(
                j_caller_real.user,
                {caller_non_lid_expr},
                j_caller.user
            ) AS caller_number,
            COALESCE(j_caller_real.raw_string, j_caller.raw_string) AS caller_raw,
            con_caller.display_name AS con_display_name,
            con_caller.folder AS con_folder,
            {ldn_col}
            {chat_row_id_expr} AS chat_row_id,
            {chat_subject_expr} AS chat_subject
        FROM call_log cl
        {caller_join}
        {chat_join}
        {con_caller_join}
        {ldn_caller_join}
        {where_sql}
        GROUP BY cl._id
        ORDER BY {ts_expr} DESC
        {limit_sql}
    """
    rows = conn.execute(sql).fetchall()
    contacts_map = _get_contacts_lookup(arch_conn, conn)
    results = []
    seen_call_log_ids: set[int] = set()
    for r in rows:
        row_dict = dict(r)
        cl_id = int(row_dict["call_log_id"])
        if cl_id in seen_call_log_ids:
            continue
        seen_call_log_ids.add(cl_id)
        from_me = int(row_dict["from_me"])
        result_code = int(row_dict["call_result"])
        is_video = bool(row_dict["is_video"] == 1)
        duration_sec = max(0, int(row_dict["duration"] or 0))
        call_type, _ = _map_android_call_outcome(from_me, result_code, duration_sec)

        if filter_type == "missed" and call_type != "missed":
            continue
        if filter_type == "video" and not is_video:
            continue

        raw_num, caller_phone, caller_name = _resolve_android_caller_info(row_dict, contacts_map)

        is_group_call = bool(row_dict.get("is_group_call") == 1)
        if is_group_call:
            chat_id_val = (
                str(row_dict["chat_row_id"])
                if row_dict["chat_row_id"] is not None
                else (raw_num or "call")
            )
        else:
            chat_id_val = raw_num or (
                str(row_dict["chat_row_id"]) if row_dict["chat_row_id"] is not None else "call"
            )

        ts_ms = int(row_dict["timestamp_ms"])
        results.append(
            {
                "id": str(row_dict["id"]),
                "caller_name": caller_name,
                "caller_phone": caller_phone,
                "chat_id": chat_id_val,
                "call_type": call_type,
                "is_missed": bool(call_type == "missed"),
                "from_me": bool(from_me == 1),
                "is_video": is_video,
                "duration": duration_sec,
                "timestamp": int(round(ts_ms / 1000)),
                "timestamp_ms": ts_ms,
                "is_group": is_group_call,
                "is_preserved": False,
            }
        )
    return results


def _query_android_chat_calls(
    conn: sqlite3.Connection,
    arch_conn: sqlite3.Connection | None,
    chat_id: str,
    chat_type: str,
    before_ms: int | None,
    after_ms: int | None,
    before_inclusive: bool,
    after_inclusive: bool,
    limit: int,
    row_ids_cache: dict[tuple[str, str], list[int]],
) -> list[dict]:
    """Query calls belonging to a single Android chat within the requested window."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='call_log'"
    ).fetchone()
    if not has_table:
        return []

    cl_cols = {r[1] for r in conn.execute("PRAGMA table_info(call_log)").fetchall()}
    if "timestamp" not in cl_cols or "jid_row_id" not in cl_cols:
        return []

    has_video = "video_call" in cl_cols
    has_duration = "duration" in cl_cols
    has_result = "call_result" in cl_cols
    has_from_me = "from_me" in cl_cols
    has_group = "group_jid_row_id" in cl_cols
    has_call_id = "call_id" in cl_cols

    if chat_type == "group" and not has_group:
        return []

    present_contacts, present_groups = _get_call_log_present_jids(conn)
    if chat_type == "group" and not present_groups:
        return []
    if chat_type != "group" and not present_contacts:
        return []

    contact_jid_ids, group_jid_ids = _resolve_android_call_targets(
        conn, arch_conn, chat_id, chat_type, row_ids_cache
    )
    if chat_type == "group":
        matching_groups = group_jid_ids.intersection(present_groups)
        if not matching_groups:
            return []
        target_ids = sorted(matching_groups)
        scope_ph = ",".join("?" * len(target_ids))
        scope_pred = f"cl.group_jid_row_id IN ({scope_ph})"
        scope_params: list = list(target_ids)
    else:
        matching_contacts = contact_jid_ids.intersection(present_contacts)
        if not matching_contacts:
            return []
        target_ids = sorted(matching_contacts)
        scope_ph = ",".join("?" * len(target_ids))
        if has_group:
            scope_pred = (
                f"cl.jid_row_id IN ({scope_ph}) "
                "AND (cl.group_jid_row_id IS NULL OR cl.group_jid_row_id = 0)"
            )
        else:
            scope_pred = f"cl.jid_row_id IN ({scope_ph})"
        scope_params = list(target_ids)

    where_parts = [scope_pred]
    params: list = list(scope_params)
    if before_ms is not None:
        op = "<=" if before_inclusive else "<"
        where_parts.append(f"cl.timestamp {op} ?")
        params.append(before_ms)
    if after_ms is not None:
        op = ">=" if after_inclusive else ">"
        where_parts.append(f"cl.timestamp {op} ?")
        params.append(after_ms)

    order_dir = "ASC" if (after_ms is not None and before_ms is None) else "DESC"
    params.append(limit)

    ctx = None
    try:
        from ...context import get_viewer_context

        ctx = get_viewer_context()
    except Exception:
        ctx = None

    if ctx is not None:
        has_ldn = ctx.caps.has_lid_dn
        non_lid_cond = (
            "j_caller.server != 'lid'"
            if ctx.caps.has_jid_server
            else "COALESCE(j_caller.raw_string, '') NOT LIKE '%@lid'"
        )
    else:
        has_ldn = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lid_display_name'"
            ).fetchone()
        )
        jid_cols = {r[1] for r in conn.execute("PRAGMA table_info(jid)").fetchall()}
        non_lid_cond = (
            "j_caller.server != 'lid'"
            if "server" in jid_cols
            else "COALESCE(j_caller.raw_string, '') NOT LIKE '%@lid'"
        )
    id_expr = (
        "COALESCE(NULLIF(cl.call_id, ''), 'call_' || cl._id)"
        if has_call_id
        else "'call_' || cl._id"
    )
    video_expr = "COALESCE(cl.video_call, 0)" if has_video else "0"
    dur_expr = "COALESCE(cl.duration, 0)" if has_duration else "0"
    result_expr = "COALESCE(cl.call_result, 0)" if has_result else "0"
    from_me_expr = "COALESCE(cl.from_me, 0)" if has_from_me else "0"
    is_group_expr = (
        "CASE WHEN cl.group_jid_row_id IS NOT NULL AND cl.group_jid_row_id > 0 THEN 1 ELSE 0 END"
        if has_group
        else "0"
    )
    ldn_join = (
        "LEFT JOIN lid_display_name ldn_caller ON ldn_caller.lid_row_id = cl.jid_row_id"
        if has_ldn
        else ""
    )
    ldn_col = (
        "ldn_caller.display_name AS ldn_display_name," if has_ldn else "NULL AS ldn_display_name,"
    )

    sql = f"""
        SELECT
            cl._id AS call_log_id,
            {id_expr} AS id,
            {from_me_expr} AS from_me,
            cl.timestamp AS timestamp_ms,
            {dur_expr} AS duration,
            {video_expr} AS is_video,
            {result_expr} AS call_result,
            {is_group_expr} AS is_group_call,
            COALESCE(
                j_caller_real.user,
                CASE WHEN {non_lid_cond} THEN j_caller.user END,
                j_caller.user
            ) AS caller_number,
            con_caller.display_name AS con_display_name,
            con_caller.folder AS con_folder,
            {ldn_col}
            NULL AS chat_subject
        FROM call_log cl
        LEFT JOIN jid j_caller ON j_caller._id = cl.jid_row_id
        LEFT JOIN _jid_map_resolved jm_caller ON jm_caller.lid_row_id = cl.jid_row_id
        LEFT JOIN jid j_caller_real ON j_caller_real._id = jm_caller.jid_row_id
        LEFT JOIN _contacts_resolved con_caller ON con_caller.clean_number = COALESCE(
            j_caller_real.user,
            CASE WHEN {non_lid_cond} THEN j_caller.user END,
            j_caller.user
        )
        {ldn_join}
        WHERE {" AND ".join(where_parts)}
        ORDER BY cl.timestamp {order_dir}, cl._id {order_dir}
        LIMIT ?
    """
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    if not rows:
        return []

    participant_counts: dict[int, int] = {}
    if chat_type == "group":
        has_parts = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='call_log_participant_v2'"
            ).fetchone()
        )
        if has_parts:
            p_cols = {
                r[1] for r in conn.execute("PRAGMA table_info(call_log_participant_v2)").fetchall()
            }
            if "call_log_row_id" in p_cols:
                row_pks = [r["call_log_id"] for r in rows]
                ph = ",".join("?" * len(row_pks))
                with contextlib.suppress(sqlite3.OperationalError):
                    for pr in conn.execute(
                        f"SELECT call_log_row_id, COUNT(*) FROM call_log_participant_v2 WHERE call_log_row_id IN ({ph}) GROUP BY call_log_row_id",
                        row_pks,
                    ).fetchall():
                        participant_counts[int(pr[0])] = int(pr[1])

    contacts_map = _get_contacts_lookup(arch_conn, conn) if chat_type == "group" else {}
    bubbles: list[dict] = []
    for row_dict in rows:
        from_me_int = int(row_dict["from_me"] or 0)
        from_me = from_me_int == 1
        duration_sec = max(0, int(row_dict["duration"] or 0))
        is_video = bool(row_dict["is_video"] == 1)
        result_code = int(row_dict["call_result"] or 0)
        call_type, outcome = _map_android_call_outcome(from_me_int, result_code, duration_sec)
        is_group = bool(row_dict.get("is_group_call") == 1) or chat_type == "group"

        sender_name = None
        if is_group and not from_me:
            _, _, sender_name = _resolve_android_caller_info(row_dict, contacts_map)

        parts_count = participant_counts.get(int(row_dict["call_log_id"]), 1 if not is_group else 2)
        bubbles.append(
            _build_chat_call_bubble(
                str(row_dict["id"]),
                "android",
                int(row_dict["timestamp_ms"]),
                from_me,
                is_video,
                call_type,
                outcome,
                duration_sec,
                parts_count,
                is_group,
                sender_name,
                False,
                None,
                None,
                "android",
            )
        )
    return bubbles
