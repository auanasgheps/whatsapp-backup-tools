"""Contact Management API routes: list, preview, apply, unlock, and import."""

from __future__ import annotations

import os
import re
import sqlite3
import time
from pathlib import Path

from flask import Blueprint, jsonify, request
from shared.db import build_contact_folder_name, resolve_number_change_family_donors

from ..contacts_io import (
    match_imported_contacts,
    normalize_phone_digits,
    parse_contact_file,
)
from ..context import ViewerContext, get_viewer_context
from ..db_cache import load_android_number_change_map
from ..web_enrichment import enrich_contacts_list

bp = Blueprint("contacts", __name__)


def _prefix_upper_bound(prefix: str) -> str:
    """Compute exclusive upper bound for B-tree range seeks on a string prefix."""
    return prefix[:-1] + chr(ord(prefix[-1]) + 1)


def _canonical_number(raw: str) -> str:
    """Normalize a phone/JID user string to digits-only E.164 without leading 00."""
    digits = normalize_phone_digits(raw)
    if digits.startswith("00") and len(digits) > 4:
        return digits[2:]
    return digits


def _load_folder_media_counts(archive_conn: sqlite3.Connection) -> dict[str, int]:
    """Count archived files per Contacts/<folder> in one indexed range scan."""
    counts: dict[str, int] = {}
    rows = archive_conn.execute(
        """
        SELECT
            SUBSTR(archive_path, 10, INSTR(SUBSTR(archive_path, 10), '/') - 1) AS folder,
            COUNT(*) AS cnt
        FROM archive_copies
        WHERE archive_path >= 'Contacts/' AND archive_path < 'Contacts0'
        GROUP BY folder
        """
    ).fetchall()
    for r in rows:
        folder = r[0]
        if folder:
            counts[str(folder)] = int(r[1])
    return counts


def _load_lid_to_phone_map(ctx: ViewerContext) -> dict[str, str]:
    """Return {canonical_lid: canonical_phone} for known LID-to-phone mappings."""
    wa_conn = ctx.get_wa()
    if wa_conn is None:
        return {}

    lid_map: dict[str, str] = {}
    if ctx.source_type == "android":
        has_jmr = bool(
            wa_conn.execute(
                "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_jid_map_resolved'"
            ).fetchone()
        )
        if not has_jmr:
            return {}
        real_filter = (
            "j_real.server = 's.whatsapp.net'"
            if ctx.caps.has_jid_server
            else "j_real.raw_string LIKE '%@s.whatsapp.net'"
        )
        rows = wa_conn.execute(
            f"""
            SELECT j_lid.user AS lid_user, j_real.user AS real_user
            FROM _jid_map_resolved jm
            JOIN jid j_lid ON j_lid._id = jm.lid_row_id
            JOIN jid j_real ON j_real._id = jm.jid_row_id
            WHERE {real_filter}
              AND j_lid.user IS NOT NULL AND j_lid.user != ''
              AND j_real.user IS NOT NULL AND j_real.user != ''
            """
        ).fetchall()
        for r in rows:
            lid_c = _canonical_number(str(r["lid_user"]).split(":")[0].split(".")[0])
            real_c = _canonical_number(str(r["real_user"]).split(":")[0].split(".")[0])
            if lid_c and real_c and lid_c != real_c:
                lid_map[lid_c] = real_c
    elif ctx.source_type == "ios":
        has_ic = bool(
            wa_conn.execute(
                "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_ios_contacts'"
            ).fetchone()
        )
        if not has_ic:
            return {}
        rows = wa_conn.execute(
            """
            SELECT
                CASE WHEN jid LIKE '%@%' THEN SUBSTR(jid, 1, INSTR(jid, '@') - 1) ELSE jid END AS lid_user,
                phone_number AS real_user
            FROM _ios_contacts
            WHERE (jid LIKE '%@lid' OR jid NOT LIKE '%@%')
              AND phone_number IS NOT NULL
              AND phone_number != ''
            """
        ).fetchall()
        for r in rows:
            lid_c = _canonical_number(str(r["lid_user"]).split(":")[0])
            real_c = _canonical_number(str(r["real_user"]).split(":")[0])
            if lid_c and real_c and lid_c != real_c:
                lid_map[lid_c] = real_c

    return lid_map


def _load_ios_addressbook_names(ctx: ViewerContext) -> tuple[dict[str, str], bool]:
    """Return ({canonical_phone: full_name}, has_addressbook) from attached iOS ContactsV2.sqlite (cv)."""
    if ctx.source_type != "ios":
        return {}, False
    wa_conn = ctx.get_wa()
    if wa_conn is None:
        return {}, False
    try:
        rows = wa_conn.execute(
            """
            SELECT ZWHATSAPPID, ZFULLNAME
            FROM cv.ZWAADDRESSBOOKCONTACT
            WHERE ZWHATSAPPID LIKE '%@s.whatsapp.net'
              AND ZFULLNAME IS NOT NULL
              AND ZFULLNAME != ''
              AND ZFULLNAME NOT LIKE '+%'
              AND ZFULLNAME NOT LIKE 'Unknown%'
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return {}, False

    names: dict[str, str] = {}
    for r in rows:
        jid = str(r["ZWHATSAPPID"] or "")
        raw_user = jid.split("@", 1)[0].split(":")[0]
        canonical = _canonical_number(raw_user)
        name = str(r["ZFULLNAME"] or "").strip()
        if canonical and canonical != "0" and name:
            names[canonical] = name
    return names, True


def _load_ios_pushnames(ctx: ViewerContext, lid_to_phone: dict[str, str]) -> dict[str, str]:
    """Return {canonical_phone: push_name} from iOS ChatStorage.sqlite (ZWAPROFILEPUSHNAME)."""
    if ctx.source_type != "ios":
        return {}
    wa_conn = ctx.get_wa()
    if wa_conn is None:
        return {}
    try:
        rows = wa_conn.execute(
            """
            SELECT ZJID, ZPUSHNAME
            FROM ZWAPROFILEPUSHNAME
            WHERE ZJID IS NOT NULL
              AND ZPUSHNAME IS NOT NULL
              AND ZPUSHNAME != ''
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return {}

    pushnames: dict[str, str] = {}
    for r in rows:
        jid = str(r["ZJID"] or "")
        name = str(r["ZPUSHNAME"] or "").strip()
        if not jid or not name:
            continue
        raw_user = jid.split("@", 1)[0].split(":")[0]
        canonical = _canonical_number(raw_user)
        if not canonical or canonical == "0":
            continue
        if jid.endswith("@lid") or canonical in lid_to_phone:
            mapped = lid_to_phone.get(canonical)
            if mapped:
                pushnames.setdefault(mapped, name)
        elif jid.endswith("@s.whatsapp.net"):
            pushnames[canonical] = name
    return pushnames


def _load_1on1_chat_counts(ctx: ViewerContext) -> dict[str, tuple[str, int]]:
    """Return {canonical_digits_or_export_id: (chat_id, msg_count)} for active 1:1 chats."""
    if ctx.source_type == "preserved_only":
        pres = ctx.get_preserved()
        if pres is None:
            return {}
        result: dict[str, tuple[str, int]] = {}
        rows = pres.execute(
            "SELECT chat_id, msg_count FROM preserved_chats WHERE chat_type = 'contact'"
        ).fetchall()
        for r in rows:
            cid = str(r["chat_id"])
            result[cid] = (cid, int(r["msg_count"] or 0))
        return result

    wa_conn = ctx.get_wa()
    if wa_conn is None:
        return {}

    result: dict[str, tuple[str, int]] = {}
    if ctx.source_type == "android":
        chat_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(chat)").fetchall()}
        has_jmr = bool(
            wa_conn.execute(
                "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_jid_map_resolved'"
            ).fetchone()
        )
        jmr_join = (
            "LEFT JOIN _jid_map_resolved jm ON jm.lid_row_id = c.jid_row_id "
            "LEFT JOIN jid j_real ON j_real._id = jm.jid_row_id"
            if has_jmr
            else ""
        )
        user_expr = "COALESCE(j_real.user, j.user)" if has_jmr else "j.user"
        if ctx.caps.has_jid_server:
            wa_net_filter = (
                "(j_real.server = 's.whatsapp.net' OR (j_real._id IS NULL AND j.server = 's.whatsapp.net'))"
                if has_jmr
                else "j.server = 's.whatsapp.net'"
            )
        else:
            wa_net_filter = (
                "(j_real.raw_string LIKE '%@s.whatsapp.net' OR (j_real._id IS NULL AND j.raw_string LIKE '%@s.whatsapp.net'))"
                if has_jmr
                else "j.raw_string LIKE '%@s.whatsapp.net'"
            )

        from ..queries.sql_builder import android_is_group_pred

        is_group_chat = android_is_group_pred(
            ctx.caps.has_jid_server, ctx.caps.has_jid_raw_string, "c", "j"
        )

        hidden_filter = "AND COALESCE(c.hidden, 0) = 0" if "hidden" in chat_cols else ""
        archived_col = "COALESCE(c.archived, 0)" if ctx.caps.has_chat_archived else "0"
        ms_cond = (
            "OR (m.message_type = 7 AND EXISTS (SELECT 1 FROM message_system ms WHERE ms.message_row_id = m._id AND ms.action_type = 1))"
            if ctx.caps.has_message_system
            else ""
        )
        mrev_cond = (
            "OR EXISTS (SELECT 1 FROM message_revoked mrev WHERE mrev.message_row_id = m._id)"
            if ctx.caps.has_message_revoked
            else ""
        )

        rows = wa_conn.execute(
            f"""
            SELECT {user_expr} AS user_num, COUNT(m._id) AS msg_count
            FROM chat c
            JOIN jid j ON j._id = c.jid_row_id
            {jmr_join}
            LEFT JOIN message m ON m.chat_row_id = c._id
                AND m.message_type NOT IN (25, 67, 74, 79, 90)
                AND (
                    (m.text_data IS NOT NULL AND m.text_data != '' AND (m.message_type IS NULL OR m.message_type = 0 OR m.message_type IN (5, 16)))
                    OR (m.message_type IN (1, 2, 3, 4, 5, 9, 13, 14, 15, 16, 20, 28, 42, 43, 64, 66, 82) {mrev_cond})
                    {ms_cond}
                )
            WHERE NOT ({is_group_chat})
              AND {wa_net_filter}
              {hidden_filter}
              AND {user_expr} IS NOT NULL
              AND {user_expr} != ''
              AND {user_expr} != '0'
            GROUP BY c._id
            HAVING COUNT(m._id) > 0 OR MAX({archived_col}) = 1
            """
        ).fetchall()
        for r in rows:
            raw_user = str(r["user_num"]).split(":")[0].split(".")[0]
            canonical = _canonical_number(raw_user)
            if not canonical or canonical == "0":
                continue
            cnt = int(r["msg_count"] or 0)
            prev = result.get(canonical)
            if prev is None or cnt > prev[1]:
                result[canonical] = (raw_user, cnt)
    elif ctx.source_type == "ios":
        cs_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(ZWACHATSESSION)").fetchall()}
        has_ic = bool(
            wa_conn.execute(
                "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='_ios_contacts'"
            ).fetchone()
        )
        cs_ident_col = "cs.ZCONTACTIDENTIFIER" if ctx.caps.has_cs_ident else "NULL"
        ic_join = "LEFT JOIN _ios_contacts ic ON ic.jid = cs.ZCONTACTJID" if has_ic else ""
        ic_phone_col = "ic.phone_number" if has_ic else "NULL"
        phone_expr = f"""
            COALESCE(
                CASE WHEN cs.ZCONTACTJID LIKE '%@s.whatsapp.net'
                     THEN SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1) END,
                CASE WHEN {cs_ident_col} LIKE '%@s.whatsapp.net'
                     THEN SUBSTR({cs_ident_col}, 1, INSTR({cs_ident_col}, '@') - 1) END,
                {ic_phone_col}
            )
        """
        hidden_filter = "AND COALESCE(cs.ZHIDDEN, 0) = 0" if "ZHIDDEN" in cs_cols else ""
        group_filter = "AND cs.ZGROUPINFO IS NULL" if "ZGROUPINFO" in cs_cols else ""
        session_filter = "AND COALESCE(cs.ZSESSIONTYPE, 0) = 0" if "ZSESSIONTYPE" in cs_cols else ""
        archived_col = (
            f"COALESCE(cs.{ctx.caps.cs_archived_col_name}, 0)" if ctx.caps.has_cs_archived else "0"
        )

        rows = wa_conn.execute(
            f"""
            SELECT cs.Z_PK AS cs_pk, ({phone_expr}) AS user_num, COUNT(m.Z_PK) AS msg_count
            FROM ZWACHATSESSION cs
            {ic_join}
            LEFT JOIN ZWAMESSAGE m ON m.ZCHATSESSION = cs.Z_PK
                AND (m.ZMESSAGETYPE NOT IN (6, 10) OR m.ZMESSAGETYPE IS NULL)
            WHERE 1=1
              {session_filter}
              {hidden_filter}
              {group_filter}
              AND ({phone_expr}) IS NOT NULL
              AND ({phone_expr}) != ''
              AND ({phone_expr}) != '0'
            GROUP BY cs.Z_PK
            HAVING COUNT(m.Z_PK) > 0 OR MAX({archived_col}) = 1
            """
        ).fetchall()
        for r in rows:
            raw_user = str(r["user_num"] or "").split("@", 1)[0].split(":")[0]
            canonical = _canonical_number(raw_user)
            if not canonical or canonical == "0":
                continue
            cnt = int(r["msg_count"] or 0)
            prev = result.get(canonical)
            if prev is None or cnt > prev[1]:
                result[canonical] = (str(r["cs_pk"]), cnt)

    return result


def _build_unified_contacts(ctx: ViewerContext) -> list[dict]:
    """Merge .wa_media_archiver.db contacts with active 1:1 chats and disk state."""
    archive_conn = ctx.get_archive()
    media_counts = _load_folder_media_counts(archive_conn)
    chat_counts = _load_1on1_chat_counts(ctx)
    lid_to_phone = _load_lid_to_phone_map(ctx)
    ios_ab_names, has_ios_ab = _load_ios_addressbook_names(ctx)
    ios_pushnames = _load_ios_pushnames(ctx, lid_to_phone)

    cols = {r[1] for r in archive_conn.execute("PRAGMA table_info(contacts)").fetchall()}
    has_lock = "is_user_locked" in cols
    has_upd = "updated_at" in cols
    select_cols = "number, folder, display_name"
    select_cols += ", is_user_locked" if has_lock else ", 0 AS is_user_locked"
    select_cols += ", updated_at" if has_upd else ", NULL AS updated_at"

    db_rows = archive_conn.execute(f"SELECT {select_cols} FROM contacts").fetchall()

    contacts_by_num: dict[str, dict] = {}
    contacts_root = ctx.output_root / "Contacts"
    deferred_lids: list[tuple[str, str]] = []

    for r in db_rows:
        raw_num = str(r["number"] or "").strip()
        canonical = raw_num if raw_num.startswith("export:") else _canonical_number(raw_num)
        if not canonical:
            continue
        folder = str(r["folder"] or "").strip()
        disp = str(r["display_name"] or "").strip()
        if not disp and folder and not folder.startswith("Unknown") and not folder.startswith("+"):
            extracted = re.sub(r"\s*\(\+?\d+\)$", "", folder).strip()
            if extracted:
                disp = extracted
        if not disp and canonical in ios_ab_names:
            disp = ios_ab_names[canonical]
        has_folder = bool(folder) and (contacts_root / folder).is_dir()
        is_locked = bool(r["is_user_locked"])
        if ctx.source_type == "ios" and not is_locked:
            if canonical in ios_ab_names:
                if not disp:
                    disp = ios_ab_names[canonical]
            elif has_ios_ab:
                disp = ""
            elif disp and disp == ios_pushnames.get(canonical):
                disp = ""

        mapped_phone = lid_to_phone.get(canonical)
        if mapped_phone and not is_locked and not has_folder:
            if disp:
                deferred_lids.append((mapped_phone, disp))
            continue

        chat_info = chat_counts.get(canonical)
        has_chat = chat_info is not None
        is_e164 = (
            has_chat
            or canonical in ios_ab_names
            or raw_num.startswith("+")
            or raw_num.startswith("00")
            or len(canonical) >= 11
        )
        contacts_by_num[canonical] = {
            "number": canonical,
            "db_number": raw_num,
            "display_name": disp,
            "push_name": ios_pushnames.get(canonical, ""),
            "folder": folder if folder else None,
            "has_folder_on_disk": has_folder,
            "archived_media_count": media_counts.get(folder, 0) if folder else 0,
            "has_1on1_chat": has_chat,
            "is_e164": is_e164,
            "chat_id": chat_info[0] if chat_info is not None else canonical,
            "message_count": chat_info[1] if chat_info is not None else 0,
            "is_user_locked": is_locked,
            "updated_at": r["updated_at"],
        }

    for mapped_phone, disp in deferred_lids:
        existing = contacts_by_num.get(mapped_phone)
        if existing is not None and not existing["display_name"]:
            existing["display_name"] = disp

    number_change_name_by_num: dict[str, str] = {}
    if ctx.source_type == "android":
        wa_conn = ctx.get_wa()
        if wa_conn is not None:
            number_change_map = load_android_number_change_map(wa_conn)
            donors = resolve_number_change_family_donors(
                number_change_map,
                {num: entry["display_name"] for num, entry in contacts_by_num.items()},
            )
            for m, donor_num in donors.items():
                donor_name = contacts_by_num[donor_num]["display_name"]
                number_change_name_by_num[m] = donor_name
                if m in contacts_by_num:
                    contacts_by_num[m]["display_name"] = donor_name

    preserved_subjects: dict[str, str] = {}
    if ctx.source_type == "preserved_only":
        pres = ctx.get_preserved()
        if pres is not None:
            for pr in pres.execute(
                "SELECT chat_id, subject FROM preserved_chats WHERE chat_type = 'contact'"
            ).fetchall():
                if pr["subject"]:
                    preserved_subjects[str(pr["chat_id"])] = str(pr["subject"]).strip()

    for canonical, (chat_id, msg_count) in chat_counts.items():
        if canonical in contacts_by_num:
            continue
        is_export_id = canonical.startswith("export:")
        ab_name = (
            preserved_subjects.get(canonical, "")
            if is_export_id
            else ios_ab_names.get(canonical, "")
        )
        if not ab_name and not is_export_id:
            ab_name = number_change_name_by_num.get(canonical, "")
        default_folder = (
            build_contact_folder_name(ab_name, "")
            if is_export_id
            else build_contact_folder_name(ab_name, canonical)
        )
        has_folder = bool(default_folder) and (contacts_root / default_folder).is_dir()
        contacts_by_num[canonical] = {
            "number": canonical,
            "db_number": canonical,
            "display_name": ab_name,
            "push_name": "" if is_export_id else ios_pushnames.get(canonical, ""),
            "folder": default_folder if has_folder else None,
            "has_folder_on_disk": has_folder,
            "archived_media_count": media_counts.get(default_folder, 0) if has_folder else 0,
            "has_1on1_chat": True,
            "is_e164": not is_export_id,
            "chat_id": chat_id,
            "message_count": msg_count,
            "is_user_locked": False,
            "updated_at": None,
        }

    # Collapse redundant local-format aliases (e.g. Android data1 '3913682724' alongside E.164 '393913682724')
    named_e164_by_name: dict[str, list[str]] = {}
    for c in contacts_by_num.values():
        if c["display_name"]:
            named_e164_by_name.setdefault(c["display_name"].lower(), []).append(c["number"])

    redundant_locals: list[str] = []
    for num, c in contacts_by_num.items():
        if (
            c["has_1on1_chat"]
            or c["has_folder_on_disk"]
            or c["is_user_locked"]
            or not c["display_name"]
        ):
            continue
        if len(num) == 11 and num.startswith("1"):
            continue
        core = num.lstrip("0")
        if len(core) < 6:
            continue
        siblings = named_e164_by_name.get(c["display_name"].lower(), [])
        for sib in siblings:
            if (
                sib != num
                and len(sib) > len(core)
                and len(sib) - len(core) <= 3
                and sib.endswith(core)
            ):
                redundant_locals.append(num)
                break
    for num in redundant_locals:
        contacts_by_num.pop(num, None)

    items = list(contacts_by_num.values())
    items.sort(
        key=lambda c: (
            0
            if (not c["display_name"] and c["has_1on1_chat"])
            else (1 if not c["display_name"] else 2),
            c["display_name"].lower(),
            -c["message_count"],
            c["number"],
        )
    )
    return items


@bp.route("/api/contacts")
def api_contacts_list():
    """Return unified contact list, summary counts, and sweeper presence."""
    ctx = get_viewer_context()
    items = _build_unified_contacts(ctx)
    enrich_contacts_list(ctx, items, [])
    unsaved_1on1 = sum(1 for c in items if not c["display_name"] and c["has_1on1_chat"])
    locked = sum(1 for c in items if c["is_user_locked"])
    saved = sum(1 for c in items if bool(c["display_name"]))
    has_sweeper = (ctx.output_root / ".wab-sweeper.db").is_file()
    return jsonify(
        {
            "contacts": items,
            "summary": {
                "total": len(items),
                "saved": saved,
                "unsaved_1on1": unsaved_1on1,
                "locked": locked,
            },
            "has_sweeper_db": has_sweeper,
        }
    )


def _compute_preview_items(
    ctx: ViewerContext, raw_updates: list[dict]
) -> tuple[list[dict], list[str]]:
    """Validate requested updates and compute exact DB/disk impact."""
    archive_conn = ctx.get_archive()
    existing_contacts = {c["number"]: c for c in _build_unified_contacts(ctx)}
    contacts_root = ctx.output_root / "Contacts"
    previews: list[dict] = []
    errors: list[str] = []

    for entry in raw_updates:
        if not isinstance(entry, dict):
            errors.append("Each contact update must be an object.")
            continue
        raw_num = str(entry.get("number") or "").strip()
        is_export_id = raw_num.startswith("export:")
        num = raw_num if is_export_id else _canonical_number(raw_num)
        assigned_phone = _canonical_number(str(entry.get("phone_number") or ""))
        new_name = str(entry.get("new_display_name") or "").strip()
        if not num:
            errors.append("Contact number is required.")
            continue
        if not new_name:
            errors.append(f"Name cannot be empty for {num}. Use Unlock to revert to device sync.")
            continue

        cur = existing_contacts.get(num)
        old_name = cur["display_name"] if cur else ""
        old_folder = cur["folder"] if cur else None
        db_number = cur["db_number"] if cur else num
        chat_id = cur["chat_id"] if cur else num
        folder_phone = assigned_phone if assigned_phone else ("" if is_export_id else num)
        new_folder = build_contact_folder_name(new_name, folder_phone)

        old_path = (contacts_root / old_folder) if old_folder else None
        new_path = contacts_root / new_folder
        folder_exists_on_disk = bool(old_path and old_path.is_dir())
        collision = bool(folder_exists_on_disk and old_folder != new_folder and new_path.exists())

        affected_copies = 0
        if old_folder and old_folder != new_folder:
            old_prefix = f"Contacts/{old_folder}/"
            upper = _prefix_upper_bound(old_prefix)
            row = archive_conn.execute(
                "SELECT COUNT(*) FROM archive_copies WHERE archive_path >= ? AND archive_path < ?",
                (old_prefix, upper),
            ).fetchone()
            affected_copies = int(row[0]) if row else 0

        previews.append(
            {
                "number": num,
                "db_number": db_number,
                "chat_id": chat_id,
                "old_display_name": old_name,
                "new_display_name": new_name,
                "old_folder": old_folder,
                "new_folder": new_folder,
                "folder_exists_on_disk": folder_exists_on_disk,
                "affected_archive_copies": affected_copies,
                "collision": collision,
            }
        )

    return previews, errors


@bp.route("/api/contacts/preview-update", methods=["POST"])
def api_contacts_preview_update():
    """Dry-run impact preview for contact renames before user confirmation."""
    ctx = get_viewer_context()
    payload = request.get_json(silent=True) or {}
    updates = payload.get("updates")
    if not isinstance(updates, list) or not updates:
        return jsonify({"error": "No contact updates provided."}), 400

    previews, errors = _compute_preview_items(ctx, updates)
    if errors:
        return jsonify({"error": errors[0], "errors": errors}), 400

    has_collision = any(p["collision"] for p in previews)
    return jsonify(
        {
            "previews": previews,
            "has_collision": has_collision,
            "has_sweeper_db": (ctx.output_root / ".wab-sweeper.db").is_file(),
        }
    )


def _rewrite_archive_path_prefix(
    conn: sqlite3.Connection,
    table: str,
    old_prefix: str,
    new_prefix: str,
    scope_clause: str,
    scope_params: tuple,
) -> None:
    upper = _prefix_upper_bound(old_prefix)
    conn.execute(
        f"UPDATE {table} "
        f"SET archive_path = ? || SUBSTR(archive_path, ?) "
        f"WHERE {scope_clause} archive_path >= ? AND archive_path < ?",
        (new_prefix, len(old_prefix) + 1, *scope_params, old_prefix, upper),
    )


def _open_optional_rw_db(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@bp.route("/api/contacts/apply", methods=["POST"])
def api_contacts_apply():
    """Atomically apply confirmed contact renames across DBs and disk folders."""
    ctx = get_viewer_context()
    payload = request.get_json(silent=True) or {}
    if not payload.get("confirmed"):
        return jsonify({"error": "Explicit user confirmation is required."}), 400
    updates = payload.get("updates")
    if not isinstance(updates, list) or not updates:
        return jsonify({"error": "No contact updates provided."}), 400
    if len(updates) > 5000:
        return jsonify({"error": "Too many contact updates in a single request (max 5000)."}), 400
    for item in updates:
        if not isinstance(item, dict):
            return jsonify({"error": "Each contact update must be an object."}), 400
        if len(str(item.get("new_display_name") or "")) > 200:
            return jsonify(
                {"error": "Contact display name exceeds maximum length (200 chars)."}
            ), 400

    previews, errors = _compute_preview_items(ctx, updates)
    if errors:
        return jsonify({"error": errors[0], "errors": errors}), 400
    if any(p["collision"] for p in previews):
        return jsonify({"error": "Target folder already exists on disk for another contact."}), 409

    archive_conn = ctx.get_archive()
    contacts_root = ctx.output_root / "Contacts"
    contacts_root_resolved = contacts_root.resolve()
    renamed_on_disk: list[tuple[Path, Path]] = []
    archive_committed = False

    try:
        with ctx.archive_lock:
            qc = [tuple(r) for r in archive_conn.execute("PRAGMA quick_check").fetchall()]
            if qc != [("ok",)]:
                return jsonify({"error": f"Archive database integrity check failed: {qc}"}), 500

            # 1. Perform filesystem renames before committing DBs so PermissionError aborts cleanly
            for p in previews:
                old_folder = p["old_folder"]
                new_folder = p["new_folder"]
                if p["folder_exists_on_disk"] and old_folder and old_folder != new_folder:
                    old_path = contacts_root / old_folder
                    new_path = contacts_root / new_folder
                    if not old_path.resolve().is_relative_to(
                        contacts_root_resolved
                    ) or not new_path.resolve().is_relative_to(contacts_root_resolved):
                        return jsonify({"error": "Invalid contact folder path."}), 400
                    os.rename(old_path, new_path)
                    renamed_on_disk.append((old_path, new_path))

            now_ts = int(time.time())
            pres_conn = (
                _open_optional_rw_db(ctx.preserved_db_path)
                if ctx.preserved_db_path is not None
                else None
            )
            sweeper_conn = _open_optional_rw_db(ctx.output_root / ".wab-sweeper.db")

            try:
                renamed_prefixes: list[tuple[str, str]] = []
                archive_conn.execute("BEGIN IMMEDIATE")
                if pres_conn is not None:
                    pres_conn.execute("BEGIN IMMEDIATE")
                if sweeper_conn is not None:
                    sweeper_conn.execute("BEGIN IMMEDIATE")

                for p in previews:
                    db_num = p["db_number"]
                    new_name = p["new_display_name"]
                    new_folder = p["new_folder"]
                    old_folder = p["old_folder"]
                    chat_id = p["chat_id"]

                    archive_conn.execute(
                        """
                        INSERT INTO contacts (number, folder, display_name, is_user_locked, updated_at)
                        VALUES (?, ?, ?, 1, ?)
                        ON CONFLICT(number) DO UPDATE SET
                            folder = excluded.folder,
                            display_name = excluded.display_name,
                            is_user_locked = 1,
                            updated_at = excluded.updated_at
                        """,
                        (db_num, new_folder, new_name, now_ts),
                    )

                    archive_conn.execute(
                        "UPDATE recent_messages SET sender = ? WHERE chat_id = ? AND chat_type = 'contact' AND from_me = 0",
                        (new_name, chat_id),
                    )

                    if pres_conn is not None and str(chat_id).startswith("export:"):
                        has_pc = pres_conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='preserved_chats'"
                        ).fetchone()
                        if has_pc:
                            pres_conn.execute(
                                "UPDATE preserved_chats SET subject = ? WHERE chat_id = ? AND chat_type = 'contact'",
                                (new_name, chat_id),
                            )

                    if old_folder and old_folder != new_folder:
                        old_prefix = f"Contacts/{old_folder}/"
                        new_prefix = f"Contacts/{new_folder}/"
                        renamed_prefixes.append((old_prefix, new_prefix))

                        _rewrite_archive_path_prefix(
                            archive_conn, "archive_copies", old_prefix, new_prefix, "", ()
                        )
                        _rewrite_archive_path_prefix(
                            archive_conn,
                            "recent_messages",
                            old_prefix,
                            new_prefix,
                            "",
                            (),
                        )
                        if pres_conn is not None:
                            _rewrite_archive_path_prefix(
                                pres_conn,
                                "preserved_messages",
                                old_prefix,
                                new_prefix,
                                "",
                                (),
                            )
                        if sweeper_conn is not None:
                            for tbl in ("adb_sweep_state", "adb_restore_state"):
                                has_tbl = sweeper_conn.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                    (tbl,),
                                ).fetchone()
                                if has_tbl:
                                    _rewrite_archive_path_prefix(
                                        sweeper_conn, tbl, old_prefix, new_prefix, "", ()
                                    )

                archive_conn.commit()
                archive_committed = True
                if pres_conn is not None:
                    pres_conn.commit()
                if sweeper_conn is not None:
                    sweeper_conn.commit()
                if renamed_prefixes:
                    with ctx.cache_write_lock:
                        cache_conn = ctx.get_cache()
                        has_vt = cache_conn.execute(
                            "SELECT 1 FROM sqlite_master "
                            "WHERE type='table' AND name='voice_transcriptions'"
                        ).fetchone()
                        if has_vt:
                            for old_prefix, new_prefix in renamed_prefixes:
                                _rewrite_archive_path_prefix(
                                    cache_conn,
                                    "voice_transcriptions",
                                    old_prefix,
                                    new_prefix,
                                    "",
                                    (),
                                )
                            cache_conn.commit()
            except Exception:
                if not archive_committed:
                    try:
                        archive_conn.rollback()
                    except sqlite3.Error:
                        pass
                for c in (pres_conn, sweeper_conn):
                    if c is not None:
                        try:
                            c.rollback()
                        except sqlite3.Error:
                            pass
                raise
            finally:
                if pres_conn is not None:
                    pres_conn.close()
                if sweeper_conn is not None:
                    sweeper_conn.close()

    except OSError as exc:
        if not archive_committed:
            for old_path, new_path in reversed(renamed_on_disk):
                try:
                    if new_path.exists() and not old_path.exists():
                        os.rename(new_path, old_path)
                except OSError:
                    pass
        return (
            jsonify(
                {
                    "error": (
                        f"Could not rename contact folder on disk ({exc}). "
                        "Close any open media players or Explorer windows in that folder and retry."
                    )
                }
            ),
            409,
        )
    except Exception as exc:
        if not archive_committed:
            for old_path, new_path in reversed(renamed_on_disk):
                try:
                    if new_path.exists() and not old_path.exists():
                        os.rename(new_path, old_path)
                except OSError:
                    pass
        return jsonify({"error": f"Failed to update contacts: {exc}"}), 500
    finally:
        if archive_committed:
            ctx.invalidate_contacts_cache()

    return jsonify({"updated": len(previews), "previews": previews})


@bp.route("/api/contacts/unlock", methods=["POST"])
def api_contacts_unlock():
    """Clear is_user_locked so future wab-archiver runs can sync from device."""
    ctx = get_viewer_context()
    payload = request.get_json(silent=True) or {}
    num = _canonical_number(str(payload.get("number") or ""))
    if not num:
        return jsonify({"error": "Contact number is required."}), 400

    archive_conn = ctx.get_archive()
    now_ts = int(time.time())
    with ctx.archive_lock:
        cur = archive_conn.execute(
            "UPDATE contacts SET is_user_locked = 0, updated_at = ? WHERE number = ?",
            (now_ts, num),
        )
        if cur.rowcount == 0:
            for item in _build_unified_contacts(ctx):
                if item["number"] == num and item["db_number"] != num:
                    cur = archive_conn.execute(
                        "UPDATE contacts SET is_user_locked = 0, updated_at = ? WHERE number = ?",
                        (now_ts, item["db_number"]),
                    )
                    break
        archive_conn.commit()
    if cur.rowcount == 0:
        return jsonify({"error": f"Contact {num} not found in archive database."}), 404

    ctx.invalidate_contacts_cache()
    return jsonify({"unlocked": num})


@bp.route("/api/contacts/import/parse", methods=["POST"])
def api_contacts_import_parse():
    """Parse an uploaded .vcf or .csv file and match against archive 1:1 contacts."""
    file_obj = request.files.get("file")
    if file_obj is None or not file_obj.filename:
        return jsonify({"error": "Please select a .vcf or .csv file to upload."}), 400

    raw_bytes = file_obj.read(10 * 1024 * 1024 + 1)
    if len(raw_bytes) > 10 * 1024 * 1024:
        return jsonify({"error": "Uploaded file exceeds 10 MiB limit."}), 413
    try:
        entries = parse_contact_file(file_obj.filename, raw_bytes)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    ctx = get_viewer_context()
    archive_contacts = _build_unified_contacts(ctx)
    matched = match_imported_contacts(entries, archive_contacts)
    return jsonify(matched)
