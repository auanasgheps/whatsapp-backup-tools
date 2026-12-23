"""Chat list SQL queries and metadata hydration for Android and iOS."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from ...db_cache import _ensure_jid_map_resolved
from ...hydration import _hydrate_android_service_participants, _hydrate_mentions
from ...preserved import _merge_preserved_chats
from ...protobuf import _extract_ios_group_description, _parse_ios_chat_session_meta
from ...system_events import ALLOWED_GROUP_SYSTEM_ACTIONS
from ...web_enrichment import enrich_chat_list
from ..communities import enrich_chats_with_communities
from ..sql_builder import _SUPPORTED_ANDROID_SYSTEM_ACTIONS, _clean_user_sql, android_is_group_pred
from ._business import get_android_business_chats, get_ios_business_chats
from .list_formatting import apply_last_message_preview


def _load_android_pinned_chats(ctx: Any) -> dict[str, int]:
    """Load pinned chat JIDs -> pinned_time from optional chatsettingsbackup.db."""
    pinned: dict[str, int] = {}
    if ctx.source_type != "android" or not ctx.output_root:
        return pinned
    cand = ctx.output_root / "Whatsapp Databases" / "chatsettingsbackup.db"
    if not cand.exists() and ctx.wa_db_path:
        alt = Path(ctx.wa_db_path).parent / "chatsettingsbackup.db"
        if alt.exists():
            cand = alt
    if not cand.exists():
        return pinned
    try:
        cs_conn = sqlite3.connect(f"file:{cand.resolve().as_posix()}?mode=ro", uri=True)
        try:
            cols = {r[1] for r in cs_conn.execute("PRAGMA table_info(settings)").fetchall()}
            if "jid" not in cols or "pinned" not in cols:
                return pinned
            pt_col = "COALESCE(pinned_time, 0)" if "pinned_time" in cols else "0"
            for row in cs_conn.execute(
                f"SELECT jid, {pt_col} FROM settings WHERE pinned = 1 AND jid IS NOT NULL"
            ).fetchall():
                jid_str = str(row[0])
                pt = int(row[1] or 0)
                pinned[jid_str] = max(pinned.get(jid_str, 0), pt)
                if "@" in jid_str:
                    bare = jid_str.split("@", 1)[0]
                    pinned[bare] = max(pinned.get(bare, 0), pt)
        finally:
            cs_conn.close()
    except sqlite3.Error:
        return {}
    return pinned


def _query_android_chats(conn: sqlite3.Connection, ctx: Any) -> list[dict[str, Any]]:
    j_s_is_lid = (
        "(j_s.server IS NOT NULL AND j_s.server = 'lid')" if ctx.caps.has_jid_server else "0"
    )
    lid_c_parts = []
    if ctx.caps.has_jid_server:
        lid_c_parts.append("(j_chat.server IS NOT NULL AND j_chat.server = 'lid')")
    if ctx.caps.has_jid_raw_string:
        lid_c_parts.append("(j_chat.raw_string IS NOT NULL AND j_chat.raw_string LIKE '%@lid')")
    j_c_is_lid = f"({' OR '.join(lid_c_parts)})" if lid_c_parts else "0"

    is_group_chat = android_is_group_pred(
        ctx.caps.has_jid_server, ctx.caps.has_jid_raw_string, "c", "j_chat"
    )
    ms_chat_col = "ms.action_type" if ctx.caps.has_message_system else "NULL"
    ms_chat_join = (
        "LEFT JOIN message_system ms ON ms.message_row_id = m._id"
        if ctx.caps.has_message_system
        else ""
    )
    ms_allowed_actions_tuple = tuple(ALLOWED_GROUP_SYSTEM_ACTIONS)
    ms_sub_join = (
        "LEFT JOIN message_system ms_sub ON ms_sub.message_row_id = m_sub._id"
        if ctx.caps.has_message_system
        else ""
    )
    ms_sub_col = "ms_sub.action_type" if ctx.caps.has_message_system else "NULL"
    ms_sub_allowed_clause = (
        f"AND ms_sub.action_type IN {ms_allowed_actions_tuple}"
        if ctx.caps.has_message_system
        else "AND 0"
    )
    mrev_sub_filter = (
        "OR EXISTS (SELECT 1 FROM message_revoked mrev_sub WHERE mrev_sub.message_row_id = m_sub._id)"
        if ctx.caps.has_message_revoked
        else ""
    )
    ldn_s_join = (
        """
        LEFT JOIN _lid_map_resolved jm_s ON jm_s.lid_row_id = m.sender_jid_row_id
        LEFT JOIN lid_display_name ldn_s_direct ON ldn_s_direct.lid_row_id = m.sender_jid_row_id
        LEFT JOIN lid_display_name ldn_s_mapped ON ldn_s_mapped.lid_row_id = jm_s.lid_row_id
    """
        if ctx.caps.has_lid_dn
        else "LEFT JOIN _jid_map_resolved jm_s ON jm_s.lid_row_id = m.sender_jid_row_id"
    )
    ldn_s_arm = (
        """
        NULLIF(ldn_s_direct.display_name, ''),
        NULLIF(ldn_s_mapped.display_name, ''),
    """
        if ctx.caps.has_lid_dn
        else ""
    )
    ldn_c_join = (
        "LEFT JOIN lid_display_name ldn_c ON ldn_c.lid_row_id = c.jid_row_id"
        if ctx.caps.has_lid_dn
        else ""
    )
    con_ldn_join = (
        f"LEFT JOIN _contacts_resolved con_ldn ON con_ldn.clean_number = {_clean_user_sql('ldn_c.display_name')}"
        if ctx.caps.has_lid_dn
        else ""
    )
    con_ldn_arm = "NULLIF(con_ldn.display_name, '')," if ctx.caps.has_lid_dn else ""
    con_ldn_folder_arm = "con_ldn.folder," if ctx.caps.has_lid_dn else ""
    ldn_chat_name_arm = (
        "CASE WHEN ldn_c.display_name NOT LIKE '%∙%' AND ldn_c.display_name NOT LIKE '%\u2219%' THEN NULLIF(ldn_c.display_name, '') END,"
        if ctx.caps.has_lid_dn
        else ""
    )
    ldn_chat_user_arm = "NULLIF(ldn_c.username, '')," if ctx.caps.has_lid_dn else ""
    chat_archived_col = "COALESCE(c.archived, 0)" if ctx.caps.has_chat_archived else "0"
    chat_unseen_col = "COALESCE(c.unseen_message_count, 0)" if ctx.caps.has_chat_unseen else "0"
    chat_ephemeral_col = (
        "COALESCE(c.ephemeral_expiration, 0)" if ctx.caps.has_chat_ephemeral else "0"
    )
    chat_biz_col = "COALESCE(c.business_chat_state, 0)" if ctx.caps.has_chat_business_state else "0"
    chat_raw_jid_col = "j_chat.raw_string" if ctx.caps.has_jid_raw_string else "NULL"
    chat_real_jid_col = "j_chat_real.raw_string" if ctx.caps.has_jid_raw_string else "NULL"
    android_pinned_map = _load_android_pinned_chats(ctx)
    android_biz_map = get_android_business_chats(conn, ctx)
    android_group_root_clause = "OR (c.group_type = 1)" if ctx.caps.has_chat_group_type else ""
    rows = conn.execute(f"""
        SELECT
            c._id                                               AS chat_row_id,
            {chat_archived_col}                                 AS is_archived,
            {chat_unseen_col}                                   AS unread_count,
            {chat_ephemeral_col}                                AS ephemeral_duration,
            {chat_biz_col}                                      AS business_chat_state,
            {chat_raw_jid_col}                                  AS chat_raw_jid,
            {chat_real_jid_col}                                 AS chat_real_jid,
            CASE WHEN {is_group_chat} THEN CAST(c._id AS TEXT)
                 ELSE COALESCE(
                     {_clean_user_sql("j_chat_real.user")},
                     {_clean_user_sql("j_chat.user")},
                     CAST(c._id AS TEXT)
                 )
            END                                                 AS id,
            CASE WHEN {is_group_chat} THEN 'group'
                 ELSE 'contact' END                            AS type,
            CASE WHEN {is_group_chat} THEN ''
                 ELSE COALESCE(
                     {_clean_user_sql("j_chat_real.user")},
                     {_clean_user_sql("j_chat.user")},
                     ''
                 )
            END                                                 AS phone_number,
            COALESCE(
                NULLIF(c.subject, ''),
                NULLIF(grp.subject, ''),
                NULLIF(con.display_name, ''),
                {con_ldn_arm}
                CASE WHEN COALESCE(j_chat_real.user, j_chat.user) = '0' THEN 'WhatsApp' END,
                con.folder,
                {con_ldn_folder_arm}
                {ldn_chat_name_arm}
                {ldn_chat_user_arm}
                CASE WHEN {is_group_chat} THEN 'Unknown Group (' || c._id || ')' END,
                CASE WHEN j_chat_real.user IS NOT NULL THEN '+' || {_clean_user_sql("j_chat_real.user")} END,
                CASE WHEN NOT ({j_c_is_lid}) AND j_chat.user IS NOT NULL THEN '+' || {_clean_user_sql("j_chat.user")} END,
                'Unknown Contact (' || c._id || ')'
            )                                                   AS display_name,
            COALESCE(
                m.timestamp,
                NULLIF(c.sort_timestamp, 0),
                0
            ) AS newest_ts,
            COALESCE(m.text_data, '')                          AS last_msg_preview,
            COALESCE(m.message_type, 0)                        AS last_msg_type,
            COALESCE(m.from_me, 0)                             AS last_msg_from_me,
            m._id                                               AS last_msg_id,
            mm.file_path                                        AS last_msg_media_path,
            {ms_chat_col}                                       AS last_msg_action_type,
            ''                                                  AS last_msg_participant_name,
            COALESCE(
                NULLIF(con_s.display_name, ''),
                CASE WHEN COALESCE(j_s_real.user, CASE WHEN NOT ({j_s_is_lid}) THEN j_s.user END) = '0' THEN 'WhatsApp' END,
                CASE WHEN j_s_real.user IS NOT NULL THEN '+' || {_clean_user_sql("j_s_real.user")} END,
                {ldn_s_arm}
                CASE WHEN NOT ({j_s_is_lid}) AND j_s.user IS NOT NULL THEN '+' || {_clean_user_sql("j_s.user")} END,
                ''
            )                                                   AS last_msg_sender
        FROM chat c
        LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id
        LEFT JOIN _jid_map_resolved jm_chat ON jm_chat.lid_row_id = c.jid_row_id
        LEFT JOIN jid j_chat_real ON j_chat_real._id = jm_chat.jid_row_id
        {ldn_c_join}
        LEFT JOIN _contacts_resolved con ON con.clean_number = {_clean_user_sql("COALESCE(j_chat_real.user, j_chat.user)")}
        {con_ldn_join}
        LEFT JOIN arch.groups grp ON grp.chat_row_id = CAST(c._id AS TEXT)
        LEFT JOIN message m ON m._id = (
            SELECT m_sub._id
            FROM message m_sub
            {ms_sub_join}
            WHERE m_sub.chat_row_id = c._id
              AND m_sub.message_type NOT IN (25, 67, 74, 79, 90)
              AND (
                  (m_sub.text_data IS NOT NULL AND m_sub.text_data != '' AND (m_sub.message_type IS NULL OR m_sub.message_type = 0 OR m_sub.message_type IN (5, 16)))
                  OR (m_sub.message_type IN (1, 2, 3, 4, 5, 9, 13, 14, 15, 16, 20, 28, 42, 43, 64, 66, 82) {mrev_sub_filter})
                  OR (m_sub.message_type = 7 AND {ms_sub_col} = 1 AND NOT ({is_group_chat}))
                  OR ({is_group_chat} AND m_sub.message_type = 7 {ms_sub_allowed_clause})
              )
            ORDER BY m_sub.timestamp DESC, m_sub._id DESC
            LIMIT 1
        )
        LEFT JOIN message_media mm ON mm.message_row_id = m._id
        LEFT JOIN jid j_s ON j_s._id = m.sender_jid_row_id
        {ldn_s_join}
        LEFT JOIN jid j_s_real ON j_s_real._id = jm_s.jid_row_id
        LEFT JOIN _contacts_resolved con_s ON con_s.clean_number = {_clean_user_sql("COALESCE(j_s_real.user, j_s.user)")}
        {ms_chat_join}
        WHERE (
            ({chat_archived_col} = 1)
            {android_group_root_clause}
            OR
            ({is_group_chat} AND (c.hidden = 0 OR c.hidden IS NULL OR m._id IS NOT NULL))
            OR
            (NOT ({is_group_chat}) AND m._id IS NOT NULL)
        )
        ORDER BY newest_ts DESC
    """).fetchall()

    deduped_chats: dict[str, dict[str, Any]] = {}
    for r in rows:
        cid = r["id"]
        r_dict = dict(r)
        raw_jid = r_dict.pop("chat_raw_jid", None)
        real_jid = r_dict.pop("chat_real_jid", None)
        p_time = 0
        is_pin = False
        for jid_cand in (real_jid, raw_jid, cid):
            if jid_cand and jid_cand in android_pinned_map:
                is_pin = True
                p_time = max(p_time, android_pinned_map[jid_cand])
        r_dict["is_pinned"] = is_pin
        r_dict["pinned_time"] = p_time
        r_dict["unread_count"] = int(r_dict.get("unread_count") or 0)
        r_dict["ephemeral_duration"] = int(r_dict.get("ephemeral_duration") or 0)
        biz_state = int(r_dict.pop("business_chat_state", 0) or 0)
        c_row_id_int = r_dict.get("chat_row_id")
        has_biz_msg = c_row_id_int is not None and int(c_row_id_int) in android_biz_map
        r_dict["is_business"] = r_dict.get("type") == "contact" and (biz_state > 0 or has_biz_msg)
        r_dict["business_name"] = (
            android_biz_map.get(int(c_row_id_int))
            if r_dict["is_business"] and has_biz_msg
            else None
        )
        if cid in deduped_chats:
            existing = deduped_chats[cid]
            if r_dict.get("is_archived"):
                existing["is_archived"] = 1
            existing["unread_count"] = max(existing["unread_count"], r_dict["unread_count"])
            existing["ephemeral_duration"] = max(
                existing["ephemeral_duration"], r_dict["ephemeral_duration"]
            )
            if r_dict["is_pinned"]:
                existing["is_pinned"] = True
                existing["pinned_time"] = max(existing["pinned_time"], r_dict["pinned_time"])
            if r_dict["is_business"]:
                existing["is_business"] = True
                if not existing["business_name"] and r_dict["business_name"]:
                    existing["business_name"] = r_dict["business_name"]
            continue
        deduped_chats[cid] = r_dict
    return list(deduped_chats.values())


def _query_ios_chats(conn: sqlite3.Connection, ctx: Any) -> list[sqlite3.Row]:
    group_ev_col = "m.ZGROUPEVENTTYPE" if ctx.caps.has_ios_group_event else "0"
    ios_service_filter_last_real = (
        "OR (msg.ZMESSAGETYPE IN (6, 10) AND msg.ZGROUPEVENTTYPE IN (1, 3, 4, 5, 6, 7, 9, 10, 12, 15, 21, 26, 36, 37, 38, 44, 50, 58))"
        if ctx.caps.has_ios_group_event
        else ""
    )
    cs_ident_col = "cs.ZCONTACTIDENTIFIER" if ctx.caps.has_cs_ident else "NULL"
    ios_archived_col = (
        f"COALESCE(cs.{ctx.caps.cs_archived_col_name}, 0)" if ctx.caps.has_cs_archived else "0"
    )
    ios_unread_col = "COALESCE(cs.ZUNREADCOUNT, 0)" if ctx.caps.has_cs_unread else "0"
    ios_last_msg_text_col = "cs.ZLASTMESSAGETEXT" if ctx.caps.has_cs_last_msg_text else "NULL"
    ios_cs_last_date_col = "cs.ZLASTMESSAGEDATE" if ctx.caps.has_cs_last_msg_date else "NULL"
    ios_raw_ts_expr = (
        "COALESCE(m.ZMESSAGEDATE, CASE WHEN cs.ZLASTMESSAGEDATE < 100000000000 THEN cs.ZLASTMESSAGEDATE END)"
        if ctx.caps.has_cs_last_msg_date
        else "m.ZMESSAGEDATE"
    )
    mi_cols = {r[1] for r in conn.execute("PRAGMA table_info(ZWAMEDIAITEM)").fetchall()}
    vcard_name_ios = "mi.ZVCARDNAME" if "ZVCARDNAME" in mi_cols else "NULL"
    if "ZMOVIEDURATION" in mi_cols and "ZVCARDSTRING" in mi_cols:
        ios_dur_col = """CASE
            WHEN mi.ZMOVIEDURATION IS NOT NULL AND mi.ZMOVIEDURATION > 0 THEN mi.ZMOVIEDURATION
            WHEN mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0
                THEN CAST(ROUND(CAST(SUBSTR(SUBSTR(mi.ZVCARDSTRING, INSTR(mi.ZVCARDSTRING, ';') + 1), INSTR(SUBSTR(mi.ZVCARDSTRING, INSTR(mi.ZVCARDSTRING, ';') + 1), ';') + 1) AS REAL)) AS INTEGER)
            ELSE 0
        END"""
    elif "ZMOVIEDURATION" in mi_cols:
        ios_dur_col = "COALESCE(mi.ZMOVIEDURATION, 0)"
    elif "ZVCARDSTRING" in mi_cols:
        ios_dur_col = """CASE
            WHEN mi.ZVCARDSTRING IS NOT NULL AND INSTR(mi.ZVCARDSTRING, ';') > 0
                THEN CAST(ROUND(CAST(SUBSTR(SUBSTR(mi.ZVCARDSTRING, INSTR(mi.ZVCARDSTRING, ';') + 1), INSTR(SUBSTR(mi.ZVCARDSTRING, INSTR(mi.ZVCARDSTRING, ';') + 1), ';') + 1) AS REAL)) AS INTEGER)
            ELSE 0
        END"""
    else:
        ios_dur_col = "0"
    ios_phone_expr = f"""
        COALESCE(
            CASE WHEN cs.ZCONTACTJID LIKE '%@s.whatsapp.net'
                 THEN SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1) END,
            CASE WHEN {cs_ident_col} LIKE '%@s.whatsapp.net'
                 THEN SUBSTR({cs_ident_col}, 1, INSTR({cs_ident_col}, '@') - 1) END,
            ic.phone_number
        )
    """
    has_groupinfo = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWAGROUPINFO'"
        ).fetchone()
    )
    gi_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(ZWAGROUPINFO)").fetchall()}
        if has_groupinfo
        else set()
    )
    gi_join = "LEFT JOIN ZWAGROUPINFO gi ON gi.Z_PK = cs.ZGROUPINFO" if has_groupinfo else ""
    extra_gi_cols = []
    if "ZDESCRIPTION" in gi_cols:
        extra_gi_cols.append("gi.ZDESCRIPTION AS group_direct_desc")
    elif "ZGROUPDESCRIPTION" in gi_cols:
        extra_gi_cols.append("gi.ZGROUPDESCRIPTION AS group_direct_desc")
    else:
        extra_gi_cols.append("NULL AS group_direct_desc")

    if "ZPICTUREID" in gi_cols:
        extra_gi_cols.append("gi.ZPICTUREID AS group_picture_id")
    else:
        extra_gi_cols.append("NULL AS group_picture_id")
    extra_gi_select = ", " + ", ".join(extra_gi_cols)

    try:
        arch_grp_cols = {c[1] for c in conn.execute("PRAGMA arch.table_info(groups)").fetchall()}
    except sqlite3.OperationalError:
        arch_grp_cols = set()
    arch_grp_desc_col = (
        "grp.description AS group_arch_desc,"
        if "description" in arch_grp_cols
        else "NULL AS group_arch_desc,"
    )

    ic_ident_join = (
        "LEFT JOIN _ios_contacts ic_ident ON ic_ident.jid = cs.ZCONTACTIDENTIFIER"
        if ctx.caps.has_cs_ident
        else ""
    )
    biz_name_expr = (
        "COALESCE(NULLIF(ic.business_name, ''), NULLIF(ic_ident.business_name, ''))"
        if ctx.caps.has_cs_ident
        else "ic.business_name"
    )

    ios_raw_metadata = "mi.ZMETADATA" if ctx.caps.has_ios_metadata else "NULL"

    return conn.execute(f"""
        SELECT
            CAST(cs.Z_PK AS TEXT)                               AS id,
            {ios_archived_col}                                  AS is_archived,
            {ios_unread_col}                                    AS unread_count,
            {ios_last_msg_text_col}                             AS last_msg_proto,
            {ios_cs_last_date_col}                              AS cs_last_msg_date,
            COALESCE(ic.disappearing_duration, 0)               AS contact_ephemeral_duration,
            {biz_name_expr}                                     AS contact_business_name,
            CASE WHEN cs.ZGROUPINFO IS NOT NULL THEN 'group'
                 ELSE 'contact' END                            AS type,
            CASE WHEN cs.ZGROUPINFO IS NOT NULL THEN ''
                 ELSE COALESCE(({ios_phone_expr}), '')
            END                                                 AS phone_number,
            {arch_grp_desc_col}
            COALESCE(
                NULLIF(con.display_name, ''),
                NULLIF(con_lid.display_name, ''),
                CASE WHEN ({ios_phone_expr}) = '0' OR cs.ZCONTACTJID = '0@s.whatsapp.net' THEN 'WhatsApp' END,
                CASE WHEN cs.ZGROUPINFO IS NOT NULL THEN COALESCE(NULLIF(grp.subject, ''), NULLIF(cs.ZPARTNERNAME, ''), 'Unknown Group (' || cs.Z_PK || ')') END,
                CASE WHEN ic.full_name IS NOT NULL AND ic.full_name != '' AND ic.full_name NOT LIKE '+%' AND ic.full_name NOT LIKE 'Unknown%' THEN ic.full_name END,
                NULLIF(cs.ZPARTNERNAME, ''),
                CASE WHEN con.folder IS NOT NULL AND con.folder != '' AND con.folder NOT LIKE 'Unknown%'
                     THEN RTRIM(SUBSTR(con.folder, 1, INSTR(con.folder || ' (', ' (') - 1)) END,
                CASE WHEN ({ios_phone_expr}) IS NOT NULL AND ({ios_phone_expr}) != '' THEN '+' || ({ios_phone_expr}) END,
                'Unknown Contact (' || cs.Z_PK || ')'
            )                                                   AS display_name,
            CASE WHEN ({ios_raw_ts_expr}) IS NOT NULL
                 THEN CAST((({ios_raw_ts_expr}) + 978307200) * 1000 AS INTEGER)
                 ELSE 0 END                                     AS newest_ts,
            COALESCE(NULLIF(m.ZTEXT, ''), NULLIF({vcard_name_ios}, ''), '') AS last_msg_preview,
            COALESCE(m.ZMESSAGETYPE, 0)                        AS last_msg_type,
            {ios_dur_col}                                      AS last_msg_duration,
            {group_ev_col}                                     AS last_msg_group_event_type,
            COALESCE(m.ZISFROMME, 0)                           AS last_msg_from_me,
            mi.ZMEDIALOCALPATH                                  AS last_msg_media_path,
            CASE WHEN m.ZFROMJID NOT LIKE '%@g.us' THEN m.ZFROMJID END AS last_msg_sender_jid,
            gm.ZMEMBERJID                                       AS last_msg_member_jid,
            m.Z_PK                                              AS last_msg_id,
            {ios_raw_metadata}                                  AS _raw_metadata
            {extra_gi_select}
        FROM ZWACHATSESSION cs
        {gi_join}
        LEFT JOIN _ios_contacts ic ON ic.jid = cs.ZCONTACTJID
        {ic_ident_join}
        LEFT JOIN arch.contacts con
              ON con.number = ({ios_phone_expr})
        LEFT JOIN arch.contacts con_lid
              ON con_lid.number = SUBSTR(COALESCE(cs.ZCONTACTJID,''), 1,
                                         INSTR(COALESCE(cs.ZCONTACTJID,'') || '@', '@') - 1)
        LEFT JOIN arch.groups grp ON grp.chat_row_id = CAST(cs.Z_PK AS TEXT)
        LEFT JOIN (
            SELECT msg.ZCHATSESSION, MAX(msg.Z_PK) AS last_pk
            FROM ZWAMESSAGE msg
            LEFT JOIN ZWAMEDIAITEM mi2 ON mi2.Z_PK = msg.ZMEDIAITEM
            WHERE (msg.ZTEXT IS NOT NULL AND msg.ZTEXT != '' AND (msg.ZMESSAGETYPE IS NULL OR msg.ZMESSAGETYPE = 0))
               OR (msg.ZMESSAGETYPE IS NOT NULL AND msg.ZMESSAGETYPE NOT IN (0, 6, 10, 14, 38, 39, 53)
                   AND (mi2.ZMEDIALOCALPATH IS NOT NULL OR msg.ZMESSAGETYPE IN (1, 2, 3, 5, 7, 8, 11, 15, 23, 46, 54) OR mi2.ZTITLE IS NOT NULL))
               OR (msg.ZMESSAGETYPE IN (4, 14, 38, 39, 53))
               {ios_service_filter_last_real}
            GROUP BY msg.ZCHATSESSION
        ) last_real ON last_real.ZCHATSESSION = cs.Z_PK
        LEFT JOIN ZWAMESSAGE m ON m.Z_PK = last_real.last_pk
        LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM
        LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
        WHERE cs.ZHIDDEN = 0
          AND (
              ({ios_archived_col}) = 1
              OR cs.ZGROUPINFO IS NOT NULL
              OR EXISTS (
                  SELECT 1 FROM ZWAMESSAGE msg_real
                  WHERE msg_real.ZCHATSESSION = cs.Z_PK
                    AND (msg_real.ZMESSAGETYPE NOT IN (6, 10) OR msg_real.ZMESSAGETYPE IS NULL)
              )
          )
        ORDER BY COALESCE({ios_raw_ts_expr}, 0) DESC
    """).fetchall()


def _add_jid_variants(needed_jids: set[str], token: str) -> None:
    needed_jids.add(token)
    if not token.endswith("@s.whatsapp.net") and not token.endswith("@lid"):
        needed_jids.add(f"{token}@s.whatsapp.net")
        needed_jids.add(f"{token}@lid")
    elif token.endswith("@s.whatsapp.net"):
        needed_jids.add(token.split("@")[0])


def _load_ios_system_contacts(
    conn: sqlite3.Connection, rows: list[sqlite3.Row]
) -> dict[str, tuple[str | None, str | None]]:
    ios_contacts_map: dict[str, tuple[str | None, str | None]] = {}
    needed_jids: set[str] = set()
    for r in rows:
        if r["last_msg_type"] in (6, 10):
            for s_jid in (r["last_msg_sender_jid"], r["last_msg_member_jid"]):
                if s_jid:
                    _add_jid_variants(needed_jids, s_jid)
            txt = (r["last_msg_preview"] or "").strip()
            if txt.startswith("{"):
                try:
                    data = json.loads(txt)
                    author = data.get("author")
                    if author:
                        _add_jid_variants(needed_jids, author)
                except (json.JSONDecodeError, AttributeError):
                    pass
            for part in re.split(r"[;,]", txt):
                part = part.strip()
                if part:
                    _add_jid_variants(needed_jids, part)

    if needed_jids:
        needed_list = list(needed_jids)
        for i in range(0, len(needed_list), 900):
            chunk = needed_list[i : i + 900]
            ph = ",".join("?" * len(chunk))
            try:
                for cr in conn.execute(
                    f"SELECT jid, full_name, phone_number FROM _ios_contacts WHERE jid IN ({ph})",
                    chunk,
                ).fetchall():
                    ios_contacts_map[cr["jid"]] = (cr["full_name"], cr["phone_number"])
            except sqlite3.OperationalError:
                pass
            try:
                for ar in conn.execute(
                    f"SELECT number, display_name FROM arch.contacts WHERE number IN ({ph})",
                    chunk,
                ).fetchall():
                    if ar["display_name"]:
                        ios_contacts_map[ar["number"]] = (ar["display_name"], ar["number"])
                        ios_contacts_map[f"{ar['number']}@s.whatsapp.net"] = (
                            ar["display_name"],
                            ar["number"],
                        )
            except sqlite3.OperationalError:
                pass
            try:
                for pr in conn.execute(
                    f"SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME WHERE ZJID IN ({ph})",
                    chunk,
                ).fetchall():
                    if pr["ZPUSHNAME"]:
                        if pr["ZJID"] not in ios_contacts_map:
                            ios_contacts_map[pr["ZJID"]] = (pr["ZPUSHNAME"], None)
                        bare_p = pr["ZJID"].split("@")[0]
                        if bare_p not in ios_contacts_map:
                            ios_contacts_map[bare_p] = (pr["ZPUSHNAME"], None)
            except sqlite3.OperationalError:
                pass

    try:
        user_row = conn.execute(
            "SELECT ZTOJID FROM ZWAMESSAGE WHERE ZFROMJID LIKE '%@g.us' AND ZTOJID LIKE '%@s.whatsapp.net' LIMIT 1"
        ).fetchone()
        if not user_row:
            user_row = conn.execute(
                "SELECT ZTOJID FROM ZWAMESSAGE WHERE ZISFROMME = 0 AND ZTOJID LIKE '%@s.whatsapp.net' LIMIT 1"
            ).fetchone()
        if user_row and user_row[0]:
            u_jid = user_row[0]
            u_phone = u_jid.split("@")[0]
            ios_contacts_map[u_jid] = ("You", u_phone)
            ios_contacts_map[u_phone] = ("You", u_phone)
            ios_contacts_map[f"+{u_phone}"] = ("You", u_phone)
    except sqlite3.OperationalError:
        pass
    return ios_contacts_map


def resolve_android_unnamed_group_names(
    conn: sqlite3.Connection,
    ctx: Any,
    chat_ids: list[int],
) -> dict[int, str]:
    """Resolve display names for active Android groups with NULL/empty chat.subject.

    Checks in order:
      1. Latest message_system action_type IN (1, 11, 122) non-empty text_data
      2. Latest non-empty message_system_with_group_nodes.group_subject
      3. Comma-separated participant names from group_participant_user (up to 3)
    """
    resolved: dict[int, str] = {}
    if not chat_ids:
        return resolved

    remaining = list(dict.fromkeys(int(c) for c in chat_ids))

    # 1. message_system (1=subject change, 11=group create, 122=community announcement create)
    if ctx.caps.has_message_system:
        for i in range(0, len(remaining), 900):
            chunk = remaining[i : i + 900]
            ph = ",".join("?" * len(chunk))
            try:
                rows = conn.execute(
                    f"""
                    SELECT m.chat_row_id, m.text_data
                    FROM message m
                    JOIN message_system ms ON ms.message_row_id = m._id
                    WHERE m.chat_row_id IN ({ph})
                      AND ms.action_type IN (1, 11, 122)
                      AND m.text_data IS NOT NULL
                      AND TRIM(m.text_data) != ''
                    ORDER BY m.timestamp DESC, m._id DESC
                    """,
                    chunk,
                ).fetchall()
                for r in rows:
                    cid = int(r[0])
                    if cid not in resolved:
                        val = str(r[1]).strip()
                        if val:
                            resolved[cid] = val
            except sqlite3.OperationalError:
                pass

    remaining = [c for c in remaining if c not in resolved]
    if not remaining:
        return resolved

    # 2. message_system_with_group_nodes.group_subject
    if ctx.caps.has_msg_sys_group_nodes:
        for i in range(0, len(remaining), 900):
            chunk = remaining[i : i + 900]
            ph = ",".join("?" * len(chunk))
            try:
                rows = conn.execute(
                    f"""
                    SELECT c._id, n.group_subject
                    FROM chat c
                    JOIN message_system_with_group_nodes n ON n.group_jid_row_id = c.jid_row_id
                    LEFT JOIN message m ON m._id = n.message_row_id
                    WHERE c._id IN ({ph})
                      AND n.group_subject IS NOT NULL
                      AND TRIM(n.group_subject) != ''
                    ORDER BY COALESCE(m.timestamp, 0) DESC, n.message_row_id DESC
                    """,
                    chunk,
                ).fetchall()
                for r in rows:
                    cid = int(r[0])
                    if cid not in resolved:
                        val = str(r[1]).strip()
                        if val:
                            resolved[cid] = val
            except sqlite3.OperationalError:
                pass

    remaining = [c for c in remaining if c not in resolved]
    if not remaining:
        return resolved

    # 3. Participant list fallback from group_participant_user
    has_gpu = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='group_participant_user'"
        ).fetchone()
    )
    if has_gpu:
        _ensure_jid_map_resolved(conn, ctx.get_archive())
        gpu_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(group_participant_user)").fetchall()
        }
        order_rank = "gpu.rank DESC, " if "rank" in gpu_cols else ""
        self_filters = ["COALESCE(j_p_real.user, j_p.user, '') != '0'"]
        if ctx.caps.has_jid_raw_string:
            self_filters.append("COALESCE(j_p.raw_string, '') != 'lid_me'")
        self_pred = " AND ".join(self_filters)
        lid_p_parts = []
        if ctx.caps.has_jid_server:
            lid_p_parts.append("(j_p.server IS NOT NULL AND j_p.server = 'lid')")
        if ctx.caps.has_jid_raw_string:
            lid_p_parts.append("(j_p.raw_string IS NOT NULL AND j_p.raw_string LIKE '%@lid')")
        j_p_is_lid = f"({' OR '.join(lid_p_parts)})" if lid_p_parts else "0"
        for i in range(0, len(remaining), 900):
            chunk = remaining[i : i + 900]
            ph = ",".join("?" * len(chunk))
            try:
                rows = conn.execute(
                    f"""
                    SELECT c._id,
                           COALESCE(
                               NULLIF(con_p.display_name, ''),
                               CASE WHEN j_p_real.user IS NOT NULL THEN '+' || {_clean_user_sql("j_p_real.user")} END,
                               CASE WHEN NOT ({j_p_is_lid}) AND j_p.user IS NOT NULL THEN '+' || {_clean_user_sql("j_p.user")} END,
                               ''
                           ) AS part_name
                    FROM chat c
                    JOIN group_participant_user gpu ON gpu.group_jid_row_id = c.jid_row_id
                    JOIN jid j_p ON j_p._id = gpu.user_jid_row_id
                    LEFT JOIN _jid_map_resolved jm_p ON jm_p.lid_row_id = gpu.user_jid_row_id
                    LEFT JOIN jid j_p_real ON j_p_real._id = jm_p.jid_row_id
                    LEFT JOIN _contacts_resolved con_p
                      ON con_p.clean_number = {_clean_user_sql("COALESCE(j_p_real.user, j_p.user)")}
                    WHERE c._id IN ({ph})
                      AND {self_pred}
                    ORDER BY c._id, {order_rank}part_name ASC
                    """,
                    chunk,
                ).fetchall()
                by_chat: dict[int, list[str]] = {}
                for r in rows:
                    cid = int(r[0])
                    name = str(r[1] or "").strip()
                    if not name:
                        continue
                    names = by_chat.setdefault(cid, [])
                    if name not in names:
                        names.append(name)
                for cid, names in by_chat.items():
                    if not names:
                        continue
                    if len(names) <= 3:
                        resolved[cid] = ", ".join(names)
                    else:
                        resolved[cid] = f"{', '.join(names[:3])} +{len(names) - 3}"
            except sqlite3.OperationalError:
                pass

    return resolved


def _fetch_android_chat_extras(
    conn: sqlite3.Connection, ctx: Any, rows: list[dict[str, Any]]
) -> tuple[dict[int, list[str]], set[int], set[int], set[int], dict[int, str | None]]:
    android_p_map: dict[int, list[str]] = {}
    android_poll_mids: set[int] = set()
    android_vom_mids: set[int] = set()
    android_revoked_mids: set[int] = set()
    candidate_last_mids = [r["last_msg_id"] for r in rows if r["last_msg_id"]]
    if candidate_last_mids:
        mao_cols = {r[1] for r in conn.execute("PRAGMA table_info(message_add_on)").fetchall()}
        has_mao_type = "message_add_on_type" in mao_cols
        for i in range(0, len(candidate_last_mids), 900):
            c_chunk = candidate_last_mids[i : i + 900]
            c_ph = ",".join("?" * len(c_chunk))
            try:
                android_poll_mids.update(
                    r[0]
                    for r in conn.execute(
                        f"SELECT message_row_id FROM message_poll WHERE message_row_id IN ({c_ph})",
                        c_chunk,
                    ).fetchall()
                )
            except sqlite3.OperationalError:
                pass
            if has_mao_type:
                try:
                    android_poll_mids.update(
                        r[0]
                        for r in conn.execute(
                            f"SELECT parent_message_row_id FROM message_add_on WHERE parent_message_row_id IN ({c_ph}) AND message_add_on_type = 67",
                            c_chunk,
                        ).fetchall()
                    )
                except sqlite3.OperationalError:
                    pass
            if ctx.caps.has_message_view_once_media:
                try:
                    android_vom_mids.update(
                        r[0]
                        for r in conn.execute(
                            f"SELECT message_row_id FROM message_view_once_media WHERE message_row_id IN ({c_ph})",
                            c_chunk,
                        ).fetchall()
                    )
                except sqlite3.OperationalError:
                    pass
            if ctx.caps.has_message_revoked:
                try:
                    android_revoked_mids.update(
                        r[0]
                        for r in conn.execute(
                            f"SELECT message_row_id FROM message_revoked WHERE message_row_id IN ({c_ph})",
                            c_chunk,
                        ).fetchall()
                    )
                except sqlite3.OperationalError:
                    pass

    if ctx.caps.has_mcp:
        svc_mids = [
            r["last_msg_id"]
            for r in rows
            if r["last_msg_type"] == 7
            and r["last_msg_action_type"] in _SUPPORTED_ANDROID_SYSTEM_ACTIONS
            and r["last_msg_id"]
        ]
        if svc_mids:
            android_p_map = _hydrate_android_service_participants(
                conn,
                svc_mids,
                ctx.caps.has_mcp,
                ctx.caps.has_lid_dn,
                ctx.caps.has_jid_server,
                ctx.caps.has_jid_raw_string,
            )

    android_group_desc: dict[int, str | None] = {}
    group_c_ids = [
        r["chat_row_id"]
        for r in rows
        if r.get("type") == "group" and r.get("chat_row_id") is not None
    ]
    if group_c_ids:
        arch_grp_cols = {c[1] for c in conn.execute("PRAGMA arch.table_info(groups)").fetchall()}
        has_grp_desc = "description" in arch_grp_cols
        for i in range(0, len(group_c_ids), 900):
            g_chunk = group_c_ids[i : i + 900]
            g_ph = ",".join("?" * len(g_chunk))
            if ctx.caps.has_message_system:
                try:
                    desc_rows = conn.execute(
                        f"""
                        SELECT m.chat_row_id, ms.action_type, m.text_data
                        FROM message m
                        JOIN message_system ms ON ms.message_row_id = m._id
                        WHERE ms.action_type IN (27, 28) AND m.chat_row_id IN ({g_ph})
                        ORDER BY m.timestamp ASC, m._id ASC
                        """,
                        g_chunk,
                    ).fetchall()
                    for dr in desc_rows:
                        if dr["action_type"] == 27 and dr["text_data"]:
                            android_group_desc[dr["chat_row_id"]] = dr["text_data"].strip() or None
                        else:
                            android_group_desc[dr["chat_row_id"]] = None
                except sqlite3.OperationalError:
                    pass
            if has_grp_desc:
                try:
                    arch_desc_rows = conn.execute(
                        f"SELECT chat_row_id, NULLIF(description, '') AS description FROM arch.groups WHERE chat_row_id IN ({g_ph})",
                        [str(cid) for cid in g_chunk],
                    ).fetchall()
                    for ar in arch_desc_rows:
                        cid_str = str(ar["chat_row_id"])
                        if cid_str.isdigit():
                            cid_val = int(cid_str)
                            if ar["description"] and not android_group_desc.get(cid_val):
                                android_group_desc[cid_val] = ar["description"].strip()
                except sqlite3.OperationalError:
                    pass

    return (
        android_p_map,
        android_poll_mids,
        android_vom_mids,
        android_revoked_mids,
        android_group_desc,
    )


def _hydrate_chat_preview_mentions(
    chats: list[dict[str, Any]],
    source_type: str | None,
    conn: sqlite3.Connection | None,
    pres: sqlite3.Connection | None,
) -> None:
    """Resolve @mention tokens on each chat's last_msg_preview into last_msg_mentions."""
    mention_proxies: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for chat in chats:
        last_msg_id = chat.pop("_last_msg_id_for_mentions", None)
        raw_meta = chat.pop("_last_msg_raw_metadata", None)
        preview = chat.get("last_msg_preview") or ""
        if not preview or chat.get("last_msg_type") not in ("text", "poll", "link"):
            chat.setdefault("last_msg_mentions", None)
            continue
        proxy: dict[str, Any] = {
            "msg_id": last_msg_id,
            "_raw_metadata": raw_meta,
            "text_body": preview,
            "mentions": chat.get("last_msg_mentions"),
            "is_preserved": bool(chat.get("is_preserved_only")),
        }
        mention_proxies.append((chat, proxy))

    if mention_proxies:
        _hydrate_mentions([proxy for _, proxy in mention_proxies], source_type, conn, pres)
        for chat, proxy in mention_proxies:
            chat["last_msg_mentions"] = proxy.get("mentions") or None


def list_chats(ctx: Any) -> list[dict[str, Any]]:
    """Query, hydrate, merge preserved chats, and enrich the chat list for `/api/chats`."""
    conn = ctx.get_wa()
    if conn is None:
        result: list[dict[str, Any]] = []
        pres = ctx.get_preserved()
        if pres is not None:
            result = _merge_preserved_chats(result, pres, ctx.get_archive())
            _hydrate_chat_preview_mentions(result, ctx.source_type, None, pres)
            for c in result:
                c["has_preservation"] = True
        return enrich_chat_list(ctx, enrich_chats_with_communities(result, None, ctx))

    ios_contacts_map: dict[str, tuple[str | None, str | None]] = {}
    ios_biz_map: dict[str, str | None] = {}
    android_p_map: dict[int, list[str]] = {}
    android_poll_mids: set[int] = set()
    android_vom_mids: set[int] = set()
    android_revoked_mids: set[int] = set()
    android_group_desc: dict[int, str | None] = {}

    if ctx.source_type == "android":
        rows = _query_android_chats(conn, ctx)
        (
            android_p_map,
            android_poll_mids,
            android_vom_mids,
            android_revoked_mids,
            android_group_desc,
        ) = _fetch_android_chat_extras(conn, ctx, rows)
    else:
        rows = _query_ios_chats(conn, ctx)
        ios_contacts_map = _load_ios_system_contacts(conn, rows)
        ios_biz_map = get_ios_business_chats(conn, ctx)

    result = []
    for r in rows:
        d = dict(r)
        c_row_id = d.pop("chat_row_id", None)
        if ctx.source_type == "android":
            d["description"] = (
                android_group_desc.get(c_row_id)
                if d.get("type") == "group" and c_row_id is not None
                else None
            )
            if c_row_id is not None:
                c_key = (d["id"], d["type"])
                with ctx.cache_dict_lock:
                    existing_c = ctx.android_chat_row_ids_cache.get(c_key)
                    if existing_c is None:
                        ctx.android_chat_row_ids_cache[c_key] = [c_row_id]
                    elif c_row_id not in existing_c:
                        ctx.android_chat_row_ids_cache[c_key] = [*existing_c, c_row_id]
        else:
            last_msg_proto = d.pop("last_msg_proto", None)
            cs_last_msg_date = d.pop("cs_last_msg_date", None)
            contact_ephem = int(d.pop("contact_ephemeral_duration", 0) or 0)
            contact_biz = d.pop("contact_business_name", None)
            ephem_pb, _pb_pin, _pb_ptime = _parse_ios_chat_session_meta(last_msg_proto or "")
            is_pin = cs_last_msg_date is not None and float(cs_last_msg_date) >= 100_000_000_000
            p_time = int(float(cs_last_msg_date)) if is_pin else 0
            d["unread_count"] = int(d.get("unread_count") or 0)
            d["ephemeral_duration"] = ephem_pb if ephem_pb > 0 else contact_ephem
            d["is_pinned"] = is_pin
            d["pinned_time"] = p_time
            bname = str(contact_biz).strip() if contact_biz else None
            cid_str = str(d.get("id", ""))
            has_biz_ev = cid_str in ios_biz_map
            if not bname and has_biz_ev:
                bname = ios_biz_map.get(cid_str)
            d["is_business"] = d.get("type") == "contact" and (bool(bname) or has_biz_ev)
            d["business_name"] = bname if d["is_business"] else None
            group_direct_desc = d.pop("group_direct_desc", None)
            group_picture_id = d.pop("group_picture_id", None)
            group_arch_desc = d.pop("group_arch_desc", None)
            if d.get("type") == "group":
                if group_direct_desc:
                    d["description"] = str(group_direct_desc).strip() or None
                elif group_picture_id:
                    d["description"] = _extract_ios_group_description(group_picture_id)
                elif group_arch_desc:
                    d["description"] = str(group_arch_desc).strip() or None
                else:
                    d["description"] = None
            else:
                d["description"] = None

        d["_last_msg_id_for_mentions"] = d.get("last_msg_id")
        d["_last_msg_raw_metadata"] = d.pop("_raw_metadata", None)
        apply_last_message_preview(
            d,
            ctx,
            conn,
            android_p_map,
            android_poll_mids,
            android_vom_mids,
            android_revoked_mids,
            ios_contacts_map,
        )
        result.append(d)

    pres = ctx.get_preserved()
    has_preservation = pres is not None
    if pres is not None:
        result = _merge_preserved_chats(result, pres, ctx.get_archive())
    else:
        for c in result:
            c.setdefault("is_preserved_only", False)
            c.setdefault("description", None)
            c.setdefault("unread_count", 0)
            c.setdefault("ephemeral_duration", 0)
            c.setdefault("is_pinned", False)
            c.setdefault("pinned_time", 0)
            c.setdefault("is_business", False)
            c.setdefault("business_name", None)
        result.sort(
            key=lambda c: (
                bool(c.get("is_pinned")),
                int(c.get("pinned_time") or 0),
                int(c.get("newest_ts") or 0),
            ),
            reverse=True,
        )
    for c in result:
        c["has_preservation"] = has_preservation
    _hydrate_chat_preview_mentions(result, ctx.source_type, conn, pres)
    result = enrich_chats_with_communities(result, conn, ctx)
    if ctx.source_type == "android":
        unnamed_cids = [
            int(c["id"])
            for c in result
            if c.get("type") == "group"
            and str(c.get("id", "")).isdigit()
            and str(c.get("display_name", "")).startswith("Unknown Group (")
        ]
        if unnamed_cids:
            fallback_names = resolve_android_unnamed_group_names(conn, ctx, unnamed_cids)
            for c in result:
                if (
                    c.get("type") == "group"
                    and str(c.get("id", "")).isdigit()
                    and str(c.get("display_name", "")).startswith("Unknown Group (")
                ):
                    new_name = fallback_names.get(int(c["id"]))
                    if new_name:
                        c["display_name"] = new_name
    return enrich_chat_list(ctx, result)
