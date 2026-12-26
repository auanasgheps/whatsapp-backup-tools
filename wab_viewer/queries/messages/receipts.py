"""Delivery, read, and played receipt queries for Android and iOS messages."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from ...db_cache import _ensure_jid_map_resolved
from ...hydration import (
    _ios_read_without_timestamp,
    _merge_receipt_timestamps,
    _parse_ios_receipt_blob,
    _parse_ios_receipt_device_rows,
)
from ...web_enrichment import _resolve_fallback_name, get_enrichment_index

if TYPE_CHECKING:
    from ...context import ViewerContext


def get_message_receipts(ctx: ViewerContext, message_id: int) -> dict[str, Any]:
    """Return per-recipient delivery, read, and played timestamps for one message."""
    conn = ctx.get_wa()
    if conn is None:
        return {"available": False}

    if ctx.source_type == "android":
        table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_user'"
        ).fetchone()
        if not table_exists:
            return {"available": False}

        _ensure_jid_map_resolved(conn, ctx.get_archive())
        has_jid_map = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_jid_map_resolved'"
            ).fetchone()
        )
        jm_join = (
            """
            LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = ru.receipt_user_jid_row_id
            LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id
        """
            if has_jid_map
            else """
            LEFT JOIN (SELECT NULL AS lid_row_id, NULL AS jid_row_id) jm ON 1=0
            LEFT JOIN (SELECT NULL AS _id, NULL AS raw_string, NULL AS user) j_real ON 1=0
        """
        )
        rows = conn.execute(
            f"""
            SELECT ru.receipt_timestamp, ru.read_timestamp, ru.played_timestamp,
                   COALESCE(j_real.raw_string, j.raw_string) AS jid,
                   COALESCE(j_real.user, j.user)             AS phone,
                   COALESCE(con.display_name, con2.display_name,
                            CASE WHEN COALESCE(j_real.user, j.user) = '0' THEN 'WhatsApp' END,
                            CASE WHEN COALESCE(j_real.user, j.user) IS NOT NULL
                                 THEN '+' || COALESCE(j_real.user, j.user)
                            END,
                            COALESCE(j_real.raw_string, j.raw_string)) AS name
            FROM receipt_user ru
            LEFT JOIN jid j ON j._id = ru.receipt_user_jid_row_id
            {jm_join}
            LEFT JOIN arch.contacts con  ON con.number  = j_real.user
            LEFT JOIN arch.contacts con2 ON con2.number = j.user
            WHERE ru.message_row_id = ?
        """,
            (message_id,),
        ).fetchall()

        if not rows:
            cols = {r[1] for r in conn.execute("PRAGMA table_info('message')").fetchall()}
            status_expr = "status" if "status" in cols else "0"
            msg_row = conn.execute(
                f"SELECT from_me, {status_expr} AS status, timestamp FROM message WHERE _id = ?",
                (message_id,),
            ).fetchone()
            if msg_row and msg_row["from_me"] == 1:
                st = msg_row["status"] or 0
                ts = msg_row["timestamp"]
                read_known = st == 13
                deliv_ts = ts if st in (5, 6, 13) else None
                read_ts = None
                played_ts = ts if st == 6 else None
                return {
                    "available": True,
                    "members": [
                        {
                            "name": "",
                            "jid": "",
                            "delivered_ts": deliv_ts,
                            "read_ts": read_ts,
                            "played_ts": played_ts,
                            "read_known": read_known,
                        }
                    ],
                    "delivered_ts": deliv_ts,
                    "read_ts": read_ts,
                    "played_ts": played_ts,
                    "read_known": read_known,
                }
            return {"available": True, "members": []}

        merged_members: dict[str, dict] = {}
        anon_idx = 0
        for r in rows:
            raw_jid = r["jid"] or ""
            if ":" in raw_jid and "@" in raw_jid:
                user_part, domain_part = raw_jid.split("@", 1)
                clean_jid = f"{user_part.split(':', 1)[0]}@{domain_part}"
            else:
                clean_jid = raw_jid

            name_val = r["name"] or clean_jid or ""
            if clean_jid:
                key = f"jid:{clean_jid}"
            elif name_val:
                key = f"name:{name_val}"
            else:
                key = f"anon:{anon_idx}"
                anon_idx += 1

            deliv = r["receipt_timestamp"] or None
            read = r["read_timestamp"] or None
            played = r["played_timestamp"] or None

            if key not in merged_members:
                merged_members[key] = {
                    "name": name_val,
                    "jid": clean_jid,
                    "delivered_ts": deliv,
                    "read_ts": read,
                    "played_ts": played,
                }
            else:
                entry = merged_members[key]
                if not entry["name"] and name_val:
                    entry["name"] = name_val
                _merge_receipt_timestamps(entry, deliv, read, played)

        members = list(merged_members.values())
        enrichment = get_enrichment_index(ctx)
        if enrichment.has_data:
            for member in members:
                web_name = _resolve_fallback_name(
                    enrichment, member.get("name"), member.get("jid") or None
                )
                if web_name:
                    member["name"] = web_name
        result = {"available": True, "members": members}
        if len(members) == 1:
            result["delivered_ts"] = members[0]["delivered_ts"]
            result["read_ts"] = members[0]["read_ts"]
            result["played_ts"] = members[0]["played_ts"]
            result["read_known"] = members[0]["read_ts"] is not None
        return result

    else:
        table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWAMESSAGE'"
        ).fetchone()
        if not table_exists:
            return {"available": False}

        cols = {r[1] for r in conn.execute("PRAGMA table_info('ZWAMESSAGE')").fetchall()}
        status_col = "m.ZMESSAGESTATUS" if "ZMESSAGESTATUS" in cols else "NULL"
        stanza_col = "m.ZSTANZAID" if "ZSTANZAID" in cols else "NULL"

        row = conn.execute(
            f"""SELECT mi.ZRECEIPTINFO,
                      cs.ZGROUPINFO IS NOT NULL AS is_group,
                      CAST(m.ZMESSAGEDATE + 978307200 AS INTEGER) AS msg_ts_s,
                      m.ZCHATSESSION AS chat_session_pk,
                      {status_col} AS msg_status,
                      {stanza_col} AS stanza_id
               FROM ZWAMESSAGE m
               LEFT JOIN ZWAMESSAGEINFO mi ON mi.ZMESSAGE = m.Z_PK
               JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
               WHERE m.Z_PK = ?""",
            (message_id,),
        ).fetchone()
        if not row:
            return {"available": False}

        is_group = bool(row["is_group"])
        members = []

        has_receipt_device = False
        try:
            conn.execute("SELECT 1 FROM infra.receipt_device LIMIT 1")
            has_receipt_device = True
        except sqlite3.OperationalError:
            has_receipt_device = False

        if has_receipt_device and row["stanza_id"]:
            infra_rows = conn.execute(
                """SELECT user_jid, device_id, delivered_timestamp, read_timestamp, played_timestamp
                   FROM infra.receipt_device
                   WHERE stanza_id = ?""",
                (row["stanza_id"],),
            ).fetchall()
            if infra_rows:
                members = _parse_ios_receipt_device_rows(infra_rows, conn, is_group)

        if not members and row["ZRECEIPTINFO"]:
            blob = bytes(row["ZRECEIPTINFO"])
            members = _parse_ios_receipt_blob(
                blob, conn, is_group=is_group, msg_ts_s=row["msg_ts_s"] or 0
            )

        if not members and not row["ZRECEIPTINFO"]:
            return {"available": False}

        if is_group and members:
            # 1. Try active or all group members directly from ZWAGROUPMEMBER
            member_jids = set()
            try:
                for r in conn.execute(
                    """SELECT DISTINCT gm.ZMEMBERJID
                       FROM ZWAGROUPMEMBER gm
                       WHERE gm.ZCHATSESSION = CAST(? AS INTEGER)
                         AND gm.ZMEMBERJID IS NOT NULL""",
                    (row["chat_session_pk"],),
                ).fetchall():
                    if r[0]:
                        member_jids.add(r[0])
            except sqlite3.OperationalError:
                pass

            # 2. Fallback to message history senders via ZGROUPMEMBER if direct query yielded nothing
            if not member_jids:
                try:
                    for r in conn.execute(
                        """SELECT DISTINCT gm.ZMEMBERJID
                           FROM ZWAMESSAGE m
                           JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
                           WHERE m.ZCHATSESSION = ?
                             AND gm.ZMEMBERJID IS NOT NULL""",
                        (row["chat_session_pk"],),
                    ).fetchall():
                        if r[0]:
                            member_jids.add(r[0])
                except sqlite3.OperationalError:
                    pass

            if member_jids:
                known_jids = set()
                for jid in member_jids:
                    prefix = jid.split("@")[0]
                    known_jids.add(prefix)
                    known_jids.add(jid)
                    # Also resolve corresponding LID or phone number via _ios_contacts
                    if jid.endswith("@s.whatsapp.net"):
                        try:
                            lids = conn.execute(
                                "SELECT jid FROM _ios_contacts WHERE phone_number = ? AND jid LIKE '%@lid'",
                                (prefix,),
                            ).fetchall()
                            for l_row in lids:
                                known_jids.add(l_row[0].split("@")[0])
                                known_jids.add(l_row[0])
                        except sqlite3.OperationalError:
                            pass
                    elif jid.endswith("@lid"):
                        try:
                            phones = conn.execute(
                                "SELECT phone_number FROM _ios_contacts WHERE jid = ?",
                                (jid,),
                            ).fetchall()
                            for p_row in phones:
                                if p_row[0]:
                                    known_jids.add(p_row[0])
                                    known_jids.add(f"{p_row[0]}@s.whatsapp.net")
                        except sqlite3.OperationalError:
                            pass
                members = [
                    m
                    for m in members
                    if m.get("jid") in known_jids
                    or f"{m.get('jid')}@lid" in known_jids
                    or f"{m.get('jid')}@s.whatsapp.net" in known_jids
                ]

        enrichment = get_enrichment_index(ctx)
        for m in members:
            if enrichment.has_data:
                web_name = _resolve_fallback_name(enrichment, m.get("name"), m.get("jid") or None)
                if web_name:
                    m["name"] = web_name
            if m.get("read_known") is None or not m["read_known"]:
                m["read_known"] = bool(
                    m.get("read_ts") is not None
                    or _ios_read_without_timestamp(row["msg_status"], m.get("read_ts"))
                )

        result = {"available": True, "members": members}
        if len(members) == 1:
            result["delivered_ts"] = members[0].get("delivered_ts")
            result["read_ts"] = members[0].get("read_ts")
            result["played_ts"] = members[0].get("played_ts")
            result["read_known"] = members[0].get("read_known")
        return result
