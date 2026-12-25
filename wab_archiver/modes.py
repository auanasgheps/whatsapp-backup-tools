"""Secondary CLI execution modes: restore and update-metadata."""

from __future__ import annotations

import argparse
import csv
import logging
import os
import shutil
import sys

from shared import db, hashing, metadata_writer

from . import archive_db
from .file_utils import set_file_times
from .progress import ProgressReporter

file_md5 = hashing.file_md5


def run_restore_mode(args, logger):
    """
    Reconstruct the original WhatsApp Media/ folder structure from the archive.
    Queries .wa_media_archiver.db to determine original file paths and their archive copies.
    The reconstructed tree is written to <output>/Media/.
    """
    conn = archive_db.open_archive_db(args.output)
    try:
        archive_db.check_db_health(conn, logger)
        file_count = conn.execute(
            "SELECT COUNT(DISTINCT original_path) FROM archive_copies "
            "WHERE original_path NOT LIKE 'vcard:%' AND original_path NOT LIKE ?",
            (f"{db.EXPORT_ZIP_PREFIX}%",),
        ).fetchone()[0]
        if file_count == 0:
            logger.error(
                "No restore data found in the archive database.\n"
                "  No files have been archived yet. Re-run the archiver (forward mode) "
                "to build the restore data, then run restore mode again."
            )
            raise SystemExit(1)

        has_ios = conn.execute(
            "SELECT 1 FROM archive_copies WHERE original_path LIKE 'Message/%' LIMIT 1"
        ).fetchone()
        has_android = conn.execute(
            "SELECT 1 FROM archive_copies WHERE original_path LIKE 'Media/%' LIMIT 1"
        ).fetchone()
        if has_ios and not has_android:
            logger.error(
                "Restore mode is only supported for Android archives. "
                "iOS original paths cannot be reconstructed into a usable media folder."
            )
            raise SystemExit(1)
        if has_ios and has_android:
            logger.warning(
                "This archive contains both iOS and Android entries. "
                "Only Android entries (Media/...) will be restored."
            )

        logger.info(f"Restore data loaded: {file_count} unique original file(s).")

        stats = {"restored": 0, "skipped": 0, "unrestorable": 0, "warnings": 0}
        report_rows = []
        restore_report_path = os.path.join(args.output, "restore_report.csv")

        restore_map: dict[str, list[str]] = {}
        for original_path, archive_path in conn.execute(
            "SELECT original_path, archive_path FROM archive_copies "
            "WHERE original_path NOT LIKE 'vcard:%' AND original_path NOT LIKE ? "
            "ORDER BY original_path, rowid",
            (f"{db.EXPORT_ZIP_PREFIX}%",),
        ):
            restore_map.setdefault(original_path, []).append(archive_path)

        progress = ProgressReporter("Restore", len(restore_map), logger, sys.stderr, 0.2)

        for i, (original_path, archive_paths) in enumerate(restore_map.items(), 1):
            src = None
            src_rel = None
            for rel_path in archive_paths:
                candidate = os.path.join(args.output, *rel_path.split("/"))
                if os.path.isfile(candidate):
                    src = candidate
                    src_rel = rel_path
                    break

            if src is None:
                logger.warning(f"UNRESTORABLE (no archive copy found): {original_path}")
                stats["unrestorable"] += 1
                report_rows.append(
                    {
                        "original_path": original_path,
                        "source_archive_path": "",
                        "status": "unrestorable",
                    }
                )
                progress.update(
                    i,
                    {
                        "Restored": stats["restored"],
                        "Skipped": stats["skipped"],
                        "Unrestorable": stats["unrestorable"],
                    },
                )
                continue

            dest = os.path.join(args.output, *original_path.split("/"))

            if os.path.exists(dest):
                if file_md5(src) == file_md5(dest):
                    logger.debug(f"SKIP (identical already restored): {original_path}")
                    stats["skipped"] += 1
                    progress.update(
                        i,
                        {
                            "Restored": stats["restored"],
                            "Skipped": stats["skipped"],
                            "Unrestorable": stats["unrestorable"],
                        },
                    )
                    continue
                logger.warning(
                    f"{'[DRY RUN] ' if args.dry_run else ''}"
                    f"COLLISION at restore destination (different content): {dest}"
                )
                stats["warnings"] += 1
                if not args.dry_run:
                    report_rows.append(
                        {
                            "original_path": original_path,
                            "source_archive_path": src_rel,
                            "status": "collision_skipped",
                        }
                    )
                progress.update(
                    i,
                    {
                        "Restored": stats["restored"],
                        "Skipped": stats["skipped"],
                        "Unrestorable": stats["unrestorable"],
                    },
                )
                continue

            if args.dry_run:
                logger.info(f"[DRY RUN] Would restore: {original_path}")
                stats["restored"] += 1
                progress.update(
                    i,
                    {
                        "Restored": stats["restored"],
                        "Skipped": stats["skipped"],
                        "Unrestorable": stats["unrestorable"],
                    },
                )
                continue

            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                shutil.copy2(src, dest)
                logger.debug(f"RESTORED: {original_path}")
                stats["restored"] += 1
            except Exception as e:
                logger.error(f"ERROR restoring {original_path}: {e}")
                stats["warnings"] += 1
                report_rows.append(
                    {
                        "original_path": original_path,
                        "source_archive_path": src_rel,
                        "status": f"error: {e}",
                    }
                )
            progress.update(
                i,
                {
                    "Restored": stats["restored"],
                    "Skipped": stats["skipped"],
                    "Unrestorable": stats["unrestorable"],
                },
            )

        progress.finish(
            {
                "Restored": stats["restored"],
                "Skipped": stats["skipped"],
                "Unrestorable": stats["unrestorable"],
            }
        )

        arch_db_source = os.path.join(args.output, "Whatsapp Databases", "msgstore.db")
        if os.path.isfile(arch_db_source):
            db_dest = os.path.join(args.output, "Databases", "msgstore.db")
            if os.path.exists(db_dest) and file_md5(arch_db_source) == file_md5(db_dest):
                logger.debug("SKIP database (identical already restored): Databases/msgstore.db")
                stats["skipped"] += 1
            elif args.dry_run:
                logger.info("[DRY RUN] Would restore database: Databases/msgstore.db")
                stats["restored"] += 1
            else:
                os.makedirs(os.path.dirname(db_dest), exist_ok=True)
                try:
                    shutil.copy2(arch_db_source, db_dest)
                    logger.info("RESTORED database: Databases/msgstore.db")
                    stats["restored"] += 1
                except Exception as e:
                    logger.error(f"ERROR restoring database Databases/msgstore.db: {e}")
                    stats["warnings"] += 1
                    report_rows.append(
                        {
                            "original_path": "Databases/msgstore.db",
                            "source_archive_path": "Whatsapp Databases/msgstore.db",
                            "status": f"error: {e}",
                        }
                    )

        if not args.dry_run:
            if report_rows:
                fieldnames = ["original_path", "source_archive_path", "status"]
                with open(restore_report_path, "w", newline="", encoding="utf-8") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames)
                    writer.writeheader()
                    writer.writerows(report_rows)
                logger.info(
                    f"Restore report written to: {restore_report_path} "
                    f"({len(report_rows)} issue(s))"
                )
            else:
                logger.info("No restore issues to report.")

        logger.info("=== Restore complete ===")
        if args.dry_run:
            logger.info("  (DRY RUN — no files were written)")
        logger.info(f"  {'Would restore' if args.dry_run else 'Restored':<20}: {stats['restored']}")
        logger.info(f"  {'Skipped (identical)':<20}: {stats['skipped']}")
        logger.info(f"  {'Unrestorable':<20}: {stats['unrestorable']}")
        logger.info(f"  {'Errors / Warnings':<20}: {stats['warnings']}")
        if not args.dry_run and report_rows:
            logger.info(f"  {'Restore report':<20}: {restore_report_path}")

    finally:
        conn.close()


def run_update_metadata_mode(args: argparse.Namespace, logger: logging.Logger) -> None:
    """
    Retroactively write EXIF and container metadata into previously archived media.
    Queries .wa_media_archiver.db for archive copies and injects timestamps into
    supported image (.jpg, .jpeg, .png), video/audio (.mp4, .mov, .3gp, .m4a, .m4v),
    voice note (.opus, .ogg), and MP3 (.mp3) containers.
    """
    db_path = os.path.join(args.output, ".wa_media_archiver.db")
    if not os.path.isfile(db_path):
        logger.error(
            f"No archive database found at {db_path}. "
            "Please specify a valid archive output directory containing .wa_media_archiver.db."
        )
        raise SystemExit(1)

    tz = None
    if args.timezone:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            tz = ZoneInfo(args.timezone)
        except ZoneInfoNotFoundError:
            msg = f"Unknown timezone: '{args.timezone}'."
            if sys.platform == "win32":
                msg += "\n  On Windows, the IANA timezone database must be installed: pip install tzdata"
            msg += "\n  Use an IANA name, e.g. Europe/London, America/New_York, UTC."
            logger.error(msg)
            raise SystemExit(1)

    conn = archive_db.open_archive_db(args.output)
    try:
        archive_db.check_db_health(conn, logger)

        is_force = bool(getattr(args, "force", False))
        needs_opus_backfill = not archive_db.is_opus_backfill_done(conn)
        needs_tier1_backfill = not archive_db.is_tier1_backfill_done(conn)
        if is_force:
            pending = archive_db.get_all_metadata_copies_with_origin(conn)
        else:
            pending = list(archive_db.get_pending_metadata_copies_with_origin(conn))
            if needs_opus_backfill:
                legacy_opus = archive_db.get_legacy_opus_metadata_copies_with_origin(conn)
                if legacy_opus:
                    pending.extend(legacy_opus)
            if needs_tier1_backfill:
                legacy_tier1 = archive_db.get_legacy_tier1_metadata_copies_with_origin(conn)
                if legacy_tier1:
                    pending.extend(legacy_tier1)

        total_files = len(pending)
        if total_files == 0:
            if not args.dry_run and (needs_opus_backfill or needs_tier1_backfill):
                cur = conn.cursor()
                if needs_opus_backfill:
                    archive_db.mark_opus_backfill_done(cur)
                if needs_tier1_backfill:
                    archive_db.mark_tier1_backfill_done(cur)
                conn.commit()
            logger.info("All media files are already up-to-date. Nothing to update.")
            return

        logger.info(f"Evaluating {total_files:,} media file(s) for metadata injection...")

        stats = {
            "completed": 0,
            "skipped": 0,
            "hardlinks": 0,
            "missing": 0,
            "errors": 0,
        }

        progress = ProgressReporter("Updating metadata", total_files, logger, sys.stderr, 0.2)

        cursor = conn.cursor()
        batch_size = 250

        try:
            for idx, (archive_path, timestamp_ms, original_path) in enumerate(pending, start=1):
                full_path = os.path.join(args.output, *archive_path.split("/"))
                lp_full = db.ensure_long_path(full_path)

                if not os.path.isfile(lp_full):
                    stats["missing"] += 1
                    if not args.dry_run:
                        archive_db.mark_metadata_stamped(cursor, archive_path, 3)
                    progress.update(
                        idx,
                        {
                            "Completed": stats["completed"],
                            "Skipped": stats["skipped"],
                            "Hardlinks": stats["hardlinks"],
                        },
                    )
                    continue

                try:
                    stat_info = os.stat(lp_full)
                    if stat_info.st_nlink > 1:
                        stats["hardlinks"] += 1
                        if not args.dry_run:
                            archive_db.mark_metadata_stamped(cursor, archive_path, 2)
                        progress.update(
                            idx,
                            {
                                "Completed": stats["completed"],
                                "Skipped": stats["skipped"],
                                "Hardlinks": stats["hardlinks"],
                            },
                        )
                        continue
                except OSError as e:
                    logger.debug(f"Could not stat {full_path}: {e}")
                    stats["errors"] += 1
                    progress.update(
                        idx,
                        {
                            "Completed": stats["completed"],
                            "Skipped": stats["skipped"],
                            "Hardlinks": stats["hardlinks"],
                        },
                    )
                    continue

                ext = os.path.splitext(full_path)[1].lower()
                is_android_shared_audio = (
                    ext in metadata_writer.ANDROID_SHARED_AUDIO_EXTENSIONS
                    and metadata_writer.is_android_shared_audio_path(original_path)
                )
                if ext not in metadata_writer.SUPPORTED_EXTENSIONS or is_android_shared_audio:
                    stats["skipped"] += 1
                    if not args.dry_run:
                        archive_db.mark_metadata_stamped(cursor, archive_path, 2)
                    progress.update(
                        idx,
                        {
                            "Completed": stats["completed"],
                            "Skipped": stats["skipped"],
                            "Hardlinks": stats["hardlinks"],
                        },
                    )
                    continue

                if args.dry_run:
                    stats["completed"] += 1
                    progress.update(
                        idx,
                        {
                            "Completed": stats["completed"],
                            "Skipped": stats["skipped"],
                            "Hardlinks": stats["hardlinks"],
                        },
                    )
                    continue

                try:
                    injected = metadata_writer.write_media_timestamp(
                        full_path, timestamp_ms, tz, False
                    )
                    set_file_times(full_path, timestamp_ms)
                    if injected:
                        stats["completed"] += 1
                        archive_db.mark_metadata_stamped(cursor, archive_path, 1)
                    else:
                        stats["skipped"] += 1
                        # Protect previously stamped files (1) from being demoted to skipped (2) on --force
                        cursor.execute(
                            "UPDATE archive_copies SET exif_stamped = 2 "
                            "WHERE archive_path = ? AND exif_stamped != 1",
                            (archive_path,),
                        )
                except Exception as e:
                    logger.warning(f"Error injecting metadata on {archive_path}: {e}")
                    stats["errors"] += 1

                if idx % batch_size == 0 and not args.dry_run:
                    conn.commit()

                progress.update(
                    idx,
                    {
                        "Completed": stats["completed"],
                        "Skipped": stats["skipped"],
                        "Hardlinks": stats["hardlinks"],
                    },
                )
            if not args.dry_run and stats["errors"] == 0:
                if needs_opus_backfill:
                    archive_db.mark_opus_backfill_done(cursor)
                if needs_tier1_backfill:
                    archive_db.mark_tier1_backfill_done(cursor)
        finally:
            if not args.dry_run:
                conn.commit()
            progress.finish(
                {
                    "Completed": stats["completed"],
                    "Skipped": stats["skipped"],
                    "Hardlinks": stats["hardlinks"],
                }
            )

        logger.info("=== Metadata Update Summary ===")
        logger.info(f"  Files evaluated:     {total_files:,}")
        logger.info(f"  Metadata completed:  {stats['completed']:,}")
        logger.info(f"  Preserved / skipped: {stats['skipped']:,}")
        logger.info(f"  Hardlinks protected: {stats['hardlinks']:,}")
        if stats["missing"]:
            logger.info(f"  Missing from disk:   {stats['missing']:,}")
        if stats["errors"]:
            logger.warning(f"  Errors encountered:  {stats['errors']:,}")
        logger.info("===============================")
    finally:
        conn.close()
