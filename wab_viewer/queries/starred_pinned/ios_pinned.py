"""iOS pinned-message SQL queries."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

from ..calls import _get_contacts_lookup, _resolve_ios_chat_jids
from ._common import _is_stanza_id, _is_unreadable_token
from ._dialects import _parse_ios_chat_session_pins, _resolve_ios_chat_session_pks


def _query_ios_pinned(
    conn: sqlite3.Connection,
    ext_db_path: Path | None,
    chat_id: str,
    arch_conn: sqlite3.Connection | None,
) -> list[dict]:
    """Query active pinned messages for a chat from iOS databases."""
    has_msg = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWAMESSAGE'"
    ).fetchone()
    if not has_msg:
        return []

    zwa_cols = {r[1] for r in conn.execute("PRAGMA table_info(ZWAMESSAGE)").fetchall()}
    contacts_map = _get_contacts_lookup(arch_conn, None)

    session_pks = _resolve_ios_chat_session_pks(conn, chat_id)
    cand_jids = _resolve_ios_chat_jids(conn, chat_id)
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

    has_mi = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWAMEDIAITEM'"
        ).fetchone()
    )
    mi_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(ZWAMEDIAITEM)").fetchall()}
        if has_mi
        else set()
    )
    mi_join = "LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM" if has_mi else ""
    mi_title = "mi.ZTITLE" if "ZTITLE" in mi_cols else "NULL"
    mi_path = "mi.ZMEDIALOCALPATH" if "ZMEDIALOCALPATH" in mi_cols else "NULL"
    mi_duration = "COALESCE(mi.ZMOVIEDURATION, 0)" if "ZMOVIEDURATION" in mi_cols else "0"
    mi_lat = "mi.ZLATITUDE" if "ZLATITUDE" in mi_cols else "NULL"
    mi_lng = "mi.ZLONGITUDE" if "ZLONGITUDE" in mi_cols else "NULL"
    mi_vcard = "mi.ZVCARDNAME" if "ZVCARDNAME" in mi_cols else "NULL"

    wa_tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    has_gm = "ZWAGROUPMEMBER" in wa_tables
    has_pp = "ZWAPROFILEPUSHNAME" in wa_tables

    gm_join = (
        "LEFT JOIN ZWAGROUPMEMBER gm ON m.ZGROUPMEMBER = gm.Z_PK\n"
        if (has_gm and "ZGROUPMEMBER" in zwa_cols)
        else ""
    )
    pp_member_join = (
        "LEFT JOIN ZWAPROFILEPUSHNAME pp_member ON pp_member.ZJID = gm.ZMEMBERJID\n"
        if (has_gm and has_pp and "ZGROUPMEMBER" in zwa_cols)
        else ""
    )
    pp_from_join = (
        "LEFT JOIN ZWAPROFILEPUSHNAME pp_from ON pp_from.ZJID = m.ZFROMJID\n"
        if (has_pp and "ZFROMJID" in zwa_cols)
        else ""
    )

    member_jid_col = (
        "gm.ZMEMBERJID AS member_jid"
        if (has_gm and "ZGROUPMEMBER" in zwa_cols)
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

    def _query_ios_msg_rows(where_sql: str, params: list | tuple) -> list[dict]:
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
                {"m.ZPARENTMESSAGE" if "ZPARENTMESSAGE" in zwa_cols else "NULL"} AS parent_msg_pk,
                {"m.ZSTANZAID" if "ZSTANZAID" in zwa_cols else "NULL"} AS stanza_id,
                {"m.ZMEDIAITEM" if "ZMEDIAITEM" in zwa_cols else "NULL"} AS media_item_pk,
                {mi_title} AS media_title,
                {mi_path} AS media_path,
                {mi_duration} AS media_duration,
                {mi_lat} AS latitude,
                {mi_lng} AS longitude,
                {mi_vcard} AS vcard_name
            FROM ZWAMESSAGE m
            {mi_join}
            {gm_join}
            {pp_member_join}
            {pp_from_join}
            WHERE {where_sql}
        """
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    sess_list = sorted(session_pks)

    def _resolve_candidate(cand_row: dict) -> dict | None:
        if int(cand_row["message_type"]) != 66:
            return cand_row

        # In WhatsApp iOS, type 66 with ZMEDIAITEM attached is an album container, not a pin.
        if cand_row.get("media_item_pk") is not None:
            return None

        parent_pk = cand_row["parent_msg_pk"]
        if parent_pk:
            p_rows = _query_ios_msg_rows("m.Z_PK = ?", (parent_pk,))
            if p_rows:
                return p_rows[0]

        target_stanza = (cand_row["raw_text"] or "").strip()
        # If raw_text is empty or not a valid stanza ID, it is not a pin announcement
        if not target_stanza or not _is_stanza_id(target_stanza):
            return None

        if target_stanza and sess_list:
            s_ph = ",".join("?" * len(sess_list))
            p_rows = _query_ios_msg_rows(
                f"m.ZSTANZAID = ? AND m.ZCHATSESSION IN ({s_ph})",
                [target_stanza] + sess_list,
            )
            if p_rows:
                return p_rows[0]
        elif target_stanza and not sess_list:
            p_rows = _query_ios_msg_rows("m.ZSTANZAID = ?", (target_stanza,))
            if p_rows:
                return p_rows[0]

        # Target message was purged from local chat history; suppress raw stanza ID
        unresolved = dict(cand_row)
        unresolved["raw_text"] = ""
        return unresolved

    def _build_ios_pin(target_row: dict) -> dict:
        is_from_me = int(target_row["is_from_me"])
        from_jid = target_row.get("member_jid") or target_row.get("from_jid") or ""
        if from_jid.endswith("@g.us"):
            from_jid = ""
        from_phone = from_jid.split("@")[0] if "@" in from_jid else from_jid

        resolved_push = target_row.get("resolved_push_name") or ""
        clean_resolved_push = "" if _is_unreadable_token(resolved_push) else resolved_push

        raw_push = target_row.get("push_name") or ""
        clean_push = "" if _is_unreadable_token(raw_push) else raw_push

        if is_from_me == 1:
            sender_name = "You"
        elif clean_resolved_push:
            sender_name = clean_resolved_push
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

        m_type = int(target_row["message_type"])
        fp = (target_row["media_path"] or "").lower()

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
            or "http://" in (target_row["raw_text"] or "").lower()
            or "https://" in (target_row["raw_text"] or "").lower()
        ):
            media_type = "link"
        else:
            media_type = None

        raw_text = target_row["raw_text"] or ""
        if _is_unreadable_token(raw_text):
            raw_text = ""

        media_title = target_row.get("media_title") or ""
        if _is_unreadable_token(media_title):
            media_title = ""
        vcard_name = target_row.get("vcard_name") or ""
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
            text = raw_text
        else:
            text = raw_text

        file_name = ""
        if media_type == "document":
            file_name = (
                raw_text
                or (Path(target_row["media_path"]).name if target_row["media_path"] else "")
                or media_title
            )
        elif target_row["media_path"]:
            file_name = Path(target_row["media_path"]).name
        if _is_unreadable_token(file_name):
            file_name = ""

        dur_sec = int(target_row["media_duration"] or 0)
        place_name = ""
        if media_type in ("location", "live_location"):
            place_name = media_title or vcard_name or raw_text
        if _is_unreadable_token(place_name):
            place_name = ""

        fallback_text = text or ("Pinned message" if not media_type else "")

        return {
            "id": int(target_row["id"]),
            "sender_name": sender_name,
            "text": fallback_text,
            "text_body": fallback_text,
            "media_type": media_type,
            "duration": dur_sec,
            "file_name": file_name,
            "latitude": target_row["latitude"],
            "longitude": target_row["longitude"],
            "place_name": place_name,
            "is_pinned": True,
            "timestamp": int(round(float(target_row["msg_date"]) + 978307200)),
        }

    # 1. Check ExtChatDatabase if available
    ext_pins: list[dict] = []
    if (
        ext_db_path is not None
        and ext_db_path.is_file()
        and "ZSTANZAID" in zwa_cols
        and session_pks
    ):
        with contextlib.closing(sqlite3.connect(str(ext_db_path))) as ext_conn:
            ext_conn.row_factory = sqlite3.Row
            has_tm = ext_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='thread_messages'"
            ).fetchone()
            if has_tm:
                tm_cols = {
                    r[1] for r in ext_conn.execute("PRAGMA table_info(thread_messages)").fetchall()
                }
                key_col = (
                    "key_id"
                    if "key_id" in tm_cols
                    else ("stanza_id" if "stanza_id" in tm_cols else None)
                )
                if key_col:
                    has_ti = bool(
                        ext_conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='thread_id'"
                        ).fetchone()
                    )
                    ti_cols = (
                        {r[1] for r in ext_conn.execute("PRAGMA table_info(thread_id)").fetchall()}
                        if has_ti
                        else set()
                    )
                    del_clause = "AND COALESCE(ti.deleted, 0) = 0" if "deleted" in ti_cols else ""
                    ti_join = (
                        "LEFT JOIN thread_id ti ON ti.key_id = tm.thread_key_id"
                        if (has_ti and "thread_key_id" in tm_cols)
                        else ""
                    )

                    if "chat_jid" in tm_cols and cand_jids:
                        j_ph = ",".join("?" * len(cand_jids))
                        tm_rows = ext_conn.execute(
                            f"SELECT tm.{key_col} FROM thread_messages tm {ti_join} "
                            f"WHERE tm.chat_jid IN ({j_ph}) {del_clause} "
                            "ORDER BY tm.rowid DESC LIMIT 3",
                            cand_jids,
                        ).fetchall()
                    elif "chat_jid" not in tm_cols:
                        tm_rows = ext_conn.execute(
                            f"SELECT tm.{key_col} FROM thread_messages tm {ti_join} "
                            f"WHERE 1=1 {del_clause} "
                            "ORDER BY tm.rowid DESC LIMIT 3"
                        ).fetchall()
                    else:
                        tm_rows = []
                    stanzas = [r[0] for r in tm_rows if r[0]]
                    if stanzas:
                        s_ph = ",".join("?" * len(stanzas))
                        sess_ph = ",".join("?" * len(sess_list))
                        m_rows = _query_ios_msg_rows(
                            f"m.ZSTANZAID IN ({s_ph}) AND m.ZCHATSESSION IN ({sess_ph}) ORDER BY m.ZMESSAGEDATE DESC LIMIT 3",
                            stanzas + sess_list,
                        )
                        for mr in m_rows:
                            resolved_mr = _resolve_candidate(mr)
                            if resolved_mr is not None:
                                ext_pins.append(_build_ios_pin(resolved_mr))

    pins: list[dict] = []
    # 2. Check ZWACHATSESSION.ZLASTMESSAGETEXT (Modern iOS active pins protobuf in ChatStorage.sqlite)
    if has_cs and session_pks and "ZLASTMESSAGETEXT" in cs_cols:
        sess_ph = ",".join("?" * len(sess_list))
        cs_rows = conn.execute(
            f"SELECT Z_PK, ZLASTMESSAGETEXT FROM ZWACHATSESSION WHERE Z_PK IN ({sess_ph})",
            sess_list,
        ).fetchall()
        for csr in cs_rows:
            parsed_pins = _parse_ios_chat_session_pins(csr[1])
            for p in parsed_pins:
                target_stanza = p.get("stanza_id")
                if target_stanza:
                    t_rows = _query_ios_msg_rows(
                        f"m.ZSTANZAID = ? AND m.ZCHATSESSION IN ({sess_ph})",
                        [target_stanza] + sess_list,
                    )
                    if t_rows:
                        pins.append(_build_ios_pin(t_rows[0]))

    # 3. Check ZMESSAGETYPE = 66 in ZWAMESSAGE (Legacy / synthetic test pin announcements)
    if not pins and "ZMESSAGETYPE" in zwa_cols and session_pks:
        sess_ph = ",".join("?" * len(sess_list))
        rows = _query_ios_msg_rows(
            f"m.ZCHATSESSION IN ({sess_ph}) AND m.ZMESSAGETYPE = 66 ORDER BY m.ZMESSAGEDATE DESC LIMIT 3",
            sess_list,
        )
        for r in rows:
            resolved_r = _resolve_candidate(r)
            if resolved_r is not None:
                pins.append(_build_ios_pin(resolved_r))

    merged: dict[int, dict] = {}
    for pin in pins + ext_pins:
        merged[int(pin["id"])] = pin
    return sorted(merged.values(), key=lambda p: p["timestamp"], reverse=True)[:3]
