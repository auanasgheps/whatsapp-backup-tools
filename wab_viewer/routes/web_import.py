"""WhatsApp Web enrichment ZIP upload, status, clear, and avatar serving routes."""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from flask import Blueprint, Response, jsonify, request, send_file

from ..context import ViewerContext, get_viewer_context
from ..web_enrichment import (
    AVATAR_MIME_BY_EXT,
    _load_contact_chat_ident_map,
    _load_group_row_to_jid_map,
    build_avatar_index_payload,
    canonical_digits,
    get_avatars_dir,
    normalize_group_jid,
    resolve_avatar_file,
)

bp = Blueprint("web_import", __name__)

MAX_UPLOAD_ZIP_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_JSON_BYTES = 32 * 1024 * 1024
MAX_AVATAR_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_AVATARS_BYTES = 256 * 1024 * 1024
MAX_ZIP_ENTRIES = 100_000
_SAFE_ARC_AVATAR_RE = re.compile(r"^avatars/[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class UploadValidationError(ValueError):
    """Raised when an uploaded WhatsApp Web bundle fails validation."""


def _detect_image_ext(raw: bytes) -> str | None:
    """Validate strict magic bytes for JPEG, PNG, or WebP images."""
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    return None


def _validate_zip_member_path(name: str) -> None:
    """Reject Zip Slip paths containing traversal, backslashes, or drive prefixes."""
    if not name or "\\" in name or name.startswith("/") or ":" in name:
        raise UploadValidationError(f"Unsafe zip member path: {name!r}")
    parts = PurePosixPath(name).parts
    if any(p in ("", ".", "..") for p in parts):
        raise UploadValidationError(f"Path traversal in zip member: {name!r}")


def _spool_uploaded_zip() -> tempfile.SpooledTemporaryFile[bytes]:
    """Stream multipart or raw uploaded zip payload into a disk-backed SpooledTemporaryFile."""
    spooled: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(
        max_size=2 * 1024 * 1024
    )
    total = 0
    chunk_size = 64 * 1024

    try:
        if request.files and "file" in request.files:
            src = request.files["file"].stream
        else:
            src = request.stream

        while True:
            chunk = src.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_UPLOAD_ZIP_BYTES:
                raise UploadValidationError(
                    f"Upload exceeds {MAX_UPLOAD_ZIP_BYTES // (1024 * 1024)} MiB size limit."
                )
            spooled.write(chunk)

        if total == 0:
            raise UploadValidationError("No zip file payload received.")
        spooled.seek(0)
        return spooled
    except BaseException:
        spooled.close()
        raise


def _parse_and_validate_bundle(
    spooled: tempfile.SpooledTemporaryFile[bytes],
) -> tuple[dict[str, Any], dict[str, tuple[str, bytes]]]:
    """Validate manifest.json schema, Zip Slip, zip-bomb caps, and avatar image bytes."""
    try:
        zf = zipfile.ZipFile(spooled, "r")
    except zipfile.BadZipFile as exc:
        raise UploadValidationError(f"Invalid zip file: {exc}") from exc

    with zf:
        infos_by_name: dict[str, zipfile.ZipInfo] = {}
        for idx, info in enumerate(zf.infolist(), start=1):
            if idx > MAX_ZIP_ENTRIES:
                raise UploadValidationError(
                    f"Zip archive exceeds maximum entry limit ({MAX_ZIP_ENTRIES})."
                )
            _validate_zip_member_path(info.filename)
            infos_by_name[info.filename] = info

        m_info = infos_by_name.get("manifest.json")
        if m_info is None:
            raise UploadValidationError("Bundle is missing manifest.json.")
        if m_info.file_size > MAX_MANIFEST_JSON_BYTES:
            raise UploadValidationError("manifest.json exceeds maximum decompressed size.")

        with zf.open(m_info, "r") as mf:
            raw_manifest = mf.read(MAX_MANIFEST_JSON_BYTES + 1)
        if len(raw_manifest) > MAX_MANIFEST_JSON_BYTES:
            raise UploadValidationError("manifest.json decompressed payload exceeds limit.")

        try:
            manifest = json.loads(raw_manifest.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise UploadValidationError(f"Malformed manifest.json: {exc}") from exc

        if (
            not isinstance(manifest, dict)
            or type(manifest.get("schema_version")) is not int
            or manifest.get("schema_version") != 1
        ):
            raise UploadValidationError("Unsupported manifest.json schema_version (expected 1).")
        if (
            not isinstance(manifest.get("contacts"), list)
            or not isinstance(manifest.get("groups"), list)
            or not isinstance(manifest.get("lid_mappings"), list)
        ):
            raise UploadValidationError(
                "manifest.json is missing required contacts/groups/lid lists."
            )

        referenced_avatars: set[str] = set()
        for entry in manifest["contacts"] + manifest["groups"]:
            if not isinstance(entry, dict):
                raise UploadValidationError("Malformed entry inside manifest.json.")
            av = entry.get("avatar_file")
            if av is not None:
                if not isinstance(av, str) or not _SAFE_ARC_AVATAR_RE.match(av):
                    raise UploadValidationError(f"Invalid avatar_file reference: {av!r}")
                referenced_avatars.add(av)

        decoded_avatars: dict[str, tuple[str, bytes]] = {}
        total_avatar_bytes = 0
        for arc_name in sorted(referenced_avatars):
            av_info = infos_by_name.get(arc_name)
            if av_info is None:
                raise UploadValidationError(f"Referenced avatar missing from zip: {arc_name}")
            if av_info.file_size > MAX_AVATAR_FILE_BYTES:
                raise UploadValidationError(f"Avatar exceeds per-file size cap: {arc_name}")

            with zf.open(av_info, "r") as af:
                img_bytes = af.read(MAX_AVATAR_FILE_BYTES + 1)
            if len(img_bytes) > MAX_AVATAR_FILE_BYTES:
                raise UploadValidationError(f"Avatar decompressed payload too large: {arc_name}")
            total_avatar_bytes += len(img_bytes)
            if total_avatar_bytes > MAX_TOTAL_AVATARS_BYTES:
                raise UploadValidationError("Total decompressed avatar payload exceeds limit.")

            ext = _detect_image_ext(img_bytes)
            if ext is None:
                raise UploadValidationError(
                    f"Avatar is not a valid JPEG/PNG/WebP image: {arc_name}"
                )
            sha_prefix = hashlib.sha256(img_bytes).hexdigest()[:16]
            canonical_name = f"{sha_prefix}.{ext}"
            decoded_avatars[arc_name] = (canonical_name, img_bytes)

        return manifest, decoded_avatars


def _compute_account_overlap(
    ctx: ViewerContext,
    contacts: list[dict[str, Any]],
    groups: list[dict[str, Any]],
    lid_mappings: list[Any],
) -> tuple[int, int, float, bool]:
    """Compare incoming web entries against local archive identities to warn on wrong accounts."""
    archive_phones: set[str] = set()
    archive_lids: set[str] = set()
    archive_groups: set[str] = set()

    for cid, (pn, lid) in _load_contact_chat_ident_map(ctx).items():
        if pn:
            archive_phones.add(pn)
        elif not lid and not cid.lower().endswith("@lid"):
            d = canonical_digits(cid)
            if d:
                archive_phones.add(d)
        if lid:
            archive_lids.add(lid)
        if cid.lower().endswith("@lid"):
            archive_lids.add(cid.lower())

    try:
        arch_rows = ctx.get_archive().execute("SELECT number FROM contacts").fetchall()
        for ar in arch_rows:
            d = canonical_digits(str(ar[0] or ""))
            if d:
                archive_phones.add(d)
    except sqlite3.OperationalError:
        pass

    for gjid in _load_group_row_to_jid_map(ctx).values():
        archive_groups.add(gjid)

    incoming_lid_to_phone: dict[str, str] = {}
    for lm in lid_mappings:
        if not isinstance(lm, dict):
            continue
        lid_raw = str(lm.get("lid") or "").strip().lower()
        pn_raw = canonical_digits(str(lm.get("phone_digits") or ""))
        if lid_raw and pn_raw and not lid_raw.startswith("@"):
            lid_norm = lid_raw if lid_raw.endswith("@lid") else f"{lid_raw}@lid"
            incoming_lid_to_phone[lid_norm] = pn_raw

    total_archive_ids = len(archive_phones) + len(archive_lids) + len(archive_groups)
    matched = 0
    unmatched = 0

    for item in contacts:
        etype = str(item.get("entity_type") or "contact").strip().lower()
        raw_id = str(item.get("entity_id") or "").strip()
        if etype == "contact":
            eid = canonical_digits(raw_id)
            if eid and eid in archive_phones:
                matched += 1
            else:
                unmatched += 1
        elif etype == "lid":
            low = raw_id.lower()
            lid_norm = low if low.endswith("@lid") else f"{low}@lid"
            mapped_pn = incoming_lid_to_phone.get(lid_norm)
            if (
                low
                and not low.startswith("@")
                and (
                    lid_norm in archive_lids
                    or (mapped_pn is not None and mapped_pn in archive_phones)
                )
            ):
                matched += 1
            else:
                unmatched += 1
        else:
            unmatched += 1

    for grp in groups:
        gjid = normalize_group_jid(grp.get("entity_id"))
        if gjid and gjid in archive_groups:
            matched += 1
        else:
            unmatched += 1

    comparable_total = matched + unmatched
    ratio = (matched / comparable_total) if comparable_total > 0 else 1.0
    low_warning = total_archive_ids >= 5 and comparable_total >= 5 and ratio < 0.10
    return matched, unmatched, round(ratio, 4), low_warning


def _normalize_row_for_db(
    entry: dict[str, Any],
    default_type: str,
    avatar_map: dict[str, tuple[str, bytes]],
    now_ms: int,
) -> tuple[Any, ...] | None:
    """Validate and normalize one contact/group dict into a web_enrichment INSERT tuple."""
    raw_type = str(entry.get("entity_type") or default_type).strip().lower()
    raw_id = str(entry.get("entity_id") or "").strip()
    if raw_type == "group":
        eid = normalize_group_jid(raw_id)
        if eid is None:
            return None
    elif raw_type == "lid":
        low = raw_id.lower()
        if not low or low.startswith("@"):
            return None
        eid = low if low.endswith("@lid") else f"{low}@lid"
    elif raw_type == "contact":
        eid = canonical_digits(raw_id)
        if not eid:
            return None
    else:
        return None

    av_arc = entry.get("avatar_file")
    av_filename = (
        avatar_map[av_arc][0] if isinstance(av_arc, str) and av_arc in avatar_map else None
    )

    about = entry.get("about")
    about_str = str(about).strip() if isinstance(about, str) and about.strip() else None
    raw_about_ts = entry.get("about_ts")
    about_ts = (
        int(raw_about_ts)
        if isinstance(raw_about_ts, (int, float))
        and not isinstance(raw_about_ts, bool)
        and math.isfinite(raw_about_ts)
        and raw_about_ts > 0
        else None
    )

    push = entry.get("pushname")
    push_str = str(push).strip() if isinstance(push, str) and push.strip() else None
    vname = entry.get("verified_name")
    vname_str = str(vname).strip() if isinstance(vname, str) and vname.strip() else None
    blevel = entry.get("business_level")
    blevel_str = str(blevel).strip() if isinstance(blevel, str) and blevel.strip() else None
    src_upd = entry.get("source_updated_at")
    src_upd_int = (
        int(src_upd)
        if isinstance(src_upd, (int, float))
        and not isinstance(src_upd, bool)
        and math.isfinite(src_upd)
        and src_upd > 0
        else 0
    )

    return (
        raw_type,
        eid,
        push_str,
        about_str,
        about_ts,
        1 if entry.get("is_business") else 0,
        vname_str,
        blevel_str,
        1 if entry.get("is_smb") else 0,
        1 if entry.get("is_api") else 0,
        av_filename,
        src_upd_int,
        now_ms,
    )


def _stage_avatar_blobs(
    avatars_dir: Path, decoded_avatars: dict[str, tuple[str, bytes]]
) -> list[Path]:
    """Atomically write new content-addressed avatars to disk, returning newly created paths."""
    avatars_dir.mkdir(parents=True, exist_ok=True)
    written_paths: list[Path] = []
    seen_targets: set[str] = set()

    try:
        for canonical_name, img_bytes in decoded_avatars.values():
            if canonical_name in seen_targets:
                continue
            seen_targets.add(canonical_name)
            dest = avatars_dir / canonical_name
            if dest.is_file():
                continue
            fd, tmp_name = tempfile.mkstemp(prefix=".av_", suffix=".tmp", dir=str(avatars_dir))
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                tmp_path.write_bytes(img_bytes)
                os.replace(tmp_path, dest)
                written_paths.append(dest)
            except BaseException:
                if tmp_path.exists():
                    tmp_path.unlink()
                raise
    except BaseException:
        for p in written_paths:
            p.unlink(missing_ok=True)
        raise

    return written_paths


def _cleanup_orphaned_avatars(avatars_dir: Path, referenced_names: set[str]) -> None:
    """Remove stale avatar files in .avatars/ not referenced by any web_enrichment row."""
    if not avatars_dir.is_dir():
        return
    try:
        for child in avatars_dir.iterdir():
            if child.is_file() and child.name not in referenced_names:
                try:
                    child.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def _read_status_payload(ctx: ViewerContext) -> dict[str, Any]:
    """Query web_enrichment counts and sync_meta web_import_* status."""
    cache = ctx.get_cache()
    meta_rows = cache.execute(
        "SELECT key, value FROM sync_meta WHERE key LIKE 'web_import_%'"
    ).fetchall()
    meta = {str(r[0]): r[1] for r in meta_rows}

    counts_rows = cache.execute(
        """
        SELECT entity_type, COUNT(*) AS cnt, COUNT(avatar_filename) AS av_cnt
        FROM web_enrichment
        GROUP BY entity_type
        """
    ).fetchall()
    by_type = {str(r[0]): int(r[1]) for r in counts_rows}
    av_distinct = cache.execute(
        "SELECT COUNT(DISTINCT avatar_filename) FROM web_enrichment WHERE avatar_filename IS NOT NULL"
    ).fetchone()[0]
    lid_count = cache.execute("SELECT COUNT(*) FROM web_lid_mappings").fetchone()[0]

    imported_at_raw = meta.get("web_import_at")
    imported_at = int(imported_at_raw) if imported_at_raw and imported_at_raw.isdigit() else None
    has_data = bool(by_type or lid_count or imported_at)

    return {
        "has_data": has_data,
        "imported_at": imported_at,
        "contacts_count": by_type.get("contact", 0) + by_type.get("lid", 0),
        "groups_count": by_type.get("group", 0),
        "lid_mappings_count": int(lid_count or 0),
        "avatars_count": int(av_distinct or 0),
        "source_meta": {
            "os": meta.get("web_import_os") or "",
            "browser": meta.get("web_import_browser") or "",
            "profile": meta.get("web_import_profile") or "",
        },
        "matched_chats": int(meta.get("web_import_matched_chats") or 0),
        "unmatched_entries": int(meta.get("web_import_unmatched_entries") or 0),
        "overlap_ratio": float(meta.get("web_import_overlap_ratio") or 1.0),
        "low_overlap_warning": meta.get("web_import_low_overlap") == "1",
    }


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
    try:
        spooled = _spool_uploaded_zip()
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
