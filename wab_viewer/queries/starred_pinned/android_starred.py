"""Android starred-message SQL queries."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ...db_cache import _ensure_jid_map_resolved
from ..calls import _get_contacts_lookup
from ..sql_builder import _clean_user_sql, _resolve_android_chat_row_ids


def _query_android_starred(
    conn: sqlite3.Connection,
    target_chat_id: str | None,
    arch_conn: sqlite3.Connection | None,
    fetch_limit: int | None,
    row_ids_cache: dict[tuple[str, str], list[int]],
) -> list[dict]:
    """Query starred messages from Android msgstore.db."""
    has_msg = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message'"
    ).fetchone()
    if not has_msg:
        return []

    msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(message)").fetchall()}
    if "starred" not in msg_cols:
        return []

    has_resolved = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_contacts_resolved'"
        ).fetchone()
        and conn.execute(
            "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_lid_map_resolved'"
        ).fetchone()
        and conn.execute(
            "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_jid_map_resolved'"
        ).fetchone()
    )
    if not has_resolved:
        _ensure_jid_map_resolved(conn, arch_conn)

    has_mm = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_media'"
        ).fetchone()
    )
    mm_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(message_media)").fetchall()}
        if has_mm
        else set()
    )
    mm_join = "LEFT JOIN message_media mm ON mm.message_row_id = m._id" if has_mm else ""
    mm_file = "mm.file_path" if has_mm else "NULL"
    mm_mime = "mm.mime_type" if has_mm else "NULL"
    mm_duration = "COALESCE(mm.media_duration, 0)" if "media_duration" in mm_cols else "0"
    mm_name = "COALESCE(mm.media_name, '')" if "media_name" in mm_cols else "''"

    has_ml = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_location'"
        ).fetchone()
    )
    ml_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(message_location)").fetchall()}
        if has_ml
        else set()
    )
    ml_join = "LEFT JOIN message_location ml ON ml.message_row_id = m._id" if has_ml else ""
    ml_lat = "ml.latitude" if "latitude" in ml_cols else "NULL"
    ml_lng = "ml.longitude" if "longitude" in ml_cols else "NULL"
    ml_place = (
        "COALESCE(ml.place_name, ml.place_address, '')"
        if ("place_name" in ml_cols or "place_address" in ml_cols)
        else "''"
    )

    has_chat = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat'").fetchone()
    )
    chat_join = "LEFT JOIN chat c ON c._id = m.chat_row_id" if has_chat else ""

    has_jid = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jid'").fetchone()
    )
    jid_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(jid)").fetchall()} if has_jid else set()
    )
    has_jid_server = "server" in jid_cols
    has_jid_raw_string = "raw_string" in jid_cols
    has_ldn = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lid_display_name'"
        ).fetchone()
    )

    if has_chat and has_jid:
        chat_jid_joins = """
            LEFT JOIN jid j_c ON j_c._id = c.jid_row_id
            LEFT JOIN _jid_map_resolved jm_c ON jm_c.lid_row_id = c.jid_row_id
            LEFT JOIN jid j_c_real ON j_c_real._id = jm_c.jid_row_id
        """
        con_c_join = (
            f"LEFT JOIN _contacts_resolved con_c ON con_c.clean_number = "
            f"{_clean_user_sql('COALESCE(j_c_real.user, j_c.user)')}"
        )
    else:
        chat_jid_joins = ""
        con_c_join = ""

    if has_jid:
        sender_jid_joins = """
            LEFT JOIN jid j_s ON j_s._id = m.sender_jid_row_id
            LEFT JOIN _jid_map_resolved jm_s ON jm_s.lid_row_id = m.sender_jid_row_id
            LEFT JOIN jid j_s_real ON j_s_real._id = jm_s.jid_row_id
        """
        con_s_join = (
            f"LEFT JOIN _contacts_resolved con_s ON con_s.clean_number = "
            f"{_clean_user_sql('COALESCE(j_s_real.user, j_s.user)')}"
        )
    else:
        sender_jid_joins = ""
        con_s_join = ""

    ldn_c_join = (
        "LEFT JOIN lid_display_name ldn_c ON ldn_c.lid_row_id = c.jid_row_id"
        if (has_chat and has_ldn)
        else ""
    )
    ldn_s_join = (
        """
            LEFT JOIN _lid_map_resolved jm_lid_s ON jm_lid_s.jid_row_id = m.sender_jid_row_id
            LEFT JOIN lid_display_name ldn_s_direct ON ldn_s_direct.lid_row_id = m.sender_jid_row_id
            LEFT JOIN lid_display_name ldn_s_mapped ON ldn_s_mapped.lid_row_id = jm_lid_s.lid_row_id
        """
        if (has_jid and has_ldn)
        else ""
    )

    if has_chat:
        from ..sql_builder import android_is_group_pred

        is_group_chat = android_is_group_pred(
            has_jid and has_jid_server, has_jid and has_jid_raw_string, "c", "j_c"
        )
    else:
        is_group_chat = "0"

    lid_c_parts = []
    if has_jid_server:
        lid_c_parts.append("(j_c.server IS NOT NULL AND j_c.server = 'lid')")
    if has_jid_raw_string:
        lid_c_parts.append("(j_c.raw_string IS NOT NULL AND j_c.raw_string LIKE '%@lid')")
    j_c_is_lid = f"({' OR '.join(lid_c_parts)})" if (has_chat and has_jid and lid_c_parts) else "0"

    lid_s_parts = []
    if has_jid_server:
        lid_s_parts.append("(j_s.server IS NOT NULL AND j_s.server = 'lid')")
    if has_jid_raw_string:
        lid_s_parts.append("(j_s.raw_string IS NOT NULL AND j_s.raw_string LIKE '%@lid')")
    j_s_is_lid = f"({' OR '.join(lid_s_parts)})" if (has_jid and lid_s_parts) else "0"

    where_clauses = ["m.starred = 1"]
    params: list = []
    if target_chat_id is not None:
        clean_target = target_chat_id.split(":")[0] if ":" in target_chat_id else target_chat_id
        if has_chat and has_jid:
            resolved_ids = _resolve_android_chat_row_ids(
                conn, clean_target, "contact", row_ids_cache
            )
            if resolved_ids:
                r_ph = ",".join("?" * len(resolved_ids))
                where_clauses.append(f"m.chat_row_id IN ({r_ph})")
                params.extend(resolved_ids)
            elif clean_target.isdigit():
                where_clauses.append("m.chat_row_id = ?")
                params.append(int(clean_target))
            else:
                return []
        else:
            where_clauses.append("m.chat_row_id = ?")
            params.append(int(target_chat_id) if target_chat_id.isdigit() else target_chat_id)

    where_sql = " AND ".join(where_clauses)
    limit_sql = f"LIMIT {int(fetch_limit)}" if fetch_limit is not None else ""

    if has_chat and has_jid:
        canonical_chat_id_expr = f"""
            CASE WHEN ({is_group_chat}) THEN CAST(m.chat_row_id AS TEXT)
                 ELSE COALESCE(
                     {_clean_user_sql("j_c_real.user")},
                     {_clean_user_sql("j_c.user")},
                     CAST(m.chat_row_id AS TEXT)
                 )
            END
        """
        chat_user_expr = (
            f"COALESCE({_clean_user_sql('j_c_real.user')}, {_clean_user_sql('j_c.user')})"
        )
        chat_is_unmapped_lid_expr = (
            f"CASE WHEN ({j_c_is_lid}) AND j_c_real.user IS NULL THEN 1 ELSE 0 END"
        )
        con_c_name_expr = "COALESCE(NULLIF(con_c.display_name, ''), NULLIF(con_c.folder, ''))"
    else:
        canonical_chat_id_expr = "CAST(m.chat_row_id AS TEXT)"
        chat_user_expr = "NULL"
        chat_is_unmapped_lid_expr = "0"
        con_c_name_expr = "NULL"

    if has_jid:
        sender_user_expr = (
            f"COALESCE({_clean_user_sql('j_s_real.user')}, {_clean_user_sql('j_s.user')})"
        )
        sender_is_unmapped_lid_expr = (
            f"CASE WHEN ({j_s_is_lid}) AND j_s_real.user IS NULL THEN 1 ELSE 0 END"
        )
        con_s_name_expr = "COALESCE(NULLIF(con_s.display_name, ''), NULLIF(con_s.folder, ''))"
    else:
        sender_user_expr = "NULL"
        sender_is_unmapped_lid_expr = "0"
        con_s_name_expr = "NULL"

    ldn_c_name_expr = (
        "COALESCE("
        "CASE WHEN ldn_c.display_name NOT LIKE '%∙%' AND ldn_c.display_name NOT LIKE '%\u2219%' "
        "THEN NULLIF(ldn_c.display_name, '') END, "
        "NULLIF(ldn_c.username, ''))"
        if (has_chat and has_ldn)
        else "NULL"
    )
    ldn_s_name_expr = (
        "COALESCE(NULLIF(ldn_s_direct.display_name, ''), NULLIF(ldn_s_mapped.display_name, ''))"
        if (has_jid and has_ldn)
        else "NULL"
    )

    sql = f"""
        SELECT
            m._id AS id,
            m.chat_row_id AS chat_row_id,
            {canonical_chat_id_expr} AS canonical_chat_id,
            CASE WHEN ({is_group_chat}) THEN 'group' ELSE 'contact' END AS chat_type,
            m.from_me AS from_me,
            COALESCE(m.timestamp, 0) AS timestamp_ms,
            COALESCE(m.text_data, '') AS text,
            COALESCE(m.message_type, 0) AS message_type,
            {mm_file} AS file_path,
            {mm_mime} AS mime_type,
            {mm_duration} AS media_duration,
            {mm_name} AS media_name,
            {ml_lat} AS latitude,
            {ml_lng} AS longitude,
            {ml_place} AS place_name,
            {"c.subject" if has_chat else "NULL"} AS chat_subject,
            {chat_user_expr} AS chat_user,
            {chat_is_unmapped_lid_expr} AS chat_is_unmapped_lid,
            {con_c_name_expr} AS chat_contact_name,
            {ldn_c_name_expr} AS chat_ldn_name,
            {sender_user_expr} AS sender_user,
            {sender_is_unmapped_lid_expr} AS sender_is_unmapped_lid,
            {con_s_name_expr} AS sender_contact_name,
            {ldn_s_name_expr} AS sender_ldn_name
        FROM message m
        {chat_join}
        {chat_jid_joins}
        {con_c_join}
        {ldn_c_join}
        {sender_jid_joins}
        {con_s_join}
        {ldn_s_join}
        {mm_join}
        {ml_join}
        WHERE {where_sql}
        ORDER BY m.timestamp DESC
        {limit_sql}
    """
    rows = conn.execute(sql, params).fetchall()
    contacts_map = _get_contacts_lookup(arch_conn, conn)
    groups_map: dict[str, str] = {}
    if arch_conn is not None:
        try:
            for gr in arch_conn.execute(
                "SELECT chat_row_id, subject, folder FROM groups"
            ).fetchall():
                if gr[0]:
                    groups_map[str(gr[0])] = gr[1] or gr[2] or ""
        except sqlite3.OperationalError:
            pass

    results = []
    for r in rows:
        row_dict = dict(r)
        m_type = int(row_dict["message_type"])
        fp = (row_dict["file_path"] or "").lower()

        if m_type in (1, 42) or any(
            fp.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".heic", ".webp")
        ):
            media_type = "photo"
        elif m_type in (2, 43, 28, 81) or any(
            fp.endswith(ext) for ext in (".mp4", ".mov", ".mkv", ".3gp")
        ):
            media_type = "video"
        elif m_type in (3, 82) or any(
            fp.endswith(ext) for ext in (".mp3", ".ogg", ".opus", ".m4a", ".aac")
        ):
            media_type = "audio"
        elif m_type in (8, 9) or any(
            fp.endswith(ext) for ext in (".pdf", ".doc", ".docx", ".zip", ".xlsx")
        ):
            media_type = "document"
        elif (
            m_type == 7
            or "http://" in row_dict["text"].lower()
            or "https://" in row_dict["text"].lower()
        ):
            media_type = "link"
        elif m_type == 5:
            media_type = "location"
        elif m_type == 66:
            media_type = "poll"
        else:
            media_type = None

        chat_type = row_dict["chat_type"] or "contact"
        c_user = row_dict["chat_user"] or ""
        chat_name = row_dict["chat_subject"] or ""
        if not chat_name and chat_type == "group" and row_dict["chat_row_id"] is not None:
            chat_name = groups_map.get(str(row_dict["chat_row_id"]), "")
        if not chat_name and row_dict.get("chat_contact_name"):
            chat_name = row_dict["chat_contact_name"]
        if not chat_name and c_user:
            chat_name = contacts_map.get(c_user, "")
        if not chat_name and c_user == "0":
            chat_name = "WhatsApp"
        if not chat_name and row_dict.get("chat_ldn_name"):
            chat_name = row_dict["chat_ldn_name"]
        if not chat_name:
            if chat_type == "group":
                chat_name = f"Unknown Group ({row_dict['chat_row_id']})"
            elif c_user and c_user.isdigit() and not row_dict.get("chat_is_unmapped_lid"):
                chat_name = f"+{c_user}"
            elif c_user and not row_dict.get("chat_is_unmapped_lid"):
                chat_name = c_user
            elif row_dict["chat_row_id"] is not None:
                chat_name = f"Unknown Contact ({row_dict['chat_row_id']})"
            else:
                chat_name = "Unknown Contact"

        from_me = int(row_dict["from_me"])
        s_user = row_dict["sender_user"] or ""
        if from_me == 1:
            sender_name = "You"
        else:
            sender_name = row_dict.get("sender_contact_name") or ""
            if not sender_name and s_user:
                sender_name = contacts_map.get(s_user, "")
            if not sender_name and s_user == "0":
                sender_name = "WhatsApp"
            if not sender_name and row_dict.get("sender_ldn_name"):
                ldn_s_val = str(row_dict["sender_ldn_name"]).strip()
                if "∙" not in ldn_s_val and "\u2219" not in ldn_s_val:
                    sender_name = ldn_s_val
            if not sender_name:
                if s_user and s_user.isdigit() and not row_dict.get("sender_is_unmapped_lid"):
                    sender_name = f"+{s_user}"
                elif s_user and not row_dict.get("sender_is_unmapped_lid"):
                    sender_name = s_user
                elif chat_type == "contact":
                    sender_name = chat_name
                else:
                    sender_name = "Unknown"

        chat_id_val = str(
            row_dict["canonical_chat_id"]
            if row_dict["canonical_chat_id"] is not None
            else (c_user or row_dict["chat_row_id"] or "0")
        )

        file_name = row_dict.get("media_name") or ""
        if not file_name and row_dict.get("file_path"):
            file_name = Path(row_dict["file_path"]).name
        dur_sec = int(row_dict.get("media_duration") or 0)
        lat = row_dict.get("latitude")
        lng = row_dict.get("longitude")
        place = row_dict.get("place_name") or ""

        results.append(
            {
                "id": int(row_dict["id"]),
                "chat_id": chat_id_val,
                "chat_type": chat_type,
                "chat_name": chat_name,
                "sender_name": sender_name,
                "timestamp": int(round(int(row_dict["timestamp_ms"]) / 1000)),
                "text": row_dict["text"],
                "text_body": row_dict["text"],
                "media_type": media_type,
                "duration": dur_sec,
                "file_name": file_name,
                "latitude": lat,
                "longitude": lng,
                "place_name": place,
                "_raw_metadata": row_dict.get("_raw_metadata"),
            }
        )
    return results
