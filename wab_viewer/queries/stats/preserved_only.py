"""Statistics queries backed exclusively by preserved_messages.db in preserved_only mode."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ._common import (
    CONVERSATION_GAP_MS,
    build_chat_storage_result,
    compute_streak_and_peak,
    format_chat_dist,
)

_MEDIA_TYPES = ("image", "video", "audio", "document", "sticker", "gif")


def _get_pres(ctx: Any) -> sqlite3.Connection | None:
    return ctx.get_preserved()


def query_po_global_overview(
    ctx: Any, _conn: sqlite3.Connection | None, include_archived: bool
) -> dict[str, Any]:
    pres = _get_pres(ctx)
    if pres is None:
        return {
            "total_messages": 0,
            "dm_messages": 0,
            "group_messages": 0,
            "min_ts_ms": None,
            "max_ts_ms": None,
            "total_chats": 0,
            "dm_chats": 0,
            "group_chats": 0,
            "archived_chats": 0,
            "media_files": 0,
            "calls": None,
        }
    arch_pred = "1=1" if include_archived else "COALESCE(pc.is_archived, 0) = 0"
    msg_row = pres.execute(
        f"""
        SELECT
            COUNT(*) AS total_messages,
            COALESCE(SUM(CASE WHEN pm.chat_type = 'contact' THEN 1 ELSE 0 END), 0) AS dm_messages,
            COALESCE(SUM(CASE WHEN pm.chat_type = 'group' THEN 1 ELSE 0 END), 0) AS group_messages,
            COALESCE(SUM(CASE WHEN pm.media_type IN {_MEDIA_TYPES} THEN 1 ELSE 0 END), 0) AS media_files,
            MIN(CASE WHEN pm.timestamp_ms > 0 THEN pm.timestamp_ms END) AS min_ts_ms,
            MAX(CASE WHEN pm.timestamp_ms > 0 THEN pm.timestamp_ms END) AS max_ts_ms
        FROM preserved_messages pm
        LEFT JOIN preserved_chats pc
          ON pc.chat_id = pm.chat_id AND pc.chat_type = pm.chat_type
        WHERE pm.media_type != 'service' AND {arch_pred}
        """
    ).fetchone()
    chat_row = pres.execute(
        f"""
        SELECT
            COUNT(*) AS total_chats,
            COALESCE(SUM(CASE WHEN pc.chat_type = 'contact' THEN 1 ELSE 0 END), 0) AS dm_chats,
            COALESCE(SUM(CASE WHEN pc.chat_type = 'group' THEN 1 ELSE 0 END), 0) AS group_chats,
            COALESCE(SUM(CASE WHEN COALESCE(pc.is_archived, 0) != 0 THEN 1 ELSE 0 END), 0) AS archived_chats
        FROM preserved_chats pc
        WHERE {arch_pred}
        """
    ).fetchone()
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
        "calls": None,
    }


def query_po_global_activity(
    ctx: Any, _conn: sqlite3.Connection | None, include_archived: bool
) -> dict[str, Any]:
    pres = _get_pres(ctx)
    if pres is None:
        return {
            "yearly_messages": [],
            "top_chats_messages": [],
            "top_chats_span": [],
            "largest_groups": [],
            "largest_groups_no_communities": [],
        }
    arch_pred = "1=1" if include_archived else "COALESCE(pc.is_archived, 0) = 0"
    yearly_rows = pres.execute(
        f"""
        SELECT
            strftime('%Y', pm.timestamp_ms / 1000, 'unixepoch', 'localtime') AS yr,
            COALESCE(SUM(CASE WHEN pm.chat_type = 'contact' THEN 1 ELSE 0 END), 0) AS dm_count,
            COALESCE(SUM(CASE WHEN pm.chat_type = 'group' THEN 1 ELSE 0 END), 0) AS group_count
        FROM preserved_messages pm
        LEFT JOIN preserved_chats pc
          ON pc.chat_id = pm.chat_id AND pc.chat_type = pm.chat_type
        WHERE pm.media_type != 'service' AND pm.timestamp_ms > 0 AND {arch_pred}
        GROUP BY yr
        ORDER BY yr ASC
        """
    ).fetchall()
    top_rows = pres.execute(
        f"""
        SELECT
            pm.chat_id,
            pm.chat_type,
            COALESCE(pc.subject, pm.chat_id) AS name,
            COUNT(*) AS cnt,
            MIN(CASE WHEN pm.timestamp_ms > 0 THEN pm.timestamp_ms END) AS first_ts_ms,
            MAX(CASE WHEN pm.timestamp_ms > 0 THEN pm.timestamp_ms END) AS last_ts_ms,
            COUNT(DISTINCT date(pm.timestamp_ms / 1000, 'unixepoch', 'localtime')) AS active_days
        FROM preserved_messages pm
        LEFT JOIN preserved_chats pc
          ON pc.chat_id = pm.chat_id AND pc.chat_type = pm.chat_type
        WHERE pm.media_type != 'service' AND {arch_pred}
        GROUP BY pm.chat_id, pm.chat_type
        ORDER BY cnt DESC
        LIMIT 10
        """
    ).fetchall()
    group_rows = pres.execute(
        f"""
        SELECT chat_id, COALESCE(subject, chat_id) AS name, members_json
        FROM preserved_chats pc
        WHERE pc.chat_type = 'group' AND {arch_pred}
        """
    ).fetchall()
    largest_groups = []
    for g in group_rows:
        cnt = 0
        if g["members_json"]:
            try:
                parsed = json.loads(g["members_json"])
                if isinstance(parsed, list):
                    cnt = len(parsed)
            except (TypeError, ValueError):
                cnt = 0
        largest_groups.append({"chat_id": g["chat_id"], "name": g["name"], "member_count": cnt})
    largest_groups.sort(key=lambda x: x["member_count"], reverse=True)
    largest_groups = largest_groups[:10]

    return {
        "yearly_messages": [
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
            for r in top_rows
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
            for r in top_rows
        ],
        "largest_groups": largest_groups,
        "largest_groups_no_communities": largest_groups,
    }


def query_po_global_users(
    ctx: Any, _conn: sqlite3.Connection | None, include_archived: bool
) -> dict[str, Any]:
    pres = _get_pres(ctx)
    if pres is None:
        return {"most_active_group_users": [], "most_active_contacts": []}
    arch_pred = "1=1" if include_archived else "COALESCE(pc.is_archived, 0) = 0"
    group_users = pres.execute(
        f"""
        SELECT
            pm.sender AS name,
            pm.sender AS canonical_id,
            COUNT(DISTINCT pm.chat_id) AS group_count,
            COUNT(*) AS message_count
        FROM preserved_messages pm
        LEFT JOIN preserved_chats pc
          ON pc.chat_id = pm.chat_id AND pc.chat_type = pm.chat_type
        WHERE pm.chat_type = 'group' AND pm.media_type != 'service'
          AND pm.from_me = 0 AND {arch_pred}
        GROUP BY pm.sender
        ORDER BY message_count DESC
        LIMIT 15
        """
    ).fetchall()
    dm_rows = pres.execute(
        f"""
        SELECT
            pm.chat_id,
            COALESCE(pc.subject, pm.chat_id) AS name,
            COUNT(*) AS message_count,
            COALESCE(SUM(CASE WHEN pm.from_me = 1 THEN 1 ELSE 0 END), 0) AS sent_count,
            COALESCE(SUM(CASE WHEN pm.from_me = 0 THEN 1 ELSE 0 END), 0) AS received_count
        FROM preserved_messages pm
        LEFT JOIN preserved_chats pc
          ON pc.chat_id = pm.chat_id AND pc.chat_type = pm.chat_type
        WHERE pm.chat_type = 'contact' AND pm.media_type != 'service' AND {arch_pred}
        GROUP BY pm.chat_id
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
            for r in group_users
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


def query_po_global_storage(
    ctx: Any, _conn: sqlite3.Connection | None, include_archived: bool
) -> dict[str, Any]:
    pres = _get_pres(ctx)
    if pres is None:
        return {
            "by_media_type": [],
            "heaviest_chats": [],
            "media_distribution": {
                "total_bytes": 0,
                "total_count": 0,
                "chat_count": 0,
                "by_size": [],
                "by_count": [],
            },
            "heaviest_files": [],
            "dedup": None,
            "missing_files": 0,
            "archived_bytes": 0,
            "expected_bytes": 0,
        }
    arch_pred = "1=1" if include_archived else "COALESCE(pc.is_archived, 0) = 0"
    type_rows = pres.execute(
        f"""
        SELECT pm.media_type, COUNT(*) AS cnt, COALESCE(SUM(pm.media_size), 0) AS logical_bytes
        FROM preserved_messages pm
        LEFT JOIN preserved_chats pc
          ON pc.chat_id = pm.chat_id AND pc.chat_type = pm.chat_type
        WHERE pm.media_type IN {_MEDIA_TYPES} AND {arch_pred}
        GROUP BY pm.media_type
        ORDER BY logical_bytes DESC
        """
    ).fetchall()
    dist_rows = pres.execute(
        f"""
        SELECT
            pm.chat_id,
            pm.chat_type,
            COALESCE(pc.subject, pm.chat_id) AS name,
            COUNT(*) AS file_count,
            COALESCE(SUM(pm.media_size), 0) AS bytes
        FROM preserved_messages pm
        LEFT JOIN preserved_chats pc
          ON pc.chat_id = pm.chat_id AND pc.chat_type = pm.chat_type
        WHERE pm.media_type IN {_MEDIA_TYPES} AND {arch_pred}
        GROUP BY pm.chat_id, pm.chat_type
        ORDER BY bytes DESC
        """
    ).fetchall()
    file_rows = pres.execute(
        f"""
        SELECT
            pm.chat_id,
            pm.chat_type,
            COALESCE(pc.subject, pm.chat_id) AS chat_name,
            -pm.rowid AS msg_id,
            pm.timestamp_ms,
            pm.media_type,
            COALESCE(pm.media_name, pm.archive_path, '') AS filename,
            COALESCE(pm.media_size, 0) AS bytes
        FROM preserved_messages pm
        LEFT JOIN preserved_chats pc
          ON pc.chat_id = pm.chat_id AND pc.chat_type = pm.chat_type
        WHERE pm.media_type IN {_MEDIA_TYPES} AND pm.media_size > 0 AND {arch_pred}
        ORDER BY pm.media_size DESC
        LIMIT 20
        """
    ).fetchall()
    missing_row = pres.execute(
        f"""
        SELECT
            COALESCE(SUM(CASE WHEN pm.archive_path IS NULL OR pm.archive_path = '' THEN 1 ELSE 0 END), 0) AS missing_files,
            COALESCE(SUM(CASE WHEN pm.archive_path IS NOT NULL AND pm.archive_path != '' THEN COALESCE(pm.media_size, 0) ELSE 0 END), 0) AS archived_bytes,
            COALESCE(SUM(COALESCE(pm.media_size, 0)), 0) AS expected_bytes,
            COUNT(*) AS total_count
        FROM preserved_messages pm
        LEFT JOIN preserved_chats pc
          ON pc.chat_id = pm.chat_id AND pc.chat_type = pm.chat_type
        WHERE pm.media_type IN {_MEDIA_TYPES} AND {arch_pred}
        """
    ).fetchone()
    dist_by_count = sorted(dist_rows, key=lambda r: int(r["file_count"] or 0), reverse=True)
    return {
        "by_media_type": [
            {
                "media_type": r["media_type"],
                "count": int(r["cnt"] or 0),
                "logical_bytes": int(r["logical_bytes"] or 0),
            }
            for r in type_rows
        ],
        "heaviest_chats": format_chat_dist(dist_rows[:10]),
        "media_distribution": {
            "total_bytes": int(missing_row["expected_bytes"] or 0),
            "total_count": int(missing_row["total_count"] or 0),
            "chat_count": len(dist_rows),
            "by_size": format_chat_dist(dist_rows),
            "by_count": format_chat_dist(dist_by_count),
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
        "dedup": None,
        "missing_files": int(missing_row["missing_files"] or 0),
        "archived_bytes": int(missing_row["archived_bytes"] or 0),
        "expected_bytes": int(missing_row["expected_bytes"] or 0),
    }


def query_po_chat_overview(
    ctx: Any, _conn: sqlite3.Connection | None, chat_id: str, chat_type: str
) -> dict[str, Any]:
    pres = _get_pres(ctx)
    if pres is None:
        return {"empty": True}
    agg = pres.execute(
        """
        SELECT
            COUNT(*) AS total_messages,
            COUNT(DISTINCT date(timestamp_ms / 1000, 'unixepoch', 'localtime')) AS active_days,
            MIN(CASE WHEN timestamp_ms > 0 THEN timestamp_ms END) AS first_ts_ms,
            MAX(CASE WHEN timestamp_ms > 0 THEN timestamp_ms END) AS last_ts_ms,
            COALESCE(SUM(CASE WHEN from_me = 1 THEN 1 ELSE 0 END), 0) AS sent_count,
            COALESCE(SUM(CASE WHEN from_me = 0 THEN 1 ELSE 0 END), 0) AS recv_count
        FROM preserved_messages
        WHERE chat_id = ? AND chat_type = ? AND media_type != 'service'
        """,
        (chat_id, chat_type),
    ).fetchone()
    if not agg or not agg["total_messages"]:
        return {"empty": True}
    mix_rows = pres.execute(
        f"""
        SELECT media_type, COUNT(*) AS cnt
        FROM preserved_messages
        WHERE chat_id = ? AND chat_type = ? AND media_type IN {_MEDIA_TYPES}
        GROUP BY media_type
        ORDER BY cnt DESC
        """,
        (chat_id, chat_type),
    ).fetchall()
    most_active = []
    if chat_type == "group":
        u_rows = pres.execute(
            """
            SELECT sender, from_me, COUNT(*) AS cnt
            FROM preserved_messages
            WHERE chat_id = ? AND chat_type = ? AND media_type != 'service'
            GROUP BY sender, from_me
            ORDER BY cnt DESC
            LIMIT 15
            """,
            (chat_id, chat_type),
        ).fetchall()
        most_active = [
            {"name": "You" if r["from_me"] else r["sender"], "count": int(r["cnt"] or 0)}
            for r in u_rows
        ]
    balance = (
        {"you": int(agg["sent_count"] or 0), "them": int(agg["recv_count"] or 0)}
        if chat_type == "contact"
        else None
    )
    return {
        "total_messages": int(agg["total_messages"] or 0),
        "active_days": int(agg["active_days"] or 0),
        "first_ts_ms": agg["first_ts_ms"],
        "last_ts_ms": agg["last_ts_ms"],
        "deleted_count": 0,
        "preserved_count": 0,
        "voice_duration_s": 0,
        "voice_avg_s": 0,
        "voice_median_s": 0,
        "voice_breakdown": None,
        "media_mix": [
            {"media_type": r["media_type"], "count": int(r["cnt"] or 0)} for r in mix_rows
        ],
        "calls": None,
        "balance": balance,
        "most_active_users": most_active,
        "participation": None,
        "top_replied_users": [],
        "polls_count": 0,
    }


def query_po_chat_timeline(
    ctx: Any, _conn: sqlite3.Connection | None, chat_id: str, chat_type: str
) -> dict[str, Any]:
    pres = _get_pres(ctx)
    if pres is None:
        return {
            "monthly": [],
            "heatmap": [],
            "longest_streak": None,
            "peak_day": None,
            "starters": None,
        }
    monthly = pres.execute(
        """
        SELECT strftime('%Y-%m', timestamp_ms / 1000, 'unixepoch', 'localtime') AS ym, COUNT(*) AS cnt
        FROM preserved_messages
        WHERE chat_id = ? AND chat_type = ? AND media_type != 'service' AND timestamp_ms > 0
        GROUP BY ym
        ORDER BY ym ASC
        """,
        (chat_id, chat_type),
    ).fetchall()
    heatmap = pres.execute(
        """
        SELECT
            CAST(strftime('%w', timestamp_ms / 1000, 'unixepoch', 'localtime') AS INTEGER) AS dow,
            CAST(strftime('%H', timestamp_ms / 1000, 'unixepoch', 'localtime') AS INTEGER) AS hr,
            COUNT(*) AS cnt
        FROM preserved_messages
        WHERE chat_id = ? AND chat_type = ? AND media_type != 'service' AND timestamp_ms > 0
        GROUP BY dow, hr
        """,
        (chat_id, chat_type),
    ).fetchall()
    day_rows = pres.execute(
        """
        SELECT date(timestamp_ms / 1000, 'unixepoch', 'localtime') AS d, COUNT(*) AS cnt
        FROM preserved_messages
        WHERE chat_id = ? AND chat_type = ? AND media_type != 'service' AND timestamp_ms > 0
        GROUP BY d
        ORDER BY d ASC
        """,
        (chat_id, chat_type),
    ).fetchall()
    longest_streak, peak_day = compute_streak_and_peak(
        [(r["d"], int(r["cnt"])) for r in day_rows if r["d"]]
    )
    starters = None
    if chat_type == "contact":
        ts_rows = pres.execute(
            """
            SELECT timestamp_ms, from_me
            FROM preserved_messages
            WHERE chat_id = ? AND chat_type = ? AND media_type != 'service' AND timestamp_ms > 0
            ORDER BY timestamp_ms ASC
            """,
            (chat_id, chat_type),
        ).fetchall()
        you_starts = them_starts = 0
        prev_ts: int | None = None
        for r in ts_rows:
            ts = int(r["timestamp_ms"] or 0)
            if prev_ts is None or (ts - prev_ts) >= CONVERSATION_GAP_MS:
                if r["from_me"] == 1:
                    you_starts += 1
                else:
                    them_starts += 1
            prev_ts = ts
        starters = {"you_starts": you_starts, "them_starts": them_starts, "gap_hours": 6}
    return {
        "monthly": [{"month": r["ym"], "count": int(r["cnt"] or 0)} for r in monthly if r["ym"]],
        "heatmap": [
            {"dow": int(r["dow"]), "hour": int(r["hr"]), "count": int(r["cnt"] or 0)}
            for r in heatmap
        ],
        "longest_streak": longest_streak,
        "peak_day": peak_day,
        "starters": starters,
    }


def query_po_chat_storage(
    ctx: Any, _conn: sqlite3.Connection | None, chat_id: str, chat_type: str
) -> dict[str, Any]:
    pres = _get_pres(ctx)
    if pres is None:
        return build_chat_storage_result([], 0, 0, [])
    type_rows = pres.execute(
        f"""
        SELECT media_type, COUNT(*) AS cnt, COALESCE(SUM(media_size), 0) AS bytes
        FROM preserved_messages
        WHERE chat_id = ? AND chat_type = ? AND media_type IN {_MEDIA_TYPES}
        GROUP BY media_type
        ORDER BY bytes DESC
        """,
        (chat_id, chat_type),
    ).fetchall()
    m_row = pres.execute(
        f"""
        SELECT
            COALESCE(SUM(CASE WHEN archive_path IS NULL OR archive_path = '' THEN 1 ELSE 0 END), 0) AS missing_files,
            COALESCE(SUM(CASE WHEN archive_path IS NOT NULL AND archive_path != '' THEN COALESCE(media_size, 0) ELSE 0 END), 0) AS archived_bytes
        FROM preserved_messages
        WHERE chat_id = ? AND chat_type = ? AND media_type IN {_MEDIA_TYPES}
        """,
        (chat_id, chat_type),
    ).fetchone()
    top_contributors: list[dict[str, Any]] = []
    if chat_type == "group":
        c_rows = pres.execute(
            f"""
            SELECT sender, from_me, COUNT(*) AS file_count, COALESCE(SUM(media_size), 0) AS bytes
            FROM preserved_messages
            WHERE chat_id = ? AND chat_type = ? AND media_type IN {_MEDIA_TYPES}
            GROUP BY sender, from_me
            ORDER BY bytes DESC
            LIMIT 10
            """,
            (chat_id, chat_type),
        ).fetchall()
        top_contributors = [
            {
                "name": "You" if r["from_me"] else r["sender"],
                "file_count": int(r["file_count"] or 0),
                "bytes": int(r["bytes"] or 0),
            }
            for r in c_rows
        ]
    return build_chat_storage_result(
        type_rows,
        int(m_row["missing_files"] or 0),
        int(m_row["archived_bytes"] or 0),
        top_contributors,
    )
