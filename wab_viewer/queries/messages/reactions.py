"""Per-message reaction detail queries across Android, iOS, and preserved DBs."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from ...db_cache import _ensure_jid_map_resolved
from ...protobuf import _extract_ios_reaction_reactors
from ...web_enrichment import _resolve_fallback_name, get_enrichment_index
from ..sql_builder import _clean_user_sql

if TYPE_CHECKING:
    from ...context import ViewerContext


def get_reaction_details(ctx: ViewerContext, mid: int) -> dict[str, Any]:
    """Return resolved reactor identities and emoji reactions for one message."""
    if mid < 0:
        pres = ctx.get_preserved()
        if pres is None:
            return {"available": False}
        pr_row = pres.execute(
            "SELECT reactions, from_me, sender FROM preserved_messages WHERE rowid = ?",
            (-mid,),
        ).fetchone()
        if not pr_row or not pr_row["reactions"]:
            return {"available": False}
        rx_list = [e.strip() for e in pr_row["reactions"].split(",") if e.strip()]
        reactors = [
            {
                "name": "You" if pr_row["from_me"] else (pr_row["sender"] or "Unknown"),
                "emoji": e,
                "from_me": int(pr_row["from_me"] or 0),
            }
            for e in rx_list
        ]
        return {"available": True, "total": len(reactors), "reactors": reactors}

    conn = ctx.get_wa()
    if conn is None:
        return {"available": False}

    message_id = mid

    if ctx.source_type == "android":
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "message_add_on" not in tables:
            return {"available": False}
        _ensure_jid_map_resolved(conn, ctx.get_archive())
        mao_cols = {r[1] for r in conn.execute("PRAGMA table_info(message_add_on)").fetchall()}
        chat_join_expr = (
            "COALESCE(ao.chat_row_id, m.chat_row_id)"
            if "chat_row_id" in mao_cols
            else "m.chat_row_id"
        )
        has_lid_dn = "lid_display_name" in tables
        ldn_rx_join = (
            """
            LEFT JOIN _lid_map_resolved jm_lid ON jm_lid.jid_row_id = ao.sender_jid_row_id
            LEFT JOIN lid_display_name ldn_direct ON ldn_direct.lid_row_id = ao.sender_jid_row_id
            LEFT JOIN lid_display_name ldn_mapped ON ldn_mapped.lid_row_id = jm_lid.lid_row_id
        """
            if has_lid_dn
            else ""
        )
        ldn_rx_arm = (
            """
                       NULLIF(ldn_direct.display_name, ''),
                       NULLIF(ldn_mapped.display_name, ''),
        """
            if has_lid_dn
            else ""
        )
        ldn_c_join = (
            """
            LEFT JOIN _lid_map_resolved jm_lid_c ON jm_lid_c.jid_row_id = c.jid_row_id
            LEFT JOIN lid_display_name ldn_c_direct ON ldn_c_direct.lid_row_id = c.jid_row_id
            LEFT JOIN lid_display_name ldn_c_mapped ON ldn_c_mapped.lid_row_id = jm_lid_c.lid_row_id
        """
            if has_lid_dn
            else ""
        )
        ldn_c_arm = (
            """
                               NULLIF(ldn_c_direct.display_name, ''),
                               NULLIF(ldn_c_mapped.display_name, ''),
        """
            if has_lid_dn
            else ""
        )
        rows = conn.execute(
            f"""
            SELECT r.reaction AS emoji,
                   ao.from_me,
                   COALESCE(j2.user, j.user) AS sender_user,
                   COALESCE(
                       NULLIF(con_s.display_name, ''),
                       CASE WHEN COALESCE(j2.user, j.user) = '0' THEN 'WhatsApp' END,
                       CASE WHEN COALESCE(j2.user, j.user) IS NOT NULL
                            THEN '+' || {_clean_user_sql("COALESCE(j2.user, j.user)")} END,
                       {ldn_rx_arm}
                       CASE WHEN ao.from_me = 0 AND (ao.sender_jid_row_id <= 0 OR ao.sender_jid_row_id IS NULL)
                            THEN COALESCE(
                                NULLIF(con_c.display_name, ''),
                                NULLIF(c.subject, ''),
                                CASE WHEN COALESCE(j2_c.user, j_c.user) = '0' THEN 'WhatsApp' END,
                                CASE WHEN COALESCE(j2_c.user, j_c.user) IS NOT NULL
                                     THEN '+' || {_clean_user_sql("COALESCE(j2_c.user, j_c.user)")} END,
                                {ldn_c_arm}
                                ''
                            )
                       END,
                       ''
                   ) AS name
            FROM message_add_on ao
            JOIN message_add_on_reaction r ON r.message_add_on_row_id = ao._id
            LEFT JOIN jid j ON j._id = ao.sender_jid_row_id
            LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = ao.sender_jid_row_id
            LEFT JOIN jid j2 ON j2._id = jm.jid_row_id
            {ldn_rx_join}
            LEFT JOIN arch.contacts con_s ON con_s.number = {_clean_user_sql("COALESCE(j2.user, j.user)")}
            LEFT JOIN message m ON m._id = ao.parent_message_row_id
            LEFT JOIN chat c ON c._id = {chat_join_expr}
            LEFT JOIN jid j_c ON j_c._id = c.jid_row_id
            LEFT JOIN _jid_map_resolved jm_c ON jm_c.lid_row_id = c.jid_row_id
            LEFT JOIN jid j2_c ON j2_c._id = jm_c.jid_row_id
            {ldn_c_join}
            LEFT JOIN arch.contacts con_c ON con_c.number = {_clean_user_sql("COALESCE(j2_c.user, j_c.user)")}
            WHERE ao.parent_message_row_id = ?
        """,
            (message_id,),
        ).fetchall()
        enrichment = get_enrichment_index(ctx)
        reactors = []
        for r in rows:
            name_val = r["name"] or ""
            from_me = r["from_me"] or 0
            if not from_me and enrichment.has_data:
                web_name = _resolve_fallback_name(enrichment, name_val, r["sender_user"] or None)
                if web_name:
                    name_val = web_name
            reactors.append({"name": name_val, "emoji": r["emoji"] or "", "from_me": from_me})
        return {"available": True, "total": len(reactors), "reactors": reactors}

    else:
        table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWAMESSAGEINFO'"
        ).fetchone()
        if not table_exists:
            return {"available": False}

        row = conn.execute(
            """
            SELECT mi.ZRECEIPTINFO, m.ZCHATSESSION AS chat_session_pk
            FROM ZWAMESSAGEINFO mi
            JOIN ZWAMESSAGE m ON m.Z_PK = mi.ZMESSAGE
            WHERE mi.ZMESSAGE = ?
        """,
            (message_id,),
        ).fetchone()
        if not row or not row[0]:
            return {"available": False}

        blob = bytes(row[0])
        raw_reactors = _extract_ios_reaction_reactors(blob)
        if not raw_reactors:
            return {"available": True, "total": 0, "reactors": []}

        # Resolve "me" from a sent message in this chat, and the 1-to-1 partner.
        my_row = conn.execute(
            """
            SELECT COALESCE(gm.ZMEMBERJID, m.ZFROMJID) AS me_jid
            FROM ZWAMESSAGE m
            LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
            WHERE m.ZCHATSESSION = ? AND m.ZISFROMME = 1
            LIMIT 1
        """,
            (row["chat_session_pk"],),
        ).fetchone()
        my_phone = None
        if my_row and my_row["me_jid"]:
            at = my_row["me_jid"].find("@")
            if at > 0:
                my_phone = my_row["me_jid"][:at]

        def _resolve_number(num):
            r = conn.execute(
                "SELECT full_name FROM _ios_contacts WHERE jid = ?", (f"{num}@s.whatsapp.net",)
            ).fetchone()
            if r and r[0]:
                return r[0]
            r = conn.execute(
                "SELECT display_name FROM arch.contacts WHERE number = ?", (num,)
            ).fetchone()
            if r and r[0]:
                return r[0]
            return None

        def _resolve_lid(lid_jid):
            # Same chain the message-sender query uses for @lid group members:
            # ContactsV2 full name, then chat-session partner name, then the
            # broadcast push name keyed by the LID.
            r = conn.execute(
                "SELECT full_name, phone_number FROM _ios_contacts WHERE jid = ?", (lid_jid,)
            ).fetchone()
            if r and r[0] and not r[0].startswith("+"):
                return r[0]
            try:
                r_cs = conn.execute(
                    "SELECT ZPARTNERNAME FROM ZWACHATSESSION WHERE ZCONTACTJID = ? "
                    "AND ZPARTNERNAME IS NOT NULL AND ZPARTNERNAME != '' LIMIT 1",
                    (lid_jid,),
                ).fetchone()
                if r_cs and r_cs[0]:
                    return r_cs[0]
                r_pp = conn.execute(
                    "SELECT ZPUSHNAME FROM ZWAPROFILEPUSHNAME WHERE ZJID = ? "
                    "AND ZPUSHNAME IS NOT NULL AND ZPUSHNAME != '' LIMIT 1",
                    (lid_jid,),
                ).fetchone()
                if r_pp and r_pp[0]:
                    return r_pp[0]
            except sqlite3.OperationalError as e:
                if "no such table" not in str(e).lower():
                    raise
            if r and r[1]:
                return f"+{r[1]}"
            if r and r[0]:
                return r[0]
            return None

        enrichment = get_enrichment_index(ctx)
        reactors = []
        for rr in raw_reactors:
            emoji_char = rr["emoji"]
            phone = rr["phone"]
            lid = rr["lid"]
            if (not phone and not lid) or (phone and my_phone and phone == my_phone):
                # Own reaction: WhatsApp stores no reactor JID for the DB owner.
                reactors.append({"name": "", "emoji": emoji_char, "from_me": 1})
            elif phone:
                name = _resolve_number(phone) or f"+{phone}"
                if enrichment.has_data:
                    web_name = _resolve_fallback_name(enrichment, name, phone)
                    if web_name:
                        name = web_name
                reactors.append({"name": name, "emoji": emoji_char, "from_me": 0})
            else:
                # @lid reactor (recent group reactions). Resolves via the same
                # push-name chain as group message senders; "Unknown" only when
                # the LID is absent from every name source in the export.
                name = _resolve_lid(lid) or "Unknown"
                if enrichment.has_data:
                    web_name = _resolve_fallback_name(enrichment, name, lid)
                    if web_name:
                        name = web_name
                reactors.append({"name": name, "emoji": emoji_char, "from_me": 0})

        return {"available": True, "total": len(reactors), "reactors": reactors}
