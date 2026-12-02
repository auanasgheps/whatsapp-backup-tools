"""Contact Management API routes: list, preview, apply, unlock, and import."""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

from flask import Blueprint, jsonify, request
from shared.db import build_contact_folder_name

from ..contacts_io import (
    match_imported_contacts,
    normalize_phone_digits,
    parse_contact_file,
)
from ..context import ViewerContext, get_viewer_context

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


def _load_1on1_chat_counts(ctx: ViewerContext) -> dict[str, tuple[str, int]]:
    """Return {canonical_digits: (chat_id, msg_count)} for phone-numbered 1:1 chats."""
    wa_conn = ctx.get_wa()
    if wa_conn is None:
        return {}

    result: dict[str, tuple[str, int]] = {}
    if ctx.source_type == "android":
        server_filter = (
            "j.server = 's.whatsapp.net'"
            if ctx.caps.has_jid_server
            else "j.raw_string LIKE '%@s.whatsapp.net'"
        )
        rows = wa_conn.execute(
            f"""
            SELECT j.user AS user_num, COUNT(m._id) AS msg_count
            FROM chat c
            JOIN jid j ON j._id = c.jid_row_id
            LEFT JOIN message m ON m.chat_row_id = c._id
            WHERE {server_filter}
              AND j.user IS NOT NULL
              AND j.user != ''
            GROUP BY c._id, j.user
            """
        ).fetchall()
        for r in rows:
            raw_user = str(r["user_num"]).split(":")[0].split(".")[0]
            canonical = _canonical_number(raw_user)
            if not canonical:
                continue
            cnt = int(r["msg_count"] or 0)
            prev = result.get(canonical)
            if prev is None or cnt > prev[1]:
                result[canonical] = (raw_user, cnt)
    elif ctx.source_type == "ios":
        rows = wa_conn.execute(
            """
            SELECT cs.ZCONTACTJID AS jid, COUNT(m.Z_PK) AS msg_count
            FROM ZWACHATSESSION cs
            LEFT JOIN ZWAMESSAGE m ON m.ZCHATSESSION = cs.Z_PK
            WHERE cs.ZSESSIONTYPE = 0
              AND cs.ZCONTACTJID LIKE '%@s.whatsapp.net'
            GROUP BY cs.Z_PK, cs.ZCONTACTJID
            """
        ).fetchall()
        for r in rows:
            jid = str(r["jid"] or "")
            raw_user = jid.split("@", 1)[0].split(":")[0]
            canonical = _canonical_number(raw_user)
            if not canonical:
                continue
            cnt = int(r["msg_count"] or 0)
            prev = result.get(canonical)
            if prev is None or cnt > prev[1]:
                result[canonical] = (jid, cnt)

    return result


def _build_unified_contacts(ctx: ViewerContext) -> list[dict]:
    """Merge .wa_media_archiver.db contacts with active 1:1 chats and disk state."""
    archive_conn = ctx.get_archive()
    media_counts = _load_folder_media_counts(archive_conn)
    chat_counts = _load_1on1_chat_counts(ctx)

    cols = {r[1] for r in archive_conn.execute("PRAGMA table_info(contacts)").fetchall()}
    has_lock = "is_user_locked" in cols
    has_upd = "updated_at" in cols
    select_cols = "number, folder, display_name"
    select_cols += ", is_user_locked" if has_lock else ", 0 AS is_user_locked"
    select_cols += ", updated_at" if has_upd else ", NULL AS updated_at"

    db_rows = archive_conn.execute(f"SELECT {select_cols} FROM contacts").fetchall()

    contacts_by_num: dict[str, dict] = {}
    contacts_root = ctx.output_root / "Contacts"

    for r in db_rows:
        raw_num = str(r["number"] or "").strip()
        canonical = _canonical_number(raw_num)
        if not canonical:
            continue
        folder = str(r["folder"] or "").strip()
        disp = str(r["display_name"] or "").strip()
        chat_info = chat_counts.get(canonical)
        has_folder = bool(folder) and (contacts_root / folder).is_dir()

        contacts_by_num[canonical] = {
            "number": canonical,
            "db_number": raw_num,
            "display_name": disp,
            "folder": folder if folder else None,
            "has_folder_on_disk": has_folder,
            "archived_media_count": media_counts.get(folder, 0) if folder else 0,
            "has_1on1_chat": chat_info is not None,
            "chat_id": chat_info[0] if chat_info is not None else canonical,
            "message_count": chat_info[1] if chat_info is not None else 0,
            "is_user_locked": bool(r["is_user_locked"]),
            "updated_at": r["updated_at"],
        }

    for canonical, (chat_id, msg_count) in chat_counts.items():
        if canonical in contacts_by_num:
            continue
        if msg_count <= 0:
            continue
        default_folder = build_contact_folder_name("", canonical)
        has_folder = (contacts_root / default_folder).is_dir()
        contacts_by_num[canonical] = {
            "number": canonical,
            "db_number": canonical,
            "display_name": "",
            "folder": default_folder if has_folder else None,
            "has_folder_on_disk": has_folder,
            "archived_media_count": media_counts.get(default_folder, 0) if has_folder else 0,
            "has_1on1_chat": True,
            "chat_id": chat_id,
            "message_count": msg_count,
            "is_user_locked": False,
            "updated_at": None,
        }

    items = list(contacts_by_num.values())
    items.sort(
        key=lambda c: (
            1 if c["display_name"] else 0,
            c["display_name"].lower(),
            c["number"],
        )
    )
    return items


@bp.route("/api/contacts")
def api_contacts_list():
    """Return unified contact list, summary counts, and sweeper presence."""
    ctx = get_viewer_context()
    items = _build_unified_contacts(ctx)
    unsaved_1on1 = sum(1 for c in items if not c["display_name"] and c["has_1on1_chat"])
    locked = sum(1 for c in items if c["is_user_locked"])
    saved = len(items) - unsaved_1on1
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
        num = _canonical_number(str(entry.get("number") or ""))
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
        new_folder = build_contact_folder_name(new_name, num)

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

    previews, errors = _compute_preview_items(ctx, updates)
    if errors:
        return jsonify({"error": errors[0], "errors": errors}), 400
    if any(p["collision"] for p in previews):
        return jsonify({"error": "Target folder already exists on disk for another contact."}), 409

    archive_conn = ctx.get_archive()
    qc = [tuple(r) for r in archive_conn.execute("PRAGMA quick_check").fetchall()]
    if qc != [("ok",)]:
        return jsonify({"error": f"Archive database integrity check failed: {qc}"}), 500

    contacts_root = ctx.output_root / "Contacts"
    renamed_on_disk: list[tuple[Path, Path]] = []

    try:
        # 1. Perform filesystem renames before committing DBs so PermissionError aborts cleanly
        for p in previews:
            old_folder = p["old_folder"]
            new_folder = p["new_folder"]
            if p["folder_exists_on_disk"] and old_folder and old_folder != new_folder:
                old_path = contacts_root / old_folder
                new_path = contacts_root / new_folder
                os.rename(old_path, new_path)
                renamed_on_disk.append((old_path, new_path))

        now_ts = int(time.time())
        pres_conn = _open_optional_rw_db(ctx.output_root / "preserved_messages.db")
        sweeper_conn = _open_optional_rw_db(ctx.output_root / ".wab-sweeper.db")

        try:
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

                if old_folder and old_folder != new_folder:
                    old_prefix = f"Contacts/{old_folder}/"
                    new_prefix = f"Contacts/{new_folder}/"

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
            if pres_conn is not None:
                pres_conn.commit()
            if sweeper_conn is not None:
                sweeper_conn.commit()
        except Exception:
            for c in (archive_conn, pres_conn, sweeper_conn):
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
        for old_path, new_path in reversed(renamed_on_disk):
            try:
                if new_path.exists() and not old_path.exists():
                    os.rename(new_path, old_path)
            except OSError:
                pass
        return jsonify({"error": f"Failed to update contacts: {exc}"}), 500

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

    raw_bytes = file_obj.read()
    try:
        entries = parse_contact_file(file_obj.filename, raw_bytes)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    ctx = get_viewer_context()
    archive_contacts = _build_unified_contacts(ctx)
    matched = match_imported_contacts(entries, archive_contacts)
    return jsonify(matched)
