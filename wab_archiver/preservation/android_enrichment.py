"""Post-extraction enrichment helpers for Android preserved messages (polls, reactions, pins, rosters)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ._common import _load_archive_contacts_map
from .hydration import (
    hydrate_android_link_previews,
    hydrate_android_mentions_for_preservation,
)


@dataclass(slots=True)
class AndroidEnrichmentContext:
    """Schema flags and metadata needed to enrich extracted Android preservation rows."""

    old_tables: set[str]
    archive_db_path: str
    sender_jid_sql: str
    has_add_on: bool
    has_poll_option: bool
    has_pin: bool
    has_cur_revoked: bool
    has_arch_contacts: bool
    has_message_text: bool
    has_message_thumbnail: bool
    has_group_participants: bool


def _hydrate_android_polls(
    conn: sqlite3.Connection,
    extracted_rows: list[dict],
    tables: set[str],
    db_prefix: str,
) -> None:
    """Hydrate interactive poll options, vote totals, and selectable count onto extracted rows."""
    if "message_poll_option" not in tables or not extracted_rows:
        return
    poll_rows = [r for r in extracted_rows if r.get("media_type") == "poll"]
    if not poll_rows:
        return

    poll_msg_ids = [r["msg_id"] for r in poll_rows]
    has_poll = "message_poll" in tables
    has_add_on_votes = (
        "message_add_on_poll_vote_selected_option" in tables and "message_add_on" in tables
    )

    for i in range(0, len(poll_msg_ids), 900):
        chunk = poll_msg_ids[i : i + 900]
        ph = ",".join("?" * len(chunk))
        opt_sql = f"""
            SELECT _id, message_row_id, option_name, COALESCE(vote_total, 0) AS votes
            FROM {db_prefix}message_poll_option
            WHERE message_row_id IN ({ph})
            ORDER BY message_row_id, _id ASC
        """
        opts_by_msg: dict[int, list[dict]] = {}
        opt_ids: list[int] = []
        with contextlib.suppress(sqlite3.OperationalError):
            for opt_r in conn.execute(opt_sql, chunk).fetchall():
                opt_ids.append(opt_r[0])
                opts_by_msg.setdefault(opt_r[1], []).append(
                    {
                        "id": opt_r[0],
                        "name": opt_r[2] or "",
                        "votes": int(opt_r[3] or 0),
                    }
                )

        addon_votes_by_opt: dict[int, int] = {}
        if has_add_on_votes and opt_ids:
            for j in range(0, len(opt_ids), 900):
                opt_chunk = opt_ids[j : j + 900]
                opt_ph = ",".join("?" * len(opt_chunk))
                with contextlib.suppress(sqlite3.OperationalError):
                    v_rows = conn.execute(
                        f"""
                        SELECT ps.message_poll_option_id, COUNT(DISTINCT ps.message_add_on_row_id)
                        FROM {db_prefix}message_add_on_poll_vote_selected_option ps
                        WHERE ps.message_poll_option_id IN ({opt_ph})
                        GROUP BY ps.message_poll_option_id
                        """,
                        opt_chunk,
                    ).fetchall()
                    for vr in v_rows:
                        addon_votes_by_opt[vr[0]] = vr[1]

        poll_meta: dict[int, int] = {}
        if has_poll:
            p_sql = f"""
                SELECT message_row_id, selectable_options_count
                FROM {db_prefix}message_poll
                WHERE message_row_id IN ({ph})
            """
            with contextlib.suppress(sqlite3.OperationalError):
                for p_r in conn.execute(p_sql, chunk).fetchall():
                    poll_meta[p_r[0]] = int(p_r[1] or 1)

        for r in poll_rows:
            mid = r["msg_id"]
            if mid in opts_by_msg:
                options = opts_by_msg[mid]
                for o in options:
                    o["votes"] = max(o["votes"], addon_votes_by_opt.get(o["id"], 0))
                total_votes = sum(o["votes"] for o in options)
                sel_count = poll_meta.get(mid, 1)
                poll_payload = {
                    "selectable_options_count": sel_count,
                    "options": [{"name": o["name"], "votes": o["votes"]} for o in options],
                    "total_votes": total_votes,
                }
                r["poll_data"] = json.dumps(poll_payload, ensure_ascii=False, separators=(",", ":"))


def _merge_service_metadata(row: dict, patch: dict) -> None:
    """Merge key/value entries into a row's JSON-serialized service_metadata dict."""
    existing: dict = {}
    raw = row.get("service_metadata")
    if raw:
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(parsed, dict):
                existing = parsed
        except (ValueError, TypeError):
            existing = {}
    existing.update(patch)
    row["service_metadata"] = json.dumps(existing, ensure_ascii=False, separators=(",", ":"))


def _hydrate_android_sticker_audio(
    conn: sqlite3.Connection,
    extracted_rows: list[dict],
    tables: set[str],
    db_prefix: str,
    archive_db_path: str | Path,
) -> None:
    """Attach sticker_audio_media metadata into service_metadata['sticker_audio'] for sticker rows."""
    if "sticker_audio_media" not in tables or not extracted_rows:
        return
    sticker_rows = [r for r in extracted_rows if r.get("media_type") == "sticker"]
    if not sticker_rows:
        return

    sticker_mids = [r["msg_id"] for r in sticker_rows]
    sa_by_mid: dict[int, tuple[str, int, str]] = {}
    for i in range(0, len(sticker_mids), 900):
        chunk = sticker_mids[i : i + 900]
        ph = ",".join("?" * len(chunk))
        sql = f"""
            SELECT message_row_id, file_path, duration_seconds, mimetype
            FROM {db_prefix}sticker_audio_media
            WHERE message_row_id IN ({ph})
        """
        with contextlib.suppress(sqlite3.OperationalError):
            for mid, fpath, dur, mime in conn.execute(sql, chunk).fetchall():
                if fpath:
                    sa_by_mid[int(mid)] = (
                        str(fpath),
                        int(dur or 0),
                        str(mime or "audio/ogg; codecs=opus"),
                    )

    if not sa_by_mid:
        return

    path_to_archive: dict[str, str] = {}
    arch_p = Path(archive_db_path)
    orig_paths = sorted({v[0] for v in sa_by_mid.values() if v[0]})
    if orig_paths and arch_p.is_file():
        with contextlib.closing(sqlite3.connect(f"file:{arch_p}?mode=ro", uri=True)) as ac_conn:
            for i in range(0, len(orig_paths), 900):
                chunk = orig_paths[i : i + 900]
                ph = ",".join("?" * len(chunk))
                with contextlib.suppress(sqlite3.OperationalError):
                    for op, ap in ac_conn.execute(
                        f"SELECT original_path, archive_path FROM archive_copies WHERE original_path IN ({ph})",
                        chunk,
                    ).fetchall():
                        path_to_archive.setdefault(op, ap)

    for row in sticker_rows:
        sa = sa_by_mid.get(row["msg_id"])
        if sa is None:
            continue
        orig_path, duration, mime = sa
        resolved_path = path_to_archive.get(orig_path) or orig_path
        payload: dict[str, object] = {
            "path": resolved_path,
            "original_path": orig_path,
            "mime": mime,
        }
        if duration > 0:
            payload["duration"] = duration
        _merge_service_metadata(row, {"sticker_audio": payload})


def enrich_android_extracted_rows(
    conn: sqlite3.Connection,
    extracted_rows: list[dict],
    ctx: AndroidEnrichmentContext,
) -> None:
    """Hydrate reactions, polls, pins, admin revokes, system actions, link previews, mentions, and rosters."""
    old_tables = ctx.old_tables
    archive_db_path = ctx.archive_db_path
    sender_jid_sql = ctx.sender_jid_sql
    has_add_on = ctx.has_add_on
    has_poll_option = ctx.has_poll_option
    has_pin = ctx.has_pin
    has_cur_revoked = ctx.has_cur_revoked
    has_arch_contacts = ctx.has_arch_contacts
    has_message_text = ctx.has_message_text
    has_message_thumbnail = ctx.has_message_thumbnail
    has_group_participants = ctx.has_group_participants

    # 3. Hydrate reactions from old_db if available
    if has_add_on and extracted_rows:
        msg_ids = [r["msg_id"] for r in extracted_rows]
        chunk_size_rx = 900
        all_rx_map: dict[int, str] = {}
        for i in range(0, len(msg_ids), chunk_size_rx):
            chunk = msg_ids[i : i + chunk_size_rx]
            ph = ",".join("?" * len(chunk))
            rx_sql = f"""
                SELECT ao.parent_message_row_id AS msg_id,
                       GROUP_CONCAT(r.reaction) AS reactions
                FROM old_db.message_add_on ao
                JOIN old_db.message_add_on_reaction r ON r.message_add_on_row_id = ao._id
                WHERE ao.parent_message_row_id IN ({ph})
                GROUP BY ao.parent_message_row_id
            """
            with contextlib.suppress(sqlite3.OperationalError):
                all_rx_map.update(dict(conn.execute(rx_sql, chunk).fetchall()))

        if all_rx_map:
            for row in extracted_rows:
                if row["msg_id"] in all_rx_map:
                    row["reactions"] = all_rx_map[row["msg_id"]]

    # 4. Hydrate interactive poll options and vote counts
    if has_poll_option and extracted_rows:
        _hydrate_android_polls(conn, extracted_rows, old_tables, "old_db.")

    # 5. Hydrate pinned status and expiry
    if has_pin and has_add_on and extracted_rows:
        old_ao_cols = {
            r[1] for r in conn.execute("PRAGMA old_db.table_info(message_add_on)").fetchall()
        }
        exp_col = "ao.expiry_timestamp" if "expiry_timestamp" in old_ao_cols else "NULL"
        rows_by_mid: dict[int, list[dict]] = {}
        for r in extracted_rows:
            rows_by_mid.setdefault(r["msg_id"], []).append(r)
        seen_pin_mids: set[int] = set()
        msg_ids = list(rows_by_mid.keys())
        for i in range(0, len(msg_ids), 900):
            chunk = msg_ids[i : i + 900]
            ph = ",".join("?" * len(chunk))
            pin_sql = f"""
                SELECT ao.parent_message_row_id, pic.pin_in_chat_state, {exp_col}
                FROM old_db.message_add_on ao
                JOIN old_db.message_add_on_pin_in_chat pic ON pic.message_add_on_row_id = ao._id
                WHERE ao.parent_message_row_id IN ({ph})
                  AND ao.message_add_on_type = 79
                ORDER BY ao._id DESC
            """
            with contextlib.suppress(sqlite3.OperationalError):
                for pr in conn.execute(pin_sql, chunk).fetchall():
                    mid, pin_state, exp_ts = pr[0], pr[1], pr[2]
                    if mid in seen_pin_mids:
                        continue
                    seen_pin_mids.add(mid)
                    for r in rows_by_mid.get(mid, ()):
                        r["is_pinned"] = 1 if pin_state == 1 else 0
                        r["pin_expiry_ts"] = exp_ts

    # 6. Hydrate admin revocation metadata
    if has_cur_revoked and extracted_rows:
        admin_revoked_rows = [
            r for r in extracted_rows if r.get("preservation_reason") == "revoked_by_admin"
        ]
        for r in admin_revoked_rows:
            with contextlib.suppress(sqlite3.OperationalError):
                rev_info = conn.execute(
                    """
                    SELECT mr.admin_jid_row_id, mr.revoke_timestamp,
                           COALESCE(j.raw_string, j.user || '@' || j.server, j.user) AS admin_jid,
                           j.user AS admin_phone
                    FROM message_revoked mr
                    JOIN message cur ON cur._id = mr.message_row_id
                    LEFT JOIN jid j ON j._id = mr.admin_jid_row_id
                    WHERE cur.key_id = ?
                    LIMIT 1
                """,
                    (r["stanza_id"],),
                ).fetchone()
                if rev_info:
                    admin_jid = rev_info[2]
                    admin_phone = rev_info[3]
                    admin_name = ""
                    if has_arch_contacts and admin_phone:
                        c_match = conn.execute(
                            "SELECT display_name FROM arch.contacts WHERE number = ?",
                            (admin_phone,),
                        ).fetchone()
                        if c_match and c_match[0]:
                            admin_name = c_match[0]
                    if not admin_name and admin_phone:
                        admin_name = f"+{admin_phone}"

                    meta_dict = {
                        "revoked_by": "admin",
                        "admin_jid": admin_jid,
                        "admin_name": admin_name,
                        "revoke_timestamp": rev_info[1],
                    }
                    r["service_metadata"] = json.dumps(
                        meta_dict, ensure_ascii=False, separators=(",", ":")
                    )

    # 7. Hydrate system action metadata
    system_rows = [
        r
        for r in extracted_rows
        if r.get("media_type") == "service" or r.get("action_type") is not None
    ]
    for r in system_rows:
        if not r.get("service_metadata") and r.get("action_type") is not None:
            meta_dict = {
                "action_type": r.get("action_type"),
                "participant_name": r.get("participant_name") or "",
            }
            r["service_metadata"] = json.dumps(meta_dict, ensure_ascii=False, separators=(",", ":"))

    # Hydrate link preview metadata and thumbnail from old_db.message_text / message_thumbnail
    hydrate_android_link_previews(
        conn,
        extracted_rows,
        "old_db.",
        has_message_text,
        has_message_thumbnail,
    )
    _hydrate_android_sticker_audio(conn, extracted_rows, old_tables, "old_db.", archive_db_path)
    hydrate_android_mentions_for_preservation(
        conn,
        extracted_rows,
        "old_db.",
        _load_archive_contacts_map(archive_db_path),
    )

    # 8. Hydrate deleted group member roster
    if has_group_participants and extracted_rows:
        group_chat_jids: dict[str, int] = {}
        for r in extracted_rows:
            if (
                r.get("chat_type") == "group"
                and r.get("_chat_group_jid_id")
                and r.get("preservation_reason") == "chat_deleted"
            ):
                group_chat_jids[r["chat_id"]] = r["_chat_group_jid_id"]

        for cid, gjid_id in group_chat_jids.items():
            members = []
            if "group_participant_user" in old_tables:
                gpu_cols = {
                    c[1]
                    for c in conn.execute(
                        "PRAGMA old_db.table_info(group_participant_user)"
                    ).fetchall()
                }
                rank_expr = "gpu.rank" if "rank" in gpu_cols else "0"
                gpu_sql = f"""
                    SELECT {sender_jid_sql.replace("j2.", "j_part.").replace("j.", "j_part.")} AS jid,
                           j_part.user,
                           {rank_expr} AS rank,
                           COALESCE(con_p.display_name, '') AS name
                    FROM old_db.group_participant_user gpu
                    JOIN old_db.jid j_part ON j_part._id = gpu.user_jid_row_id
                    LEFT JOIN arch.contacts con_p ON con_p.number = j_part.user
                    WHERE gpu.group_jid_row_id = ?
                """
                with contextlib.suppress(sqlite3.OperationalError):
                    for m_row in conn.execute(gpu_sql, (gjid_id,)).fetchall():
                        p_jid = m_row[0] or (f"{m_row[1]}@s.whatsapp.net" if m_row[1] else "")
                        p_phone = f"+{m_row[1]}" if m_row[1] else ""
                        members.append(
                            {
                                "jid": p_jid,
                                "phone": p_phone,
                                "name": m_row[3] or "",
                                "rank": int(m_row[2] or 0),
                            }
                        )
            elif "group_participants" in old_tables:
                gp_cols = {
                    c[1]
                    for c in conn.execute("PRAGMA old_db.table_info(group_participants)").fetchall()
                }
                admin_expr = "gp.admin" if "admin" in gp_cols else "0"
                gjid_col = "gp.gjid" if "gjid" in gp_cols else "gp.group_jid_row_id"
                gp_sql = f"""
                    SELECT {sender_jid_sql.replace("j2.", "j_part.").replace("j.", "j_part.")} AS jid,
                           j_part.user,
                           {admin_expr} AS rank,
                           COALESCE(con_p.display_name, '') AS name
                    FROM old_db.group_participants gp
                    JOIN old_db.jid j_part ON j_part._id = gp.jid_row_id
                    LEFT JOIN arch.contacts con_p ON con_p.number = j_part.user
                    WHERE {gjid_col} = ?
                """
                with contextlib.suppress(sqlite3.OperationalError):
                    for m_row in conn.execute(gp_sql, (gjid_id,)).fetchall():
                        p_jid = m_row[0] or (f"{m_row[1]}@s.whatsapp.net" if m_row[1] else "")
                        p_phone = f"+{m_row[1]}" if m_row[1] else ""
                        members.append(
                            {
                                "jid": p_jid,
                                "phone": p_phone,
                                "name": m_row[3] or "",
                                "rank": int(m_row[2] or 0),
                            }
                        )
            if members:
                members_json = json.dumps(members, ensure_ascii=False, separators=(",", ":"))
                for r in extracted_rows:
                    if r.get("chat_id") == cid:
                        r["_chat_members_json"] = members_json
