"""Common groups lookup for 1:1 contacts on Android and iOS."""

from __future__ import annotations

import sqlite3
from typing import Any

from ...db_cache import _ensure_jid_map_resolved
from ...web_enrichment import enrich_common_groups
from ..calls import _resolve_ios_chat_jids
from ..sql_builder import android_is_group_pred
from .list_queries import resolve_android_unnamed_group_names


def _query_android_common_groups(
    conn: sqlite3.Connection, ctx: Any, chat_id: str
) -> list[dict[str, Any]]:
    _ensure_jid_map_resolved(conn, ctx.get_archive())
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    temp_tables = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_temp_master WHERE type='table'").fetchall()
    }
    jid_cols = (
        {r["name"] for r in conn.execute("PRAGMA table_info(jid)").fetchall()}
        if "jid" in tables
        else set()
    )
    has_server = "server" in jid_cols
    has_raw_string = "raw_string" in jid_cols
    user_pred = (
        "j.user = ? AND j.server IN ('s.whatsapp.net', 'lid')" if has_server else "j.user = ?"
    )
    base_jids = {
        r[0]
        for r in conn.execute(f"SELECT j._id FROM jid j WHERE {user_pred}", (chat_id,)).fetchall()
    }
    if base_jids:
        ph = ",".join("?" for _ in base_jids)
        params = tuple(base_jids)
        for tbl in ("_jid_map_resolved", "_lid_map_resolved"):
            if tbl in temp_tables:
                for r in conn.execute(
                    f"SELECT lid_row_id, jid_row_id FROM {tbl} WHERE jid_row_id IN ({ph}) OR lid_row_id IN ({ph})",
                    params + params,
                ).fetchall():
                    if r[0] is not None:
                        base_jids.add(r[0])
                    if r[1] is not None:
                        base_jids.add(r[1])

    if not base_jids or "group_participant_user" not in tables:
        return []

    is_group_pred = android_is_group_pred(has_server, has_raw_string, "c", "j_grp")
    ph_jids = ",".join("?" for _ in base_jids)
    rows = conn.execute(
        f"""
        SELECT DISTINCT
            CAST(c._id AS TEXT) AS id,
            c.jid_row_id AS group_jid_row_id,
            COALESCE(NULLIF(c.subject, ''), NULLIF(grp.subject, ''), grp.folder, 'Unknown Group (' || c._id || ')') AS display_name,
            COALESCE(c.sort_timestamp, 0) AS last_ts
        FROM group_participant_user gpu
        JOIN chat c ON c.jid_row_id = gpu.group_jid_row_id
        LEFT JOIN jid j_grp ON j_grp._id = c.jid_row_id
        LEFT JOIN arch.groups grp ON grp.chat_row_id = CAST(c._id AS TEXT)
        WHERE gpu.user_jid_row_id IN ({ph_jids})
          AND {is_group_pred}
        ORDER BY last_ts DESC, display_name ASC
        """,
        tuple(base_jids),
    ).fetchall()
    grp_jid_ids = [r["group_jid_row_id"] for r in rows if r["group_jid_row_id"] is not None]
    counts: dict[int, int] = {}
    if grp_jid_ids:
        ph_grp = ",".join("?" for _ in grp_jid_ids)
        for cr in conn.execute(
            f"SELECT group_jid_row_id, COUNT(*) AS cnt FROM group_participant_user WHERE group_jid_row_id IN ({ph_grp}) GROUP BY group_jid_row_id",
            tuple(grp_jid_ids),
        ).fetchall():
            counts[cr["group_jid_row_id"]] = int(cr["cnt"] or 0)
    result = [
        {
            "id": r["id"],
            "display_name": r["display_name"],
            "member_count": counts.get(r["group_jid_row_id"], 0),
            "last_ts": int(r["last_ts"] or 0),
        }
        for r in rows
    ]
    unnamed_ids = [
        int(g["id"])
        for g in result
        if str(g["id"]).isdigit() and str(g["display_name"]).startswith("Unknown Group (")
    ]
    if unnamed_ids:
        fallback_names = resolve_android_unnamed_group_names(conn, ctx, unnamed_ids)
        for g in result:
            if str(g["id"]).isdigit() and str(g["display_name"]).startswith("Unknown Group ("):
                new_name = fallback_names.get(int(g["id"]))
                if new_name:
                    g["display_name"] = new_name
    return result


def _query_ios_common_groups(conn: sqlite3.Connection, chat_id: str) -> list[dict[str, Any]]:
    cand_jids = _resolve_ios_chat_jids(conn, chat_id)
    gm_cols = (
        {r["name"] for r in conn.execute("PRAGMA table_info(ZWAGROUPMEMBER)").fetchall()}
        if cand_jids
        else set()
    )
    if not cand_jids or not gm_cols:
        return []
    ph = ",".join("?" for _ in cand_jids)
    active_clause = "AND gm.ZISACTIVE = 1" if "ZISACTIVE" in gm_cols else ""
    rows = conn.execute(
        f"""
        SELECT DISTINCT
            CAST(cs.Z_PK AS TEXT) AS id,
            cs.Z_PK AS pk,
            COALESCE(NULLIF(cs.ZPARTNERNAME, ''), NULLIF(grp.subject, ''), grp.folder, 'Unknown Group (' || cs.Z_PK || ')') AS display_name,
            COALESCE(CAST((cs.ZLASTMESSAGEDATE + 978307200) * 1000 AS INTEGER), 0) AS last_ts
        FROM ZWAGROUPMEMBER gm
        JOIN ZWACHATSESSION cs ON cs.Z_PK = gm.ZCHATSESSION
        LEFT JOIN arch.groups grp ON grp.chat_row_id = CAST(cs.Z_PK AS TEXT)
        WHERE gm.ZMEMBERJID IN ({ph})
          {active_clause}
          AND cs.ZGROUPINFO IS NOT NULL
        ORDER BY last_ts DESC, display_name ASC
        """,
        tuple(cand_jids),
    ).fetchall()
    pks = [r["pk"] for r in rows if r["pk"] is not None]
    counts_ios: dict[int, int] = {}
    if pks:
        ph_pk = ",".join("?" for _ in pks)
        cnt_active = "AND ZISACTIVE = 1" if "ZISACTIVE" in gm_cols else ""
        for cr in conn.execute(
            f"SELECT ZCHATSESSION, COUNT(*) AS cnt FROM ZWAGROUPMEMBER WHERE ZCHATSESSION IN ({ph_pk}) {cnt_active} GROUP BY ZCHATSESSION",
            tuple(pks),
        ).fetchall():
            counts_ios[cr["ZCHATSESSION"]] = int(cr["cnt"] or 0)
    return [
        {
            "id": r["id"],
            "display_name": r["display_name"],
            "member_count": counts_ios.get(r["pk"], 0),
            "last_ts": int(r["last_ts"] or 0),
        }
        for r in rows
    ]


def get_common_groups(ctx: Any, chat_id: str) -> list[dict[str, Any]]:
    """Return group chats shared with a given 1-to-1 contact."""
    if not chat_id:
        return []
    conn = ctx.get_wa()
    if conn is None:
        return []
    if ctx.source_type == "android":
        return enrich_common_groups(ctx, _query_android_common_groups(conn, ctx, chat_id))
    return enrich_common_groups(ctx, _query_ios_common_groups(conn, chat_id))
