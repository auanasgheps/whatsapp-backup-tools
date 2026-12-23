"""Global activity statistics: yearly volume, top chats, and largest groups."""

from __future__ import annotations

import sqlite3
from typing import Any

from ..communities import _get_community_graph
from ..sql_builder import _clean_user_sql
from ._common import APPLE_EPOCH_OFFSET_S, table_columns, table_exists
from ._dialects import (
    android_archived_predicate,
    android_chat_id_expr,
    android_chat_name_expr,
    android_is_group_expr,
    ios_archived_predicate,
    ios_chat_name_expr,
    ios_is_group_expr,
)


def _build_largest_groups(
    ctx: Any, conn: sqlite3.Connection, grp_rows: list[dict[str, Any]]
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


def _query_android_global_activity(
    ctx: Any, conn: sqlite3.Connection, include_archived: bool
) -> tuple[list[Any], list[Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    arch_pred = android_archived_predicate(conn, include_archived)
    chat_cols = table_columns(conn, "chat")
    hidden_pred = "COALESCE(c.hidden, 0) = 0" if "hidden" in chat_cols else "1=1"
    name_expr = android_chat_name_expr()
    jid_cols = table_columns(conn, "jid")
    is_grp_expr = android_is_group_expr(jid_cols, "c", "j_chat")

    yearly_rows = conn.execute(
        f"""
        SELECT
            strftime('%Y', m.timestamp / 1000, 'unixepoch', 'localtime') AS yr,
            COALESCE(SUM(CASE WHEN NOT {is_grp_expr} THEN 1 ELSE 0 END), 0) AS dm_count,
            COALESCE(SUM(CASE WHEN {is_grp_expr} THEN 1 ELSE 0 END), 0) AS group_count
        FROM message m
        JOIN chat c ON c._id = m.chat_row_id
        LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
        WHERE {hidden_pred} AND {arch_pred} AND m.timestamp > 0 AND m.message_type != 7
        GROUP BY yr
        ORDER BY yr ASC
        """
    ).fetchall()

    chat_group_key = f"CASE WHEN {is_grp_expr} THEN 'g:' || c._id ELSE 'c:' || ({android_chat_id_expr(is_grp_expr)}) END"
    grouped_chats = conn.execute(
        f"""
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
        SELECT
            {android_chat_id_expr(is_grp_expr)} AS chat_id,
            CASE WHEN {is_grp_expr} THEN 'group' ELSE 'contact' END AS chat_type,
            MAX({name_expr}) AS name,
            SUM(pc.cnt) AS cnt,
            SUM(pc.cnt_pos) AS cnt_pos,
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
        GROUP BY {chat_group_key}
        """
    ).fetchall()

    top_msg_rows = sorted(grouped_chats, key=lambda r: int(r["cnt"] or 0), reverse=True)[:10]
    top_span_candidates = sorted(
        [
            r
            for r in grouped_chats
            if int(r["cnt_pos"] or 0) >= 2
            and r["first_ts_ms"] is not None
            and r["last_ts_ms"] is not None
        ],
        key=lambda r: int(r["last_ts_ms"]) - int(r["first_ts_ms"]),
        reverse=True,
    )[:10]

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
    if table_exists(conn, "group_participant_user"):
        raw_grp_rows = conn.execute(
            f"""
            SELECT
                c._id AS raw_chat_id,
                c.jid_row_id,
                CAST(c._id AS TEXT) AS chat_id,
                COALESCE(NULLIF(grp.subject, ''), NULLIF(grp.folder, ''), NULLIF(c.subject, ''), 'Group #' || c._id) AS name,
                COUNT(DISTINCT gpu.user_jid_row_id) AS participant_count
            FROM chat c
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            JOIN group_participant_user gpu ON gpu.group_jid_row_id = c.jid_row_id
            LEFT JOIN arch.groups grp ON grp.chat_row_id = CAST(c._id AS TEXT)
            WHERE {is_grp_expr} AND {hidden_pred} AND {arch_pred}
            GROUP BY c._id
            ORDER BY participant_count DESC
            """
        ).fetchall()

        lid_map = {
            int(r["lid_row_id"]): int(r["jid_row_id"])
            for r in conn.execute("SELECT lid_row_id, jid_row_id FROM _jid_map_resolved").fetchall()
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
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            LEFT JOIN jid j ON j._id = gpu.user_jid_row_id
            WHERE {is_grp_expr} AND {hidden_pred} AND {arch_pred}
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
            LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
            WHERE {is_grp_expr} AND {hidden_pred} AND {arch_pred} AND m.message_type != 7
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
        largest_groups, largest_groups_no_communities = _build_largest_groups(ctx, conn, grp_rows)

    return yearly_rows, top_msg_rows, top_span_rows, largest_groups, largest_groups_no_communities


def _query_ios_global_activity(
    ctx: Any, conn: sqlite3.Connection, include_archived: bool
) -> tuple[list[Any], list[Any], list[Any], list[dict[str, Any]], list[dict[str, Any]]]:
    arch_pred = ios_archived_predicate(conn, include_archived)
    cs_cols = table_columns(conn, "ZWACHATSESSION")
    is_grp_expr = ios_is_group_expr(cs_cols)
    ts_expr = f"(m.ZMESSAGEDATE + {APPLE_EPOCH_OFFSET_S})"
    name_expr = ios_chat_name_expr()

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

    largest_groups: list[dict[str, Any]] = []
    largest_groups_no_communities: list[dict[str, Any]] = []
    if table_exists(conn, "ZWAGROUPMEMBER"):
        gm_cols = table_columns(conn, "ZWAGROUPMEMBER")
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
        largest_groups, largest_groups_no_communities = _build_largest_groups(ctx, conn, grp_rows)

    return yearly_rows, top_msg_rows, top_span_rows, largest_groups, largest_groups_no_communities


def query_global_activity(
    ctx: Any, conn: sqlite3.Connection, include_archived: bool
) -> dict[str, Any]:
    """Query Tier 2 global activity: yearly volume and top chats by messages, span, and participants."""
    if ctx.source_type == "android":
        yearly_rows, top_msg_rows, top_span_rows, largest_groups, largest_groups_no_communities = (
            _query_android_global_activity(ctx, conn, include_archived)
        )
    else:
        yearly_rows, top_msg_rows, top_span_rows, largest_groups, largest_groups_no_communities = (
            _query_ios_global_activity(ctx, conn, include_archived)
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
