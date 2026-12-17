"""Avatar disk staging, atomic SQLite persistence, and status queries for web import."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .index import canonical_digits, get_avatars_dir
from .validation import (
    MAX_AVATAR_FILE_BYTES,
    MAX_MANIFEST_JSON_BYTES,
    MAX_TOTAL_AVATARS_BYTES,
    MAX_UPLOAD_ZIP_BYTES,
    MAX_ZIP_ENTRIES,
    UploadValidationError,
    _compute_account_overlap,
    _detect_image_ext,
    _normalize_row_for_db,
    _parse_and_validate_bundle,
    _spool_uploaded_zip,
    _validate_zip_member_path,
)

if TYPE_CHECKING:
    from ..context import ViewerContext

__all__ = [
    "ImportStorageError",
    "MAX_AVATAR_FILE_BYTES",
    "MAX_MANIFEST_JSON_BYTES",
    "MAX_TOTAL_AVATARS_BYTES",
    "MAX_UPLOAD_ZIP_BYTES",
    "MAX_ZIP_ENTRIES",
    "UploadValidationError",
    "_cleanup_orphaned_avatars",
    "_compute_account_overlap",
    "_detect_image_ext",
    "_normalize_row_for_db",
    "_parse_and_validate_bundle",
    "_read_status_payload",
    "_spool_uploaded_zip",
    "_stage_avatar_blobs",
    "_validate_zip_member_path",
    "clear_web_import",
    "import_web_bundle",
]


class ImportStorageError(RuntimeError):
    """Raised when staging avatar files or writing web_enrichment rows fails."""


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


def import_web_bundle(ctx: ViewerContext, src_stream: Any) -> dict[str, Any]:
    """Validate, stage avatars, atomically persist a web bundle, and return status payload."""
    spooled = _spool_uploaded_zip(src_stream)
    try:
        manifest, decoded_avatars = _parse_and_validate_bundle(spooled)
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
            raise ImportStorageError(
                f"Cannot write to avatars folder '{avatars_dir}' ({exc}). "
                "Ensure the output folder is writable."
            ) from exc
        except OSError as exc:
            raise ImportStorageError(f"Failed staging avatars on disk: {exc}") from exc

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
                        "SELECT DISTINCT avatar_filename FROM web_enrichment "
                        "WHERE avatar_filename IS NOT NULL"
                    ).fetchall()
                }
        except sqlite3.OperationalError as exc:
            for p in newly_written:
                p.unlink(missing_ok=True)
            raise ImportStorageError(f"Database error saving imported web data: {exc}") from exc
        except BaseException:
            for p in newly_written:
                p.unlink(missing_ok=True)
            raise

        _cleanup_orphaned_avatars(avatars_dir, referenced_names)

    ctx.invalidate_contacts_cache()
    status = _read_status_payload(ctx)
    status["ok"] = True
    return status


def clear_web_import(ctx: ViewerContext) -> None:
    """Delete all imported WhatsApp Web enrichment rows, sync metadata, and avatar files."""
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
