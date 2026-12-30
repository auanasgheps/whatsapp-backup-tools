"""Read-only live-chat discovery and Strict Prepend Gate for Phase 2 export merging."""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from shared import db, source_detection

from .identity import normalize_name, normalize_phone_digits

PREPEND_GAP_MS = 24 * 60 * 60 * 1000  # 24 hours
_APPLE_EPOCH_OFFSET_S = 978_307_200
_SQL_CHUNK_SIZE = 500


@dataclass(frozen=True)
class LiveChatCandidate:
    """Read-only snapshot of an existing Android/iOS live chat in an archive."""

    platform: str  # "android" | "ios"
    chat_id: str
    chat_type: str  # "contact" | "group"
    chat_jid: str | None
    display_name: str
    folder_root: str
    live_min_ts: int
    live_max_ts: int
    live_msg_count: int


def _open_readonly(db_path: str) -> sqlite3.Connection:
    """Open a SQLite database strictly read-only via URI mode."""
    abs_path = Path(db_path).resolve().as_posix()
    uri = f"file:{quote(abs_path, safe='/:')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table_name})")}


def _canonical_digits(raw: str | None) -> str:
    digits = normalize_phone_digits(raw or "")
    if digits.startswith("00") and len(digits) > 4:
        return digits[2:]
    return digits


def _extract_jid_phone(jid: str | None) -> str | None:
    if not jid or "@s.whatsapp.net" not in jid:
        return None
    user = jid.split("@", 1)[0].split(":", 1)[0].split(".", 1)[0]
    digits = _canonical_digits(user)
    return digits if len(digits) >= 7 else None


def _load_archive_metadata(
    output_root: str,
) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
    """Load read-only (contacts, groups) lookups from .wa_media_archiver.db if present."""
    contacts: dict[str, tuple[str, str]] = {}
    groups: dict[str, tuple[str, str]] = {}
    arc_path = os.path.join(output_root, ".wa_media_archiver.db")
    if not os.path.isfile(arc_path):
        return contacts, groups

    conn = _open_readonly(arc_path)
    try:
        if _table_exists(conn, "contacts"):
            for r in conn.execute("SELECT number, folder, display_name FROM contacts"):
                num = str(r["number"] or "").strip()
                folder = str(r["folder"] or "").strip()
                disp = str(r["display_name"] or "").strip()
                if num:
                    contacts[num] = (folder, disp)
                    canon = _canonical_digits(num)
                    if canon and canon not in contacts:
                        contacts[canon] = (folder, disp)
        if _table_exists(conn, "groups"):
            for r in conn.execute("SELECT chat_row_id, folder, subject FROM groups"):
                gid = str(r["chat_row_id"] or "").strip()
                folder = str(r["folder"] or "").strip()
                subj = str(r["subject"] or "").strip()
                if gid:
                    groups[gid] = (folder, subj)
    finally:
        conn.close()
    return contacts, groups


def _load_android_candidates(
    db_path: str,
    archive_contacts: dict[str, tuple[str, str]],
    archive_groups: dict[str, tuple[str, str]],
) -> list[LiveChatCandidate]:
    conn = _open_readonly(db_path)
    try:
        if not (
            _table_exists(conn, "chat")
            and _table_exists(conn, "jid")
            and _table_exists(conn, "message")
        ):
            return []

        jid_cols = _table_columns(conn, "jid")
        has_server = "server" in jid_cols
        has_raw = "raw_string" in jid_cols
        has_jid_map = _table_exists(conn, "jid_map")

        server_expr = "j.server" if has_server else "NULL"
        raw_expr = "j.raw_string" if has_raw else "NULL"
        j_phone_join = (
            "LEFT JOIN jid_map jm ON jm.lid_row_id = c.jid_row_id "
            "LEFT JOIN jid j_phone ON j_phone._id = jm.jid_row_id"
            if has_jid_map
            else "LEFT JOIN jid j_phone ON 0 = 1"
        )
        phone_user_expr = "j_phone.user" if has_jid_map else "NULL"
        phone_server_expr = "j_phone.server" if (has_jid_map and has_server) else "NULL"
        phone_raw_expr = "j_phone.raw_string" if (has_jid_map and has_raw) else "NULL"

        rows = conn.execute(
            f"""
            SELECT
                c._id AS chat_row_id,
                c.subject AS subject,
                j.user AS jid_user,
                {server_expr} AS jid_server,
                {raw_expr} AS jid_raw,
                {phone_user_expr} AS phone_user,
                {phone_server_expr} AS phone_server,
                {phone_raw_expr} AS phone_raw,
                MIN(m.timestamp) AS min_ts,
                MAX(m.timestamp) AS max_ts,
                COUNT(m._id) AS msg_count
            FROM chat c
            JOIN jid j ON j._id = c.jid_row_id
            {j_phone_join}
            JOIN message m ON m.chat_row_id = c._id AND m.timestamp > 0
            GROUP BY c._id
            """
        ).fetchall()

        # Aggregate timestamp bounds per canonical (chat_id, chat_type) so contacts
        # spanning both @lid and @s.whatsapp.net rows keep true global min/max bounds.
        merged: dict[tuple[str, str], LiveChatCandidate] = {}
        for r in rows:
            msg_count = int(r["msg_count"] or 0)
            min_ts = int(r["min_ts"] or 0)
            max_ts = int(r["max_ts"] or 0)
            if msg_count <= 0 or min_ts <= 0:
                continue

            j_server = str(r["jid_server"] or "")
            j_raw = str(r["jid_raw"] or "")
            j_user = str(r["jid_user"] or "")
            p_user = str(r["phone_user"] or "")
            p_server = str(r["phone_server"] or "")
            p_raw = str(r["phone_raw"] or "")
            subj = str(r["subject"] or "").strip()

            is_group = j_server == "g.us" or j_raw.endswith("@g.us")
            if is_group:
                chat_id = str(r["chat_row_id"])
                chat_type = "group"
                chat_jid = j_raw or (f"{j_user}@{j_server}" if j_user and j_server else None)
                grp_folder, grp_subj = archive_groups.get(chat_id, ("", ""))
                display_name = subj or grp_subj or f"Unknown Group ({chat_id})"
                folder_name = (
                    grp_folder or db.sanitize_filename(display_name) or f"Unknown Group ({chat_id})"
                )
                folder_root = f"Groups/{folder_name}"
            else:
                if j_server == "broadcast" or j_raw.endswith("@broadcast"):
                    continue
                if j_server == "newsletter" or j_raw.endswith("@newsletter"):
                    continue
                chat_id = p_user or j_user or str(r["chat_row_id"])
                chat_type = "contact"
                if p_raw:
                    chat_jid = p_raw
                elif p_user and p_server:
                    chat_jid = f"{p_user}@{p_server}"
                elif j_raw:
                    chat_jid = j_raw
                elif j_user and j_server:
                    chat_jid = f"{j_user}@{j_server}"
                else:
                    chat_jid = None
                canon_id = _canonical_digits(chat_id)
                con_folder, con_disp = archive_contacts.get(
                    chat_id, archive_contacts.get(canon_id, ("", ""))
                )
                display_name = (
                    con_disp or subj or (db.format_phone(chat_id) if canon_id else chat_id)
                )
                folder_name = con_folder or db.build_contact_folder_name(con_disp or subj, chat_id)
                folder_root = f"Contacts/{folder_name}"

            key = (chat_id, chat_type)
            prev = merged.get(key)
            if prev is None:
                merged[key] = LiveChatCandidate(
                    platform="android",
                    chat_id=chat_id,
                    chat_type=chat_type,
                    chat_jid=chat_jid,
                    display_name=display_name,
                    folder_root=folder_root,
                    live_min_ts=min_ts,
                    live_max_ts=max_ts,
                    live_msg_count=msg_count,
                )
            else:
                merged[key] = LiveChatCandidate(
                    platform=prev.platform,
                    chat_id=prev.chat_id,
                    chat_type=prev.chat_type,
                    chat_jid=prev.chat_jid or chat_jid,
                    display_name=prev.display_name,
                    folder_root=prev.folder_root,
                    live_min_ts=min(prev.live_min_ts, min_ts),
                    live_max_ts=max(prev.live_max_ts, max_ts),
                    live_msg_count=prev.live_msg_count + msg_count,
                )

        return [merged[key] for key in sorted(merged)]
    finally:
        conn.close()


def _load_ios_candidates(
    db_path: str,
    archive_contacts: dict[str, tuple[str, str]],
    archive_groups: dict[str, tuple[str, str]],
) -> list[LiveChatCandidate]:
    conn = _open_readonly(db_path)
    try:
        if not (_table_exists(conn, "ZWACHATSESSION") and _table_exists(conn, "ZWAMESSAGE")):
            return []

        cs_cols = _table_columns(conn, "ZWACHATSESSION")
        group_info_expr = "cs.ZGROUPINFO" if "ZGROUPINFO" in cs_cols else "NULL"
        session_type_expr = "cs.ZSESSIONTYPE" if "ZSESSIONTYPE" in cs_cols else "NULL"
        ident_expr = "cs.ZCONTACTIDENTIFIER" if "ZCONTACTIDENTIFIER" in cs_cols else "NULL"
        partner_expr = "cs.ZPARTNERNAME" if "ZPARTNERNAME" in cs_cols else "NULL"
        session_filter = (
            "AND (cs.ZSESSIONTYPE IS NULL OR cs.ZSESSIONTYPE IN (0, 1))"
            if "ZSESSIONTYPE" in cs_cols
            else ""
        )

        rows = conn.execute(
            f"""
            SELECT
                cs.Z_PK AS session_pk,
                cs.ZCONTACTJID AS contact_jid,
                {ident_expr} AS contact_ident,
                {partner_expr} AS partner_name,
                {group_info_expr} AS group_info,
                {session_type_expr} AS session_type,
                MIN(CAST((m.ZMESSAGEDATE + {_APPLE_EPOCH_OFFSET_S}) * 1000 AS INTEGER)) AS min_ts,
                MAX(CAST((m.ZMESSAGEDATE + {_APPLE_EPOCH_OFFSET_S}) * 1000 AS INTEGER)) AS max_ts,
                COUNT(m.Z_PK) AS msg_count
            FROM ZWACHATSESSION cs
            JOIN ZWAMESSAGE m ON m.ZCHATSESSION = cs.Z_PK AND m.ZMESSAGEDATE IS NOT NULL
            WHERE 1 = 1
              {session_filter}
            GROUP BY cs.Z_PK
            """
        ).fetchall()

        candidates: list[LiveChatCandidate] = []
        for r in rows:
            msg_count = int(r["msg_count"] or 0)
            min_ts = int(r["min_ts"] or 0)
            max_ts = int(r["max_ts"] or 0)
            if msg_count <= 0 or min_ts <= 0:
                continue

            chat_id = str(r["session_pk"])
            contact_jid = str(r["contact_jid"] or "").strip() or None
            contact_ident = str(r["contact_ident"] or "").strip() or None
            partner_name = str(r["partner_name"] or "").strip()
            sess_type = r["session_type"]
            is_group = (
                r["group_info"] is not None
                or (contact_jid is not None and contact_jid.endswith("@g.us"))
                or sess_type == 1
            )
            if is_group:
                chat_type = "group"
                grp_folder, grp_subj = archive_groups.get(chat_id, ("", ""))
                display_name = partner_name or grp_subj or f"Unknown Group ({chat_id})"
                folder_name = (
                    grp_folder or db.sanitize_filename(display_name) or f"Unknown Group ({chat_id})"
                )
                folder_root = f"Groups/{folder_name}"
            else:
                chat_type = "contact"
                phone = _extract_jid_phone(contact_jid) or _extract_jid_phone(contact_ident) or ""
                con_folder, con_disp = archive_contacts.get(phone, ("", "")) if phone else ("", "")
                display_name = (
                    con_disp
                    or partner_name
                    or (db.format_phone(phone) if phone else f"Chat {chat_id}")
                )
                folder_name = con_folder or db.build_contact_folder_name(
                    con_disp or partner_name, phone
                )
                folder_root = f"Contacts/{folder_name}"

            candidates.append(
                LiveChatCandidate(
                    platform="ios",
                    chat_id=chat_id,
                    chat_type=chat_type,
                    chat_jid=contact_jid,
                    display_name=display_name,
                    folder_root=folder_root,
                    live_min_ts=min_ts,
                    live_max_ts=max_ts,
                    live_msg_count=msg_count,
                )
            )
        return candidates
    finally:
        conn.close()


def load_live_chat_candidates(output_root: str) -> list[LiveChatCandidate]:
    """Discover existing Android or iOS live chats in output_root strictly read-only."""
    source_type, db_path = source_detection.detect_source(output_root)
    if source_type not in ("android", "ios") or db_path is None:
        return []
    archive_contacts, archive_groups = _load_archive_metadata(output_root)
    if source_type == "android":
        return _load_android_candidates(db_path, archive_contacts, archive_groups)
    return _load_ios_candidates(db_path, archive_contacts, archive_groups)


def _format_ts(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).strftime("%Y-%m-%d %H:%M UTC")


def check_strict_prepend_gate(
    export_max_ts: int,
    candidate: LiveChatCandidate,
) -> tuple[bool, str]:
    """Return (allowed, reason) enforcing export_max_ts < live_min_ts - 24h."""
    cutoff = candidate.live_min_ts - PREPEND_GAP_MS
    if export_max_ts < cutoff:
        return True, ""
    if export_max_ts > candidate.live_max_ts:
        return (
            False,
            f"Export ends at {_format_ts(export_max_ts)}, which is newer than live chat "
            f"'{candidate.display_name}' ({_format_ts(candidate.live_max_ts)}). "
            "Newer exports are never merged into older live databases.",
        )
    return (
        False,
        f"Export ends at {_format_ts(export_max_ts)}, overlapping or within 24 hours of live chat "
        f"'{candidate.display_name}' start ({_format_ts(candidate.live_min_ts)}).",
    )


def find_matching_candidates(
    candidates: list[LiveChatCandidate],
    chat_title: str,
    chat_type: str,
    other_phone: str | None,
) -> list[LiveChatCandidate]:
    """Match live chat candidates by normalized phone (1:1) or normalized display name."""
    norm_title = normalize_name(chat_title)
    norm_phone = _canonical_digits(other_phone) if (chat_type == "contact" and other_phone) else ""
    matches: list[LiveChatCandidate] = []
    seen: set[tuple[str, str, str]] = set()

    for cand in candidates:
        if cand.chat_type != chat_type:
            continue
        is_match = False
        if norm_phone:
            cand_id_digits = _canonical_digits(cand.chat_id)
            cand_jid_phone = _extract_jid_phone(cand.chat_jid) or ""
            if norm_phone in (cand_id_digits, cand_jid_phone):
                is_match = True
        if not is_match and norm_title and normalize_name(cand.display_name) == norm_title:
            is_match = True

        key = (cand.platform, cand.chat_id, cand.chat_type)
        if is_match and key not in seen:
            seen.add(key)
            matches.append(cand)
    return matches


def has_existing_export_match(
    pres_db_path: str,
    candidate: LiveChatCandidate,
    candidate_stanza_ids: set[str],
) -> bool:
    """Return True if candidate.chat_id already holds any matching export_zip stanza_id."""
    if not candidate_stanza_ids or not os.path.isfile(pres_db_path):
        return False
    conn = _open_readonly(pres_db_path)
    try:
        if not _table_exists(conn, "preserved_messages"):
            return False
        stanza_list = sorted(candidate_stanza_ids)
        for idx in range(0, len(stanza_list), _SQL_CHUNK_SIZE):
            chunk = stanza_list[idx : idx + _SQL_CHUNK_SIZE]
            ph = ", ".join("?" for _ in chunk)
            row = conn.execute(
                f"SELECT 1 FROM preserved_messages "
                f"WHERE chat_id = ? AND chat_type = ? "
                f"AND source_platform = 'export_zip' AND stanza_id IN ({ph}) LIMIT 1",
                [candidate.chat_id, candidate.chat_type, *chunk],
            ).fetchone()
            if row is not None:
                return True
        return False
    finally:
        conn.close()


def resolve_merge_target(
    candidates: list[LiveChatCandidate],
    chat_title: str,
    chat_type: str,
    other_phone: str | None,
    export_min_ts: int | None,
    export_max_ts: int | None,
    merge_into: str | None,
    no_merge: bool,
    interactive: bool,
    pres_db_path: str,
    compute_stanzas_for_chat: Callable[[str], set[str]],
    prompt_fn: Callable[[str], str],
    logger: logging.Logger,
) -> LiveChatCandidate | None:
    """Resolve whether an export ZIP should merge into a live chat or stay standalone."""
    if no_merge:
        if merge_into:
            raise ValueError("--merge-into and --no-merge are mutually exclusive.")
        return None
    if export_max_ts is None:
        return None

    if merge_into:
        explicit = [c for c in candidates if c.chat_id == merge_into]
        if not explicit:
            raise ValueError(
                f"--merge-into {merge_into!r} did not match any live chat with messages in the archive."
            )
        if len(explicit) > 1:
            raise ValueError(
                f"--merge-into {merge_into!r} matched multiple live chats; cannot merge safely."
            )
        cand = explicit[0]
        allowed, reason = check_strict_prepend_gate(export_max_ts, cand)
        if not allowed:
            raise ValueError(f"Cannot merge into live chat {cand.chat_id!r}: {reason}")
        return cand

    if not candidates:
        return None

    matches = find_matching_candidates(candidates, chat_title, chat_type, other_phone)
    if not matches:
        return None
    if len(matches) > 1:
        ids = ", ".join(f"{m.chat_id} ({m.display_name})" for m in matches)
        logger.warning(
            f"Multiple live chats match '{chat_title}': {ids}. "
            "Falling back to standalone import; re-run with --merge-into <chat_id> to choose one."
        )
        return None

    cand = matches[0]
    allowed, reason = check_strict_prepend_gate(export_max_ts, cand)
    if not allowed:
        logger.info(f"{reason} Importing as standalone chat instead.")
        return None

    if has_existing_export_match(pres_db_path, cand, compute_stanzas_for_chat(cand.chat_id)):
        logger.info(
            f"Re-importing into previously merged live chat '{cand.display_name}' "
            f"({cand.platform}, chat_id={cand.chat_id})."
        )
        return cand

    if not interactive:
        logger.info(
            f"Live chat candidate '{cand.display_name}' ({cand.platform}, chat_id={cand.chat_id}) "
            "passed Strict Prepend Gate. Importing standalone in non-interactive mode; "
            f"pass --merge-into {cand.chat_id} to merge."
        )
        return None

    gap_days = (cand.live_min_ts - export_max_ts) / 86_400_000.0
    exp_range = (
        f"{_format_ts(export_min_ts)} .. {_format_ts(export_max_ts)}"
        if export_min_ts is not None
        else _format_ts(export_max_ts)
    )
    prompt_text = (
        f"\nFound matching live chat for '{chat_title}':\n"
        f"  Live chat : {cand.display_name} ({cand.platform}, chat_id={cand.chat_id}, "
        f"folder={cand.folder_root})\n"
        f"  Live span : {_format_ts(cand.live_min_ts)} .. {_format_ts(cand.live_max_ts)} "
        f"({cand.live_msg_count} messages)\n"
        f"  Export    : {exp_range} ({gap_days:.1f} day gap before live history)\n"
        "Merge into this chat? [y/N]: "
    )
    try:
        answer = prompt_fn(prompt_text)
    except EOFError:
        return None
    return cand if answer.strip().lower() in ("y", "yes") else None
