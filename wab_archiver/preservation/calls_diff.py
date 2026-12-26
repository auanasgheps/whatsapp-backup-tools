"""Android and iOS call history diff extractors for message preservation."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from ._common import _load_archive_contacts_map


def diff_and_extract_android_calls(
    old_db_path: str, new_db_path: str, archive_db_path: str, logger: logging.Logger
) -> list[dict]:
    """
    Diff call logs between old_db and new_db for Android.
    Extracts call records present in old_db but absent from new_db.
    """
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    extracted_calls: list[dict] = []

    with contextlib.closing(sqlite3.connect(new_db_path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA cache_size = -32000")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("ATTACH DATABASE ? AS old_db", (old_db_path,))
        conn.execute("ATTACH DATABASE ? AS arch", (archive_db_path,))

        old_tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM old_db.sqlite_master WHERE type='table'"
            ).fetchall()
        }
        new_tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        arch_tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM arch.sqlite_master WHERE type='table'"
            ).fetchall()
        }

        if "call_log" not in old_tables:
            return []

        has_cur_call_log = "call_log" in new_tables
        has_p2 = "call_log_participant_v2" in old_tables
        has_arch_contacts = "contacts" in arch_tables
        has_jid = "jid" in old_tables

        cl_cols = {r[1] for r in conn.execute("PRAGMA old_db.table_info(call_log)").fetchall()}
        if "call_id" not in cl_cols:
            return []

        has_group = "group_jid_row_id" in cl_cols
        has_duration = "duration" in cl_cols
        has_video = "video_call" in cl_cols
        has_result = "call_result" in cl_cols
        has_bytes = "bytes_transferred" in cl_cols
        has_jid_row_id = "jid_row_id" in cl_cols
        has_from_me = "from_me" in cl_cols
        has_ts = "timestamp" in cl_cols

        jid_cols = (
            {r[1] for r in conn.execute("PRAGMA old_db.table_info(jid)").fetchall()}
            if has_jid
            else set()
        )
        has_jid_raw = "raw_string" in jid_cols
        has_jid_server = "server" in jid_cols

        if has_jid_raw and has_jid_server:
            caller_jid_sql = "COALESCE(j_caller.raw_string, CASE WHEN j_caller.server IS NOT NULL THEN j_caller.user || '@' || j_caller.server ELSE j_caller.user END)"
            grp_jid_sql = "COALESCE(j_grp.raw_string, CASE WHEN j_grp.server IS NOT NULL THEN j_grp.user || '@' || j_grp.server ELSE j_grp.user END)"
        elif has_jid_raw:
            caller_jid_sql = "COALESCE(j_caller.raw_string, j_caller.user)"
            grp_jid_sql = "COALESCE(j_grp.raw_string, j_grp.user)"
        elif has_jid_server:
            caller_jid_sql = "CASE WHEN j_caller.server IS NOT NULL THEN j_caller.user || '@' || j_caller.server ELSE j_caller.user END"
            grp_jid_sql = "CASE WHEN j_grp.server IS NOT NULL THEN j_grp.user || '@' || j_grp.server ELSE j_grp.user END"
        else:
            caller_jid_sql = "j_caller.user"
            grp_jid_sql = "j_grp.user"

        j_caller_join = (
            "LEFT JOIN old_db.jid j_caller ON j_caller._id = cl.jid_row_id"
            if (has_jid and has_jid_row_id)
            else "LEFT JOIN old_db.jid j_caller ON 0 = 1"
        )
        j_grp_join = (
            "LEFT JOIN old_db.jid j_grp ON j_grp._id = cl.group_jid_row_id"
            if (has_jid and has_group)
            else "LEFT JOIN old_db.jid j_grp ON 0 = 1"
        )
        con_join = (
            "LEFT JOIN arch.contacts con ON con.number = j_caller.user"
            if (has_arch_contacts and has_jid and has_jid_row_id)
            else ""
        )
        con_name_arm = (
            "NULLIF(con.display_name, ''),"
            if (has_arch_contacts and has_jid and has_jid_row_id)
            else ""
        )

        from_me_expr = "cl.from_me" if has_from_me else "0"
        ts_expr = "COALESCE(cl.timestamp, 0)" if has_ts else "0"
        dur_expr = "COALESCE(cl.duration, 0)" if has_duration else "0"
        video_expr = "COALESCE(cl.video_call, 0)" if has_video else "0"
        result_expr = "COALESCE(cl.call_result, 0)" if has_result else "0"
        bytes_expr = "cl.bytes_transferred" if has_bytes else "NULL"
        is_grp_expr = (
            "CASE WHEN cl.group_jid_row_id IS NOT NULL AND cl.group_jid_row_id > 0 THEN 1 ELSE 0 END"
            if has_group
            else "0"
        )

        chat_id_expr = (
            f"CASE WHEN {is_grp_expr} = 1 THEN COALESCE(j_grp.user, CAST(cl.group_jid_row_id AS TEXT)) ELSE COALESCE(j_caller.user, CAST(cl.jid_row_id AS TEXT)) END"
            if has_jid_row_id
            else "'call'"
        )
        chat_jid_expr = (
            f"CASE WHEN {is_grp_expr} = 1 THEN {grp_jid_sql} ELSE {caller_jid_sql} END"
            if has_jid_row_id
            else "NULL"
        )

        filter_clause = (
            "WHERE cl.call_id IS NOT NULL AND cl.call_id != '' AND NOT EXISTS (SELECT 1 FROM call_log cur_cl WHERE cur_cl.call_id = cl.call_id)"
            if has_cur_call_log
            else "WHERE cl.call_id IS NOT NULL AND cl.call_id != ''"
        )

        sql = f"""
            SELECT
                cl._id AS call_log_row_id,
                cl.call_id AS call_id,
                {chat_id_expr} AS chat_id,
                {chat_jid_expr} AS chat_jid,
                {caller_jid_sql} AS caller_jid,
                COALESCE(
                    {con_name_arm}
                    CASE WHEN j_caller.user IS NOT NULL THEN '+' || j_caller.user END,
                    ''
                ) AS caller_name,
                {from_me_expr} AS from_me,
                {ts_expr} AS timestamp_ms,
                {dur_expr} AS duration_seconds,
                {video_expr} AS is_video,
                {result_expr} AS call_result,
                {is_grp_expr} AS is_group_call,
                {bytes_expr} AS bytes_transferred
            FROM old_db.call_log cl
            {j_caller_join}
            {j_grp_join}
            {con_join}
            {filter_clause}
        """

        try:
            call_rows = conn.execute(sql).fetchall()
        except sqlite3.OperationalError as e:
            logger.warning(f"Call log diff query failed ({e}); skipping call preservation.")
            return []

        if not call_rows:
            return []

        participants_by_call: dict[int, list[dict]] = {}
        if has_p2:
            row_ids = [r["call_log_row_id"] for r in call_rows]
            for i in range(0, len(row_ids), 900):
                chunk = row_ids[i : i + 900]
                ph = ",".join("?" * len(chunk))
                p_sql = f"""
                    SELECT
                        p.call_log_row_id,
                        {caller_jid_sql.replace("j_caller", "j_part")} AS jid,
                        j_part.user AS phone,
                        p.call_result,
                        COALESCE(con_p.display_name, '') AS name
                    FROM old_db.call_log_participant_v2 p
                    LEFT JOIN old_db.jid j_part ON j_part._id = p.jid_row_id
                    LEFT JOIN arch.contacts con_p ON con_p.number = j_part.user
                    WHERE p.call_log_row_id IN ({ph})
                """
                with contextlib.suppress(sqlite3.OperationalError):
                    for pr in conn.execute(p_sql, chunk).fetchall():
                        cid = pr[0]
                        p_jid = pr[1] or (f"{pr[2]}@s.whatsapp.net" if pr[2] else "")
                        p_phone = f"+{pr[2]}" if pr[2] else ""
                        participants_by_call.setdefault(cid, []).append(
                            {
                                "jid": p_jid,
                                "phone": p_phone,
                                "name": pr[4] or "",
                                "call_result": int(pr[3] or 0),
                            }
                        )

        for r in call_rows:
            c_dict = dict(r)
            c_dict["preserved_at"] = now_iso
            c_dict["source_platform"] = "android"
            call_row_id = c_dict.pop("call_log_row_id", None)
            if call_row_id in participants_by_call:
                c_dict["participants"] = json.dumps(
                    participants_by_call[call_row_id],
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            else:
                c_dict["participants"] = None
            extracted_calls.append(c_dict)

    logger.debug(
        f"Android call diff completed: {len(extracted_calls)} call candidate(s) for preservation."
    )
    return extracted_calls


def extract_incremental_android_calls(
    conn: sqlite3.Connection,
    call_row_ids: list[int],
    output_root: str,
    logger: logging.Logger,
    pre_snapshotted_participants: dict[int, list[dict]],
) -> list[dict]:
    """Extract call_log rows being deleted during an incremental merge before removal."""
    if not call_row_ids:
        return []

    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "call_log" not in tables:
        return []

    cl_cols = {r[1] for r in conn.execute("PRAGMA table_info(call_log)").fetchall()}
    if "call_id" not in cl_cols:
        return []

    has_jid = "jid" in tables
    has_p2 = "call_log_participant_v2" in tables
    has_group = "group_jid_row_id" in cl_cols
    has_duration = "duration" in cl_cols
    has_video = "video_call" in cl_cols
    has_result = "call_result" in cl_cols
    has_bytes = "bytes_transferred" in cl_cols
    has_jid_row_id = "jid_row_id" in cl_cols
    has_from_me = "from_me" in cl_cols
    has_ts = "timestamp" in cl_cols

    jid_cols = (
        {r[1] for r in conn.execute("PRAGMA table_info(jid)").fetchall()} if has_jid else set()
    )
    has_jid_raw = "raw_string" in jid_cols
    has_jid_server = "server" in jid_cols

    if has_jid_raw and has_jid_server:
        caller_jid_sql = "COALESCE(j_caller.raw_string, CASE WHEN j_caller.server IS NOT NULL THEN j_caller.user || '@' || j_caller.server ELSE j_caller.user END)"
        grp_jid_sql = "COALESCE(j_grp.raw_string, CASE WHEN j_grp.server IS NOT NULL THEN j_grp.user || '@' || j_grp.server ELSE j_grp.user END)"
    elif has_jid_raw:
        caller_jid_sql = "COALESCE(j_caller.raw_string, j_caller.user)"
        grp_jid_sql = "COALESCE(j_grp.raw_string, j_grp.user)"
    elif has_jid_server:
        caller_jid_sql = "CASE WHEN j_caller.server IS NOT NULL THEN j_caller.user || '@' || j_caller.server ELSE j_caller.user END"
        grp_jid_sql = "CASE WHEN j_grp.server IS NOT NULL THEN j_grp.user || '@' || j_grp.server ELSE j_grp.user END"
    else:
        caller_jid_sql = "j_caller.user"
        grp_jid_sql = "j_grp.user"

    j_caller_join = (
        "LEFT JOIN jid j_caller ON j_caller._id = cl.jid_row_id"
        if (has_jid and has_jid_row_id)
        else "LEFT JOIN (SELECT NULL AS user, NULL AS server, NULL AS raw_string) j_caller ON 0"
    )
    j_grp_join = (
        "LEFT JOIN jid j_grp ON j_grp._id = cl.group_jid_row_id"
        if (has_jid and has_group)
        else "LEFT JOIN (SELECT NULL AS user, NULL AS server, NULL AS raw_string) j_grp ON 0"
    )
    is_grp_expr = (
        "CASE WHEN cl.group_jid_row_id IS NOT NULL AND cl.group_jid_row_id > 0 THEN 1 ELSE 0 END"
        if has_group
        else "0"
    )
    chat_id_expr = (
        f"CASE WHEN {is_grp_expr} = 1 THEN COALESCE(j_grp.user, CAST(cl.group_jid_row_id AS TEXT)) "
        f"ELSE COALESCE(j_caller.user, CAST(cl.jid_row_id AS TEXT)) END"
        if has_jid_row_id
        else "'call'"
    )
    chat_jid_expr = (
        f"CASE WHEN {is_grp_expr} = 1 THEN {grp_jid_sql} ELSE {caller_jid_sql} END"
        if has_jid_row_id
        else "NULL"
    )
    from_me_expr = "cl.from_me" if has_from_me else "0"
    ts_expr = "COALESCE(cl.timestamp, 0)" if has_ts else "0"
    dur_expr = "COALESCE(cl.duration, 0)" if has_duration else "0"
    video_expr = "COALESCE(cl.video_call, 0)" if has_video else "0"
    result_expr = "COALESCE(cl.call_result, 0)" if has_result else "0"
    bytes_expr = "cl.bytes_transferred" if has_bytes else "NULL"

    contacts_map = _load_archive_contacts_map(Path(output_root) / ".wa_media_archiver.db")
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    extracted_calls: list[dict] = []
    cur = conn.cursor()

    for i in range(0, len(call_row_ids), 500):
        chunk = call_row_ids[i : i + 500]
        ph = ", ".join("?" for _ in chunk)
        sql = f"""
            SELECT
                cl._id AS call_log_row_id,
                cl.call_id AS call_id,
                {chat_id_expr} AS chat_id,
                {chat_jid_expr} AS chat_jid,
                {caller_jid_sql} AS caller_jid,
                j_caller.user AS _caller_user,
                {from_me_expr} AS from_me,
                {ts_expr} AS timestamp_ms,
                {dur_expr} AS duration_seconds,
                {video_expr} AS is_video,
                {result_expr} AS call_result,
                {is_grp_expr} AS is_group_call,
                {bytes_expr} AS bytes_transferred
            FROM call_log cl
            {j_caller_join}
            {j_grp_join}
            WHERE cl._id IN ({ph})
              AND cl.call_id IS NOT NULL AND cl.call_id != ''
        """
        try:
            rows = cur.execute(sql, chunk).fetchall()
        except sqlite3.OperationalError as e:
            logger.warning(f"Incremental call extraction failed ({e}); skipping.")
            return []
        if not rows:
            continue

        cols = [d[0] for d in cur.description]
        live_participants: dict[int, list[dict]] = {}
        if has_p2:
            p_sql = f"""
                SELECT
                    p.call_log_row_id,
                    {caller_jid_sql.replace("j_caller", "j_part")} AS jid,
                    j_part.user AS phone,
                    p.call_result
                FROM call_log_participant_v2 p
                LEFT JOIN jid j_part ON j_part._id = p.jid_row_id
                WHERE p.call_log_row_id IN ({ph})
            """
            with contextlib.suppress(sqlite3.OperationalError):
                for cid, p_jid, p_user, p_res in cur.execute(p_sql, chunk).fetchall():
                    resolved_jid = p_jid or (f"{p_user}@s.whatsapp.net" if p_user else "")
                    resolved_phone = f"+{p_user}" if p_user else ""
                    resolved_name = contacts_map.get(str(p_user), "") if p_user else ""
                    live_participants.setdefault(int(cid), []).append(
                        {
                            "jid": resolved_jid,
                            "phone": resolved_phone,
                            "name": resolved_name,
                            "call_result": int(p_res or 0),
                        }
                    )

        for r in rows:
            c_dict = dict(zip(cols, r))
            call_row_id = int(c_dict.pop("call_log_row_id"))
            caller_user = c_dict.pop("_caller_user", None)
            caller_name = ""
            if caller_user:
                caller_name = contacts_map.get(str(caller_user)) or f"+{caller_user}"
            c_dict["caller_name"] = caller_name
            c_dict["preserved_at"] = now_iso
            c_dict["source_platform"] = "android"

            merged_parts: list[dict] = []
            seen_keys: set[tuple[str, str]] = set()
            for part in live_participants.get(call_row_id, []) + pre_snapshotted_participants.get(
                call_row_id, []
            ):
                p_key = (str(part.get("jid") or ""), str(part.get("phone") or ""))
                if p_key in seen_keys:
                    continue
                seen_keys.add(p_key)
                merged_parts.append(part)

            c_dict["participants"] = (
                json.dumps(merged_parts, ensure_ascii=False, separators=(",", ":"))
                if merged_parts
                else None
            )
            extracted_calls.append(c_dict)

    return extracted_calls


def diff_and_extract_ios_calls(
    old_db_path: str, new_db_path: str, archive_db_path: str, logger: logging.Logger
) -> list[dict]:
    """
    Diff call logs between old_db and new_db for iOS using CallHistory.sqlite.
    Extracts call records present in old_db but absent from new_db.
    """
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    extracted_calls: list[dict] = []

    old_dir = os.path.dirname(old_db_path)
    new_dir = os.path.dirname(new_db_path)
    old_call_rotated = os.path.join(old_dir, "CallHistory.sqlite.old")
    old_call_db = (
        old_call_rotated
        if (old_db_path.endswith(".old") and os.path.isfile(old_call_rotated))
        else os.path.join(old_dir, "CallHistory.sqlite")
    )
    new_call_db = os.path.join(new_dir, "CallHistory.sqlite")

    if not os.path.isfile(old_call_db) or not os.path.isfile(new_call_db):
        return []
    if os.path.abspath(old_call_db) == os.path.abspath(new_call_db):
        return []

    with contextlib.closing(sqlite3.connect(old_call_db)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "ZWACDCALLEVENT" not in tables:
            return []

        has_new_call_db = True
        conn.execute("ATTACH DATABASE ? AS new_call_db", (new_call_db,))

        has_arch = os.path.isfile(archive_db_path)
        if has_arch:
            conn.execute("ATTACH DATABASE ? AS arch", (archive_db_path,))

        cl_cols = {r[1] for r in conn.execute("PRAGMA table_info(ZWACDCALLEVENT)").fetchall()}
        has_call_id = "ZCALLIDSTRING" in cl_cols
        has_group_jid = "ZGROUPJIDSTRING" in cl_cols
        has_duration = "ZDURATION" in cl_cols
        has_outcome = "ZOUTCOME" in cl_cols
        has_date = "ZDATE" in cl_cols
        has_bytes_rec = "ZBYTESRECEIVED" in cl_cols
        has_bytes_sent = "ZBYTESSENT" in cl_cols
        has_aggregate = "ZAGGREGATECALLEVENT" in cl_cols and "ZWAAGGREGATECALLEVENT" in tables
        has_participants = "ZWACDCALLEVENTPARTICIPANT" in tables

        call_id_expr = (
            "COALESCE(NULLIF(cl.ZCALLIDSTRING, ''), 'call_' || cl.Z_PK)"
            if has_call_id
            else "('call_' || cl.Z_PK)"
        )
        group_jid_expr = "cl.ZGROUPJIDSTRING" if has_group_jid else "NULL"
        dur_expr = "COALESCE(cl.ZDURATION, 0)" if has_duration else "0"
        outcome_expr = "COALESCE(cl.ZOUTCOME, 0)" if has_outcome else "0"
        ts_expr = "CAST((cl.ZDATE + 978307200) * 1000 AS INTEGER)" if has_date else "0"

        if has_bytes_rec and has_bytes_sent:
            bytes_expr = "COALESCE(cl.ZBYTESRECEIVED, 0) + COALESCE(cl.ZBYTESSENT, 0)"
        elif has_bytes_rec:
            bytes_expr = "COALESCE(cl.ZBYTESRECEIVED, 0)"
        else:
            bytes_expr = "NULL"

        agg_join = (
            "LEFT JOIN ZWAAGGREGATECALLEVENT agg ON agg.Z_PK = cl.ZAGGREGATECALLEVENT"
            if has_aggregate
            else ""
        )
        video_expr = "COALESCE(agg.ZVIDEO, 0)" if has_aggregate else "0"
        from_me_expr = "CASE WHEN agg.ZINCOMING = 0 THEN 1 ELSE 0 END" if has_aggregate else "0"

        filter_clause = ""
        if has_new_call_db:
            new_tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM new_call_db.sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "ZWACDCALLEVENT" in new_tables:
                if has_call_id:
                    filter_clause = "WHERE NOT EXISTS (SELECT 1 FROM new_call_db.ZWACDCALLEVENT cur WHERE cur.ZCALLIDSTRING = cl.ZCALLIDSTRING)"
                else:
                    filter_clause = "WHERE NOT EXISTS (SELECT 1 FROM new_call_db.ZWACDCALLEVENT cur WHERE cur.ZDATE = cl.ZDATE AND cur.ZDURATION = cl.ZDURATION)"

        sql = f"""
            SELECT
                cl.Z_PK AS call_pk,
                {call_id_expr} AS call_id,
                {group_jid_expr} AS group_jid,
                {ts_expr} AS timestamp_ms,
                {dur_expr} AS duration_seconds,
                {video_expr} AS is_video,
                {outcome_expr} AS call_result,
                {from_me_expr} AS from_me,
                {bytes_expr} AS bytes_transferred
            FROM ZWACDCALLEVENT cl
            {agg_join}
            {filter_clause}
        """
        try:
            call_rows = conn.execute(sql).fetchall()
        except sqlite3.OperationalError as e:
            logger.warning(f"iOS CallHistory diff query failed ({e}); skipping call preservation.")
            return []

        if not call_rows:
            return []

        participants_by_call: dict[int, list[dict]] = {}
        if has_participants:
            call_pks = [r["call_pk"] for r in call_rows]
            for i in range(0, len(call_pks), 900):
                chunk = call_pks[i : i + 900]
                ph = ",".join("?" * len(chunk))
                p_sql = f"""
                    SELECT p.Z1PARTICIPANTS, p.ZJIDSTRING, COALESCE(p.ZOUTCOME, 0)
                    FROM ZWACDCALLEVENTPARTICIPANT p
                    WHERE p.Z1PARTICIPANTS IN ({ph})
                """
                with contextlib.suppress(sqlite3.OperationalError):
                    for pr in conn.execute(p_sql, chunk).fetchall():
                        cid = pr[0]
                        p_jid = pr[1] or ""
                        p_phone = f"+{p_jid.split('@')[0]}" if "@" in p_jid else ""
                        participants_by_call.setdefault(cid, []).append(
                            {
                                "jid": p_jid,
                                "phone": p_phone,
                                "name": "",
                                "call_result": int(pr[2] or 0),
                            }
                        )

        for r in call_rows:
            c_dict = dict(r)
            c_dict["preserved_at"] = now_iso
            c_dict["source_platform"] = "ios"
            call_pk = c_dict.pop("call_pk", None)
            group_jid = c_dict.pop("group_jid", None)
            is_group = 1 if (group_jid and group_jid != "") else 0
            c_dict["is_group_call"] = is_group

            parts = participants_by_call.get(call_pk, [])
            if is_group:
                c_dict["chat_id"] = group_jid.split("@")[0] if group_jid else "call"
                c_dict["chat_jid"] = group_jid
                c_dict["caller_jid"] = parts[0]["jid"] if parts else None
                c_dict["caller_name"] = parts[0]["name"] if parts else None
            else:
                first_part = parts[0] if parts else None
                caller_jid = first_part["jid"] if first_part else None
                c_dict["caller_jid"] = caller_jid
                c_dict["caller_name"] = first_part["name"] if first_part else ""
                c_dict["chat_id"] = (
                    caller_jid.split("@")[0] if (caller_jid and "@" in caller_jid) else "call"
                )
                c_dict["chat_jid"] = caller_jid

            c_dict["participants"] = (
                json.dumps(parts, ensure_ascii=False, separators=(",", ":")) if parts else None
            )
            extracted_calls.append(c_dict)

    logger.debug(
        f"iOS call diff completed: {len(extracted_calls)} call candidate(s) for preservation."
    )
    return extracted_calls
