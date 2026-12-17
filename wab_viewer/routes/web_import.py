"""WhatsApp Web enrichment ZIP upload, status, clear, and avatar serving routes."""

from __future__ import annotations

import contextlib
import sqlite3
import time
from pathlib import Path
from typing import Any

from flask import Blueprint, Response, jsonify, request, send_file

from ..context import get_viewer_context
from ..web_enrichment import (
    AVATAR_MIME_BY_EXT,
    UploadValidationError,
    _cleanup_orphaned_avatars,
    _compute_account_overlap,
    _normalize_row_for_db,
    _parse_and_validate_bundle,
    _read_status_payload,
    _spool_uploaded_zip,
    _stage_avatar_blobs,
    build_avatar_index_payload,
    canonical_digits,
    get_avatars_dir,
    resolve_avatar_file,
)

bp = Blueprint("web_import", __name__)


@bp.route("/api/web-import/status")
def api_web_import_status():
    """Return current WhatsApp Web enrichment import status and counts."""
    ctx = get_viewer_context()
    return jsonify(_read_status_payload(ctx))


@bp.route("/api/web-import/avatar-index")
def api_web_import_avatar_index():
    """Return compact map of entity keys and phone numbers with cached avatars."""
    ctx = get_viewer_context()
    return jsonify(build_avatar_index_payload(ctx))


@bp.route("/api/web-import/upload", methods=["POST"])
def api_web_import_upload():
    """Stream, validate, atomically merge, and index an exported WhatsApp Web zip bundle."""
    ctx = get_viewer_context()
    src = (
        request.files["file"].stream
        if (request.files and "file" in request.files)
        else request.stream
    )
    try:
        spooled = _spool_uploaded_zip(src)
    except UploadValidationError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        manifest, decoded_avatars = _parse_and_validate_bundle(spooled)
    except UploadValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        spooled.close()

    now_ms = int(time.time() * 1000)
    db_rows: list[tuple[Any, ...]] = []
    for c_entry in manifest["contacts"]:
        row = _normalize_row_for_db(c_entry, "contact", decoded_avatars, now_ms)
        if row is not None:
            db_rows.append(row)
    for g_entry in manifest["groups"]:
        row = _normalize_row_for_db(g_entry, "group", decoded_avatars, now_ms)
        if row is not None:
            db_rows.append(row)

    lid_rows: list[tuple[str, str, int]] = []
    for lm in manifest["lid_mappings"]:
        if not isinstance(lm, dict):
            continue
        lid_raw = str(lm.get("lid") or "").strip().lower()
        pn_raw = canonical_digits(str(lm.get("phone_digits") or ""))
        if lid_raw and pn_raw and not lid_raw.startswith("@"):
            lid_norm = lid_raw if lid_raw.endswith("@lid") else f"{lid_raw}@lid"
            lid_rows.append((lid_norm, pn_raw, now_ms))

    matched, unmatched, ratio, low_warning = _compute_account_overlap(
        ctx, manifest["contacts"], manifest["groups"], manifest["lid_mappings"]
    )

    avatars_dir = get_avatars_dir(ctx.output_root)
    source_meta = manifest.get("source_meta")
    if not isinstance(source_meta, dict):
        source_meta = {}

    upsert_sql = """
        INSERT INTO web_enrichment (
            entity_type, entity_id, pushname, about, about_ts,
            is_business, verified_name, business_level, is_smb, is_api,
            avatar_filename, source_updated_at, imported_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(entity_type, entity_id) DO UPDATE SET
            pushname = COALESCE(NULLIF(excluded.pushname, ''), web_enrichment.pushname),
            about = CASE
                WHEN excluded.about IS NOT NULL
                 AND (web_enrichment.about IS NULL
                      OR COALESCE(excluded.about_ts, 0) >= COALESCE(web_enrichment.about_ts, 0))
                THEN excluded.about
                ELSE web_enrichment.about
            END,
            about_ts = CASE
                WHEN excluded.about IS NOT NULL
                 AND (web_enrichment.about IS NULL
                      OR COALESCE(excluded.about_ts, 0) >= COALESCE(web_enrichment.about_ts, 0))
                THEN COALESCE(excluded.about_ts, web_enrichment.about_ts)
                ELSE web_enrichment.about_ts
            END,
            is_business = MAX(web_enrichment.is_business, excluded.is_business),
            verified_name = COALESCE(NULLIF(excluded.verified_name, ''), web_enrichment.verified_name),
            business_level = COALESCE(NULLIF(excluded.business_level, ''), web_enrichment.business_level),
            is_smb = MAX(web_enrichment.is_smb, excluded.is_smb),
            is_api = MAX(web_enrichment.is_api, excluded.is_api),
            avatar_filename = COALESCE(excluded.avatar_filename, web_enrichment.avatar_filename),
            source_updated_at = MAX(web_enrichment.source_updated_at, excluded.source_updated_at),
            imported_at = excluded.imported_at
    """

    imp_lock = getattr(ctx, "web_import_lock", None)
    with imp_lock if imp_lock is not None else contextlib.nullcontext():
        try:
            newly_written = _stage_avatar_blobs(avatars_dir, decoded_avatars)
        except PermissionError as exc:
            return (
                jsonify(
                    {
                        "error": (
                            f"Cannot write to avatars folder '{avatars_dir}' ({exc}). "
                            "Ensure the output folder is writable."
                        )
                    }
                ),
                500,
            )
        except OSError as exc:
            return jsonify({"error": f"Failed staging avatars on disk: {exc}"}), 500

        referenced_names: set[str] = set()
        try:
            with ctx.cache_write_lock:
                cache = ctx.get_cache()
                cache.execute("BEGIN IMMEDIATE")
                try:
                    if db_rows:
                        cache.executemany(upsert_sql, db_rows)
                    if lid_rows:
                        cache.executemany(
                            """
                            INSERT INTO web_lid_mappings (lid, phone_digits, imported_at)
                            VALUES (?, ?, ?)
                            ON CONFLICT(lid) DO UPDATE SET
                                phone_digits = excluded.phone_digits,
                                imported_at = excluded.imported_at
                            """,
                            lid_rows,
                        )
                    meta_pairs = [
                        ("web_import_at", str(now_ms)),
                        ("web_import_browser", str(source_meta.get("browser") or "")),
                        ("web_import_os", str(source_meta.get("os") or "")),
                        ("web_import_profile", str(source_meta.get("profile") or "")),
                        ("web_import_matched_chats", str(matched)),
                        ("web_import_unmatched_entries", str(unmatched)),
                        ("web_import_overlap_ratio", str(ratio)),
                        ("web_import_low_overlap", "1" if low_warning else "0"),
                    ]
                    cache.executemany(
                        "INSERT INTO sync_meta (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        meta_pairs,
                    )
                    cache.commit()
                except BaseException:
                    cache.rollback()
                    raise

                referenced_names = {
                    str(r[0])
                    for r in cache.execute(
                        "SELECT DISTINCT avatar_filename FROM web_enrichment WHERE avatar_filename IS NOT NULL"
                    ).fetchall()
                }
        except sqlite3.OperationalError as exc:
            for p in newly_written:
                p.unlink(missing_ok=True)
            return jsonify({"error": f"Database error saving imported web data: {exc}"}), 500
        except BaseException:
            for p in newly_written:
                p.unlink(missing_ok=True)
            raise

        _cleanup_orphaned_avatars(avatars_dir, referenced_names)

    ctx.invalidate_contacts_cache()

    status = _read_status_payload(ctx)
    status["ok"] = True
    return jsonify(status)


@bp.route("/api/web-import", methods=["DELETE"])
def api_web_import_clear():
    """Delete all imported WhatsApp Web enrichment rows, sync metadata, and avatar files."""
    ctx = get_viewer_context()
    imp_lock = getattr(ctx, "web_import_lock", None)
    with imp_lock if imp_lock is not None else contextlib.nullcontext():
        with ctx.cache_write_lock:
            cache = ctx.get_cache()
            cache.execute("BEGIN IMMEDIATE")
            try:
                cache.execute("DELETE FROM web_enrichment")
                cache.execute("DELETE FROM web_lid_mappings")
                cache.execute("DELETE FROM sync_meta WHERE key LIKE 'web_import_%'")
                cache.commit()
            except BaseException:
                cache.rollback()
                raise

        avatars_dir = get_avatars_dir(ctx.output_root)
        if avatars_dir.is_dir():
            for child in avatars_dir.iterdir():
                if child.is_file():
                    try:
                        child.unlink()
                    except OSError:
                        pass
            try:
                avatars_dir.rmdir()
            except OSError:
                pass

    ctx.invalidate_contacts_cache()
    return jsonify({"ok": True})


def _serve_avatar_file(file_path: Path | None) -> Response | tuple[Any, int]:
    """Send avatar file with exact MIME type and immutable/ETag headers."""
    if file_path is None:
        return jsonify({"error": "avatar not found"}), 404
    ext = file_path.suffix.lstrip(".").lower()
    mime = AVATAR_MIME_BY_EXT.get(ext, "application/octet-stream")
    resp = send_file(file_path, mimetype=mime, conditional=True)
    resp.headers["ETag"] = f'"{file_path.name}"'
    if request.args.get("v"):
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@bp.route("/api/avatar/phone/<digits>")
def api_avatar_by_phone(digits: str):
    """Serve cached avatar image matching a phone number or @lid alias."""
    ctx = get_viewer_context()
    path = resolve_avatar_file(ctx, "contact", "", digits)
    return _serve_avatar_file(path)


@bp.route("/api/avatar/<chat_type>/<path:chat_id>")
def api_avatar(chat_type: str, chat_id: str):
    """Serve cached avatar image for a contact chat_id, @lid, or group ID/@g.us JID."""
    if chat_type not in ("contact", "group"):
        return jsonify({"error": "invalid chat_type"}), 400
    ctx = get_viewer_context()
    explicit_phone = (request.args.get("phone") or "").strip() or None
    path = resolve_avatar_file(ctx, chat_type, chat_id, explicit_phone)
    return _serve_avatar_file(path)
