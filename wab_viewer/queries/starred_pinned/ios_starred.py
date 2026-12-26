"""iOS starred-message SQL queries."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ...protobuf import _parse_ios_poll_blob
from ..calls import _fetch_ios_contacts_map, _get_contacts_lookup
from ._common import _is_unreadable_token
from ._dialects import _resolve_ios_chat_session_pks


def _query_ios_starred(
    conn: sqlite3.Connection,
    target_chat_id: str | None,
    arch_conn: sqlite3.Connection | None,
    fetch_limit: int | None,
) -> list[dict]:
    """Query starred messages from iOS ChatStorage.sqlite."""
    has_msg = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWAMESSAGE'"
    ).fetchone()
    if not has_msg:
        return []

    msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(ZWAMESSAGE)").fetchall()}
    if "ZSTARRED" not in msg_cols:
        return []

    has_mi = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWAMEDIAITEM'"
        ).fetchone()
    )
    mi_join = "LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM" if has_mi else ""
    mi_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(ZWAMEDIAITEM)").fetchall()}
        if has_mi
        else set()
    )
    mi_title = "mi.ZTITLE" if "ZTITLE" in mi_cols else "NULL"
    mi_path = "mi.ZMEDIALOCALPATH" if "ZMEDIALOCALPATH" in mi_cols else "NULL"
    mi_meta = "mi.ZMETADATA" if "ZMETADATA" in mi_cols else "NULL"
    mi_duration = "COALESCE(mi.ZMOVIEDURATION, 0)" if "ZMOVIEDURATION" in mi_cols else "0"
    mi_lat = "mi.ZLATITUDE" if "ZLATITUDE" in mi_cols else "NULL"
    mi_lng = "mi.ZLONGITUDE" if "ZLONGITUDE" in mi_cols else "NULL"
    mi_vcard = "mi.ZVCARDNAME" if "ZVCARDNAME" in mi_cols else "NULL"

    has_cs = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWACHATSESSION'"
        ).fetchone()
    )
    cs_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(ZWACHATSESSION)").fetchall()}
        if has_cs
        else set()
    )
    has_cs_group = "ZGROUPINFO" in cs_cols
    has_cs_ident = "ZCONTACTIDENTIFIER" in cs_cols
    cs_join = "LEFT JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION" if has_cs else ""

    wa_tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    has_gm = "ZWAGROUPMEMBER" in wa_tables
    has_pp = "ZWAPROFILEPUSHNAME" in wa_tables

    gm_join = (
        "LEFT JOIN ZWAGROUPMEMBER gm ON m.ZGROUPMEMBER = gm.Z_PK"
        if (has_gm and "ZGROUPMEMBER" in msg_cols)
        else ""
    )
    pp_member_join = (
        "LEFT JOIN ZWAPROFILEPUSHNAME pp_member ON pp_member.ZJID = gm.ZMEMBERJID"
        if (has_gm and has_pp and "ZGROUPMEMBER" in msg_cols)
        else ""
    )
    pp_from_join = (
        "LEFT JOIN ZWAPROFILEPUSHNAME pp_from ON pp_from.ZJID = m.ZFROMJID"
        if (has_pp and "ZFROMJID" in msg_cols)
        else ""
    )
    member_jid_col = (
        "gm.ZMEMBERJID AS member_jid"
        if (has_gm and "ZGROUPMEMBER" in msg_cols)
        else "NULL AS member_jid"
    )
    if has_pp:
        has_pp_mem = bool(pp_member_join)
        has_pp_from = bool(pp_from_join)
        if has_pp_mem and has_pp_from:
            resolved_push_col = (
                "COALESCE(pp_member.ZPUSHNAME, pp_from.ZPUSHNAME) AS resolved_push_name"
            )
        elif has_pp_mem:
            resolved_push_col = "pp_member.ZPUSHNAME AS resolved_push_name"
        elif has_pp_from:
            resolved_push_col = "pp_from.ZPUSHNAME AS resolved_push_name"
        else:
            resolved_push_col = "NULL AS resolved_push_name"
    else:
        resolved_push_col = "NULL AS resolved_push_name"

    where_clauses = ["m.ZSTARRED = 1"]
    params: list = []
    if target_chat_id is not None:
        sess_pks = _resolve_ios_chat_session_pks(conn, target_chat_id)
        if sess_pks:
            s_ph = ",".join("?" * len(sess_pks))
            where_clauses.append(f"m.ZCHATSESSION IN ({s_ph})")
            params.extend(sess_pks)
        else:
            where_clauses.append("m.ZCHATSESSION = ?")
            params.append(target_chat_id)

    where_sql = " AND ".join(where_clauses)
    limit_sql = f"LIMIT {int(fetch_limit)}" if fetch_limit is not None else ""
    sql = f"""
        SELECT
            m.Z_PK AS id,
            m.ZCHATSESSION AS chat_session,
            COALESCE(m.ZISFROMME, 0) AS is_from_me,
            COALESCE(m.ZMESSAGEDATE, 0) AS msg_date,
            COALESCE(NULLIF(m.ZTEXT, ''), '') AS raw_text,
            COALESCE(m.ZMESSAGETYPE, 0) AS message_type,
            m.ZPUSHNAME AS push_name,
            m.ZFROMJID AS from_jid,
            {member_jid_col},
            {resolved_push_col},
            {mi_title} AS media_title,
            {mi_path} AS media_path,
            {mi_meta} AS _raw_metadata,
            {mi_duration} AS media_duration,
            {mi_lat} AS latitude,
            {mi_lng} AS longitude,
            {mi_vcard} AS vcard_name,
            {"cs.ZPARTNERNAME" if has_cs else "NULL"} AS partner_name,
            {"cs.ZCONTACTJID" if has_cs else "NULL"} AS contact_jid,
            {"cs.ZCONTACTIDENTIFIER" if has_cs_ident else "NULL"} AS contact_ident,
            {"cs.ZGROUPINFO" if has_cs_group else "NULL"} AS group_info
        FROM ZWAMESSAGE m
        {cs_join}
        {mi_join}
        {gm_join}
        {pp_member_join}
        {pp_from_join}
        WHERE {where_sql}
        ORDER BY m.ZMESSAGEDATE DESC
        {limit_sql}
    """
    rows = conn.execute(sql, params).fetchall()

    all_jids: set[str] = set()
    for r in rows:
        fj = r["member_jid"] or r["from_jid"]
        if fj:
            all_jids.add(fj)
        cj = r["contact_jid"]
        if cj:
            all_jids.add(cj)
        ci = r["contact_ident"]
        if ci:
            all_jids.add(ci)

    temp_contacts = _fetch_ios_contacts_map(conn, all_jids)
    contacts_map = _get_contacts_lookup(arch_conn, None)
    results = []
    for r in rows:
        row_dict = dict(r)
        m_type = int(row_dict["message_type"])
        fp = (row_dict["media_path"] or "").lower()

        if m_type in (1, 38) or any(fp.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".heic")):
            media_type = "photo"
        elif m_type in (2, 39, 54) or any(fp.endswith(ext) for ext in (".mp4", ".mov")):
            media_type = "video"
        elif m_type in (3, 53) or any(
            fp.endswith(ext) for ext in (".mp3", ".opus", ".m4a", ".aac")
        ):
            media_type = "audio"
        elif m_type == 8 or any(
            fp.endswith(ext) for ext in (".pdf", ".doc", ".docx", ".zip", ".xlsx")
        ):
            media_type = "document"
        elif m_type == 5:
            media_type = "location"
        elif m_type == 16:
            media_type = "live_location"
        elif m_type == 15:
            media_type = "sticker"
        elif m_type == 4:
            media_type = "vcard"
        elif m_type == 11:
            media_type = "gif"
        elif m_type == 46:
            media_type = "poll"
        elif m_type == 14:
            media_type = "deleted"
        elif (
            m_type == 7
            or "http://" in (row_dict["raw_text"] or "").lower()
            or "https://" in (row_dict["raw_text"] or "").lower()
        ):
            media_type = "link"
        else:
            media_type = None

        is_from_me = int(row_dict["is_from_me"])
        from_jid = row_dict.get("member_jid") or row_dict.get("from_jid") or ""
        if from_jid.endswith("@g.us"):
            from_jid = ""
        from_phone = from_jid.split("@")[0] if "@" in from_jid else from_jid

        resolved_push = row_dict.get("resolved_push_name") or ""
        clean_resolved_push = "" if _is_unreadable_token(resolved_push) else resolved_push

        raw_push = row_dict.get("push_name") or ""
        clean_push = "" if _is_unreadable_token(raw_push) else raw_push

        temp_name = temp_contacts.get(from_jid, ("", ""))[0] if from_jid else ""
        if _is_unreadable_token(temp_name):
            temp_name = ""

        if is_from_me == 1:
            sender_name = "You"
        elif clean_resolved_push:
            sender_name = clean_resolved_push
        elif temp_name:
            sender_name = temp_name
        elif contacts_map.get(from_phone):
            sender_name = contacts_map[from_phone]
        elif clean_push:
            sender_name = clean_push
        elif (
            from_phone
            and from_phone.isdigit()
            and len(from_phone) < 16
            and not from_jid.endswith("@lid")
        ):
            sender_name = f"+{from_phone}"
        else:
            sender_name = "Unknown"

        contact_jid = row_dict.get("contact_jid") or ""
        c_phone = contact_jid.split("@")[0] if "@" in contact_jid else contact_jid
        raw_chat_name = row_dict.get("partner_name") or ""
        clean_chat_name = "" if _is_unreadable_token(raw_chat_name) else raw_chat_name

        chat_temp_name = temp_contacts.get(contact_jid, ("", ""))[0] if contact_jid else ""
        if _is_unreadable_token(chat_temp_name):
            chat_temp_name = ""

        if clean_chat_name:
            chat_name = clean_chat_name
        elif chat_temp_name:
            chat_name = chat_temp_name
        elif contacts_map.get(c_phone):
            chat_name = contacts_map[c_phone]
        elif (
            c_phone and c_phone.isdigit() and len(c_phone) < 16 and not contact_jid.endswith("@lid")
        ):
            chat_name = f"+{c_phone}"
        else:
            chat_name = f"Chat {row_dict['chat_session']}"

        is_group = bool(row_dict.get("group_info") is not None or contact_jid.endswith("@g.us"))

        raw_text = row_dict["raw_text"] or ""
        if _is_unreadable_token(raw_text):
            raw_text = ""

        media_title = row_dict.get("media_title") or ""
        if _is_unreadable_token(media_title):
            media_title = ""

        vcard_name = row_dict.get("vcard_name") or ""
        if _is_unreadable_token(vcard_name):
            vcard_name = ""

        if media_type == "deleted":
            text = "You deleted this message" if is_from_me == 1 else "This message was deleted"
        elif media_type in ("photo", "video", "gif"):
            text = media_title or raw_text
        elif media_type == "document":
            # For documents on iOS, user caption is in ZWAMEDIAITEM.ZTITLE (media_title)
            # while filename is in ZWAMESSAGE.ZTEXT (raw_text).
            text = media_title or ""
        elif media_type == "vcard":
            text = vcard_name or raw_text
        elif media_type in ("location", "live_location"):
            text = media_title or vcard_name or raw_text
        elif media_type == "poll":
            poll_title = ""
            raw_meta = row_dict.get("_raw_metadata")
            if raw_meta and isinstance(raw_meta, (bytes, bytearray)):
                poll_info = _parse_ios_poll_blob(bytes(raw_meta))
                if poll_info and poll_info.get("question"):
                    poll_title = poll_info["question"]
            text = poll_title or raw_text or media_title
        else:
            text = raw_text

        file_name = ""
        if media_type == "document":
            file_name = (
                raw_text
                or (Path(row_dict["media_path"]).name if row_dict["media_path"] else "")
                or media_title
            )
        elif row_dict.get("media_path"):
            file_name = Path(row_dict["media_path"]).name
        if _is_unreadable_token(file_name):
            file_name = ""

        place_name = ""
        if media_type in ("location", "live_location"):
            place_name = media_title or vcard_name or raw_text
        if _is_unreadable_token(place_name):
            place_name = ""

        dur_sec = int(row_dict.get("media_duration") or 0)
        lat = row_dict.get("latitude")
        lng = row_dict.get("longitude")

        results.append(
            {
                "id": int(row_dict["id"]),
                "chat_id": str(row_dict["chat_session"]),
                "chat_type": "group" if is_group else "contact",
                "chat_name": chat_name,
                "sender_name": sender_name,
                "timestamp": int(round(float(row_dict["msg_date"]) + 978307200)),
                "text": text,
                "text_body": text,
                "media_type": media_type,
                "duration": dur_sec,
                "file_name": file_name,
                "latitude": lat,
                "longitude": lng,
                "place_name": place_name,
                "_raw_metadata": row_dict.get("_raw_metadata"),
            }
        )
    return results
