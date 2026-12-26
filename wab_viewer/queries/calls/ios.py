"""iOS call-history and in-chat call-bubble SQL queries."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

from ._common import _build_chat_call_bubble, _get_contacts_lookup
from ._dialects import (
    _fetch_ios_contacts_map,
    _map_ios_call_outcome,
    _resolve_ios_call_schema,
    _resolve_ios_chat_jids,
)


def _query_ios_calls(
    call_db_path: Path,
    wa_conn: sqlite3.Connection,
    filter_type: str,
    arch_conn: sqlite3.Connection | None,
    fetch_limit: int | None,
) -> list[dict]:
    """Query voice and video call history from iOS CallHistory.sqlite."""
    if not call_db_path.is_file():
        return []

    with contextlib.closing(sqlite3.connect(str(call_db_path))) as call_conn:
        call_conn.row_factory = sqlite3.Row
        schema = _resolve_ios_call_schema(call_conn)
        if schema is None:
            return []

        has_call_id = schema["has_call_id"]
        has_group_jid = schema["has_group_jid"]
        has_duration = schema["has_duration"]
        has_outcome = schema["has_outcome"]
        has_date = schema["has_date"]
        has_creator = schema["has_creator"]
        agg_fk_col = schema["agg_fk_col"]
        has_aggregate = schema["has_aggregate"]
        has_missed_col = schema.get("has_missed_col", False)
        has_incoming_col = schema.get("has_incoming_col", False)
        has_video_col = schema.get("has_video_col", False)
        part_fk = schema["part_fk"]
        part_jid_col = schema["part_jid_col"]

        call_id_expr = (
            "COALESCE(NULLIF(cl.ZCALLIDSTRING, ''), 'call_' || cl.Z_PK)"
            if has_call_id
            else "'call_' || cl.Z_PK"
        )
        group_jid_expr = "cl.ZGROUPJIDSTRING" if has_group_jid else "NULL"
        creator_expr = "cl.ZGROUPCALLCREATORUSERJIDSTRING" if has_creator else "NULL"
        dur_expr = "COALESCE(cl.ZDURATION, 0)" if has_duration else "0"
        outcome_expr = "COALESCE(cl.ZOUTCOME, 0)" if has_outcome else "0"
        ts_expr = "CAST((cl.ZDATE + 978307200) AS INTEGER)" if has_date else "0"
        agg_join = (
            f"LEFT JOIN ZWAAGGREGATECALLEVENT agg ON agg.Z_PK = cl.{agg_fk_col}"
            if has_aggregate
            else ""
        )
        agg_pk_expr = f"cl.{agg_fk_col}" if has_aggregate else "NULL"
        video_expr = "COALESCE(agg.ZVIDEO, 0)" if (has_aggregate and has_video_col) else "0"
        from_me_expr = (
            "CASE WHEN agg.ZINCOMING = 0 THEN 1 ELSE 0 END"
            if (has_aggregate and has_incoming_col)
            else "0"
        )

        where_parts: list[str] = []
        apply_sql_limit = fetch_limit is not None
        if filter_type == "video":
            if has_aggregate and has_video_col:
                where_parts.append("agg.ZVIDEO = 1")
            else:
                apply_sql_limit = False
        elif filter_type == "missed":
            missed_conds: list[str] = []
            if has_aggregate and has_incoming_col:
                missed_conds.append("agg.ZINCOMING = 1")
            if has_duration:
                missed_conds.append("COALESCE(cl.ZDURATION, 0) = 0")
            if has_aggregate and has_missed_col:
                if has_outcome:
                    missed_conds.append("(agg.ZMISSED = 1 OR cl.ZOUTCOME IN (2, 3, 4))")
                else:
                    missed_conds.append("agg.ZMISSED = 1")
            elif has_outcome:
                missed_conds.append("cl.ZOUTCOME IN (2, 3, 4)")
            else:
                apply_sql_limit = False
            if missed_conds:
                where_parts.append(" AND ".join(missed_conds))

        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
        limit_sql = (
            f"LIMIT {int(fetch_limit)}" if (apply_sql_limit and fetch_limit is not None) else ""
        )

        raw_zdate_expr = "cl.ZDATE AS raw_zdate," if has_date else "NULL AS raw_zdate,"
        sql = f"""
            SELECT
                cl.Z_PK AS call_pk,
                {agg_pk_expr} AS agg_pk,
                {call_id_expr} AS id,
                {group_jid_expr} AS group_jid,
                {creator_expr} AS creator_jid,
                {ts_expr} AS timestamp,
                {raw_zdate_expr}
                {dur_expr} AS duration,
                {video_expr} AS is_video,
                {outcome_expr} AS outcome,
                {from_me_expr} AS from_me
            FROM ZWACDCALLEVENT cl
            {agg_join}
            {where_sql}
            ORDER BY {ts_expr} DESC
            {limit_sql}
        """
        call_rows = [dict(r) for r in call_conn.execute(sql).fetchall()]
        if not call_rows:
            return []

        participants_by_key: dict[int, list[dict]] = {}
        if part_fk and part_jid_col:
            out_col = "COALESCE(p.ZOUTCOME, 0)" if schema["part_has_outcome"] else "0"
            all_keys = set()
            for r in call_rows:
                if r.get("call_pk") is not None:
                    all_keys.add(r["call_pk"])
                if r.get("agg_pk") is not None:
                    all_keys.add(r["agg_pk"])
            key_list = list(all_keys)
            for i in range(0, len(key_list), 900):
                chunk = key_list[i : i + 900]
                ph = ",".join("?" * len(chunk))
                p_sql = f"""
                    SELECT p.{part_fk}, p.{part_jid_col}, {out_col}
                    FROM ZWACDCALLEVENTPARTICIPANT p
                    WHERE p.{part_fk} IN ({ph})
                """
                for pr in call_conn.execute(p_sql, chunk).fetchall():
                    kid = pr[0]
                    p_jid = pr[1] or ""
                    participants_by_key.setdefault(kid, []).append(
                        {
                            "jid": p_jid,
                            "outcome": int(pr[2] or 0),
                        }
                    )

    # Map chat sessions from ChatStorage.sqlite to resolve chat_id and contact names
    chat_session_map: dict[str, dict] = {}
    has_cs = bool(
        wa_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWACHATSESSION'"
        ).fetchone()
    )
    if has_cs:
        cs_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(ZWACHATSESSION)").fetchall()}
        ident_col = "ZCONTACTIDENTIFIER" if "ZCONTACTIDENTIFIER" in cs_cols else "NULL"
        cs_rows = wa_conn.execute(
            f"SELECT Z_PK, ZCONTACTJID, {ident_col}, ZPARTNERNAME FROM ZWACHATSESSION"
        ).fetchall()
        for csr in cs_rows:
            c_pk = str(csr[0])
            p_name = csr[3] or ""
            jid = csr[1]
            ident = csr[2]
            if jid:
                chat_session_map[jid] = {
                    "chat_id": c_pk,
                    "partner_name": p_name,
                    "companion_jid": ident,
                }
            if ident and ident != jid:
                chat_session_map[ident] = {
                    "chat_id": c_pk,
                    "partner_name": p_name,
                    "companion_jid": jid,
                }

    needed_jids: set[str] = set()
    for r in call_rows:
        c_pk = r["call_pk"]
        a_pk = r.get("agg_pk")
        row_parts = (
            participants_by_key[a_pk]
            if (a_pk is not None and a_pk in participants_by_key)
            else participants_by_key.get(c_pk, [])
        )
        cj = row_parts[0]["jid"] if row_parts else (r.get("creator_jid") or "")
        if cj:
            needed_jids.add(cj)
    ios_contacts_map = _fetch_ios_contacts_map(wa_conn, needed_jids)

    contacts_map = _get_contacts_lookup(arch_conn, None)
    results = []
    for r in call_rows:
        call_pk = r["call_pk"]
        agg_pk = r.get("agg_pk")
        from_me = int(r["from_me"])
        outcome = int(r["outcome"])
        duration_sec = max(0, int(r["duration"] or 0))
        is_video = bool(r["is_video"] == 1)

        call_type, _ = _map_ios_call_outcome(from_me, outcome, duration_sec)

        if filter_type == "missed" and call_type != "missed":
            continue
        if filter_type == "video" and not is_video:
            continue

        # Look up participants by aggregate PK first (CoreData canonical), fallback to call_pk
        parts = []
        if agg_pk is not None and agg_pk in participants_by_key:
            parts = participants_by_key[agg_pk]
        elif call_pk in participants_by_key:
            parts = participants_by_key[call_pk]

        group_jid = r["group_jid"]
        is_group = bool(group_jid and group_jid != "")
        caller_jid = parts[0]["jid"] if parts else (r.get("creator_jid") or "")
        resolved_name, resolved_phone = ios_contacts_map.get(caller_jid, ("", ""))

        if is_group:
            cs_info = chat_session_map.get(group_jid, {})
            chat_id_val = cs_info.get("chat_id") or (
                group_jid.split("@")[0] if "@" in group_jid else group_jid
            )
            if resolved_phone:
                caller_phone = f"+{resolved_phone.lstrip('+')}"
            elif caller_jid.endswith("@s.whatsapp.net"):
                caller_phone = f"+{caller_jid.split('@')[0]}"
            else:
                caller_phone = f"+{caller_jid.split('@')[0]}" if "@" in caller_jid else caller_jid
            caller_name = cs_info.get("partner_name") or caller_phone or "Unknown Group"
        else:
            cs_info = chat_session_map.get(caller_jid, {})
            if resolved_phone:
                caller_phone = f"+{resolved_phone.lstrip('+')}"
            elif caller_jid.endswith("@s.whatsapp.net"):
                caller_phone = f"+{caller_jid.split('@')[0]}"
            elif (cs_info.get("companion_jid") or "").endswith("@s.whatsapp.net"):
                caller_phone = f"+{cs_info['companion_jid'].split('@')[0]}"
            else:
                caller_phone = f"+{caller_jid.split('@')[0]}" if "@" in caller_jid else caller_jid

            chat_id_val = cs_info.get("chat_id")
            if not chat_id_val:
                clean_p = caller_phone.lstrip("+")
                chat_id_val = (
                    clean_p
                    if clean_p
                    else (caller_jid.split("@")[0] if "@" in caller_jid else "call")
                )

            caller_name = None
            if (
                resolved_name
                and not resolved_name.startswith("+")
                and not resolved_name.startswith("Unknown")
            ):
                caller_name = resolved_name
            if not caller_name:
                caller_name = cs_info.get("partner_name")
            if not caller_name and caller_phone:
                clean_num = caller_phone.lstrip("+")
                caller_name = contacts_map.get(clean_num, "")
            if not caller_name:
                caller_name = caller_phone or "Unknown"

        raw_zdate = r.get("raw_zdate")
        ts_ms = (
            int(round((float(raw_zdate) + 978307200.0) * 1000.0))
            if raw_zdate is not None
            else int(r["timestamp"]) * 1000
        )
        results.append(
            {
                "id": str(r["id"]),
                "caller_name": caller_name,
                "caller_phone": caller_phone,
                "chat_id": chat_id_val,
                "call_type": call_type,
                "is_missed": bool(call_type == "missed"),
                "from_me": bool(call_type == "outgoing"),
                "is_video": is_video,
                "duration": duration_sec,
                "timestamp": int(r["timestamp"]),
                "timestamp_ms": ts_ms,
                "is_group": is_group,
                "is_preserved": False,
            }
        )
        if fetch_limit is not None and len(results) >= fetch_limit:
            break

    return results


def _query_ios_chat_calls(
    call_db_path: Path | None,
    wa_conn: sqlite3.Connection | None,
    arch_conn: sqlite3.Connection | None,
    chat_id: str,
    chat_type: str,
    before_ms: int | None,
    after_ms: int | None,
    before_inclusive: bool,
    after_inclusive: bool,
    limit: int,
) -> list[dict]:
    """Query calls belonging to a single iOS chat within the requested window."""
    if call_db_path is None or not call_db_path.is_file() or wa_conn is None:
        return []

    candidate_jids = _resolve_ios_chat_jids(wa_conn, chat_id)
    if not candidate_jids:
        return []

    with contextlib.closing(sqlite3.connect(str(call_db_path))) as call_conn:
        call_conn.row_factory = sqlite3.Row
        schema = _resolve_ios_call_schema(call_conn)
        if schema is None or not schema["has_date"]:
            return []

        has_call_id = schema["has_call_id"]
        has_group_jid = schema["has_group_jid"]
        has_duration = schema["has_duration"]
        has_outcome = schema["has_outcome"]
        has_creator = schema["has_creator"]
        agg_fk_col = schema["agg_fk_col"]
        has_aggregate = schema["has_aggregate"]
        part_fk = schema["part_fk"]
        part_jid_col = schema["part_jid_col"]

        if chat_type == "group" and not has_group_jid:
            return []

        ph = ",".join("?" * len(candidate_jids))
        where_parts: list[str] = []
        params: list = []

        if chat_type == "group":
            where_parts.append(f"cl.ZGROUPJIDSTRING IN ({ph})")
            params.extend(candidate_jids)
        else:
            if has_group_jid:
                where_parts.append("(cl.ZGROUPJIDSTRING IS NULL OR cl.ZGROUPJIDSTRING = '')")
            match_clauses: list[str] = []
            if part_fk and part_jid_col:
                fk_match = (
                    f"(p.{part_fk} = cl.{agg_fk_col} OR p.{part_fk} = cl.Z_PK)"
                    if agg_fk_col
                    else f"p.{part_fk} = cl.Z_PK"
                )
                match_clauses.append(
                    f"EXISTS (SELECT 1 FROM ZWACDCALLEVENTPARTICIPANT p WHERE {fk_match} AND p.{part_jid_col} IN ({ph}))"
                )
                params.extend(candidate_jids)
            if has_creator:
                match_clauses.append(f"cl.ZGROUPCALLCREATORUSERJIDSTRING IN ({ph})")
                params.extend(candidate_jids)
            if not match_clauses:
                return []
            where_parts.append("(" + " OR ".join(match_clauses) + ")")

        if before_ms is not None:
            before_apple = (float(before_ms) / 1000.0) - 978307200.0 + 0.002
            where_parts.append("cl.ZDATE <= ?")
            params.append(before_apple)
        if after_ms is not None:
            after_apple = (float(after_ms) / 1000.0) - 978307200.0 - 0.002
            where_parts.append("cl.ZDATE >= ?")
            params.append(after_apple)

        order_dir = "ASC" if (after_ms is not None and before_ms is None) else "DESC"
        params.append(limit + 8)

        call_id_expr = (
            "COALESCE(NULLIF(cl.ZCALLIDSTRING, ''), 'call_' || cl.Z_PK)"
            if has_call_id
            else "'call_' || cl.Z_PK"
        )
        group_jid_expr = "cl.ZGROUPJIDSTRING" if has_group_jid else "NULL"
        creator_expr = "cl.ZGROUPCALLCREATORUSERJIDSTRING" if has_creator else "NULL"
        dur_expr = "COALESCE(cl.ZDURATION, 0)" if has_duration else "0"
        outcome_expr = "COALESCE(cl.ZOUTCOME, 0)" if has_outcome else "0"
        agg_join = (
            f"LEFT JOIN ZWAAGGREGATECALLEVENT agg ON agg.Z_PK = cl.{agg_fk_col}"
            if has_aggregate
            else ""
        )
        agg_pk_expr = f"cl.{agg_fk_col}" if has_aggregate else "NULL"
        video_expr = (
            "COALESCE(agg.ZVIDEO, 0)"
            if (has_aggregate and schema.get("has_video_col", False))
            else "0"
        )
        from_me_expr = (
            "CASE WHEN agg.ZINCOMING = 0 THEN 1 ELSE 0 END"
            if (has_aggregate and schema.get("has_incoming_col", False))
            else "0"
        )

        sql = f"""
            SELECT
                cl.Z_PK AS call_pk,
                {agg_pk_expr} AS agg_pk,
                {call_id_expr} AS id,
                {group_jid_expr} AS group_jid,
                {creator_expr} AS creator_jid,
                cl.ZDATE AS raw_zdate,
                {dur_expr} AS duration,
                {video_expr} AS is_video,
                {outcome_expr} AS outcome,
                {from_me_expr} AS from_me
            FROM ZWACDCALLEVENT cl
            {agg_join}
            WHERE {" AND ".join(where_parts)}
            ORDER BY cl.ZDATE {order_dir}, cl.Z_PK {order_dir}
            LIMIT ?
        """
        call_rows = [dict(r) for r in call_conn.execute(sql, params).fetchall()]
        if not call_rows:
            return []

        part_counts: dict[int, int] = {}
        first_part_jid: dict[int, str] = {}
        if part_fk and part_jid_col:
            all_keys = {
                k for r in call_rows for k in (r.get("call_pk"), r.get("agg_pk")) if k is not None
            }
            if all_keys:
                key_list = list(all_keys)
                for i in range(0, len(key_list), 900):
                    chunk = key_list[i : i + 900]
                    k_ph = ",".join("?" * len(chunk))
                    for pr in call_conn.execute(
                        f"SELECT p.{part_fk}, p.{part_jid_col} FROM ZWACDCALLEVENTPARTICIPANT p WHERE p.{part_fk} IN ({k_ph})",
                        chunk,
                    ).fetchall():
                        kid = pr[0]
                        part_counts[kid] = part_counts.get(kid, 0) + 1
                        if kid not in first_part_jid and pr[1]:
                            first_part_jid[kid] = pr[1]

    contacts_map = _get_contacts_lookup(arch_conn, None) if chat_type == "group" else {}
    needed_jids: set[str] = set()
    if chat_type == "group":
        for r in call_rows:
            cj = (
                r.get("creator_jid")
                or first_part_jid.get(r.get("agg_pk"))
                or first_part_jid.get(r["call_pk"])
                or ""
            )
            if cj:
                needed_jids.add(cj)
    ios_contacts_map = _fetch_ios_contacts_map(wa_conn, needed_jids)

    bubbles: list[dict] = []
    for r in call_rows:
        if r.get("raw_zdate") is None:
            continue
        ts_ms = int(round((float(r["raw_zdate"]) + 978307200.0) * 1000.0))
        if before_ms is not None:
            if before_inclusive and ts_ms > before_ms:
                continue
            if not before_inclusive and ts_ms >= before_ms:
                continue
        if after_ms is not None:
            if after_inclusive and ts_ms < after_ms:
                continue
            if not after_inclusive and ts_ms <= after_ms:
                continue

        from_me_int = int(r["from_me"] or 0)
        from_me = from_me_int == 1
        duration_sec = max(0, int(r["duration"] or 0))
        is_video = bool(r["is_video"] == 1)
        outcome_code = int(r["outcome"] or 0)
        call_type, outcome = _map_ios_call_outcome(from_me_int, outcome_code, duration_sec)
        is_group = bool(r.get("group_jid")) or chat_type == "group"

        agg_pk = r.get("agg_pk")
        call_pk = r["call_pk"]
        parts_count = part_counts.get(agg_pk, part_counts.get(call_pk, 1 if not is_group else 2))

        sender_name = None
        if is_group and not from_me:
            caller_jid = (
                r.get("creator_jid")
                or first_part_jid.get(agg_pk)
                or first_part_jid.get(call_pk)
                or ""
            )
            if caller_jid:
                ic_info = ios_contacts_map.get(caller_jid)
                if ic_info and ic_info[0]:
                    sender_name = ic_info[0]
                if not sender_name and "@" in caller_jid:
                    clean_num = caller_jid.split("@")[0]
                    sender_name = contacts_map.get(clean_num) or f"+{clean_num}"

        bubbles.append(
            _build_chat_call_bubble(
                str(r["id"]),
                "ios",
                ts_ms,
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
                "ios",
            )
        )
        if len(bubbles) >= limit:
            break
    return bubbles
