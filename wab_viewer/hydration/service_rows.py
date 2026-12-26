"""System and service-event row formatting for Android and iOS."""

from __future__ import annotations

import json
import re
import sqlite3

from ..system_events import (
    ALLOWED_GROUP_SYSTEM_ACTIONS,
    build_android_system_event,
    build_ios_system_event,
    format_participant_names,
)


def _resolve_ios_jid(jid_str: str, contacts_map: dict) -> str:
    """Resolve an iOS JID (phone or @lid) to a contact name, phone number, or Unknown."""
    if not jid_str:
        return "Someone"
    jid_str = jid_str.strip()
    if jid_str in ("0@s.whatsapp.net", "0"):
        return "WhatsApp"
    if jid_str in contacts_map:
        full_name, phone_number = contacts_map[jid_str]
        if full_name:
            return full_name
        if phone_number:
            return f"+{phone_number}"
    if not jid_str.endswith("@s.whatsapp.net") and not jid_str.endswith("@lid"):
        alt_s = f"{jid_str}@s.whatsapp.net"
        if alt_s in contacts_map:
            fn, pn = contacts_map[alt_s]
            if fn:
                return fn
            if pn:
                return f"+{pn}"
        alt_lid = f"{jid_str}@lid"
        if alt_lid in contacts_map:
            fn, pn = contacts_map[alt_lid]
            if fn:
                return fn
            if pn:
                return f"+{pn}"
    elif jid_str.endswith("@s.whatsapp.net"):
        bare = jid_str.split("@")[0]
        if bare in contacts_map:
            fn, pn = contacts_map[bare]
            if fn:
                return fn
            if pn:
                return f"+{pn}"
    elif jid_str.endswith("@lid"):
        bare = jid_str.split("@")[0]
        if bare in contacts_map:
            fn, pn = contacts_map[bare]
            if fn:
                return fn
            if pn:
                return f"+{pn}"
    if jid_str.endswith("@s.whatsapp.net"):
        num = jid_str.split("@")[0]
        return f"+{num}"
    if jid_str.endswith("@lid"):
        return "Unknown"
    if jid_str.isdigit():
        return f"+{jid_str}"
    return jid_str


def _format_ios_service_row(row: dict, contacts_map: dict) -> str:
    """Format an iOS service event row into a friendly human-readable string."""
    return _build_ios_service_row(row, contacts_map)[0]


def _build_ios_service_row(row: dict, contacts_map: dict) -> tuple[str, dict | None]:
    """Build an iOS service event row returning (english_text, i18n_descriptor)."""
    ev = row.get("group_event_type")
    txt = (row.get("text_body") or "").strip()
    member_jid = (row.get("member_jid") or "").strip()
    from_me = row.get("from_me", 0)
    sender = row.get("sender") or ""
    is_from_me = from_me == 1

    actor = None
    targets: list[str] = []

    if ev == 12:  # Group created
        subj = txt
        if txt.startswith("{"):
            try:
                data = json.loads(txt)
                subj = data.get("subject", "")
                author_jid = data.get("author")
                if author_jid:
                    actor = _resolve_ios_jid(author_jid, contacts_map)
            except (json.JSONDecodeError, AttributeError):
                pass
        if not actor:
            if from_me == 1:
                actor = "You"
            elif member_jid:
                actor = _resolve_ios_jid(member_jid, contacts_map)
            elif sender and sender != "Someone":
                actor = sender
            else:
                actor = "Someone"
        return build_ios_system_event(ev, actor, [], subj, is_from_me)

    if ev in (1, 3, 10):  # Subject, icon, or description changed
        if row.get("chat_type") == "contact":
            return (
                "Messages and calls are end-to-end encrypted. No one outside of this chat, not even WhatsApp, can read or listen to them.",
                {"key": "system.e2e_notice", "params": {}},
            )
        actor = (
            "You"
            if from_me == 1
            else (
                _resolve_ios_jid(member_jid, contacts_map) if member_jid else (sender or "Someone")
            )
        )
        return build_ios_system_event(ev, actor, [], txt, is_from_me)

    if ev in (4, 15):  # Left or joined via invite link
        target = (
            _resolve_ios_jid(member_jid, contacts_map)
            if member_jid
            else ("You" if from_me == 1 else "A participant")
        )
        return build_ios_system_event(ev, sender or "Someone", [target], txt, is_from_me)

    if ev == 2:  # Participant added or joined / E2E notice for 1:1 contact chats
        if row.get("chat_type") == "contact" or (not member_jid and not txt):
            return (
                "Messages and calls are end-to-end encrypted. No one outside of this chat, not even WhatsApp, can read or listen to them.",
                {"key": "system.e2e_notice", "params": {}},
            )
        if member_jid:
            actor = (
                "You" if from_me == 1 else (_resolve_ios_jid(txt, contacts_map) if txt else None)
            )
            target = _resolve_ios_jid(member_jid, contacts_map)
        elif from_me == 1:
            actor = "You"
            target = _resolve_ios_jid(txt, contacts_map) if txt else "someone"
        elif sender == "WhatsApp":
            actor = "WhatsApp"
            target = _resolve_ios_jid(txt, contacts_map) if txt else "someone"
        else:
            actor = _resolve_ios_jid(txt, contacts_map) if txt else None
            target = "you"
        return build_ios_system_event(ev, actor or "Someone", [target], txt, is_from_me)

    if ev in (21, 50):  # Multiple participants added or shared via contact
        if ";" in txt:
            actor_part, targets_part = txt.split(";", 1)
            actor = "You" if from_me == 1 else _resolve_ios_jid(actor_part.strip(), contacts_map)
            target_jids = [j.strip() for j in targets_part.split(",") if j.strip()]
        else:
            actor = "You" if from_me == 1 else None
            target_jids = [j.strip() for j in txt.split(",") if j.strip()]
        targets = [_resolve_ios_jid(j, contacts_map) for j in target_jids]
        return build_ios_system_event(ev, actor or "Someone", targets, txt, is_from_me)

    if ev == 7:  # Participant removed
        if member_jid:
            actor = (
                "You" if from_me == 1 else (_resolve_ios_jid(txt, contacts_map) if txt else None)
            )
            target = _resolve_ios_jid(member_jid, contacts_map)
        elif from_me == 1:
            actor = "You"
            target = _resolve_ios_jid(txt, contacts_map) if txt else "someone"
        elif sender == "WhatsApp":
            actor = "WhatsApp"
            target = _resolve_ios_jid(txt, contacts_map) if txt else "someone"
        else:
            actor = _resolve_ios_jid(txt, contacts_map) if txt else None
            target = "you"
        return build_ios_system_event(ev, actor or "Someone", [target], txt, is_from_me)

    if ev in (5, 9):  # Admin changed
        target = (
            _resolve_ios_jid(member_jid, contacts_map)
            if member_jid
            else (_resolve_ios_jid(txt, contacts_map) if txt else "You")
        )
        return build_ios_system_event(ev, sender or "Someone", [target], txt, is_from_me)

    if ev == 6:  # Phone number changed
        target_phone = _resolve_ios_jid(txt, contacts_map) if txt else ""
        return build_ios_system_event(ev, sender or "A contact", [], target_phone, is_from_me)

    if ev == 56:  # Security code changed
        contact = sender or (
            _resolve_ios_jid(member_jid, contacts_map) if member_jid else "this contact"
        )
        return build_ios_system_event(ev, contact, [], txt, is_from_me)

    if ev in (26, 36, 37, 38, 58):  # Settings, approvals, and announcements
        actor_name = (
            "You"
            if from_me == 1
            else (
                _resolve_ios_jid(member_jid, contacts_map) if member_jid else (sender or "Someone")
            )
        )
        return build_ios_system_event(ev, actor_name, [], txt, is_from_me)

    if txt and not txt.startswith("{") and "@lid" not in txt and not txt.isdigit():
        return txt, None
    return "Group event", {"key": "system.group_event", "params": {}}


def _format_android_service_row(row: dict) -> str:
    """Format an Android service event row into a friendly human-readable string."""
    return _build_android_service_row(row)[0]


def _build_android_service_row(row: dict) -> tuple[str, dict | None]:
    """Build an Android service event row returning (english_text, i18n_descriptor)."""
    act = row.get("action_type")
    txt = (row.get("text_body") or "").strip()
    from_me = row.get("from_me")
    sender = row.get("sender")
    part_name = row.get("participant_name")
    targets = row.get("participant_names")
    if targets is None:
        targets = [part_name] if part_name else []

    # Guard: In a 1-to-1 chat, group actions must never emit group labels
    if row.get("chat_type") == "contact" and act in ALLOWED_GROUP_SYSTEM_ACTIONS:
        if act == 1:
            if from_me == 1:
                return "You deleted this message", {"key": "msg.deleted_you", "params": {}}
            return "This message was deleted", {"key": "msg.deleted_other", "params": {}}
        return (
            "Messages and calls are end-to-end encrypted. No one outside of this chat, not even WhatsApp, can read or listen to them.",
            {"key": "system.e2e_notice", "params": {}},
        )

    actor = sender if sender else ("You" if from_me == 1 else "Someone")
    if not targets and act in (4, 5, 13, 79, 123):
        targets = [sender] if sender else (["You"] if from_me == 1 else [])

    metadata = row.get("service_metadata") or {}
    return build_android_system_event(act, actor, targets, txt, metadata)


def _hydrate_android_service_participants(
    conn: sqlite3.Connection,
    msg_ids: list,
    has_mcp: bool,
    has_lid_dn: bool,
    has_jid_server: bool,
    has_jid_raw_string: bool,
) -> dict[int, list[str]]:
    """Hydrate participant names list for Android service messages on demand."""
    if not has_mcp or not msg_ids:
        return {}
    ldn_col = "ldn.display_name AS lid_name," if has_lid_dn else "NULL AS lid_name,"
    ldn_join = (
        "LEFT JOIN lid_display_name ldn ON ldn.lid_row_id = mcp.user_jid_row_id"
        if has_lid_dn
        else ""
    )
    server_col = "j_part_raw.server AS raw_server," if has_jid_server else "NULL AS raw_server,"
    raw_str_col = (
        "j_part_raw.raw_string AS raw_string," if has_jid_raw_string else "NULL AS raw_string,"
    )
    is_lid_pred = "j_part_raw.server = 'lid'" if has_jid_server else "0"

    p_map: dict[int, list[str]] = {}
    for i in range(0, len(msg_ids), 900):
        chunk = msg_ids[i : i + 900]
        ph = ",".join("?" * len(chunk))
        sql = f"""
            SELECT
                mcp.message_row_id,
                j_part_raw.user AS raw_user,
                {server_col}
                {raw_str_col}
                j_part_real.user AS real_user,
                con_part.display_name AS contact_name,
                {ldn_col}
                con_part.number AS contact_num
            FROM message_system_chat_participant mcp
            LEFT JOIN _jid_map_resolved jm_part ON jm_part.lid_row_id = mcp.user_jid_row_id
            LEFT JOIN jid j_part_real ON j_part_real._id = jm_part.jid_row_id
            LEFT JOIN jid j_part_raw ON j_part_raw._id = mcp.user_jid_row_id
            {ldn_join}
            LEFT JOIN arch.contacts con_part ON con_part.number = COALESCE(j_part_real.user, CASE WHEN NOT ({is_lid_pred}) THEN j_part_raw.user END)
            WHERE mcp.message_row_id IN ({ph})
        """
        try:
            p_rows = conn.execute(sql, chunk).fetchall()
        except sqlite3.OperationalError:
            continue

        for pr in p_rows:
            mid = pr["message_row_id"]
            raw_str = pr["raw_string"] or ""
            raw_u = pr["raw_user"] or ""
            raw_s = pr["raw_server"] or ""
            real_u = pr["real_user"] or ""
            c_name = pr["contact_name"] or ""
            lid_n = pr["lid_name"] or ""

            if raw_str == "lid_me" or raw_u == "me":
                name = "You"
            elif c_name:
                name = c_name
            elif (real_u or (raw_s != "lid" and raw_u)) == "0":
                name = "WhatsApp"
            elif real_u:
                name = f"+{real_u}"
            elif lid_n:
                name = lid_n
            elif raw_s != "lid" and raw_u:
                name = f"+{raw_u}"
            else:
                name = "Unknown"

            p_map.setdefault(mid, []).append(name)

    return p_map


def _format_service_rows(
    rows: list,
    source_type: str,
    conn: sqlite3.Connection,
    has_mcp: bool,
    has_lid_dn: bool,
    has_jid_server: bool,
    has_jid_raw_string: bool,
) -> None:
    """Format in-place text_body for all service event rows in a result set."""
    service_rows = [r for r in rows if r.get("media_type") == "service"]
    if not service_rows:
        return

    if source_type == "ios":
        needed_jids = set()
        for r in service_rows:
            m_jid = (r.get("member_jid") or "").strip()
            if m_jid:
                needed_jids.add(m_jid)
                if not m_jid.endswith("@s.whatsapp.net") and not m_jid.endswith("@lid"):
                    needed_jids.add(f"{m_jid}@s.whatsapp.net")
                    needed_jids.add(f"{m_jid}@lid")
                elif m_jid.endswith("@s.whatsapp.net"):
                    needed_jids.add(m_jid.split("@")[0])
            txt = (r.get("text_body") or "").strip()
            if txt.startswith("{"):
                try:
                    data = json.loads(txt)
                    author = data.get("author")
                    if author:
                        needed_jids.add(author)
                        if not author.endswith("@s.whatsapp.net") and not author.endswith("@lid"):
                            needed_jids.add(f"{author}@s.whatsapp.net")
                            needed_jids.add(f"{author}@lid")
                        elif author.endswith("@s.whatsapp.net"):
                            needed_jids.add(author.split("@")[0])
                except (json.JSONDecodeError, AttributeError):
                    pass
            for part in re.split(r"[;,]", txt):
                part = part.strip()
                if part:
                    needed_jids.add(part)
                    if not part.endswith("@s.whatsapp.net") and not part.endswith("@lid"):
                        needed_jids.add(f"{part}@s.whatsapp.net")
                        needed_jids.add(f"{part}@lid")
                    elif part.endswith("@s.whatsapp.net"):
                        needed_jids.add(part.split("@")[0])

        contacts_map = {}
        if needed_jids:
            needed_list = list(needed_jids)
            for i in range(0, len(needed_list), 900):
                chunk = needed_list[i : i + 900]
                ph = ",".join("?" * len(chunk))
                try:
                    c_rows = conn.execute(
                        f"SELECT jid, full_name, phone_number FROM _ios_contacts WHERE jid IN ({ph})",
                        chunk,
                    ).fetchall()
                    for cr in c_rows:
                        contacts_map[cr["jid"]] = (cr["full_name"], cr["phone_number"])
                except sqlite3.OperationalError:
                    pass
                try:
                    arch_rows = conn.execute(
                        f"SELECT number, display_name FROM arch.contacts WHERE number IN ({ph})",
                        chunk,
                    ).fetchall()
                    for ar in arch_rows:
                        if ar["display_name"]:
                            contacts_map[ar["number"]] = (ar["display_name"], ar["number"])
                            contacts_map[f"{ar['number']}@s.whatsapp.net"] = (
                                ar["display_name"],
                                ar["number"],
                            )
                except sqlite3.OperationalError:
                    pass
                try:
                    push_rows = conn.execute(
                        f"SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME WHERE ZJID IN ({ph})",
                        chunk,
                    ).fetchall()
                    for pr in push_rows:
                        if pr["ZPUSHNAME"]:
                            if pr["ZJID"] not in contacts_map:
                                contacts_map[pr["ZJID"]] = (pr["ZPUSHNAME"], None)
                            bare_p = pr["ZJID"].split("@")[0]
                            if bare_p not in contacts_map:
                                contacts_map[bare_p] = (pr["ZPUSHNAME"], None)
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
                contacts_map[u_jid] = ("You", u_phone)
                contacts_map[u_phone] = ("You", u_phone)
                contacts_map[f"+{u_phone}"] = ("You", u_phone)
        except sqlite3.OperationalError:
            pass

        for r in service_rows:
            text_body, sys_ev = _build_ios_service_row(r, contacts_map)
            r["text_body"] = text_body
            if sys_ev is not None:
                r["system_event"] = sys_ev

    elif source_type == "android":
        p_map = _hydrate_android_service_participants(
            conn,
            [r["msg_id"] for r in service_rows],
            has_mcp,
            has_lid_dn,
            has_jid_server,
            has_jid_raw_string,
        )
        meta_map: dict[int, dict[str, str]] = {}
        m_ids = [r["msg_id"] for r in service_rows if r.get("msg_id")]
        if m_ids:
            for i in range(0, len(m_ids), 900):
                chunk = m_ids[i : i + 900]
                ph = ",".join("?" * len(chunk))
                try:
                    eph_rows = conn.execute(
                        f"SELECT message_row_id, setting_duration FROM message_ephemeral_setting WHERE message_row_id IN ({ph})",
                        chunk,
                    ).fetchall()
                    for er in eph_rows:
                        meta_map.setdefault(er[0], {})["setting_duration"] = str(er[1])
                except sqlite3.OperationalError:
                    pass
                try:
                    priv_rows = conn.execute(
                        f"SELECT message_row_id, verified_biz_name FROM message_system_initial_privacy_provider WHERE message_row_id IN ({ph}) AND verified_biz_name IS NOT NULL",
                        chunk,
                    ).fetchall()
                    for pr in priv_rows:
                        if pr[1]:
                            meta_map.setdefault(pr[0], {})["verified_biz_name"] = str(pr[1])
                except sqlite3.OperationalError:
                    pass
                try:
                    biz_rows = conn.execute(
                        f"SELECT message_row_id, privacy_message_type FROM message_system_business_state WHERE message_row_id IN ({ph}) AND privacy_message_type IS NOT NULL",
                        chunk,
                    ).fetchall()
                    for br in biz_rows:
                        meta_map.setdefault(br[0], {})["privacy_message_type"] = str(br[1])
                except sqlite3.OperationalError:
                    pass

        for r in service_rows:
            names = p_map.get(r["msg_id"], [])
            if not r.get("participant_names"):
                r["participant_names"] = names
            if not r.get("participant_name"):
                r["participant_name"] = format_participant_names(names) if names else ""
            if r.get("msg_id") in meta_map:
                r.setdefault("service_metadata", {}).update(meta_map[r["msg_id"]])
            act = r.get("service_action_type") or r.get("action_type")
            if r.get("chat_type") == "contact" and act == 1:
                r["media_type"] = "deleted"
                if r.get("from_me") == 1:
                    r["text_body"] = "You deleted this message"
                    r["system_event"] = {"key": "msg.deleted_you", "params": {}}
                else:
                    r["text_body"] = "This message was deleted"
                    r["system_event"] = {"key": "msg.deleted_other", "params": {}}
            else:
                text_body, sys_ev = _build_android_service_row(r)
                r["text_body"] = text_body
                if sys_ev is not None:
                    r["system_event"] = sys_ev
                if r.get("chat_type") == "contact" and r["text_body"] in (
                    "You deleted this message",
                    "This message was deleted",
                ):
                    r["media_type"] = "deleted"
