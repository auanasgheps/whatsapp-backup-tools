"""Platform-specific call outcome mappers and JID/schema resolvers."""

from __future__ import annotations

import contextlib
import re
import sqlite3

from ...db_cache import _ensure_jid_map_resolved
from ..sql_builder import _resolve_android_chat_row_ids


def _map_android_call_outcome(from_me: int, result_code: int, duration_sec: int) -> tuple[str, str]:
    """Return (call_type, outcome) for an Android call_log entry."""
    if duration_sec > 0:
        call_type = "outgoing" if from_me == 1 else "incoming"
        outcome = "answered"
        return call_type, outcome

    if from_me == 1:
        call_type = "outgoing"
        outcome = "declined" if result_code == 3 else "unanswered"
        return call_type, outcome

    call_type = "missed"
    if result_code == 3:
        outcome = "declined"
    elif result_code in (2, 5):
        outcome = "missed"
    else:
        outcome = "missed"
    return call_type, outcome


def _map_ios_call_outcome(from_me: int, outcome_code: int, duration_sec: int) -> tuple[str, str]:
    """Return (call_type, outcome) for an iOS ZWACDCALLEVENT entry."""
    if duration_sec > 0:
        call_type = "outgoing" if from_me == 1 else "incoming"
        outcome = "answered"
        return call_type, outcome

    if from_me == 1:
        call_type = "outgoing"
        if outcome_code == 1:
            outcome = "canceled"
        elif outcome_code == 3:
            outcome = "declined"
        else:
            outcome = "unanswered"
        return call_type, outcome

    call_type = "missed"
    if outcome_code == 3:
        outcome = "declined"
    elif outcome_code == 1:
        outcome = "canceled"
    elif outcome_code in (2, 4):
        outcome = "missed"
    else:
        outcome = "missed"
    return call_type, outcome


def _resolve_android_caller_info(
    row_dict: dict, contacts_map: dict[str, str]
) -> tuple[str, str, str]:
    """Resolve (raw_num, caller_phone, caller_name) for an Android call row."""
    raw_num = row_dict.get("caller_number") or ""
    caller_phone = f"+{raw_num}" if (raw_num and raw_num.isdigit()) else raw_num
    if bool(row_dict.get("is_group_call") == 1) and row_dict.get("chat_subject"):
        return raw_num, caller_phone, str(row_dict["chat_subject"])
    caller_name = contacts_map.get(raw_num, "")
    if not caller_name and row_dict.get("con_display_name"):
        caller_name = row_dict["con_display_name"]
    if not caller_name and row_dict.get("con_folder"):
        caller_name = re.sub(r"\s*\(\+?\d+\)$", "", row_dict["con_folder"]).strip()
    if not caller_name and row_dict.get("ldn_display_name"):
        ldn_n = str(row_dict["ldn_display_name"]).strip()
        if "∙" not in ldn_n and "\u2219" not in ldn_n:
            caller_name = ldn_n
    if not caller_name:
        caller_name = row_dict.get("chat_subject") or caller_phone or "Unknown"
    return raw_num, caller_phone, caller_name


def _resolve_ios_call_schema(call_conn: sqlite3.Connection) -> dict | None:
    """Inspect CoreData CallHistory.sqlite tables/columns and return schema metadata."""
    tables = {
        r[0]
        for r in call_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "ZWACDCALLEVENT" not in tables:
        return None

    cl_cols = {r[1] for r in call_conn.execute("PRAGMA table_info(ZWACDCALLEVENT)").fetchall()}
    agg_fk_col = (
        "Z1CALLEVENTS"
        if "Z1CALLEVENTS" in cl_cols
        else ("ZAGGREGATECALLEVENT" if "ZAGGREGATECALLEVENT" in cl_cols else None)
    )
    has_aggregate = agg_fk_col is not None and "ZWAAGGREGATECALLEVENT" in tables
    agg_cols = (
        {r[1] for r in call_conn.execute("PRAGMA table_info(ZWAAGGREGATECALLEVENT)").fetchall()}
        if has_aggregate
        else set()
    )
    has_missed_col = "ZMISSED" in agg_cols
    has_incoming_col = "ZINCOMING" in agg_cols
    has_video_col = "ZVIDEO" in agg_cols

    has_participants = "ZWACDCALLEVENTPARTICIPANT" in tables
    part_fk = None
    part_jid_col = None
    part_has_outcome = False
    if has_participants:
        part_cols = {
            r[1]
            for r in call_conn.execute("PRAGMA table_info(ZWACDCALLEVENTPARTICIPANT)").fetchall()
        }
        part_fk = (
            "Z1PARTICIPANTS"
            if "Z1PARTICIPANTS" in part_cols
            else ("ZCALLEVENT" if "ZCALLEVENT" in part_cols else None)
        )
        part_jid_col = (
            "ZJIDSTRING" if "ZJIDSTRING" in part_cols else ("ZJID" if "ZJID" in part_cols else None)
        )
        part_has_outcome = "ZOUTCOME" in part_cols

    return {
        "has_call_id": "ZCALLIDSTRING" in cl_cols,
        "has_group_jid": "ZGROUPJIDSTRING" in cl_cols,
        "has_duration": "ZDURATION" in cl_cols,
        "has_outcome": "ZOUTCOME" in cl_cols,
        "has_date": "ZDATE" in cl_cols,
        "has_creator": "ZGROUPCALLCREATORUSERJIDSTRING" in cl_cols,
        "agg_fk_col": agg_fk_col,
        "has_aggregate": has_aggregate,
        "has_missed_col": has_missed_col,
        "has_incoming_col": has_incoming_col,
        "has_video_col": has_video_col,
        "has_participants": has_participants,
        "part_fk": part_fk,
        "part_jid_col": part_jid_col,
        "part_has_outcome": part_has_outcome,
    }


def _fetch_ios_contacts_map(
    wa_conn: sqlite3.Connection, caller_jids: set[str]
) -> dict[str, tuple[str, str]]:
    """Batch-load resolved (full_name, phone_number) pairs from TEMP _ios_contacts."""
    if not caller_jids:
        return {}
    has_tbl = bool(
        wa_conn.execute(
            "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_ios_contacts'"
        ).fetchone()
    )
    if not has_tbl:
        return {}
    jid_list = sorted(caller_jids)
    resolved: dict[str, tuple[str, str]] = {}
    for i in range(0, len(jid_list), 900):
        chunk = jid_list[i : i + 900]
        ph = ",".join("?" * len(chunk))
        for r in wa_conn.execute(
            f"SELECT jid, full_name, phone_number FROM _ios_contacts WHERE jid IN ({ph})",
            chunk,
        ).fetchall():
            resolved[r[0]] = (r[1] or "", r[2] or "")
    return resolved


def _resolve_ios_chat_jids(wa_conn: sqlite3.Connection | None, chat_id: str) -> list[str]:
    """Resolve canonical JID and companion LID candidates for an iOS chat_id."""
    if not chat_id:
        return []
    target_jid = None
    ident_jid = None
    if wa_conn is not None and str(chat_id).isdigit():
        with contextlib.suppress(sqlite3.OperationalError):
            cs_cols = {
                r[1] for r in wa_conn.execute("PRAGMA table_info(ZWACHATSESSION)").fetchall()
            }
            ident_col = ", ZCONTACTIDENTIFIER" if "ZCONTACTIDENTIFIER" in cs_cols else ""
            csr = wa_conn.execute(
                f"SELECT ZCONTACTJID{ident_col} FROM ZWACHATSESSION WHERE Z_PK = ?",
                (int(chat_id),),
            ).fetchone()
            if csr:
                target_jid = csr[0]
                if len(csr) > 1 and csr[1]:
                    ident_jid = csr[1]

    candidates: set[str] = set()
    if target_jid:
        candidates.add(target_jid)
    if ident_jid:
        candidates.add(ident_jid)
    if not candidates and "@" in str(chat_id):
        candidates.add(str(chat_id))
    elif not candidates and str(chat_id).lstrip("+").isdigit():
        candidates.add(f"{str(chat_id).lstrip('+')}@s.whatsapp.net")

    if wa_conn is not None and candidates:
        for c_jid in list(candidates):
            with contextlib.suppress(sqlite3.OperationalError):
                clean_p = c_jid.split("@")[0]
                c_rows = wa_conn.execute(
                    "SELECT jid, phone_number FROM _ios_contacts WHERE jid = ? OR phone_number = ?",
                    (c_jid, clean_p),
                ).fetchall()
                for cr in c_rows:
                    if cr[0]:
                        candidates.add(cr[0])
                    if cr[1]:
                        candidates.add(f"{cr[1]}@s.whatsapp.net")
    return sorted(candidates)


def _resolve_android_call_targets(
    conn: sqlite3.Connection,
    arch_conn: sqlite3.Connection | None,
    chat_id: str,
    chat_type: str,
    row_ids_cache: dict[tuple[str, str], list[int]],
) -> tuple[set[int], set[int]]:
    """Return (contact_jid_row_ids, group_jid_row_ids) for an Android chat."""
    _ensure_jid_map_resolved(conn, arch_conn)
    row_ids = _resolve_android_chat_row_ids(conn, chat_id, chat_type, row_ids_cache)

    chat_cols = {r[1] for r in conn.execute("PRAGMA table_info(chat)").fetchall()}
    has_account_jid = "account_jid_row_id" in chat_cols

    if chat_type == "group":
        if not row_ids:
            return set(), set()
        ph = ",".join("?" * len(row_ids))
        g_rows = conn.execute(
            f"SELECT jid_row_id FROM chat WHERE _id IN ({ph}) AND jid_row_id IS NOT NULL",
            row_ids,
        ).fetchall()
        return set(), {int(r[0]) for r in g_rows if r[0] is not None}

    base_jid_ids: set[int] = set()
    if row_ids:
        ph = ",".join("?" * len(row_ids))
        acct_col = ", account_jid_row_id" if has_account_jid else ""
        c_rows = conn.execute(
            f"SELECT jid_row_id{acct_col} FROM chat WHERE _id IN ({ph})",
            row_ids,
        ).fetchall()
        for cr in c_rows:
            if cr[0] is not None:
                base_jid_ids.add(int(cr[0]))
            if has_account_jid and len(cr) > 1 and cr[1] is not None:
                base_jid_ids.add(int(cr[1]))

    clean_id = chat_id.split(":")[0] if ":" in chat_id else chat_id
    if clean_id and not row_ids:
        with contextlib.suppress(sqlite3.OperationalError):
            j_rows = conn.execute(
                "SELECT _id FROM jid WHERE user = ?",
                (clean_id,),
            ).fetchall()
            for jr in j_rows:
                if jr[0] is not None:
                    base_jid_ids.add(int(jr[0]))

    if not base_jid_ids:
        return set(), set()

    expanded = set(base_jid_ids)
    jid_list = list(base_jid_ids)
    ph = ",".join("?" * len(jid_list))
    with contextlib.suppress(sqlite3.OperationalError):
        jm_rows = conn.execute(
            f"""
            SELECT lid_row_id, jid_row_id
            FROM _jid_map_resolved
            WHERE lid_row_id IN ({ph}) OR jid_row_id IN ({ph})
            """,
            jid_list + jid_list,
        ).fetchall()
        for jm in jm_rows:
            if jm[0] is not None:
                expanded.add(int(jm[0]))
            if jm[1] is not None:
                expanded.add(int(jm[1]))
    return expanded, set()


def _resolve_preserved_call_jids(
    wa_conn: sqlite3.Connection | None,
    source_type: str,
    chat_id: str,
    chat_type: str,
    row_ids_cache: dict[tuple[str, str], list[int]],
) -> list[str]:
    """Resolve possible chat_jid strings used by preserved_calls for a chat."""
    candidates: set[str] = {str(chat_id)}
    if "@" not in str(chat_id):
        suffix = "@g.us" if chat_type == "group" else "@s.whatsapp.net"
        candidates.add(f"{chat_id}{suffix}")

    if wa_conn is None:
        return sorted(candidates)

    if source_type == "ios":
        candidates.update(_resolve_ios_chat_jids(wa_conn, chat_id))
    elif source_type == "android":
        row_ids = _resolve_android_chat_row_ids(wa_conn, chat_id, chat_type, row_ids_cache)
        if row_ids:
            ph = ",".join("?" * len(row_ids))
            with contextlib.suppress(sqlite3.OperationalError):
                j_rows = wa_conn.execute(
                    f"""
                    SELECT j.raw_string, j_real.raw_string
                    FROM chat c
                    LEFT JOIN jid j ON j._id = c.jid_row_id
                    LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = c.jid_row_id
                    LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id
                    WHERE c._id IN ({ph})
                    """,
                    row_ids,
                ).fetchall()
                for jr in j_rows:
                    if jr[0]:
                        candidates.add(str(jr[0]))
                    if jr[1]:
                        candidates.add(str(jr[1]))
    return sorted(candidates)


_CALL_LOG_JIDS_CACHE: dict[int, tuple[set[int], set[int]]] = {}


def _get_call_log_present_jids(conn: sqlite3.Connection) -> tuple[set[int], set[int]]:
    """Return cached (contact_jids, group_jids) present in call_log for fast pre-filtering."""
    conn_key = id(conn)
    cached = _CALL_LOG_JIDS_CACHE.get(conn_key)
    if cached is not None:
        return cached
    try:
        cl_cols = {r[1] for r in conn.execute("PRAGMA table_info(call_log)").fetchall()}
        if "jid_row_id" not in cl_cols:
            res: tuple[set[int], set[int]] = (set(), set())
            _CALL_LOG_JIDS_CACHE[conn_key] = res
            return res
        contact_jids = {
            int(r[0])
            for r in conn.execute(
                "SELECT DISTINCT jid_row_id FROM call_log WHERE jid_row_id IS NOT NULL"
            ).fetchall()
        }
        group_jids = set()
        if "group_jid_row_id" in cl_cols:
            group_jids = {
                int(r[0])
                for r in conn.execute(
                    "SELECT DISTINCT group_jid_row_id FROM call_log WHERE group_jid_row_id IS NOT NULL AND group_jid_row_id > 0"
                ).fetchall()
            }
        res = (contact_jids, group_jids)
        _CALL_LOG_JIDS_CACHE[conn_key] = res
        return res
    except sqlite3.OperationalError:
        return set(), set()
