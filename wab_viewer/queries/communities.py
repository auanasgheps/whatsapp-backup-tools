"""Community root discovery, parent-child linkage, and sibling tree helpers."""

from __future__ import annotations

import contextlib
import sqlite3
from typing import TYPE_CHECKING

from ..protobuf import _extract_ios_group_description, parse_ios_community_meta

if TYPE_CHECKING:
    from ..context import SchemaCapabilities, ViewerContext


_ANDROID_GROUP_TYPE_MAP: dict[int, int] = {
    1: 1,  # Community root
    3: 2,  # Announcement channel -> canonical 2
    2: 3,  # Linked sub-group -> canonical 3
    6: 3,  # Community General chat -> canonical 3
}


def _normalize_android_group_type(raw_gt: int) -> int:
    """Map Android raw chat.group_type values to the viewer's canonical contract."""
    return _ANDROID_GROUP_TYPE_MAP.get(raw_gt, 0)


def _clean_subject(value: str | None) -> str:
    """Normalize a group or community subject string."""
    if not value:
        return ""
    return str(value).strip()


def _load_group_chat_rows(
    conn: sqlite3.Connection,
    caps: SchemaCapabilities,
) -> tuple[dict[int, dict], dict[int, str], dict[str, str]]:
    """Load group chat rows and lookup maps from chat/jid."""
    raw_col = "j.raw_string" if caps.has_jid_raw_string else "NULL"
    gt_col = "COALESCE(c.group_type, 0)" if caps.has_chat_group_type else "0"
    server_pred = "OR j.server = 'g.us'" if caps.has_jid_server else ""
    raw_pred = "OR j.raw_string LIKE '%@g.us'" if caps.has_jid_raw_string else ""
    rows = conn.execute(
        f"""
        SELECT c._id, c.jid_row_id, c.subject, {gt_col} AS group_type,
               {raw_col} AS raw_string
        FROM chat c
        LEFT JOIN jid j ON j._id = c.jid_row_id
        WHERE ((c.hidden = 0 OR c.hidden IS NULL) AND (c.subject IS NOT NULL {server_pred} {raw_pred}))
           OR {gt_col} IN (1, 2, 3, 6)
        """
    ).fetchall()

    chats_by_id: dict[int, dict] = {}
    jid_id_to_chat_id: dict[int, str] = {}
    raw_jid_to_chat_id: dict[str, str] = {}
    for row in rows:
        cid = int(row[0])
        cid_str = str(cid)
        jid_row_id = int(row[1]) if row[1] is not None else None
        subject = _clean_subject(row[2])
        group_type = _normalize_android_group_type(int(row[3] or 0))
        raw_jid = str(row[4]).strip() if row[4] else ""
        chats_by_id[cid] = {
            "chat_row_id": cid,
            "id": cid_str,
            "jid_row_id": jid_row_id,
            "raw_jid": raw_jid,
            "subject": subject,
            "group_type": group_type,
        }
        if jid_row_id is not None:
            jid_id_to_chat_id[jid_row_id] = cid_str
        if raw_jid:
            raw_jid_to_chat_id[raw_jid] = cid_str
    return chats_by_id, jid_id_to_chat_id, raw_jid_to_chat_id


def _load_parent_member_counts(
    conn: sqlite3.Connection,
    caps: SchemaCapabilities,
) -> dict[int, int]:
    """Return parent_group_jid_row_id -> member count from parent_group_participants."""
    if not caps.has_parent_group_participants:
        return {}
    try:
        rows = conn.execute(
            """
            SELECT parent_group_jid_row_id, COUNT(DISTINCT user_jid_row_id)
            FROM parent_group_participants
            WHERE parent_group_jid_row_id IS NOT NULL
            GROUP BY parent_group_jid_row_id
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {int(r[0]): int(r[1]) for r in rows if r[0] is not None}


def _load_group_member_counts(
    conn: sqlite3.Connection,
    jid_row_ids: list[int],
) -> dict[int, int]:
    """Return group_jid_row_id -> active member count from group_participant_user."""
    if not jid_row_ids:
        return {}
    try:
        has_gpu = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='group_participant_user'"
        ).fetchone()
        if not has_gpu:
            return {}
        rows = []
        for i in range(0, len(jid_row_ids), 900):
            chunk = jid_row_ids[i : i + 900]
            ph = ",".join("?" * len(chunk))
            rows.extend(
                conn.execute(
                    f"""
                    SELECT group_jid_row_id, COUNT(DISTINCT user_jid_row_id)
                    FROM group_participant_user
                    WHERE group_jid_row_id IN ({ph})
                    GROUP BY group_jid_row_id
                    """,
                    chunk,
                ).fetchall()
            )
    except sqlite3.OperationalError:
        return {}
    return {int(r[0]): int(r[1]) for r in rows if r[0] is not None}


def _load_community_descriptions(
    conn: sqlite3.Connection,
    caps: SchemaCapabilities,
    root_chat_ids: list[int],
) -> dict[int, str]:
    """Return chat_row_id -> latest description for community roots."""
    if not caps.has_message_system or not root_chat_ids:
        return {}
    descs: dict[int, str] = {}
    try:
        rows = []
        for i in range(0, len(root_chat_ids), 900):
            chunk = root_chat_ids[i : i + 900]
            ph = ",".join("?" * len(chunk))
            rows.extend(
                conn.execute(
                    f"""
                    SELECT m.chat_row_id, m.text_data
                    FROM message m
                    JOIN message_system ms ON ms.message_row_id = m._id
                    WHERE m.chat_row_id IN ({ph})
                      AND ms.action_type = 27
                      AND m.text_data IS NOT NULL
                      AND m.text_data != ''
                    ORDER BY m.timestamp DESC, m._id DESC
                    """,
                    chunk,
                ).fetchall()
            )
    except sqlite3.OperationalError:
        return {}
    for row in rows:
        cid = int(row[0])
        if cid not in descs:
            descs[cid] = str(row[1]).strip()
    return descs


def build_android_community_graph(
    conn: sqlite3.Connection,
    caps: SchemaCapabilities,
) -> dict:
    """Build the relational community tree for an Android msgstore.db."""
    if not caps.has_chat_group_type:
        return {
            "roots_by_id": {},
            "child_to_parent_id": {},
            "unjoined_by_parent_id": {},
            "group_types_by_chat_id": {},
        }

    chats_by_id, jid_id_to_chat_id, raw_jid_to_chat_id = _load_group_chat_rows(conn, caps)
    group_types_by_chat_id = {str(cid): info["group_type"] for cid, info in chats_by_id.items()}
    member_counts = _load_parent_member_counts(conn, caps)
    group_jid_ids = [
        info["jid_row_id"]
        for info in chats_by_id.values()
        if info["jid_row_id"] is not None and info["group_type"] in (1, 2, 3)
    ]
    group_member_counts = _load_group_member_counts(conn, group_jid_ids)
    group_member_counts_by_chat_id = {
        str(cid): group_member_counts.get(info["jid_row_id"], 0)
        for cid, info in chats_by_id.items()
        if info["jid_row_id"] is not None and info["group_type"] in (2, 3)
    }

    root_ids = [cid for cid, info in chats_by_id.items() if info["group_type"] == 1]
    descriptions = _load_community_descriptions(conn, caps, root_ids)

    roots_by_id: dict[str, dict] = {}
    jid_id_to_root_id: dict[int, str] = {}
    raw_jid_to_root_id: dict[str, str] = {}

    for cid in root_ids:
        info = chats_by_id[cid]
        root_id = info["id"]
        jid_id = info["jid_row_id"]
        raw_jid = info["raw_jid"]
        root_members = member_counts.get(jid_id) if jid_id is not None else None
        if not root_members and jid_id is not None:
            root_members = group_member_counts.get(jid_id) or None
        root_entry = {
            "id": root_id,
            "chat_row_id": cid,
            "jid_row_id": jid_id,
            "raw_jid": raw_jid,
            "name": info["subject"] or f"Community ({cid})",
            "description": descriptions.get(cid),
            "member_count": root_members,
            "is_virtual": False,
        }
        roots_by_id[root_id] = root_entry
        if jid_id is not None:
            jid_id_to_root_id[jid_id] = root_id
        if raw_jid:
            raw_jid_to_root_id[raw_jid] = root_id

    child_to_parent_id: dict[str, str] = {}
    parent_name_hints: dict[str, str] = {}
    discovered_siblings: list[tuple[str, int | None, str, str]] = []

    if caps.has_msg_sys_group_nodes:
        raw_col = "j.raw_string" if caps.has_jid_raw_string else "NULL"
        ms_col = "ms.action_type" if caps.has_message_system else "NULL"
        ms_join = (
            "LEFT JOIN message_system ms ON ms.message_row_id = m._id"
            if caps.has_message_system
            else ""
        )
        try:
            node_rows = conn.execute(
                f"""
                SELECT m.chat_row_id, n.group_jid_row_id, n.group_node_type,
                       n.group_subject, {raw_col} AS raw_string, {ms_col} AS action_type
                FROM message_system_with_group_nodes n
                JOIN message m ON m._id = n.message_row_id
                {ms_join}
                LEFT JOIN jid j ON j._id = n.group_jid_row_id
                ORDER BY m.timestamp DESC, m._id DESC
                """
            ).fetchall()
        except sqlite3.OperationalError:
            node_rows = []

        chat_to_parent_jid: dict[int, tuple[int | None, str, str]] = {}
        for row in node_rows:
            src_cid = int(row[0])
            node_jid_id = int(row[1]) if row[1] is not None else None
            node_type = int(row[2] or 0)
            node_subject = _clean_subject(row[3])
            node_raw_jid = str(row[4]).strip() if row[4] else ""
            if node_type == 1 and node_jid_id is not None:
                src_info = chats_by_id.get(src_cid)
                if src_info and src_info["group_type"] in (2, 3):
                    chat_to_parent_jid.setdefault(
                        src_cid, (node_jid_id, node_raw_jid, node_subject)
                    )
                    if node_subject:
                        p_key = jid_id_to_root_id.get(node_jid_id) or f"community:{node_jid_id}"
                        parent_name_hints.setdefault(p_key, node_subject)

        for src_cid, (p_jid_id, p_raw_jid, p_subject) in chat_to_parent_jid.items():
            if p_jid_id is None:
                continue
            root_id = _ensure_root_for_jid(
                roots_by_id,
                jid_id_to_root_id,
                raw_jid_to_root_id,
                p_jid_id,
                p_raw_jid,
                p_subject or parent_name_hints.get(f"community:{p_jid_id}", ""),
                member_counts,
            )
            child_to_parent_id[str(src_cid)] = root_id

        # node_rows is ordered newest-first; track the latest action and best non-empty subject
        # per (parent_id, node_key) so unlinked/removed sub-groups (action_type 109, 111)
        # are excluded without losing subjects from earlier rows.
        latest_sibling_event: dict[tuple[str, str], tuple[int | None, int | None, str]] = {}
        best_sibling_subject: dict[tuple[str, str], str] = {}
        for row in node_rows:
            src_cid = int(row[0])
            node_jid_id = int(row[1]) if row[1] is not None else None
            node_type = int(row[2] or 0)
            node_subject = _clean_subject(row[3])
            node_raw_jid = str(row[4]).strip() if row[4] else ""
            action_type = int(row[5]) if row[5] is not None else None
            if node_type != 2:
                continue
            src_str = str(src_cid)
            if src_str in roots_by_id:
                parent_id = src_str
            elif src_str in child_to_parent_id:
                parent_id = child_to_parent_id[src_str]
            else:
                continue
            node_key = node_raw_jid or (
                f"jid:{node_jid_id}" if node_jid_id is not None else node_subject
            )
            if not node_key:
                continue
            ev_key = (parent_id, node_key)
            if ev_key not in latest_sibling_event:
                latest_sibling_event[ev_key] = (action_type, node_jid_id, node_raw_jid)
            if node_subject and ev_key not in best_sibling_subject:
                best_sibling_subject[ev_key] = node_subject

        for (parent_id, _), (
            action_type,
            node_jid_id,
            node_raw_jid,
        ) in latest_sibling_event.items():
            if action_type in (109, 111):
                continue
            sib_subj = best_sibling_subject.get((parent_id, _), "")
            discovered_siblings.append((parent_id, node_jid_id, node_raw_jid, sib_subj))

    if caps.has_msg_sys_comm_link:
        raw_col = "j.raw_string" if caps.has_jid_raw_string else "NULL"
        try:
            link_rows = conn.execute(
                f"""
                SELECT m.chat_row_id, l.linked_parent_group_jid_row_id, {raw_col} AS raw_string
                FROM message_system_community_link_changed l
                JOIN message m ON m._id = l.message_row_id
                LEFT JOIN jid j ON j._id = l.linked_parent_group_jid_row_id
                WHERE l.linked_parent_group_jid_row_id IS NOT NULL
                ORDER BY m.timestamp DESC, m._id DESC
                """
            ).fetchall()
        except sqlite3.OperationalError:
            link_rows = []
        for row in link_rows:
            src_cid = int(row[0])
            src_str = str(src_cid)
            if src_str in child_to_parent_id:
                continue
            src_info = chats_by_id.get(src_cid)
            if not src_info or src_info["group_type"] not in (2, 3):
                continue
            p_jid_id = int(row[1])
            p_raw_jid = str(row[2]).strip() if row[2] else ""
            root_id = _ensure_root_for_jid(
                roots_by_id,
                jid_id_to_root_id,
                raw_jid_to_root_id,
                p_jid_id,
                p_raw_jid,
                parent_name_hints.get(f"community:{p_jid_id}", ""),
                member_counts,
            )
            child_to_parent_id[src_str] = root_id

    if caps.has_msg_sys_sibling_link:
        raw_col = "j.raw_string" if caps.has_jid_raw_string else "NULL"
        try:
            sib_rows = conn.execute(
                f"""
                SELECT s.parent_group_jid_row_id, s.subgroup_raw_jid, s.subgroup_subject,
                       {raw_col} AS parent_raw_jid
                FROM message_system_sibling_group_link_change s
                LEFT JOIN jid j ON j._id = s.parent_group_jid_row_id
                WHERE s.parent_group_jid_row_id IS NOT NULL
                """
            ).fetchall()
        except sqlite3.OperationalError:
            sib_rows = []
        for row in sib_rows:
            p_jid_id = int(row[0])
            sub_raw = str(row[1]).strip() if row[1] else ""
            sub_subj = _clean_subject(row[2])
            p_raw_jid = str(row[3]).strip() if row[3] else ""
            root_id = _ensure_root_for_jid(
                roots_by_id,
                jid_id_to_root_id,
                raw_jid_to_root_id,
                p_jid_id,
                p_raw_jid,
                parent_name_hints.get(f"community:{p_jid_id}", ""),
                member_counts,
            )
            if sub_raw and sub_raw in raw_jid_to_chat_id:
                child_cid = raw_jid_to_chat_id[sub_raw]
                child_to_parent_id.setdefault(child_cid, root_id)
            elif sub_raw or sub_subj:
                discovered_siblings.append((root_id, None, sub_raw, sub_subj))

    if caps.has_msg_sys_group_parent:
        try:
            gp_rows = conn.execute(
                """
                SELECT m.chat_row_id, p.linked_parent_group_name
                FROM message_system_group_with_parent p
                JOIN message m ON m._id = p.message_row_id
                WHERE p.linked_parent_group_name IS NOT NULL
                  AND p.linked_parent_group_name != ''
                ORDER BY m.timestamp DESC, m._id DESC
                """
            ).fetchall()
        except sqlite3.OperationalError:
            gp_rows = []
        for row in gp_rows:
            src_cid = int(row[0])
            src_str = str(src_cid)
            p_name = _clean_subject(row[1])
            if not p_name:
                continue
            if src_str in child_to_parent_id:
                root = roots_by_id.get(child_to_parent_id[src_str])
                if root and root.get("is_virtual") and root["name"].startswith("Community ("):
                    root["name"] = p_name
                continue
            src_info = chats_by_id.get(src_cid)
            if src_info and src_info["group_type"] in (2, 3):
                virtual_id = f"community:name:{p_name}"
                if virtual_id not in roots_by_id:
                    roots_by_id[virtual_id] = {
                        "id": virtual_id,
                        "chat_row_id": None,
                        "jid_row_id": None,
                        "raw_jid": "",
                        "name": p_name,
                        "description": None,
                        "member_count": None,
                        "is_virtual": True,
                    }
                child_to_parent_id[src_str] = virtual_id

    for child_cid, parent_id in child_to_parent_id.items():
        if group_types_by_chat_id.get(child_cid) == 2 and parent_id in roots_by_id:
            ann_cnt = group_member_counts_by_chat_id.get(child_cid)
            if ann_cnt and parent_id not in [
                r["id"] for r in roots_by_id.values() if member_counts.get(r.get("jid_row_id"))
            ]:
                roots_by_id[parent_id]["member_count"] = ann_cnt

    unjoined_by_parent_id: dict[str, list[dict]] = {}
    seen_unjoined: dict[str, set[str]] = {}
    for parent_id, sib_jid_id, sib_raw, sib_subj in discovered_siblings:
        if sib_jid_id is not None and sib_jid_id in jid_id_to_chat_id:
            joined_cid = jid_id_to_chat_id[sib_jid_id]
            child_to_parent_id.setdefault(joined_cid, parent_id)
            continue
        if sib_raw and sib_raw in raw_jid_to_chat_id:
            joined_cid = raw_jid_to_chat_id[sib_raw]
            child_to_parent_id.setdefault(joined_cid, parent_id)
            continue
        if not sib_subj:
            continue
        dedup_key = sib_raw or (f"jid:{sib_jid_id}" if sib_jid_id is not None else sib_subj)
        parent_seen = seen_unjoined.setdefault(parent_id, set())
        if dedup_key in parent_seen:
            continue
        parent_seen.add(dedup_key)
        unjoined_id = f"unjoined:{parent_id}:{dedup_key}"
        unjoined_by_parent_id.setdefault(parent_id, []).append(
            {
                "id": unjoined_id,
                "raw_jid": sib_raw,
                "name": sib_subj,
                "group_type": 3,
                "is_joined": False,
            }
        )

    return {
        "roots_by_id": roots_by_id,
        "child_to_parent_id": child_to_parent_id,
        "unjoined_by_parent_id": unjoined_by_parent_id,
        "group_types_by_chat_id": group_types_by_chat_id,
        "group_member_counts_by_chat_id": group_member_counts_by_chat_id,
    }


def _ensure_root_for_jid(
    roots_by_id: dict[str, dict],
    jid_id_to_root_id: dict[int, str],
    raw_jid_to_root_id: dict[str, str],
    jid_id: int,
    raw_jid: str,
    name_hint: str,
    member_counts: dict[int, int],
) -> str:
    """Return existing Community root ID or synthesize a virtual root."""
    if jid_id in jid_id_to_root_id:
        root_id = jid_id_to_root_id[jid_id]
        if (
            name_hint
            and roots_by_id[root_id]["is_virtual"]
            and roots_by_id[root_id]["name"].startswith("Community (")
        ):
            roots_by_id[root_id]["name"] = name_hint
        return root_id
    if raw_jid and raw_jid in raw_jid_to_root_id:
        return raw_jid_to_root_id[raw_jid]
    virtual_id = f"community:{jid_id}"
    roots_by_id[virtual_id] = {
        "id": virtual_id,
        "chat_row_id": None,
        "jid_row_id": jid_id,
        "raw_jid": raw_jid,
        "name": name_hint or f"Community ({jid_id})",
        "description": None,
        "member_count": member_counts.get(jid_id),
        "is_virtual": True,
    }
    jid_id_to_root_id[jid_id] = virtual_id
    if raw_jid:
        raw_jid_to_root_id[raw_jid] = virtual_id
    return virtual_id


def get_android_community_graph(
    conn: sqlite3.Connection,
    ctx: ViewerContext,
) -> dict:
    """Return cached Android community graph for the active ViewerContext."""
    lock = getattr(ctx, "cache_dict_lock", None)
    with lock if lock is not None else contextlib.nullcontext():
        cached = ctx.android_communities_cache
    if cached is not None:
        return cached
    graph = build_android_community_graph(conn, ctx.caps)
    with lock if lock is not None else contextlib.nullcontext():
        if ctx.android_communities_cache is None:
            ctx.android_communities_cache = graph
        return ctx.android_communities_cache


def build_ios_community_graph(
    conn: sqlite3.Connection,
    caps: SchemaCapabilities,
) -> dict:
    """Build the relational community tree for an iOS ChatStorage.sqlite database."""
    empty = {
        "roots_by_id": {},
        "child_to_parent_id": {},
        "unjoined_by_parent_id": {},
        "group_types_by_chat_id": {},
        "group_member_counts_by_chat_id": {},
    }
    if not caps.has_cs_last_msg_text:
        return empty
    cs_cols = {r[1] for r in conn.execute("PRAGMA table_info(ZWACHATSESSION)").fetchall()}
    if "ZSESSIONTYPE" not in cs_cols:
        return empty

    gi_cols = {r[1] for r in conn.execute("PRAGMA table_info(ZWAGROUPINFO)").fetchall()}
    pic_col = "gi.ZPICTUREID" if "ZPICTUREID" in gi_cols else "NULL"
    gi_join = (
        "LEFT JOIN ZWAGROUPINFO gi ON gi.ZCHATSESSION = cs.Z_PK"
        if "ZCHATSESSION" in gi_cols and "ZGROUPINFO" not in cs_cols
        else "LEFT JOIN ZWAGROUPINFO gi ON gi.Z_PK = cs.ZGROUPINFO"
    )
    rows = conn.execute(
        f"""
        SELECT cs.Z_PK, cs.ZCONTACTJID, cs.ZPARTNERNAME,
               COALESCE(cs.ZSESSIONTYPE, 0) AS session_type,
               cs.ZLASTMESSAGETEXT,
               {pic_col} AS picture_id
        FROM ZWACHATSESSION cs
        {gi_join}
        WHERE cs.ZGROUPINFO IS NOT NULL
           OR COALESCE(cs.ZSESSIONTYPE, 0) = 4
        """
    ).fetchall()

    member_counts: dict[str, int] = {}
    try:
        gm_cols = {r[1] for r in conn.execute("PRAGMA table_info(ZWAGROUPMEMBER)").fetchall()}
        active_filter = "WHERE ZISACTIVE = 1" if "ZISACTIVE" in gm_cols else ""
        if "ZCHATSESSION" in gm_cols:
            for gm_r in conn.execute(
                f"SELECT ZCHATSESSION, COUNT(*) FROM ZWAGROUPMEMBER {active_filter} GROUP BY ZCHATSESSION"
            ).fetchall():
                if gm_r[0] is not None:
                    member_counts[str(int(gm_r[0]))] = int(gm_r[1])
    except sqlite3.OperationalError:
        pass

    jid_to_row: dict[str, dict] = {}
    parsed_by_cid: dict[str, dict] = {}
    roots_by_id: dict[str, dict] = {}
    jid_to_root_id: dict[str, str] = {}
    child_to_parent_id: dict[str, str] = {}
    group_types_by_chat_id: dict[str, int] = {}

    for r in rows:
        cid = str(int(r[0]))
        jid = str(r[1]).strip() if r[1] else ""
        name = _clean_subject(r[2])
        stype = int(r[3] or 0)
        lmt = r[4] or ""
        pic_id = r[5]
        meta = parse_ios_community_meta(lmt)
        if meta is not None:
            parsed_by_cid[cid] = meta
        info = {
            "id": cid,
            "jid": jid,
            "name": name,
            "session_type": stype,
            "picture_id": pic_id,
        }
        if jid:
            jid_to_row[jid] = info
        if stype == 4 or (meta and meta.get("role_tag") == 1):
            desc = _extract_ios_group_description(pic_id) if pic_id else None
            roots_by_id[cid] = {
                "id": cid,
                "chat_row_id": int(r[0]),
                "jid_row_id": None,
                "raw_jid": jid,
                "name": name or f"Community ({cid})",
                "description": desc,
                "member_count": member_counts.get(cid),
                "is_virtual": False,
            }
            group_types_by_chat_id[cid] = 1
            if jid:
                jid_to_root_id[jid] = cid

    unjoined_by_parent_id: dict[str, list[dict]] = {}
    seen_unjoined: dict[str, set[str]] = {}

    for root_id in list(roots_by_id.keys()):
        meta = parsed_by_cid.get(root_id)
        if not meta:
            continue
        for link in meta.get("links", []):
            child_jid = link["jid"]
            if child_jid in jid_to_row:
                child_cid = jid_to_row[child_jid]["id"]
                if child_cid == root_id:
                    continue
                child_to_parent_id[child_cid] = root_id
                group_types_by_chat_id[child_cid] = 2 if link["is_announcement"] else 3
            else:
                subj = _clean_subject(link.get("subject"))
                if not subj:
                    continue
                parent_seen = seen_unjoined.setdefault(root_id, set())
                if child_jid in parent_seen:
                    continue
                parent_seen.add(child_jid)
                unjoined_by_parent_id.setdefault(root_id, []).append(
                    {
                        "id": f"unjoined:{root_id}:{child_jid}",
                        "raw_jid": child_jid,
                        "name": subj,
                        "group_type": 2 if link["is_announcement"] else 3,
                        "is_joined": False,
                    }
                )

    for info in jid_to_row.values():
        cid = info["id"]
        if cid in roots_by_id or cid in child_to_parent_id:
            continue
        meta = parsed_by_cid.get(cid)
        if not meta or meta.get("role_tag") != 2:
            continue
        for link in meta.get("links", []):
            p_jid = link["jid"]
            if p_jid == info["jid"]:
                continue
            if p_jid in jid_to_root_id:
                root_id = jid_to_root_id[p_jid]
            else:
                virtual_id = f"community:{p_jid}"
                if virtual_id not in roots_by_id:
                    roots_by_id[virtual_id] = {
                        "id": virtual_id,
                        "chat_row_id": None,
                        "jid_row_id": None,
                        "raw_jid": p_jid,
                        "name": _clean_subject(link.get("subject"))
                        or f"Community ({p_jid.split('@')[0]})",
                        "description": None,
                        "member_count": None,
                        "is_virtual": True,
                    }
                jid_to_root_id[p_jid] = virtual_id
                root_id = virtual_id
            child_to_parent_id[cid] = root_id
            group_types_by_chat_id[cid] = 2 if link["is_announcement"] else 3
            break

    return {
        "roots_by_id": roots_by_id,
        "child_to_parent_id": child_to_parent_id,
        "unjoined_by_parent_id": unjoined_by_parent_id,
        "group_types_by_chat_id": group_types_by_chat_id,
        "group_member_counts_by_chat_id": member_counts,
    }


def get_ios_community_graph(
    conn: sqlite3.Connection,
    ctx: ViewerContext,
) -> dict:
    """Return cached iOS community graph for the active ViewerContext."""
    lock = getattr(ctx, "cache_dict_lock", None)
    with lock if lock is not None else contextlib.nullcontext():
        cached = ctx.ios_communities_cache
    if cached is not None:
        return cached
    graph = build_ios_community_graph(conn, ctx.caps)
    with lock if lock is not None else contextlib.nullcontext():
        if ctx.ios_communities_cache is None:
            ctx.ios_communities_cache = graph
        return ctx.ios_communities_cache


def _get_community_graph(
    conn: sqlite3.Connection | None,
    ctx: ViewerContext,
) -> dict | None:
    """Return platform-appropriate community graph or None when unsupported."""
    if conn is None:
        return None
    if ctx.source_type == "android" and ctx.caps.has_chat_group_type:
        return get_android_community_graph(conn, ctx)
    if ctx.source_type == "ios":
        return get_ios_community_graph(conn, ctx)
    return None


def enrich_chats_with_communities(
    chats: list[dict],
    conn: sqlite3.Connection | None,
    ctx: ViewerContext,
) -> list[dict]:
    """Attach community hierarchy metadata and synthetic/unjoined nodes to /api/chats."""
    graph = _get_community_graph(conn, ctx)
    if graph is None:
        for chat in chats:
            chat.setdefault("group_type", 0)
            chat.setdefault("community_id", None)
            chat.setdefault("community_name", None)
            chat.setdefault("is_joined", True)
            chat.setdefault("community_member_count", None)
            chat.setdefault("member_count", None)
        return chats

    roots_by_id = graph["roots_by_id"]
    child_to_parent_id = graph["child_to_parent_id"]
    unjoined_by_parent_id = graph["unjoined_by_parent_id"]
    group_types = graph["group_types_by_chat_id"]
    group_member_counts = graph.get("group_member_counts_by_chat_id", {})

    present_ids: set[str] = set()
    max_ts_by_parent: dict[str, int] = {}

    for chat in chats:
        cid = str(chat.get("id", ""))
        present_ids.add(cid)
        is_group = chat.get("type") == "group"
        gt = group_types.get(cid, int(chat.get("group_type") or 0)) if is_group else 0
        chat["group_type"] = gt
        chat["is_joined"] = True
        chat["member_count"] = group_member_counts.get(cid) if gt in (2, 3) else None
        parent_id = child_to_parent_id.get(cid) if is_group else None
        if parent_id and parent_id in roots_by_id:
            chat["community_id"] = parent_id
            chat["community_name"] = roots_by_id[parent_id]["name"]
            ts = int(chat.get("newest_ts") or 0)
            if ts > max_ts_by_parent.get(parent_id, 0):
                max_ts_by_parent[parent_id] = ts
        else:
            chat["community_id"] = None
            chat["community_name"] = None

        if gt == 1 and cid in roots_by_id:
            chat["community_member_count"] = roots_by_id[cid].get("member_count")
            chat["display_name"] = roots_by_id[cid]["name"]
        else:
            chat["community_member_count"] = None
            if (
                gt == 2
                and parent_id
                and parent_id in roots_by_id
                and (
                    not chat.get("display_name")
                    or str(chat["display_name"]).startswith("Unknown Group (")
                )
            ):
                chat["display_name"] = roots_by_id[parent_id]["name"]

    for root_id, root in roots_by_id.items():
        if root_id not in present_ids and (
            root["is_virtual"]
            or root_id in max_ts_by_parent
            or bool(unjoined_by_parent_id.get(root_id))
        ):
            chats.append(
                {
                    "id": root_id,
                    "type": "group",
                    "display_name": root["name"],
                    "phone_number": "",
                    "newest_ts": max_ts_by_parent.get(root_id, 0),
                    "last_msg_preview": "",
                    "last_msg_type": "text",
                    "last_msg_from_me": 0,
                    "is_view_once": 0,
                    "is_archived": 0,
                    "is_pinned": False,
                    "pinned_time": 0,
                    "unread_count": 0,
                    "ephemeral_duration": 0,
                    "is_business": False,
                    "business_name": None,
                    "is_preserved_only": False,
                    "description": root.get("description"),
                    "group_type": 1,
                    "community_id": None,
                    "community_name": None,
                    "is_joined": True,
                    "is_virtual": bool(root.get("is_virtual")),
                    "community_member_count": root.get("member_count"),
                }
            )
            present_ids.add(root_id)

        for unjoined in unjoined_by_parent_id.get(root_id, []):
            uid = unjoined["id"]
            if uid in present_ids:
                continue
            chats.append(
                {
                    "id": uid,
                    "type": "group",
                    "display_name": unjoined["name"],
                    "phone_number": "",
                    "newest_ts": 0,
                    "last_msg_preview": "",
                    "last_msg_type": "text",
                    "last_msg_from_me": 0,
                    "is_view_once": 0,
                    "is_archived": 0,
                    "is_pinned": False,
                    "pinned_time": 0,
                    "unread_count": 0,
                    "ephemeral_duration": 0,
                    "is_business": False,
                    "business_name": None,
                    "is_preserved_only": False,
                    "description": None,
                    "group_type": 3,
                    "community_id": root_id,
                    "community_name": root["name"],
                    "is_joined": False,
                    "community_member_count": None,
                }
            )
            present_ids.add(uid)

    return chats


def get_chat_community_info(
    conn: sqlite3.Connection,
    ctx: ViewerContext,
    chat_id: str,
) -> dict | None:
    """Return parent community metadata and ordered sibling list for /api/chat-info."""
    graph = _get_community_graph(conn, ctx)
    if graph is None:
        return None
    roots_by_id = graph["roots_by_id"]
    child_to_parent_id = graph["child_to_parent_id"]
    unjoined_by_parent_id = graph["unjoined_by_parent_id"]
    group_types = graph["group_types_by_chat_id"]
    group_member_counts = graph.get("group_member_counts_by_chat_id", {})

    cid_str = str(chat_id)
    if cid_str in roots_by_id:
        parent_id = cid_str
    elif cid_str in child_to_parent_id:
        parent_id = child_to_parent_id[cid_str]
    else:
        return None

    root = roots_by_id.get(parent_id)
    if root is None:
        return None

    child_ids = [c for c, p in child_to_parent_id.items() if p == parent_id]
    siblings: list[dict] = []
    if child_ids:
        int_ids = [int(c) for c in child_ids if c.isdigit()]
        if int_ids:
            rows = []
            for i in range(0, len(int_ids), 900):
                chunk = int_ids[i : i + 900]
                ph = ",".join("?" * len(chunk))
                if ctx.source_type == "android":
                    rows.extend(
                        conn.execute(
                            f"""
                            SELECT c._id, c.subject, COALESCE(c.sort_timestamp, 0) AS sort_ts
                            FROM chat c
                            WHERE c._id IN ({ph})
                            """,
                            chunk,
                        ).fetchall()
                    )
                else:
                    ts_expr = (
                        "COALESCE(cs.ZLASTMESSAGEDATE, 0)" if ctx.caps.has_cs_last_msg_date else "0"
                    )
                    rows.extend(
                        conn.execute(
                            f"""
                            SELECT cs.Z_PK, cs.ZPARTNERNAME, {ts_expr} AS sort_ts
                            FROM ZWACHATSESSION cs
                            WHERE cs.Z_PK IN ({ph})
                            """,
                            chunk,
                        ).fetchall()
                    )
            unnamed_sib_ids = [
                int(r[0])
                for r in rows
                if not _clean_subject(r[1]) and group_types.get(str(int(r[0])), 3) != 2
            ]
            fallback_sib_names: dict[int, str] = {}
            if unnamed_sib_ids and ctx.source_type == "android":
                from .chats.list_queries import resolve_android_unnamed_group_names

                fallback_sib_names = resolve_android_unnamed_group_names(conn, ctx, unnamed_sib_ids)
            for r in rows:
                scid_int = int(r[0])
                scid = str(scid_int)
                s_gt = group_types.get(scid, 3)
                s_name = _clean_subject(r[1])
                if not s_name and s_gt == 2:
                    s_name = root["name"]
                elif not s_name:
                    s_name = fallback_sib_names.get(scid_int, "")
                siblings.append(
                    {
                        "id": scid,
                        "name": s_name or f"Group ({scid})",
                        "group_type": s_gt,
                        "is_joined": True,
                        "member_count": group_member_counts.get(scid),
                        "sort_ts": int(r[2] or 0),
                    }
                )

    for unjoined in unjoined_by_parent_id.get(parent_id, []):
        siblings.append(
            {
                "id": unjoined["id"],
                "name": unjoined["name"],
                "group_type": 3,
                "is_joined": False,
                "member_count": None,
                "sort_ts": 0,
            }
        )

    siblings.sort(
        key=lambda s: (
            0 if s["group_type"] == 2 else (1 if s["is_joined"] else 2),
            -s["sort_ts"],
            s["name"].lower(),
        )
    )
    for s in siblings:
        s.pop("sort_ts", None)

    return {
        "id": root["id"],
        "name": root["name"],
        "description": root.get("description"),
        "member_count": root.get("member_count"),
        "siblings": siblings,
    }
