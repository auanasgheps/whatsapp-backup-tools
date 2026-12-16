"""Per-chat detail metadata, message counts, and call count queries."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from typing import Any

from ...db_cache import _find_ios_call_history_db
from ...protobuf import _extract_ios_group_description, _parse_ios_chat_session_meta
from ...web_enrichment import enrich_chat_info
from ..calls import (
    _resolve_android_call_targets,
    _resolve_ios_call_schema,
    _resolve_ios_chat_jids,
)
from ..communities import get_chat_community_info
from ..group_members import _group_members_android, _group_members_ios
from ..sql_builder import _ios_chat_filter, _resolve_android_chat_filter


def _sort_group_members(members: list[dict[str, Any]], creator_number: str | None) -> None:
    if not creator_number or not members:
        return
    for m in members:
        if m.get("number") and m["number"] == creator_number:
            m["is_creator"] = True
    members.sort(
        key=lambda m: (
            not m.get("is_creator"),
            not m.get("is_admin"),
            (m.get("name") or "").lower(),
        )
    )


def _read_arch_group_description(conn: sqlite3.Connection, chat_id: str) -> str | None:
    arch_grp_cols = {c[1] for c in conn.execute("PRAGMA arch.table_info(groups)").fetchall()}
    if "description" not in arch_grp_cols:
        return None
    arch_desc_row = conn.execute(
        "SELECT NULLIF(description, '') AS description FROM arch.groups WHERE chat_row_id = ?",
        (str(chat_id),),
    ).fetchone()
    if arch_desc_row and arch_desc_row["description"]:
        return str(arch_desc_row["description"]).strip() or None
    return None


def _fetch_android_chat_stats(
    conn: sqlite3.Connection, ctx: Any, chat_id: str, chat_type: str
) -> tuple[Any, Any, int, int, int, str, list[Any]]:
    chat_pred, chat_params = _resolve_android_chat_filter(
        conn, chat_id, chat_type, ctx.android_chat_row_ids_cache
    )
    extra = ctx.queries.android_filter
    stat_select = (
        ctx.queries.android_stat_aggregate_select
        if ctx.queries.android_stat_aggregate_select is not None
        else ctx.queries.android_stat_select
    )
    stat_row = conn.execute(
        f"SELECT MIN(CASE WHEN media_type != 'service' THEN timestamp_ms END) AS first_ts,"
        f" MAX(CASE WHEN media_type != 'service' THEN timestamp_ms END) AS last_ts,"
        f" COUNT(CASE WHEN media_type != 'service' THEN 1 END) AS total,"
        f" SUM(CASE WHEN media_type != 'service' AND from_me=1 THEN 1 ELSE 0 END) AS sent,"
        f" SUM(CASE WHEN media_type != 'service' AND from_me=0 THEN 1 ELSE 0 END) AS received"
        f" FROM ({stat_select} WHERE {chat_pred} {extra})",
        chat_params,
    ).fetchone()
    if stat_row:
        return (
            stat_row["first_ts"],
            stat_row["last_ts"],
            stat_row["total"] or 0,
            stat_row["sent"] or 0,
            stat_row["received"] or 0,
            chat_pred,
            chat_params,
        )
    return None, None, 0, 0, 0, chat_pred, chat_params


def _fetch_ios_live_bounds(conn: sqlite3.Connection, ctx: Any, chat_id: str) -> tuple[Any, Any]:
    chat_pred, chat_params = _ios_chat_filter(chat_id)
    live = conn.execute(
        f"""
        SELECT
            MIN(CAST((m.ZMESSAGEDATE + 978307200) * 1000 AS INTEGER)) AS first_ts,
            MAX(CAST((m.ZMESSAGEDATE + 978307200) * 1000 AS INTEGER)) AS last_ts
        FROM ZWAMESSAGE m
        LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
        WHERE {chat_pred} {ctx.queries.ios_filter_ts}
          AND COALESCE(m.ZMESSAGETYPE, 0) NOT IN (6, 10)
        """,
        chat_params,
    ).fetchone()
    if live:
        return live["first_ts"], live["last_ts"]
    return None, None


def _populate_android_contact_metadata(
    conn: sqlite3.Connection,
    ctx: Any,
    chat_id: str,
    chat_pred: str,
    chat_params: list[Any],
    meta: dict[str, Any],
) -> None:
    ephem_col = "COALESCE(c.ephemeral_expiration, 0)" if ctx.caps.has_chat_ephemeral else "0"
    biz_col = "c.business_chat_state" if ctx.caps.has_chat_business_state else "NULL"
    raw_jid_col = (
        "COALESCE("
        "MAX(CASE WHEN COALESCE(j_real.raw_string, j.raw_string) LIKE '%@s.whatsapp.net' "
        "THEN COALESCE(j_real.raw_string, j.raw_string) END), "
        "MAX(COALESCE(j_real.raw_string, j.raw_string))"
        ")"
        if ctx.caps.has_jid_raw_string
        else "NULL"
    )
    row = conn.execute(
        f"""
        SELECT MAX(COALESCE(j_real.user, j.user)) AS user,
               {raw_jid_col} AS raw_jid,
               MAX({ephem_col}) AS ephemeral_duration,
               MAX(CASE WHEN {biz_col} > 0 THEN 1 ELSE 0 END) AS has_biz_state
        FROM chat c
        LEFT JOIN jid j ON j._id = c.jid_row_id
        LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = c.jid_row_id
        LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id
        WHERE c.subject IS NULL
          AND COALESCE(j_real.user, j.user) = ?
        """,
        (chat_id,),
    ).fetchone()
    number = (row["user"] if row and row["user"] else None) or chat_id
    meta["number"] = number
    meta["jid"] = (row["raw_jid"] if row and row["raw_jid"] else None) or (
        f"{number}@s.whatsapp.net" if number else None
    )
    if row:
        meta["ephemeral_duration"] = int(row["ephemeral_duration"] or 0)
        if row["has_biz_state"]:
            meta["is_business"] = True

    if ctx.caps.has_msg_sys_biz_state:
        try:
            biz_rows = conn.execute(
                f"""
                SELECT b.privacy_message_type, b.business_name
                FROM message m
                JOIN message_system_business_state b ON b.message_row_id = m._id
                WHERE {chat_pred} AND m.message_type = 7
                ORDER BY m.timestamp DESC, m._id DESC
                """,
                chat_params,
            ).fetchall()
            if biz_rows:
                latest_ptype = biz_rows[0]["privacy_message_type"]
                if latest_ptype is not None and int(latest_ptype) != 1:
                    meta["is_business"] = True
                    for biz_row in biz_rows:
                        ptype = biz_row["privacy_message_type"]
                        if ptype is None or int(ptype) == 1:
                            continue
                        if biz_row["business_name"]:
                            bname = str(biz_row["business_name"]).strip()
                            if bname:
                                meta["business_name"] = bname
                                break
        except sqlite3.OperationalError:
            pass

    name_row = conn.execute(
        """
        SELECT COALESCE(NULLIF(con.display_name,''), con.folder) AS name
        FROM arch.contacts con
        WHERE con.number = ?
        """,
        (chat_id,),
    ).fetchone()
    if chat_id == "0":
        meta["display_name"] = "WhatsApp"
    elif name_row and name_row["name"]:
        meta["display_name"] = name_row["name"]


def _populate_android_group_metadata(
    conn: sqlite3.Connection,
    ctx: Any,
    chat_id: str,
    meta: dict[str, Any],
) -> None:
    members = _group_members_android(conn, chat_id)
    meta["members"] = members
    if ctx.caps.has_chat_ephemeral:
        ep_row = conn.execute(
            "SELECT COALESCE(ephemeral_expiration, 0) FROM chat WHERE _id = CAST(? AS INTEGER)",
            (chat_id,),
        ).fetchone()
        if ep_row:
            meta["ephemeral_duration"] = int(ep_row[0] or 0)

    grp_row = conn.execute(
        "SELECT COALESCE(NULLIF(grp.subject,''), grp.folder) AS name"
        " FROM arch.groups grp WHERE grp.chat_row_id = ?",
        (chat_id,),
    ).fetchone()
    meta["display_name"] = grp_row["name"] if grp_row else None

    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "message_system" in tables:
            desc_row = conn.execute(
                """
                SELECT m.text_data
                FROM message m
                JOIN message_system ms ON ms.message_row_id = m._id
                WHERE m.chat_row_id = CAST(? AS INTEGER)
                  AND ms.action_type = 27
                ORDER BY m.timestamp DESC, m._id DESC
                LIMIT 1
                """,
                (chat_id,),
            ).fetchone()
            if desc_row and desc_row["text_data"]:
                meta["description"] = desc_row["text_data"].strip() or None

        if not meta["description"]:
            meta["description"] = _read_arch_group_description(conn, chat_id)

        jid_cols = (
            {c[1] for c in conn.execute("PRAGMA table_info(jid)").fetchall()}
            if "jid" in tables
            else set()
        )
        j_fallback = (
            "CASE WHEN j.server = 's.whatsapp.net' THEN j.user END"
            if "server" in jid_cols
            else "j.user"
        )
        has_lid_dn = "lid_display_name" in tables
        creator_expr = f"COALESCE(j_real.user, {j_fallback})"
        ldn_creator_join = (
            """
            LEFT JOIN _lid_map_resolved jm_lid ON jm_lid.jid_row_id = m.sender_jid_row_id
            LEFT JOIN lid_display_name ldn_direct ON ldn_direct.lid_row_id = m.sender_jid_row_id
            LEFT JOIN lid_display_name ldn_mapped ON ldn_mapped.lid_row_id = jm_lid.lid_row_id
            """
            if has_lid_dn
            else ""
        )
        ldn_creator_arm = (
            """
            NULLIF(ldn_direct.display_name, ''),
            NULLIF(ldn_mapped.display_name, ''),
            """
            if has_lid_dn
            else ""
        )
        cre_row = conn.execute(
            f"""
            SELECT c.created_timestamp,
                   {("j_grp.raw_string" if "raw_string" in jid_cols else "NULL")} AS group_jid,
                   {creator_expr} AS creator,
                   COALESCE(
                       NULLIF(con.display_name, ''),
                       CASE WHEN {creator_expr} IS NOT NULL THEN '+' || {creator_expr} END,
                       {ldn_creator_arm}
                       ''
                   ) AS creator_name
            FROM chat c
            LEFT JOIN jid j_grp ON j_grp._id = c.jid_row_id
            LEFT JOIN message m
                   ON m.chat_row_id = c._id
                  AND m.timestamp = c.created_timestamp
                  AND m.message_type = 7
            LEFT JOIN jid j ON j._id = m.sender_jid_row_id
            LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = m.sender_jid_row_id
            LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id
            {ldn_creator_join}
            LEFT JOIN arch.contacts con ON con.number = {creator_expr}
            WHERE c._id = CAST(? AS INTEGER)
            LIMIT 1
            """,
            (chat_id,),
        ).fetchone()
        if cre_row:
            meta["jid"] = cre_row["group_jid"] or None
            meta["created_ts"] = cre_row["created_timestamp"]
            meta["creator_number"] = cre_row["creator"]
            meta["creator_name"] = cre_row["creator_name"]
            _sort_group_members(members, meta["creator_number"])
    except sqlite3.OperationalError:
        pass


def _populate_ios_contact_metadata(
    conn: sqlite3.Connection,
    ctx: Any,
    chat_id: str,
    meta: dict[str, Any],
) -> None:
    cs_cols = {r[1] for r in conn.execute("PRAGMA table_info(ZWACHATSESSION)").fetchall()}
    has_cs_ident = "ZCONTACTIDENTIFIER" in cs_cols
    cs_ident_col = "cs.ZCONTACTIDENTIFIER" if has_cs_ident else "NULL"
    phone_expr = f"""
        COALESCE(
            CASE WHEN cs.ZCONTACTJID LIKE '%@s.whatsapp.net'
                 THEN SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1) END,
            CASE WHEN {cs_ident_col} LIKE '%@s.whatsapp.net'
                 THEN SUBSTR({cs_ident_col}, 1, INSTR({cs_ident_col}, '@') - 1) END,
            ic.phone_number
        )
    """
    ios_lmt_col = "cs.ZLASTMESSAGETEXT" if ctx.caps.has_cs_last_msg_text else "NULL"
    ic_ident_join = (
        "LEFT JOIN _ios_contacts ic_ident ON ic_ident.jid = cs.ZCONTACTIDENTIFIER"
        if has_cs_ident
        else ""
    )
    ic_biz_expr = (
        "COALESCE(ic.business_name, ic_ident.business_name)" if has_cs_ident else "ic.business_name"
    )
    ic_dis_expr = (
        "MAX(COALESCE(ic.disappearing_duration, 0), COALESCE(ic_ident.disappearing_duration, 0))"
        if has_cs_ident
        else "COALESCE(ic.disappearing_duration, 0)"
    )
    ic_about_expr = "COALESCE(ic.about, ic_ident.about)" if has_cs_ident else "ic.about"
    ic_about_ts_expr = "COALESCE(ic.about_ts, ic_ident.about_ts)" if has_cs_ident else "ic.about_ts"
    ic_biz_desc_expr = (
        "COALESCE(ic.business_desc, ic_ident.business_desc)" if has_cs_ident else "ic.business_desc"
    )
    ic_biz_cat_expr = (
        "COALESCE(ic.business_cat, ic_ident.business_cat)" if has_cs_ident else "ic.business_cat"
    )
    ios_jid_expr = (
        "COALESCE(NULLIF(cs.ZCONTACTIDENTIFIER, ''), cs.ZCONTACTJID)"
        if has_cs_ident
        else "cs.ZCONTACTJID"
    )
    row = conn.execute(
        f"""
        SELECT
            ({phone_expr}) AS user,
            {ios_jid_expr} AS canonical_jid,
            {ic_biz_expr} AS business_name,
            {ic_biz_desc_expr} AS business_desc,
            {ic_biz_cat_expr} AS business_cat,
            {ic_about_expr} AS about,
            {ic_about_ts_expr} AS about_ts,
            {ic_dis_expr} AS contact_ephemeral_duration,
            {ios_lmt_col} AS last_msg_proto,
            COALESCE(
                NULLIF(con.display_name,''),
                NULLIF(con_lid.display_name,''),
                CASE WHEN ({phone_expr}) = '0' OR cs.ZCONTACTJID = '0@s.whatsapp.net' THEN 'WhatsApp' END,
                CASE WHEN ic.full_name IS NOT NULL AND ic.full_name != '' AND ic.full_name NOT LIKE '+%' AND ic.full_name NOT LIKE 'Unknown%' THEN ic.full_name END,
                NULLIF(cs.ZPARTNERNAME, ''),
                CASE WHEN con.folder IS NOT NULL AND con.folder != '' AND con.folder NOT LIKE 'Unknown%'
                     THEN RTRIM(SUBSTR(con.folder, 1, INSTR(con.folder || ' (', ' (') - 1)) END,
                CASE WHEN ({phone_expr}) IS NOT NULL AND ({phone_expr}) != '' THEN '+' || ({phone_expr}) END,
                'Unknown Contact (' || cs.Z_PK || ')'
            ) AS name
        FROM ZWACHATSESSION cs
        LEFT JOIN _ios_contacts ic ON ic.jid = cs.ZCONTACTJID
        {ic_ident_join}
        LEFT JOIN arch.contacts con ON con.number = ({phone_expr})
        LEFT JOIN arch.contacts con_lid ON con_lid.number = NULLIF(
            SUBSTR(COALESCE(cs.ZCONTACTJID,''), 1,
                   INSTR(COALESCE(cs.ZCONTACTJID,'') || '@', '@') - 1), '')
        WHERE cs.Z_PK = CAST(? AS INTEGER) AND cs.ZGROUPINFO IS NULL
        """,
        (chat_id,),
    ).fetchone()
    number = row["user"] if row else None
    meta["number"] = number
    meta["display_name"] = row["name"] if row else None
    if row:
        meta["jid"] = row["canonical_jid"] or (f"{number}@s.whatsapp.net" if number else None)
        meta["about"] = row["about"] or None
        meta["about_ts"] = row["about_ts"] or None
        if row["business_name"]:
            meta["is_business"] = True
            meta["business_name"] = str(row["business_name"]).strip() or None
        if row["business_desc"]:
            meta["business_desc"] = str(row["business_desc"]).strip() or None
        if row["business_cat"]:
            meta["business_cat"] = str(row["business_cat"]).strip() or None
        ephem_pb, _, _ = _parse_ios_chat_session_meta(row["last_msg_proto"] or "")
        meta["ephemeral_duration"] = (
            ephem_pb if ephem_pb > 0 else int(row["contact_ephemeral_duration"] or 0)
        )
    if not meta["is_business"] and ctx.caps.has_ios_group_event:
        try:
            biz_ev = conn.execute(
                """
                SELECT ZTEXT
                FROM ZWAMESSAGE
                WHERE ZCHATSESSION = CAST(? AS INTEGER)
                  AND ZMESSAGETYPE IN (6, 10)
                  AND ZGROUPEVENTTYPE IN (38, 61, 69)
                ORDER BY ZMESSAGEDATE DESC
                LIMIT 1
                """,
                (chat_id,),
            ).fetchone()
            if biz_ev:
                meta["is_business"] = True
                raw_txt = (biz_ev["ZTEXT"] or "").strip()
                if raw_txt.startswith("{"):
                    try:
                        bdata = json.loads(raw_txt)
                        bname = bdata.get("verified_biz_name") or bdata.get("business_name")
                        if bname:
                            meta["business_name"] = str(bname).strip() or None
                    except (json.JSONDecodeError, AttributeError):
                        pass
        except sqlite3.OperationalError:
            pass


def _populate_ios_group_metadata(
    conn: sqlite3.Connection,
    ctx: Any,
    chat_id: str,
    meta: dict[str, Any],
) -> None:
    members = _group_members_ios(conn, chat_id)
    meta["members"] = members
    phone_expr_c = """
        COALESCE(
            CASE WHEN gi.ZCREATORJID LIKE '%@s.whatsapp.net'
                 THEN SUBSTR(gi.ZCREATORJID, 1, INSTR(gi.ZCREATORJID || '@', '@') - 1)
            END,
            ic.phone_number
        )
    """
    raw_prefix_c = "SUBSTR(gi.ZCREATORJID, 1, INSTR(gi.ZCREATORJID || '@', '@') - 1)"
    phone_jid_c = f"({phone_expr_c} || '@s.whatsapp.net')"

    gi_cols = {c[1] for c in conn.execute("PRAGMA table_info(ZWAGROUPINFO)").fetchall()}
    extra_gi_cols = []
    if "ZPICTUREID" in gi_cols:
        extra_gi_cols.append("gi.ZPICTUREID AS picture_id")
    if "ZDESCRIPTION" in gi_cols:
        extra_gi_cols.append("gi.ZDESCRIPTION AS direct_desc")
    elif "ZGROUPDESCRIPTION" in gi_cols:
        extra_gi_cols.append("gi.ZGROUPDESCRIPTION AS direct_desc")
    extra_gi_select = (", " + ", ".join(extra_gi_cols)) if extra_gi_cols else ""

    ios_grp_lmt_col = (
        "cs.ZLASTMESSAGETEXT AS last_msg_proto"
        if ctx.caps.has_cs_last_msg_text
        else "NULL AS last_msg_proto"
    )
    cre_row = conn.execute(
        f"""
        SELECT CAST((gi.ZCREATIONDATE + 978307200) * 1000 AS INTEGER) AS created_ms,
               cs.ZCONTACTJID AS group_jid,
               {ios_grp_lmt_col},
               COALESCE({phone_expr_c}, '') AS creator_number,
               COALESCE(
                   CASE WHEN ic.full_name NOT LIKE '+%' THEN NULLIF(ic.full_name, '') END,
                   NULLIF(con.display_name, ''),
                   NULLIF(con_lid.display_name, ''),
                   NULLIF(pp_lid.ZPUSHNAME, ''),
                   NULLIF(pp_phone.ZPUSHNAME, ''),
                   NULLIF(cs_lid.ZPARTNERNAME, ''),
                   NULLIF(cs_phone.ZPARTNERNAME, ''),
                   ''
               ) AS creator_name
               {extra_gi_select}
        FROM ZWACHATSESSION cs
        JOIN ZWAGROUPINFO gi ON gi.Z_PK = cs.ZGROUPINFO
        LEFT JOIN _ios_contacts ic ON ic.jid = gi.ZCREATORJID
        LEFT JOIN arch.contacts con ON con.number = {phone_expr_c}
        LEFT JOIN arch.contacts con_lid ON con_lid.number = {raw_prefix_c}
        LEFT JOIN ZWAPROFILEPUSHNAME pp_lid ON pp_lid.ZJID = gi.ZCREATORJID
        LEFT JOIN ZWAPROFILEPUSHNAME pp_phone ON pp_phone.ZJID = {phone_jid_c}
        LEFT JOIN ZWACHATSESSION cs_lid ON cs_lid.ZCONTACTJID = gi.ZCREATORJID
        LEFT JOIN ZWACHATSESSION cs_phone ON cs_phone.ZCONTACTJID = {phone_jid_c}
        WHERE cs.Z_PK = CAST(? AS INTEGER)
        """,
        (chat_id,),
    ).fetchone()
    if cre_row:
        meta["jid"] = cre_row["group_jid"] or None
        meta["created_ts"] = cre_row["created_ms"]
        ephem_pb, _, _ = _parse_ios_chat_session_meta(cre_row["last_msg_proto"] or "")
        meta["ephemeral_duration"] = ephem_pb
        meta["creator_number"] = cre_row["creator_number"] or None
        meta["creator_name"] = cre_row["creator_name"] or None
        _sort_group_members(members, meta["creator_number"])
        cre_keys = cre_row.keys()
        if "direct_desc" in cre_keys and cre_row["direct_desc"]:
            meta["description"] = str(cre_row["direct_desc"]).strip() or None
        elif "picture_id" in cre_keys and cre_row["picture_id"]:
            meta["description"] = _extract_ios_group_description(cre_row["picture_id"])

    if not meta["description"]:
        meta["description"] = _read_arch_group_description(conn, chat_id)


def _count_android_chat_calls(
    conn_wa: sqlite3.Connection, ctx: Any, chat_id: str, chat_type: str
) -> int:
    if not conn_wa.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='call_log'"
    ).fetchone():
        return 0
    contact_jids, group_jids = _resolve_android_call_targets(
        conn_wa, ctx.get_archive(), chat_id, chat_type, ctx.android_chat_row_ids_cache
    )
    cl_cols = {row[1] for row in conn_wa.execute("PRAGMA table_info(call_log)").fetchall()}
    has_group = "group_jid_row_id" in cl_cols
    if chat_type == "group" and group_jids and has_group:
        ph = ",".join("?" for _ in group_jids)
        c_cnt_row = conn_wa.execute(
            f"SELECT COUNT(*) FROM call_log WHERE group_jid_row_id IN ({ph})",
            tuple(group_jids),
        ).fetchone()
    elif chat_type != "group" and contact_jids and "jid_row_id" in cl_cols:
        ph = ",".join("?" for _ in contact_jids)
        group_filter = "AND (group_jid_row_id IS NULL OR group_jid_row_id = 0)" if has_group else ""
        c_cnt_row = conn_wa.execute(
            f"SELECT COUNT(*) FROM call_log WHERE jid_row_id IN ({ph}) {group_filter}",
            tuple(contact_jids),
        ).fetchone()
    else:
        c_cnt_row = None
    return int(c_cnt_row[0]) if c_cnt_row and c_cnt_row[0] else 0


def _count_ios_chat_calls(
    conn_wa: sqlite3.Connection | None, ctx: Any, chat_id: str, chat_type: str
) -> int:
    if ctx.wa_db_path is None:
        return 0
    call_db_p = _find_ios_call_history_db(ctx.wa_db_path, ctx.output_root)
    if call_db_p is None or not call_db_p.is_file():
        return 0
    with contextlib.closing(sqlite3.connect(str(call_db_p))) as call_conn:
        schema = _resolve_ios_call_schema(call_conn)
        if schema is None:
            return 0
        cand_list = _resolve_ios_chat_jids(conn_wa, chat_id)
        if not cand_list:
            return 0
        ph = ",".join("?" * len(cand_list))
        where_parts_cnt: list[str] = []
        params_cnt: list[Any] = []
        if chat_type == "group":
            if schema["has_group_jid"]:
                where_parts_cnt.append(f"cl.ZGROUPJIDSTRING IN ({ph})")
                params_cnt.extend(cand_list)
        else:
            if schema["has_group_jid"]:
                where_parts_cnt.append("(cl.ZGROUPJIDSTRING IS NULL OR cl.ZGROUPJIDSTRING = '')")
            match_clauses: list[str] = []
            part_fk = schema["part_fk"]
            part_jid_col = schema["part_jid_col"]
            agg_fk = schema["agg_fk_col"]
            if part_fk and part_jid_col:
                fk_match = (
                    f"(p.{part_fk} = cl.{agg_fk} OR p.{part_fk} = cl.Z_PK)"
                    if agg_fk
                    else f"p.{part_fk} = cl.Z_PK"
                )
                match_clauses.append(
                    f"EXISTS (SELECT 1 FROM ZWACDCALLEVENTPARTICIPANT p "
                    f"WHERE {fk_match} AND p.{part_jid_col} IN ({ph}))"
                )
                params_cnt.extend(cand_list)
            if schema["has_creator"]:
                match_clauses.append(f"cl.ZGROUPCALLCREATORUSERJIDSTRING IN ({ph})")
                params_cnt.extend(cand_list)
            if match_clauses:
                where_parts_cnt.append("(" + " OR ".join(match_clauses) + ")")
            else:
                where_parts_cnt.clear()
        if not where_parts_cnt:
            return 0
        sql = (
            "SELECT COUNT(DISTINCT cl.Z_PK) FROM ZWACDCALLEVENT cl "
            f"WHERE {' AND '.join(where_parts_cnt)}"
        )
        ios_cnt = call_conn.execute(sql, params_cnt).fetchone()
        return int(ios_cnt[0]) if ios_cnt and ios_cnt[0] else 0


def get_chat_info(ctx: Any, chat_id: str, chat_type: str) -> dict[str, Any]:
    """Assemble full metadata, message stats, and call counts for `/api/chat_info`."""
    cache = ctx.get_cache()
    ts_row = cache.execute(
        "SELECT MIN(timestamp_ms) AS first_ts, MAX(timestamp_ms) AS last_ts "
        "FROM message_index WHERE chat_id = ? AND chat_type = ?",
        (chat_id, chat_type),
    ).fetchone()

    last_ts = None
    first_ts = None
    sent = received = total = None
    meta: dict[str, Any] = {
        "display_name": None,
        "number": None,
        "jid": None,
        "about": None,
        "about_ts": None,
        "description": None,
        "members": [],
        "created_ts": None,
        "creator_number": None,
        "creator_name": None,
        "is_business": False,
        "business_name": None,
        "business_desc": None,
        "business_cat": None,
        "ephemeral_duration": 0,
    }

    conn = ctx.get_wa()
    if conn is not None:
        if ctx.source_type == "android":
            first_ts, last_ts, total, sent, received, chat_pred, chat_params = (
                _fetch_android_chat_stats(conn, ctx, chat_id, chat_type)
            )
            if chat_type == "contact":
                _populate_android_contact_metadata(conn, ctx, chat_id, chat_pred, chat_params, meta)
            else:
                _populate_android_group_metadata(conn, ctx, chat_id, meta)
        else:
            first_ts, last_ts = _fetch_ios_live_bounds(conn, ctx, chat_id)
            chat_pred, chat_params = _ios_chat_filter(chat_id)
            count_row = conn.execute(
                f"SELECT COUNT(*) AS total,"
                f" SUM(CASE WHEN from_me=1 THEN 1 ELSE 0 END) AS sent,"
                f" SUM(CASE WHEN from_me=0 THEN 1 ELSE 0 END) AS received"
                f" FROM ({ctx.queries.ios_select} WHERE {chat_pred} {ctx.queries.ios_filter}) WHERE media_type != 'service'",
                chat_params,
            ).fetchone()
            total = count_row["total"] or 0 if count_row else 0
            sent = count_row["sent"] or 0 if count_row else 0
            received = count_row["received"] or 0 if count_row else 0
            if chat_type == "contact":
                _populate_ios_contact_metadata(conn, ctx, chat_id, meta)
            else:
                _populate_ios_group_metadata(conn, ctx, chat_id, meta)
    elif ts_row:
        first_ts = ts_row["first_ts"]
        last_ts = ts_row["last_ts"]

    pres = ctx.get_preserved()
    if (total is None or total == 0) and pres is not None:
        p_stat = pres.execute(
            """
            SELECT COUNT(CASE WHEN media_type != 'service' THEN 1 END) AS total,
                   SUM(CASE WHEN media_type != 'service' AND from_me=1 THEN 1 ELSE 0 END) AS sent,
                   SUM(CASE WHEN media_type != 'service' AND from_me=0 THEN 1 ELSE 0 END) AS received,
                   MIN(CASE WHEN media_type != 'service' THEN timestamp_ms END) AS first_ts,
                   MAX(CASE WHEN media_type != 'service' THEN timestamp_ms END) AS last_ts
            FROM preserved_messages
            WHERE chat_id = ? AND chat_type = ?
            """,
            (chat_id, chat_type),
        ).fetchone()
        if p_stat and p_stat["total"]:
            total = p_stat["total"]
            sent = p_stat["sent"] or 0
            received = p_stat["received"] or 0
            first_ts = first_ts or p_stat["first_ts"]
            last_ts = last_ts or p_stat["last_ts"]
            if not meta["display_name"]:  # ty: ignore[redundant-condition]
                arch = ctx.get_archive()
                if chat_type == "group":
                    g_row = arch.execute(
                        "SELECT subject, folder FROM groups WHERE chat_row_id = ?", (chat_id,)
                    ).fetchone()
                    if g_row:
                        meta["display_name"] = g_row["subject"] or g_row["folder"]
                else:
                    c_row = arch.execute(
                        "SELECT display_name, folder FROM contacts WHERE number = ?", (chat_id,)
                    ).fetchone()
                    if c_row:
                        meta["display_name"] = c_row["display_name"] or c_row["folder"]
                    elif chat_id == "0":
                        meta["display_name"] = "WhatsApp"
                    else:
                        meta["display_name"] = f"+{chat_id}"
                    meta["number"] = chat_id

    calls_count = 0
    if pres is not None:
        try:
            pc_row = pres.execute(
                """
                SELECT subject, description, created_ts, creator_jid, oldest_ts, newest_ts, msg_count, members_json
                FROM preserved_chats
                WHERE chat_id = ? AND chat_type = ?
                """,
                (chat_id, chat_type),
            ).fetchone()
            if pc_row:
                if not meta["display_name"] and pc_row["subject"]:
                    meta["display_name"] = pc_row["subject"]
                if not meta["description"] and pc_row["description"]:  # ty: ignore[redundant-condition]
                    meta["description"] = pc_row["description"]
                if meta["created_ts"] is None and pc_row["created_ts"]:
                    meta["created_ts"] = pc_row["created_ts"]
                if first_ts is None and pc_row["oldest_ts"]:
                    first_ts = pc_row["oldest_ts"]
                if last_ts is None and pc_row["newest_ts"]:
                    last_ts = pc_row["newest_ts"]
                if (total is None or total == 0) and pc_row["msg_count"]:
                    total = pc_row["msg_count"]
                if chat_type == "group" and not meta["members"] and pc_row["members_json"]:
                    try:
                        meta["members"] = json.loads(pc_row["members_json"])
                    except Exception:
                        pass
        except sqlite3.OperationalError:
            pass
        try:
            c_row = pres.execute(
                "SELECT COUNT(*) AS cnt FROM preserved_calls WHERE chat_id = ? OR chat_jid = ?",
                (chat_id, chat_id),
            ).fetchone()
            if c_row and c_row["cnt"]:
                calls_count = int(c_row["cnt"])
        except sqlite3.OperationalError:
            pass

    conn_wa = ctx.get_wa()
    if conn_wa is not None and ctx.source_type == "android":
        calls_count += _count_android_chat_calls(conn_wa, ctx, chat_id, chat_type)
    elif ctx.source_type == "ios":
        calls_count += _count_ios_chat_calls(conn_wa, ctx, chat_id, chat_type)

    result: dict[str, Any] = {
        "display_name": meta["display_name"],
        "number": meta["number"],
        "jid": meta["jid"],
        "about": meta["about"],
        "about_ts": meta["about_ts"],
        "first_ts": first_ts,
        "last_ts": last_ts,
        "sent": sent,
        "received": received,
        "total": total,
        "calls_count": calls_count,
        "calls": calls_count,
        "is_business": meta["is_business"],
        "business_name": meta["business_name"],
        "business_desc": meta["business_desc"],
        "business_cat": meta["business_cat"],
        "ephemeral_duration": meta["ephemeral_duration"],
        "has_preservation": pres is not None,
    }
    if chat_type == "group":
        result["description"] = meta["description"]
        result["members"] = meta["members"]
        result["created_ts"] = meta["created_ts"]
        result["creator_number"] = meta["creator_number"]
        result["creator_name"] = meta["creator_name"]
        result["community"] = (
            get_chat_community_info(conn, ctx, chat_id) if conn is not None else None
        )
    return enrich_chat_info(ctx, chat_id, chat_type, result)
