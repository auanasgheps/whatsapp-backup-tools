"""Per-message poll vote detail queries across Android, iOS, and preserved DBs."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any

from ...protobuf import _parse_ios_poll_blob
from ...web_enrichment import _resolve_fallback_name, get_enrichment_index
from ..sql_builder import _clean_user_sql

if TYPE_CHECKING:
    from ...context import ViewerContext


def get_poll_details(ctx: ViewerContext, mid: int) -> dict[str, Any]:
    """Return poll options, vote totals, and resolved voter lists for one poll message."""
    conn = ctx.get_wa()
    if mid < 0:
        pres = ctx.get_preserved()
        if pres is None:
            return {"available": False}
        pr_row = pres.execute(
            "SELECT * FROM preserved_messages WHERE rowid = ?", (-mid,)
        ).fetchone()
        if not pr_row:
            return {"available": False}
        pr = dict(pr_row)
        if conn is not None and pr.get("stanza_id"):
            try:
                live_m = conn.execute(
                    "SELECT _id FROM message WHERE key_id = ?", (pr["stanza_id"],)
                ).fetchone()
                if live_m:
                    mid = live_m[0]
            except sqlite3.OperationalError:
                pass
        if mid < 0:
            p_data = {}
            if pr.get("poll_data"):
                try:
                    p_data = (
                        json.loads(pr["poll_data"])
                        if isinstance(pr["poll_data"], str)
                        else pr["poll_data"]
                    )
                except Exception:
                    pass
            options: list[dict[str, Any]] = []
            for opt in p_data.get("options") or []:
                vc = opt.get("vote_count", opt.get("votes", 0))
                options.append(
                    {
                        "id": opt.get("id"),
                        "name": opt.get("name", ""),
                        "vote_count": vc,
                        "voters": [],
                    }
                )
            multi = p_data.get("multiple_answers")
            if multi is None:
                multi = p_data.get("selectable_options_count") == 0
            total_v = p_data.get("total_votes", sum(int(o["vote_count"]) for o in options))
            return {
                "available": True,
                "question": p_data.get("question") or pr.get("text_body") or "Poll",
                "multiple_answers": bool(multi),
                "selectable_count": 0 if multi else 1,
                "total_voters": p_data.get("total_voters", total_v),
                "options": options,
            }

    message_id = mid
    if conn is None:
        return {"available": False}

    if ctx.source_type == "android":
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "message_poll" not in tables or "message_poll_option" not in tables:
            return {"available": False}

        q_row = conn.execute(
            "SELECT text_data FROM message WHERE _id = ?", (message_id,)
        ).fetchone()
        question = q_row[0] if q_row and q_row[0] else ""

        meta_row = conn.execute(
            "SELECT selectable_options_count FROM message_poll WHERE message_row_id = ?",
            (message_id,),
        ).fetchone()
        selectable_count = meta_row[0] if meta_row else 0

        opt_rows = conn.execute(
            "SELECT _id, option_name, vote_total FROM message_poll_option WHERE message_row_id = ? ORDER BY _id ASC",
            (message_id,),
        ).fetchall()

        voters_by_opt = {opt["_id"]: [] for opt in opt_rows}
        total_voters_set = set()
        if "message_add_on" in tables and "message_add_on_poll_vote_selected_option" in tables:
            has_lid_dn = "lid_display_name" in tables
            ldn_rx_join = (
                """
                LEFT JOIN _lid_map_resolved jm_lid ON jm_lid.jid_row_id = mao.sender_jid_row_id
                LEFT JOIN lid_display_name ldn_direct ON ldn_direct.lid_row_id = mao.sender_jid_row_id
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
            mao_cols = {r[1] for r in conn.execute("PRAGMA table_info(message_add_on)").fetchall()}
            has_pv = "message_add_on_poll_vote" in tables
            pv_join = (
                "LEFT JOIN message_add_on_poll_vote pv ON pv.message_add_on_row_id = mao._id"
                if has_pv
                else ""
            )
            if "timestamp" in mao_cols and has_pv:
                ts_expr = "COALESCE(mao.timestamp, pv.sender_timestamp, 0)"
                order_expr = "COALESCE(mao.timestamp, pv.sender_timestamp, 0) ASC"
            elif "timestamp" in mao_cols:
                ts_expr = "COALESCE(mao.timestamp, 0)"
                order_expr = "mao.timestamp ASC"
            elif has_pv:
                ts_expr = "COALESCE(pv.sender_timestamp, 0)"
                order_expr = "pv.sender_timestamp ASC"
            else:
                ts_expr = "0"
                order_expr = "mao._id ASC"

            try:
                vote_rows = conn.execute(
                    f"""
                    SELECT
                        ps.message_poll_option_id,
                        mao._id AS add_on_id,
                        mao.from_me,
                        {ts_expr} AS timestamp_ms,
                        COALESCE(j2.user, j.user) AS sender_user,
                        COALESCE(
                            NULLIF(con_s.display_name, ''),
                            CASE WHEN COALESCE(j2.user, j.user) = '0' THEN 'WhatsApp' END,
                            CASE WHEN COALESCE(j2.user, j.user) IS NOT NULL
                                 THEN '+' || {_clean_user_sql("COALESCE(j2.user, j.user)")} END,
                            {ldn_rx_arm}
                            ''
                        ) AS sender_name
                    FROM message_add_on mao
                    JOIN message_add_on_poll_vote_selected_option ps ON ps.message_add_on_row_id = mao._id
                    {pv_join}
                    LEFT JOIN jid j ON j._id = mao.sender_jid_row_id
                    LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = mao.sender_jid_row_id
                    LEFT JOIN jid j2 ON j2._id = jm.jid_row_id
                    {ldn_rx_join}
                    LEFT JOIN arch.contacts con_s ON con_s.number = {_clean_user_sql("COALESCE(j2.user, j.user)")}
                    WHERE mao.parent_message_row_id = ? AND mao.message_add_on_type = 67
                    ORDER BY {order_expr}
                    """,
                    (message_id,),
                ).fetchall()

                enrichment = get_enrichment_index(ctx)
                for vr in vote_rows:
                    total_voters_set.add(vr["add_on_id"])
                    opt_id = vr["message_poll_option_id"]
                    if opt_id in voters_by_opt:
                        if vr["from_me"] == 1:
                            voter_name = "You"
                        else:
                            voter_name = vr["sender_name"] or "Unknown"
                            if enrichment.has_data:
                                web_name = _resolve_fallback_name(
                                    enrichment, voter_name, vr["sender_user"] or None
                                )
                                if web_name:
                                    voter_name = web_name
                        voters_by_opt[opt_id].append(
                            {
                                "name": voter_name,
                                "timestamp_ms": vr["timestamp_ms"],
                            }
                        )
            except sqlite3.OperationalError:
                pass

        return {
            "available": True,
            "msg_id": message_id,
            "question": question,
            "multiple_answers": (selectable_count == 0),
            "total_voters": len(total_voters_set),
            "options": [
                {
                    "id": opt["_id"],
                    "name": opt["option_name"] or "",
                    "vote_count": opt["vote_total"] or len(voters_by_opt[opt["_id"]]),
                    "voters": voters_by_opt[opt["_id"]],
                }
                for opt in opt_rows
            ],
        }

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

        parsed = _parse_ios_poll_blob(bytes(row[0]))
        if not parsed:
            return {"available": False}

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

        def _resolve_number(num: str) -> str | None:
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

        def _resolve_lid(lid_jid: str) -> str | None:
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
        voters_by_opt = {idx: [] for idx in range(len(parsed["options"]))}
        for v in parsed["votes"]:
            v_jid = v["voter_jid"]
            v_ts = v["server_ts"] or v["client_ts"] or 0
            if not v_jid or v_jid == "You" or (my_phone and v_jid.startswith(my_phone)):
                v_name = "You"
            elif v_jid.endswith("@s.whatsapp.net"):
                phone = v_jid.split("@")[0]
                v_name = _resolve_number(phone) or f"+{phone}"
            elif v_jid.endswith("@lid"):
                v_name = _resolve_lid(v_jid) or "Unknown"
            elif v_jid.isdigit():
                v_name = _resolve_number(v_jid) or f"+{v_jid}"
            else:
                v_name = v_jid

            if v_name != "You" and enrichment.has_data:
                web_name = _resolve_fallback_name(enrichment, v_name, v_jid)
                if web_name:
                    v_name = web_name

            for o_idx in v["option_indices"]:
                if o_idx in voters_by_opt:
                    voters_by_opt[o_idx].append(
                        {
                            "name": v_name,
                            "timestamp_ms": v_ts,
                        }
                    )

        return {
            "available": True,
            "msg_id": message_id,
            "question": parsed["question"],
            "multiple_answers": parsed["multiple_answers"],
            "total_voters": len(parsed["votes"]),
            "options": [
                {
                    "id": idx,
                    "name": opt_name,
                    "vote_count": len(voters_by_opt[idx]),
                    "voters": voters_by_opt[idx],
                }
                for idx, opt_name in enumerate(parsed["options"])
            ],
        }
