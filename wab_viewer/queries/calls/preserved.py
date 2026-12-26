"""Preserved-messages database call-log and in-chat call-bubble SQL queries."""

from __future__ import annotations

import json
import sqlite3

from ._common import _build_chat_call_bubble
from ._dialects import (
    _map_android_call_outcome,
    _map_ios_call_outcome,
    _resolve_preserved_call_jids,
)


def _query_preserved_calls(
    pres_conn: sqlite3.Connection | None,
    filter_type: str,
    fetch_limit: int | None,
) -> list[dict]:
    """Query preserved calls from preserved_messages.db."""
    if pres_conn is None:
        return []

    try:
        has_table = pres_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='preserved_calls'"
        ).fetchone()
        if not has_table:
            return []

        cols = {r[1] for r in pres_conn.execute("PRAGMA table_info(preserved_calls)").fetchall()}
        dur_expr = (
            "duration_seconds"
            if "duration_seconds" in cols
            else ("duration_sec" if "duration_sec" in cols else "0")
        )
        video_expr = (
            "is_video" if "is_video" in cols else ("video_call" if "video_call" in cols else "0")
        )
        chat_jid_expr = "chat_jid" if "chat_jid" in cols else "NULL"

        where_parts: list[str] = []
        if filter_type == "video":
            where_parts.append(f"{video_expr} = 1")
        elif filter_type == "missed":
            missed_pres_conds: list[str] = ["from_me = 0"]
            if "duration_seconds" in cols or "duration_sec" in cols:
                missed_pres_conds.append(f"{dur_expr} = 0")
            if "call_result" in cols:
                missed_pres_conds.append("call_result IN (2, 3, 5)")
            where_parts.append(" AND ".join(missed_pres_conds))
        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
        limit_sql = f"LIMIT {int(fetch_limit)}" if fetch_limit is not None else ""

        rows = pres_conn.execute(f"""
            SELECT
                call_id,
                chat_id,
                {chat_jid_expr} AS chat_jid,
                caller_jid,
                caller_name,
                from_me,
                timestamp_ms,
                {dur_expr} AS duration_seconds,
                {video_expr} AS is_video,
                call_result
            FROM preserved_calls
            {where_sql}
            ORDER BY timestamp_ms DESC
            {limit_sql}
        """).fetchall()
    except sqlite3.OperationalError:
        return []

    results = []
    for r in rows:
        row_dict = dict(r)
        from_me = int(row_dict["from_me"])
        is_video = bool(row_dict["is_video"] == 1)
        duration_sec = max(0, int(row_dict["duration_seconds"] or 0))

        if duration_sec > 0:
            call_type = "outgoing" if from_me == 1 else "incoming"
        elif from_me == 1:
            call_type = "outgoing"
        else:
            call_type = "missed"

        if filter_type == "missed" and call_type != "missed":
            continue
        if filter_type == "video" and not is_video:
            continue

        c_jid = row_dict["caller_jid"] or ""
        caller_phone = f"+{c_jid.split('@')[0]}" if "@" in c_jid else c_jid
        caller_name = row_dict["caller_name"] or caller_phone or "Unknown"
        chat_id_val = str(row_dict["chat_id"]) if row_dict["chat_id"] else "call"

        ts_ms = int(row_dict["timestamp_ms"])
        is_group_call = bool(
            row_dict.get("is_group_call") == 1 or ("@g.us" in (row_dict.get("chat_jid") or ""))
        )
        results.append(
            {
                "id": str(row_dict["call_id"]),
                "caller_name": caller_name,
                "caller_phone": caller_phone,
                "chat_id": chat_id_val,
                "call_type": call_type,
                "is_missed": bool(call_type == "missed"),
                "from_me": bool(call_type == "outgoing"),
                "is_video": is_video,
                "duration": int(row_dict["duration_seconds"] or 0),
                "timestamp": int(round(ts_ms / 1000)),
                "timestamp_ms": ts_ms,
                "is_group": is_group_call,
                "is_preserved": True,
            }
        )
    return results


def _query_preserved_chat_calls(
    pres_conn: sqlite3.Connection | None,
    wa_conn: sqlite3.Connection | None,
    source_type: str,
    chat_id: str,
    chat_type: str,
    before_ms: int | None,
    after_ms: int | None,
    before_inclusive: bool,
    after_inclusive: bool,
    limit: int,
    row_ids_cache: dict[tuple[str, str], list[int]],
) -> list[dict]:
    """Query preserved calls belonging to a single chat within the requested window."""
    if pres_conn is None:
        return []

    try:
        has_table = pres_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='preserved_calls'"
        ).fetchone()
        if not has_table:
            return []

        cols = {r[1] for r in pres_conn.execute("PRAGMA table_info(preserved_calls)").fetchall()}
        dur_expr = (
            "duration_seconds"
            if "duration_seconds" in cols
            else ("duration_sec" if "duration_sec" in cols else "0")
        )
        video_expr = (
            "is_video" if "is_video" in cols else ("video_call" if "video_call" in cols else "0")
        )
        has_chat_jid = "chat_jid" in cols
        has_is_group = "is_group_call" in cols
        has_parts = "participants" in cols
        has_pres_at = "preserved_at" in cols
        has_platform = "source_platform" in cols

        cand_jids = _resolve_preserved_call_jids(
            wa_conn, source_type, chat_id, chat_type, row_ids_cache
        )
        where_parts: list[str] = []
        params: list = []

        if has_chat_jid and cand_jids:
            ph = ",".join("?" * len(cand_jids))
            where_parts.append(f"(chat_id = ? OR chat_jid IN ({ph}))")
            params.append(str(chat_id))
            params.extend(cand_jids)
        else:
            where_parts.append("chat_id = ?")
            params.append(str(chat_id))

        if has_is_group:
            where_parts.append("COALESCE(is_group_call, 0) = ?")
            params.append(1 if chat_type == "group" else 0)

        if before_ms is not None:
            op = "<=" if before_inclusive else "<"
            where_parts.append(f"timestamp_ms {op} ?")
            params.append(before_ms)
        if after_ms is not None:
            op = ">=" if after_inclusive else ">"
            where_parts.append(f"timestamp_ms {op} ?")
            params.append(after_ms)

        order_dir = "ASC" if (after_ms is not None and before_ms is None) else "DESC"
        params.append(limit)

        group_col = (
            "COALESCE(is_group_call, 0) AS is_group_call,"
            if has_is_group
            else "0 AS is_group_call,"
        )
        parts_col = "participants," if has_parts else "NULL AS participants,"
        pres_at_col = "preserved_at," if has_pres_at else "NULL AS preserved_at,"
        platform_col = "source_platform," if has_platform else "NULL AS source_platform,"

        rows = [
            dict(r)
            for r in pres_conn.execute(
                f"""
                SELECT
                    call_id,
                    caller_jid,
                    caller_name,
                    from_me,
                    timestamp_ms,
                    {dur_expr} AS duration_seconds,
                    {video_expr} AS is_video,
                    call_result,
                    {group_col}
                    {parts_col}
                    {pres_at_col}
                    {platform_col}
                    chat_id
                FROM preserved_calls
                WHERE {" AND ".join(where_parts)}
                ORDER BY timestamp_ms {order_dir}
                LIMIT ?
                """,
                params,
            ).fetchall()
        ]
    except sqlite3.OperationalError:
        return []

    bubbles: list[dict] = []
    for row_dict in rows:
        from_me_int = int(row_dict.get("from_me") or 0)
        from_me = from_me_int == 1
        duration_sec = max(0, int(row_dict.get("duration_seconds") or 0))
        is_video = bool(row_dict.get("is_video") == 1)
        result_code = int(row_dict.get("call_result") or 0)
        platform = str(row_dict.get("source_platform") or source_type or "").lower()
        if platform == "ios":
            call_type, outcome = _map_ios_call_outcome(from_me_int, result_code, duration_sec)
        else:
            call_type, outcome = _map_android_call_outcome(from_me_int, result_code, duration_sec)

        is_group = bool(row_dict.get("is_group_call") == 1) or chat_type == "group"
        parts_count = 1 if not is_group else 2
        raw_parts = row_dict.get("participants")
        if raw_parts:
            try:
                parsed_parts = json.loads(raw_parts) if isinstance(raw_parts, str) else raw_parts
                if isinstance(parsed_parts, list) and parsed_parts:
                    parts_count = len(parsed_parts)
            except (TypeError, ValueError):
                pass

        sender_name = row_dict.get("caller_name") if (is_group and not from_me) else None
        bubbles.append(
            _build_chat_call_bubble(
                str(row_dict["call_id"]),
                "preserved",
                int(row_dict["timestamp_ms"]),
                from_me,
                is_video,
                call_type,
                outcome,
                duration_sec,
                parts_count,
                is_group,
                sender_name,
                True,
                "deleted_on_device",
                row_dict.get("preserved_at"),
                row_dict.get("source_platform"),
            )
        )
    return bubbles
