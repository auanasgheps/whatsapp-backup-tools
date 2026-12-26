"""Orphaned Android media detection, archiving, and CSV reporting."""

from __future__ import annotations

import csv
import logging
import os
import shutil
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from shared import db, hashing

from .progress import ProgressReporter

ORPHAN_DIR_NAME = "_Orphaned"

IGNORED_DIR_NAMES: frozenset[str] = frozenset(
    {
        "whatsapp profile photos",
        "whatsapp business profile photos",
        "whatsapp stickers",
        "whatsapp business stickers",
        "whatsapp backup excluded stickers",
        "whatsapp business backup excluded stickers",
    }
)

IGNORED_FILENAMES: frozenset[str] = frozenset(
    {
        ".nomedia",
        ".ds_store",
        "thumbs.db",
        "desktop.ini",
    }
)

IGNORED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".mcrypt1",
        ".crypt14",
        ".crypt15",
        ".tmp",
        ".part",
    }
)


@dataclass(frozen=True)
class OrphanCandidate:
    """Represents a single unreferenced source media file under WhatsApp/Media."""

    rel_media_path: str
    rel_under_media: str
    category: str
    source_path: str
    size_bytes: int
    mtime: float


@dataclass
class OrphanRunResult:
    """Summary counters and CSV report rows produced by an orphan archival run."""

    copied: int
    hardlinked: int
    skipped_existing: int
    warnings: int
    total_bytes: int
    report_rows: list[dict[str, Any]]


def is_ignored_dir(dir_name: str) -> bool:
    """Return True if a directory name is a cache, system, profile-photo, or sticker folder."""
    return dir_name.startswith(".") or dir_name.lower() in IGNORED_DIR_NAMES


def is_ignored_file(file_name: str) -> bool:
    """Return True if a file name is a system/temp/encrypted artifact."""
    lower = file_name.lower()
    if file_name.startswith("._") or lower in IGNORED_FILENAMES:
        return True
    _, ext = os.path.splitext(lower)
    return ext in IGNORED_EXTENSIONS


def _normalize_rel_path(path: str) -> str:
    """Normalize a relative Media/... path for cross-platform comparison."""
    normalized = path.replace("\\", "/").lstrip("/").casefold()
    for prefix in ("whatsapp/", "whatsapp business/"):
        if normalized.startswith(prefix) and normalized[len(prefix) :].startswith("media/"):
            return normalized[len(prefix) :]
    return normalized


def _is_within_dir(base_dir_real: str, candidate_path: str) -> bool:
    """Return True when candidate_path resolves strictly inside base_dir_real."""
    cand_real = os.path.realpath(candidate_path)
    if cand_real == base_dir_real:
        return False
    try:
        return os.path.commonpath([base_dir_real, cand_real]) == base_dir_real
    except ValueError:
        return False


def _build_report_row(
    cand: OrphanCandidate,
    archive_path: str,
    md5_hex: str,
    status: str,
    tz: Any,
) -> dict[str, Any]:
    """Build a single CSV report dictionary for an evaluated orphan candidate."""
    mtime_human = datetime.fromtimestamp(cand.mtime, tz=tz).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "original_path": cand.rel_media_path,
        "archive_path": archive_path,
        "category": cand.category,
        "size_bytes": cand.size_bytes,
        "mtime_human": mtime_human,
        "md5": md5_hex,
        "status": status,
    }


def format_bytes(num_bytes: int) -> str:
    """Format a byte count as a human-readable string."""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{int(num_bytes)} B"


def collect_referenced_media_paths(cursor: sqlite3.Cursor) -> set[str]:
    """
    Collect all media file paths referenced anywhere in msgstore.db.

    Intentionally ignores --since, --limit, and HD dedup filters so active
    media is never misclassified as orphaned.
    """
    referenced: set[str] = set()
    tables = {row[0] for row in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "message_media" in tables:
        for (fp,) in cursor.execute(
            "SELECT DISTINCT file_path FROM message_media "
            "WHERE file_path IS NOT NULL AND file_path != ''"
        ):
            referenced.add(_normalize_rel_path(fp))
    if "extended_media_data" in tables:
        for (fp,) in cursor.execute(
            "SELECT DISTINCT file_path FROM extended_media_data "
            "WHERE file_path IS NOT NULL AND file_path != ''"
        ):
            referenced.add(_normalize_rel_path(fp))
    if "sticker_audio_media" in tables:
        for (fp,) in cursor.execute(
            "SELECT DISTINCT file_path FROM sticker_audio_media "
            "WHERE file_path IS NOT NULL AND file_path != ''"
        ):
            referenced.add(_normalize_rel_path(fp))
    return referenced


def collect_archived_original_paths(conn: sqlite3.Connection | None, output_root: str) -> set[str]:
    """
    Collect normalized original_path values from archive_copies whose archived
    destination still exists on disk.
    """
    if conn is None:
        return set()
    archived: set[str] = set()
    rows = conn.execute(
        "SELECT DISTINCT original_path, archive_path FROM archive_copies "
        "WHERE original_path IS NOT NULL AND original_path != ''"
    ).fetchall()
    for orig_path, arc_path in rows:
        if not arc_path:
            continue
        abs_arc = os.path.join(output_root, *arc_path.split("/"))
        if os.path.isfile(db.ensure_long_path(abs_arc)):
            archived.add(_normalize_rel_path(orig_path))
    return archived


def _pick_better_candidate(
    existing: OrphanCandidate,
    challenger: OrphanCandidate,
    logger: logging.Logger,
) -> OrphanCandidate:
    """Resolve a multi-root collision using largest-wins, deduplicating identical MD5s."""
    if challenger.size_bytes > existing.size_bytes:
        return challenger
    if challenger.size_bytes < existing.size_bytes:
        return existing
    if hashing.file_md5(db.ensure_long_path(existing.source_path)) == hashing.file_md5(
        db.ensure_long_path(challenger.source_path)
    ):
        return existing
    logger.warning(
        f"ORPHAN CONFLICT {existing.rel_media_path} — same size, different content; "
        f"using {existing.source_path}"
    )
    return existing


def scan_orphan_candidates(
    wa_roots: list[str],
    referenced_paths: set[str],
    archived_paths: set[str],
    logger: logging.Logger,
) -> list[OrphanCandidate]:
    """
    Walk <root>/Media across all wa_roots and return deduplicated OrphanCandidates.
    """
    by_norm_rel: dict[str, OrphanCandidate] = {}

    for root in wa_roots:
        media_root = os.path.join(root, "Media")
        if not os.path.isdir(db.ensure_long_path(media_root)):
            continue

        for dirpath, dirnames, filenames in os.walk(db.ensure_long_path(media_root)):
            dirnames[:] = sorted(d for d in dirnames if not is_ignored_dir(d))

            rel_dir = os.path.relpath(dirpath, db.ensure_long_path(media_root))
            rel_dir_posix = "" if rel_dir == "." else rel_dir.replace("\\", "/")

            for fname in sorted(filenames):
                if is_ignored_file(fname):
                    continue
                src_path = os.path.join(dirpath, fname)
                lp_src = db.ensure_long_path(src_path)
                if os.path.islink(lp_src) or not os.path.isfile(lp_src):
                    continue
                try:
                    stat = os.stat(lp_src)
                except OSError as e:
                    logger.warning(f"Cannot stat orphan candidate {src_path}: {e}")
                    continue
                if stat.st_size == 0:
                    continue

                rel_under_media = f"{rel_dir_posix}/{fname}" if rel_dir_posix else fname
                rel_media_path = f"Media/{rel_under_media}"
                norm_key = _normalize_rel_path(rel_media_path)

                if norm_key in referenced_paths or norm_key in archived_paths:
                    continue

                category = rel_under_media.split("/", 1)[0] if "/" in rel_under_media else "(root)"
                candidate = OrphanCandidate(
                    rel_media_path=rel_media_path,
                    rel_under_media=rel_under_media,
                    category=category,
                    source_path=src_path,
                    size_bytes=stat.st_size,
                    mtime=stat.st_mtime,
                )

                if norm_key in by_norm_rel:
                    by_norm_rel[norm_key] = _pick_better_candidate(
                        by_norm_rel[norm_key], candidate, logger
                    )
                else:
                    by_norm_rel[norm_key] = candidate

    return sorted(by_norm_rel.values(), key=lambda c: c.rel_under_media.casefold())


def _resolve_orphan_dest(
    dest_path: str,
    src_hash: bytes,
    logger: logging.Logger,
) -> tuple[str, bool]:
    """
    Determine the destination path for an orphan copy.

    Returns (path, already_exists). If an identical file (by MD5) already exists
    at dest_path or one of its _1, _2, ... collision variants, returns
    (existing_path, True). Otherwise returns (dest_path_or_suffixed, False).
    """
    base, ext = os.path.splitext(dest_path)
    candidate = dest_path
    counter = 0
    while os.path.exists(db.ensure_long_path(candidate)):
        if hashing.file_md5(db.ensure_long_path(candidate)) == src_hash:
            return candidate, True
        counter += 1
        candidate = f"{base}_{counter}{ext}"
    if counter > 0:
        logger.warning(f"ORPHAN COLLISION (same name, different content) -> {candidate}")
    return candidate, False


def _copy_or_link_orphan(
    src_path: str,
    dest_path: str,
    src_hash: bytes,
    link_duplicates: bool,
    hash_to_canonical: dict[bytes, str],
    logger: logging.Logger,
) -> tuple[str, bool]:
    """
    Copy or hardlink an orphan file to dest_path, preserving mtime.

    Returns (status, ok) where status is 'hardlinked' or 'copied'.
    """
    lp_dest = db.ensure_long_path(dest_path)
    os.makedirs(db.ensure_long_path(os.path.dirname(dest_path)), exist_ok=True)

    if link_duplicates:
        canonical = hash_to_canonical.get(src_hash)
        if canonical and canonical != dest_path and os.path.isfile(db.ensure_long_path(canonical)):
            try:
                os.link(db.ensure_long_path(canonical), lp_dest)
                logger.debug(f"ORPHAN LINKED: {canonical} -> {dest_path}")
                return "hardlinked", True
            except OSError as e:
                logger.warning(
                    f"Could not hard link orphan {canonical} -> {dest_path} ({e}). Falling back to copy."
                )

    try:
        shutil.copy2(db.ensure_long_path(src_path), lp_dest)
        logger.debug(f"ORPHAN COPIED: {src_path} -> {dest_path}")
        if src_hash not in hash_to_canonical:
            hash_to_canonical[src_hash] = dest_path
        return "copied", True
    except OSError as e:
        logger.error(f"ERROR copying orphan {src_path} -> {dest_path}: {e}")
        return "copied", False


def archive_orphans(
    cursor: sqlite3.Cursor,
    archive_conn: sqlite3.Connection | None,
    wa_roots: list[str],
    output_root: str,
    logger: logging.Logger,
    dry_run: bool,
    link_duplicates: bool,
    hash_to_canonical: dict[bytes, str],
    tz: Any,
) -> OrphanRunResult:
    """
    Scan wa_roots for unreferenced Android media and archive them under <output>/_Orphaned/.
    """
    referenced_paths = collect_referenced_media_paths(cursor)
    archived_paths = collect_archived_original_paths(archive_conn, output_root)
    candidates = scan_orphan_candidates(wa_roots, referenced_paths, archived_paths, logger)

    if not candidates:
        logger.info("No orphaned media files found.")
        return OrphanRunResult(
            copied=0,
            hardlinked=0,
            skipped_existing=0,
            warnings=0,
            total_bytes=0,
            report_rows=[],
        )

    logger.info(f"Found {len(candidates):,} orphaned media file(s) to evaluate.")
    progress = ProgressReporter(
        "Archiving orphaned media", len(candidates), logger, sys.stderr, 0.2
    )

    copied = 0
    hardlinked = 0
    skipped_existing = 0
    warnings = 0
    total_bytes = 0
    report_rows: list[dict[str, Any]] = []

    orphan_root_real = os.path.realpath(os.path.join(output_root, ORPHAN_DIR_NAME))

    try:
        for i, cand in enumerate(candidates, 1):
            rel_parts = cand.rel_under_media.split("/")
            dest_path = os.path.join(output_root, ORPHAN_DIR_NAME, *rel_parts)
            if not _is_within_dir(orphan_root_real, dest_path):
                logger.warning(
                    f"Skipping unsafe orphan path outside {ORPHAN_DIR_NAME}: {cand.rel_under_media}"
                )
                warnings += 1
                report_rows.append(
                    _build_report_row(
                        cand,
                        f"{ORPHAN_DIR_NAME}/{cand.rel_under_media}",
                        "",
                        "error",
                        tz,
                    )
                )
                progress.update(
                    i,
                    {
                        "Copied": copied + hardlinked,
                        "Skipped": skipped_existing,
                        "Warnings": warnings,
                    },
                )
                continue
            try:
                src_hash = hashing.file_md5(db.ensure_long_path(cand.source_path))
            except OSError as e:
                logger.error(f"ERROR reading orphan {cand.source_path}: {e}")
                warnings += 1
                report_rows.append(
                    _build_report_row(
                        cand,
                        f"{ORPHAN_DIR_NAME}/{cand.rel_under_media}",
                        "",
                        "error",
                        tz,
                    )
                )
                progress.update(
                    i,
                    {
                        "Copied": copied + hardlinked,
                        "Skipped": skipped_existing,
                        "Warnings": warnings,
                    },
                )
                continue

            resolved, already_exists = _resolve_orphan_dest(dest_path, src_hash, logger)
            archive_rel = os.path.relpath(resolved, output_root).replace("\\", "/")

            if already_exists:
                skipped_existing += 1
                status = "skipped_existing"
            elif dry_run:
                if link_duplicates and src_hash in hash_to_canonical:
                    hardlinked += 1
                    status = "hardlinked"
                else:
                    copied += 1
                    status = "copied"
                    if src_hash not in hash_to_canonical:
                        hash_to_canonical[src_hash] = resolved
                total_bytes += cand.size_bytes
            else:
                status, ok = _copy_or_link_orphan(
                    cand.source_path,
                    resolved,
                    src_hash,
                    link_duplicates,
                    hash_to_canonical,
                    logger,
                )
                if ok:
                    if status == "hardlinked":
                        hardlinked += 1
                    else:
                        copied += 1
                    total_bytes += cand.size_bytes
                else:
                    warnings += 1
                    status = "error"

            report_rows.append(_build_report_row(cand, archive_rel, src_hash.hex(), status, tz))
            progress.update(
                i,
                {
                    "Copied": copied + hardlinked,
                    "Skipped": skipped_existing,
                    "Warnings": warnings,
                },
            )
    finally:
        progress.finish(
            {
                "Copied": copied + hardlinked,
                "Skipped": skipped_existing,
                "Warnings": warnings,
            }
        )

    return OrphanRunResult(
        copied=copied,
        hardlinked=hardlinked,
        skipped_existing=skipped_existing,
        warnings=warnings,
        total_bytes=total_bytes,
        report_rows=report_rows,
    )


def write_orphan_report(
    report_path: str, rows: list[dict[str, Any]], logger: logging.Logger
) -> None:
    """Write the orphaned media audit report to a UTF-8 CSV file."""
    if not rows:
        logger.debug("No orphaned media entries to report.")
        return
    fieldnames = [
        "original_path",
        "archive_path",
        "category",
        "size_bytes",
        "mtime_human",
        "md5",
        "status",
    ]
    with open(db.ensure_long_path(report_path), "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    logger.debug(f"Orphaned media report written to: {report_path} ({len(rows)} entries)")
