import sys

if sys.version_info < (3, 11):
    print(
        f"ERROR: Python 3.11 or higher is required "
        f"(you are running {sys.version.split()[0]}).\n"
        "  Download the latest Python from https://www.python.org/downloads/",
        file=sys.stderr,
    )
    sys.exit(1)

import argparse
import contextlib
import logging
import os
import shutil
import sqlite3
from datetime import datetime

from shared import db, hashing, metadata_writer

from . import (
    android_handler,
    archive_db,
    export_importer,
    ios_handler,
    orphan_archiver,
    ping,
    preservation,
)
from . import (
    ios_e2e_reader as ios_e2e_reader,
)
from .cli import (
    _get_version as _get_version,
)
from .cli import (
    _inject_default_archive_command as _inject_default_archive_command,
)
from .cli import (
    _warn_network_paths as _warn_network_paths,
)
from .cli import (
    parse_args as parse_args,
)
from .config_templates import (
    _VALID_CONFIG_KEYS as _VALID_CONFIG_KEYS,
)
from .config_templates import (
    _build_example_config as _build_example_config,
)
from .config_templates import (
    _generate_config as _generate_config,
)
from .config_templates import (
    _load_toml as _load_toml,
)
from .copy_engine import (
    CopyResult as CopyResult,
)
from .copy_engine import (
    _build_missing_row as _build_missing_row,
)
from .copy_engine import (
    _copy_or_skip as _copy_or_skip,
)
from .copy_engine import (
    _route_contact as _route_contact,
)
from .copy_engine import (
    _route_group as _route_group,
)
from .copy_engine import (
    process_ios_link_thumbnails as process_ios_link_thumbnails,
)
from .copy_engine import (
    process_rows as process_rows,
)
from .copy_engine import (
    process_vcard_rows as process_vcard_rows,
)
from .decryption import (
    _clean_sqlite_files as _clean_sqlite_files,
)
from .decryption import (
    _decrypt_msgstore_if_needed as _decrypt_msgstore_if_needed,
)
from .decryption import (
    _safe_replace_sqlite_db as _safe_replace_sqlite_db,
)
from .decryption import (
    decrypt_msgstore as decrypt_msgstore,
)
from .decryption import (
    detect_db_platform as detect_db_platform,
)
from .file_utils import (
    append_sender_to_filename as append_sender_to_filename,
)
from .file_utils import (
    find_identical_variant as find_identical_variant,
)
from .file_utils import (
    get_year as get_year,
)
from .file_utils import (
    human_datetime as human_datetime,
)
from .file_utils import (
    probe_hardlink_support as probe_hardlink_support,
)
from .file_utils import (
    resolve_unique_dest as resolve_unique_dest,
)
from .file_utils import (
    resolve_unique_vcard_dest as resolve_unique_vcard_dest,
)
from .file_utils import (
    set_file_times as set_file_times,
)
from .input_prep import (
    _discover_msgstore_in_dir as _discover_msgstore_in_dir,
)
from .input_prep import (
    _prepare_e2e_source as _prepare_e2e_source,
)
from .input_prep import (
    _prepare_input as _prepare_input,
)
from .input_prep import (
    _sync_chat_settings_db as _sync_chat_settings_db,
)
from .modes import (
    run_restore_mode as run_restore_mode,
)
from .modes import (
    run_update_metadata_mode as run_update_metadata_mode,
)
from .reports import (
    DuplicateReportSummary as DuplicateReportSummary,
)
from .reports import (
    write_conflict_report as write_conflict_report,
)
from .reports import (
    write_duplicate_report as write_duplicate_report,
)
from .reports import (
    write_missing_report as write_missing_report,
)

# ==============================================================================
# WhatsApp Backup Archiver
# Archives WhatsApp media into a structured folder hierarchy using msgstore.db
# (Android) or ChatStorage.sqlite (iOS). Run on a backup copy of your data.
# Requires Python 3.11+.
# ==============================================================================

sanitize_filename = db.sanitize_filename
escape_like = db.escape_like
format_phone = db.format_phone
build_contact_folder_name = db.build_contact_folder_name
file_md5 = hashing.file_md5
write_media_timestamp = metadata_writer.write_media_timestamp


# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------


def setup_logging(log_path: str, debug: bool) -> logging.Logger:
    """Configure logging to both file (DEBUG if debug is True else INFO) and console (INFO)."""
    logger = logging.getLogger("wab_archiver")
    target_level = logging.DEBUG if debug else logging.INFO
    logger.setLevel(target_level)

    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setLevel(target_level)
        fh.setFormatter(fmt)

        ch = logging.StreamHandler()
        ch.setLevel(logging.INFO)
        ch.setFormatter(fmt)

        logger.addHandler(fh)
        logger.addHandler(ch)
    else:
        logger.setLevel(target_level)
        for h in logger.handlers:
            if isinstance(h, logging.FileHandler):
                h.setLevel(target_level)
            elif isinstance(h, logging.StreamHandler):
                h.setLevel(logging.INFO)
    return logger


def check_dependencies(args: argparse.Namespace, logger: logging.Logger):
    """Check all required external dependencies upfront and report everything missing at once."""
    import importlib.util

    issues = []

    if getattr(args, "from_adb", False) and shutil.which("adb") is None:
        issues.append(
            "adb not found on PATH\n"
            "      macOS/Linux: brew install android-platform-tools\n"
            "      Windows:     download platform-tools from developer.android.com/tools/releases/platform-tools"
        )
    if getattr(args, "_is_e2e_mode", False):
        if importlib.util.find_spec("lzfse") is None:
            issues.append("lzfse is not installed\n      Run: pip install lzfse")
        if importlib.util.find_spec("cryptography") is None:
            issues.append("cryptography is not installed\n      Run: pip install cryptography")
    elif getattr(args, "e2e_key", None) and importlib.util.find_spec("wa_crypt_tools") is None:
        issues.append("wa-crypt-tools is not installed\n      Run: pip install wa-crypt-tools")
    if (
        getattr(args, "ios_password", None)
        and importlib.util.find_spec("iphone_backup_decrypt") is None
    ):
        issues.append(
            "iphone-backup-decrypt is not installed\n      Run: pip install iphone-backup-decrypt"
        )
    if (
        getattr(args, "timezone", None)
        and sys.platform == "win32"
        and importlib.util.find_spec("tzdata") is None
    ):
        issues.append(
            "tzdata is not installed (required for --timezone on Windows)\n"
            "      Run: pip install tzdata"
        )

    if issues:
        msg = "Missing dependencies for the requested operation:\n\n"
        msg += "\n\n".join(f"  • {i}" for i in issues)
        logger.error(msg)
        raise SystemExit(1)


def run_forward_mode(args: argparse.Namespace, logger: logging.Logger):
    """Execute a full forward archival run."""
    check_dependencies(args, logger)

    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    tz = None
    if args.timezone:
        try:
            tz = ZoneInfo(args.timezone)
        except ZoneInfoNotFoundError:
            msg = f"Unknown timezone: '{args.timezone}'."
            if sys.platform == "win32":
                msg += "\n  On Windows, the IANA timezone database must be installed: pip install tzdata"
            msg += "\n  Use an IANA name, e.g. Europe/Rome, America/New_York, UTC."
            logger.error(msg)
            raise SystemExit(1)
        logger.info(f"Timezone: {args.timezone}")

    since_ms = None
    if args.since:
        try:
            since_dt = datetime.strptime(args.since, "%Y-%m-%d")
            if tz:
                since_dt = since_dt.replace(tzinfo=tz)
            since_ms = int(since_dt.timestamp() * 1000)
        except ValueError:
            logger.error(f"Invalid --since date '{args.since}'. Expected format: YYYY-MM-DD")
            raise SystemExit(1)
        logger.info(f"SINCE filter active: on or after {args.since}.")
    if args.limit:
        logger.info(
            f"LIMIT active: {args.limit // 2} rows per chat type "
            f"({(args.limit // 2) * 2} max total rows)."
        )

    platform, media_resolver, ios_contacts_path, contacts = _prepare_input(args, since_ms, logger)

    logger.info(f"Connecting to: {args.msgstore}")
    if not os.path.isfile(args.msgstore):
        logger.error(f"Database file not found: {args.msgstore}")
        raise SystemExit(1)

    if platform is None:
        platform = detect_db_platform(args.msgstore)
        logger.info(f"Detected platform: {platform}")

    pres_stats = getattr(
        args, "_preservation_stats", preservation.PreservationResult(messages=0, chats=0)
    )

    if (
        getattr(args, "preserve_deleted", False)
        and not args.ios_backup
        and not getattr(args, "_is_e2e_mode", False)
    ):
        target_name = "msgstore.db" if platform == "android" else "ChatStorage.sqlite"
        dest_db = os.path.join(args.output, "Whatsapp Databases", target_name)
        if not getattr(args, "dry_run", False):
            os.makedirs(os.path.dirname(dest_db), exist_ok=True)
            if os.path.isfile(dest_db):
                if os.path.abspath(args.msgstore) != os.path.abspath(dest_db):
                    archive_db_path = os.path.join(args.output, ".wa_media_archiver.db")
                    old_db = dest_db + ".old"
                    _clean_sqlite_files(old_db)
                    _safe_replace_sqlite_db(dest_db, old_db)
                    db.backup_sqlite_db(args.msgstore, dest_db)
                    try:
                        pres_stats = preservation.preserve_deleted_messages(
                            old_db,
                            dest_db,
                            args.output,
                            archive_db_path,
                            platform or "android",
                            logger,
                        )
                    except (Exception, KeyboardInterrupt) as e:
                        logger.error(
                            f"Preservation failed ({e}). Restoring previous database from {old_db}."
                        )
                        _clean_sqlite_files(dest_db)
                        with contextlib.suppress(OSError):
                            _safe_replace_sqlite_db(old_db, dest_db)
                        raise
                    finally:
                        _clean_sqlite_files(old_db)
                    args.msgstore = dest_db
            else:
                logger.info(
                    "Preserve-deleted: First run detected in output directory; establishing baseline database snapshot (0 messages preserved across 0 chats)."
                )
                pres_stats = preservation.PreservationResult(messages=0, chats=0)
                if os.path.abspath(args.msgstore) != os.path.abspath(dest_db):
                    db.backup_sqlite_db(args.msgstore, dest_db)
                    args.msgstore = dest_db
        else:
            logger.info(
                "Preserve-deleted: [DRY RUN] Skipping database preservation (0 messages preserved across 0 chats)."
            )

    with contextlib.closing(sqlite3.connect(args.msgstore)) as msgstore_conn:
        cursor = msgstore_conn.cursor()

        pushname_map: dict[str, str] = {}
        lid_map: dict[str, str] = {}
        try:
            if platform == "ios":
                ios_handler.validate_ios_schema(cursor, logger)

                if args.wa_roots:
                    ios_handler.validate_ios_wa_root(args.wa_roots[0], logger)

                number_map = ios_handler.build_ios_number_map(cursor, logger)

                prefer_staged = bool(
                    getattr(args, "_is_e2e_mode", False) or getattr(args, "dry_run", False)
                )
                staged_dir = os.path.dirname(os.path.abspath(args.msgstore))
                live_db_dir = os.path.join(args.output, "Whatsapp Databases")

                if not contacts and ios_contacts_path:
                    contacts = ios_handler.load_ios_contacts(ios_contacts_path, logger)

                if not any(k != "0" for k in contacts):
                    staged_ab = os.path.join(staged_dir, "AddressBook.sqlitedb")
                    live_ab = os.path.join(live_db_dir, "AddressBook.sqlitedb")
                    if prefer_staged and os.path.isfile(staged_ab):
                        addr_book_path = staged_ab
                    else:
                        addr_book_path = live_ab
                    if os.path.isfile(addr_book_path):
                        ab_contacts = ios_handler.load_ios_address_book_contacts(
                            addr_book_path, logger
                        )
                        for k, v in ab_contacts.items():
                            contacts.setdefault(k, v)

                if ios_contacts_path:
                    lid_map = ios_handler.load_ios_lid_map(ios_contacts_path, logger)
                    for lid_key, phone_val in lid_map.items():
                        number_map.setdefault(lid_key, phone_val)

                staged_lid_db = os.path.join(staged_dir, "LID.sqlite")
                live_lid_db = os.path.join(live_db_dir, "LID.sqlite")
                if prefer_staged and os.path.isfile(staged_lid_db):
                    lid_db_path = staged_lid_db
                else:
                    lid_db_path = live_lid_db
                if os.path.isfile(lid_db_path):
                    lid_db_map = ios_handler.load_ios_lid_db_map(lid_db_path, logger)
                    for lid_key, phone_val in lid_db_map.items():
                        number_map.setdefault(lid_key, phone_val)

                pushname_map = ios_handler.build_ios_pushname_map(cursor, logger)

                if prefer_staged:
                    candidate_dirs = [staged_dir, live_db_dir, args.output]
                else:
                    candidate_dirs = [live_db_dir, args.output, staged_dir]
                if args.wa_roots:
                    candidate_dirs.extend(args.wa_roots)
                ext_db_path = ios_handler.find_ios_ext_db(candidate_dirs)
                hd_dedup = ios_handler.check_ios_hd_association(cursor, ext_db_path, logger)
                call_history_path = ios_handler.find_ios_call_history_db(candidate_dirs)
                if call_history_path:
                    ios_handler.verify_ios_call_history_db(call_history_path, logger)

                has_thumb, has_msg_type, has_vcard, has_text = ios_handler.get_ios_schema_features(
                    cursor
                )
                query = ios_handler.build_ios_query(
                    args.limit,
                    since_ms,
                    hd_dedup,
                    has_thumb,
                    has_msg_type,
                    has_vcard,
                    has_text,
                )
                vcard_query = (
                    ios_handler.build_ios_vcard_query(args.limit, since_ms)
                    if ios_handler.has_ios_vcard_support(cursor)
                    else None
                )
                group_subjects = dict(
                    cursor.execute(ios_handler.build_ios_group_subjects_query()).fetchall()
                )

            else:
                android_handler.validate_schema(cursor, logger)
                android_handler.validate_wa_root(args.wa_roots, logger)
                number_map = android_handler.build_number_map(cursor, logger)
                lid_map = android_handler.build_lid_map(cursor, logger)
                if contacts:
                    contacts = android_handler.bridge_local_contacts(contacts, cursor, logger)

                hd_dedup = android_handler._check_hd_association(cursor, logger)
                has_jid_server, has_jid_raw = android_handler.get_jid_group_caps(cursor)
                has_account_jid = android_handler.has_chat_account_jid(cursor)
                query = android_handler.build_query(
                    args.limit,
                    since_ms,
                    hd_dedup,
                    has_jid_server,
                    has_jid_raw,
                    has_account_jid,
                )
                vcard_query = (
                    android_handler.build_vcard_query(
                        args.limit,
                        since_ms,
                        has_jid_server,
                        has_jid_raw,
                        has_account_jid,
                    )
                    if android_handler.has_vcard_support(cursor)
                    else None
                )
                if android_handler.has_extended_media_support(cursor):
                    ext_query = android_handler.build_extended_media_query(
                        args.limit,
                        since_ms,
                        has_jid_server,
                        has_jid_raw,
                        has_account_jid,
                    )
                    query = f"SELECT * FROM ({query}) UNION ALL SELECT * FROM ({ext_query})"
                if android_handler.has_sticker_audio_support(cursor):
                    sa_query = android_handler.build_sticker_audio_query(
                        args.limit,
                        since_ms,
                        has_jid_server,
                        has_jid_raw,
                        has_account_jid,
                    )
                    query = f"SELECT * FROM ({query}) UNION ALL SELECT * FROM ({sa_query})"
                group_subjects = dict(
                    cursor.execute(
                        android_handler.build_group_subjects_query(has_jid_server, has_jid_raw)
                    ).fetchall()
                )

            total_rows = cursor.execute(f"SELECT COUNT(*) FROM ({query})").fetchone()[0]
            logger.info(f"Query returned {total_rows} rows.")
        except sqlite3.OperationalError as e:
            err_msg = str(e).lower()
            if "no such column" in err_msg or "no such table" in err_msg:
                from shared.schema_validator import (
                    build_github_issue_url,
                    extract_database_fingerprint,
                    format_schema_banner,
                )

                fingerprint = extract_database_fingerprint(cursor, platform)
                issue_url = build_github_issue_url(
                    platform, [], {}, f"{fingerprint}; query error={e}", _get_version()
                )
                banner = format_schema_banner(platform, [], {}, issue_url)
                logger.error(banner)
                raise SystemExit(1)
            raise

        archive_conn = archive_db.open_archive_db(args.output)
        try:
            archive_db.check_db_health(archive_conn, logger)
            folder_index = archive_db.load_contacts_from_db(archive_conn)
            locked_numbers = archive_db.load_locked_contacts(archive_conn)
            if locked_numbers:
                for num in locked_numbers:
                    if num in folder_index and folder_index[num][1]:
                        contacts[num] = folder_index[num][1]
                for alias, canonical in number_map.items():
                    if (
                        canonical in locked_numbers
                        and canonical in folder_index
                        and folder_index[canonical][1]
                    ):
                        contacts[alias] = folder_index[canonical][1]
                logger.info(f"Preserving {len(locked_numbers)} user-locked contact(s).")
            logger.info(f"Contact index loaded: {len(folder_index)} known contact(s).")

            group_index = archive_db.load_groups_from_db(archive_conn)
            logger.info(f"Group index loaded: {len(group_index)} known group(s).")

            if platform == "android" and lid_map:
                folder_index = archive_db.migrate_lid_contact_folders(
                    lid_map,
                    contacts,
                    number_map,
                    args.output,
                    folder_index,
                    logger,
                    conn=archive_conn if not args.dry_run else None,
                    dry_run=args.dry_run,
                )

            folder_index = archive_db.sync_folder_names(
                contacts,
                number_map,
                args.output,
                folder_index,
                logger,
                conn=archive_conn if not args.dry_run else None,
                dry_run=args.dry_run,
            )

            group_index = archive_db.sync_group_names(
                group_subjects,
                args.output,
                group_index,
                logger,
                conn=archive_conn if not args.dry_run else None,
                dry_run=args.dry_run,
            )

            report_path = os.path.join(args.output, "missing_media_report.csv")

            link_duplicates = bool(getattr(args, "link_duplicates", False))
            if link_duplicates:
                if not probe_hardlink_support(args.output, logger):
                    link_duplicates = False

            if archive_conn is not None:
                hash_to_canonical = archive_db.load_canonical_copies(archive_conn, args.output)
                archived_file_set = archive_db.load_archived_file_set(archive_conn)
            else:
                hash_to_canonical = {}
                archived_file_set = set()

            logger.info("Executing query...")
            cursor.execute(query)
            stats, updated_index, updated_group_index, missing_rows = process_rows(
                cursor,
                total_rows,
                contacts,
                number_map,
                folder_index,
                group_index,
                media_resolver,
                args.output,
                logger,
                args.dry_run,
                conn=archive_conn if not args.dry_run else None,
                tz=tz,
                link_duplicates=link_duplicates,
                hash_to_canonical=hash_to_canonical,
                exif_timestamps=bool(getattr(args, "exif_timestamps", False)),
                archived_file_set=archived_file_set,
                pushname_map=pushname_map,
            )

            if vcard_query:
                vcard_rows = cursor.execute(vcard_query).fetchall()
                if vcard_rows:
                    logger.info(f"Processing {len(vcard_rows)} contact card(s)...")
                    v_stats, updated_index, updated_group_index = process_vcard_rows(
                        vcard_rows,
                        contacts,
                        number_map,
                        updated_index,
                        updated_group_index,
                        args.output,
                        logger,
                        args.dry_run,
                        conn=archive_conn if not args.dry_run else None,
                        tz=tz,
                    )
                    stats["copied"] = stats.get("copied", 0) + v_stats.get("copied", 0)
                    stats["skipped"] = stats.get("skipped", 0) + v_stats.get("skipped", 0)
                    stats["warnings"] = stats.get("warnings", 0) + v_stats.get("warnings", 0)
                    stats["hardlinked"] = stats.get("hardlinked", 0) + v_stats.get("hardlinked", 0)
                    stats["skipped_preexisting"] = stats.get(
                        "skipped_preexisting", 0
                    ) + v_stats.get("skipped_preexisting", 0)
                    stats["skipped_duplicate"] = stats.get("skipped_duplicate", 0) + v_stats.get(
                        "skipped_duplicate", 0
                    )
                    stats["skipped_empty_vcard"] = stats.get(
                        "skipped_empty_vcard", 0
                    ) + v_stats.get("skipped_empty_vcard", 0)

            if platform == "ios" and ios_handler.has_ios_link_thumbnails_support(cursor):
                logger.info("Extracting iOS link preview thumbnails...")
                link_thumb_stats = process_ios_link_thumbnails(
                    cursor,
                    media_resolver,
                    args.output,
                    archive_conn if not args.dry_run else None,
                    since_ms,
                    args.dry_run,
                    logger,
                )
                if link_thumb_stats["copied"] > 0 or link_thumb_stats["skipped"] > 0:
                    logger.info(
                        f"Link preview thumbnails: {link_thumb_stats['copied']} extracted, "
                        f"{link_thumb_stats['skipped']} already present, "
                        f"{link_thumb_stats['missing']} missing in backup source."
                    )

            if not args.dry_run:
                archive_conn.commit()
                archive_db.save_contacts_to_db(archive_conn, updated_index)
                archive_db.save_groups_to_db(archive_conn, updated_group_index)
                archive_conn.execute("ANALYZE")
                archive_conn.commit()
                logger.info(
                    f"Archive DB saved: {len(updated_index)} contact(s), "
                    f"{len(updated_group_index)} group(s)."
                )

            if not args.dry_run:
                write_missing_report(report_path, missing_rows, logger)
            else:
                logger.debug(
                    f"[DRY RUN] Would write missing media report with "
                    f"{len(missing_rows)} entries to: {report_path}"
                )

            dup_report_path = os.path.join(args.output, "duplicate_media_report.csv")
            conflict_report_path = os.path.join(args.output, "source_conflicts_report.csv")
            orphan_report_path = os.path.join(args.output, "orphaned_media_report.csv")
            dup_summary = DuplicateReportSummary(0, 0, [])
            if not args.dry_run:
                dup_summary = write_duplicate_report(dup_report_path, archive_conn, logger, tz)
                if hasattr(media_resolver, "conflict_rows"):
                    write_conflict_report(
                        conflict_report_path, media_resolver.conflict_rows, logger
                    )

            orphan_result: orphan_archiver.OrphanRunResult | None = None
            if getattr(args, "archive_orphans", False):
                if platform == "ios":
                    logger.info(
                        "Orphaned media archiving (--archive-orphans) is only supported on Android; skipping."
                    )
                else:
                    if getattr(args, "pull_media", False) and getattr(args, "since", None):
                        logger.warning(
                            "Orphaned media scan with --pull-media and --since only evaluates "
                            "files already present in --staging."
                        )
                    orphan_result = orphan_archiver.archive_orphans(
                        cursor,
                        archive_conn,
                        args.wa_roots or [],
                        args.output,
                        logger,
                        args.dry_run,
                        link_duplicates,
                        hash_to_canonical,
                        tz,
                    )
                    if not args.dry_run:
                        orphan_archiver.write_orphan_report(
                            orphan_report_path, orphan_result.report_rows, logger
                        )

        finally:
            archive_conn.close()

    db_path = os.path.join(args.output, ".wa_media_archiver.db")
    log_path = args.log or os.path.join(args.output, "wab-archiver.log")
    logger.info("=== Run complete ===")
    if args.dry_run:
        logger.info("  (DRY RUN — no files were written)")
    copied_label = "Would copy" if args.dry_run else "Copied"
    hardlinked_count = stats.get("hardlinked", 0)
    if hardlinked_count > 0:
        logger.info(
            f"  {copied_label:<20}: {stats['copied']} ({hardlinked_count} linked duplicates)"
        )
    else:
        logger.info(f"  {copied_label:<20}: {stats['copied']}")

    n_skipped = stats["skipped"]
    n_pre = stats.get("skipped_preexisting", 0)
    n_dup = stats.get("skipped_duplicate", 0)
    n_empty = stats.get("skipped_empty_vcard", 0)
    if n_skipped > 0 and (n_pre > 0 or n_dup > 0 or n_empty > 0):
        parts = []
        if n_pre > 0:
            parts.append(f"{n_pre} already archived")
        if n_dup > 0:
            parts.append(f"{n_dup} same-chat duplicates")
        if n_empty > 0:
            parts.append(f"{n_empty} empty vCards")
        logger.info(f"  {'Skipped':<20}: {n_skipped} ({', '.join(parts)})")
    else:
        logger.info(f"  {'Skipped':<20}: {n_skipped}")

    logger.info(f"  {'Errors / Warnings':<20}: {stats['warnings']}")
    if getattr(args, "preserve_deleted", False):
        pres_label = "Would preserve" if args.dry_run else "Preserved"
        logger.info(
            f"  {pres_label:<20}: {pres_stats.messages} message(s) across {pres_stats.chats} chat(s)"
        )
    if hasattr(media_resolver, "root_hits"):
        for root, count in media_resolver.root_hits.items():
            logger.info(f"  Source {root:<14}: {count} file(s) used")
        n_conflicts = len(media_resolver.conflict_rows)
        n_zero = media_resolver.zero_byte_count[0]
        if n_conflicts:
            logger.info(
                f"  Conflicts (diff content): {n_conflicts}  → see source_conflicts_report.csv"
            )
        if n_zero:
            logger.info(f"  0-byte skipped      : {n_zero}")

    logger.info("")
    logger.info(f"  {'Missing source files':<20}: {stats['missing']}")

    if dup_summary[1] > 0:
        logger.info(
            f"  {'Duplicate media':<20}: {dup_summary[1]} file(s) across {dup_summary[0]} group(s) "
            "→ see duplicate_media_report.csv"
        )
        for sec_title, sec_groups, sec_files in getattr(dup_summary, "sections", []):
            logger.info(f"    - {sec_title:<18}: {sec_groups} group(s), {sec_files} file(s)")

    if orphan_result is not None:
        orphan_copied = orphan_result.copied + orphan_result.hardlinked
        orphan_label = "Would copy orphans" if args.dry_run else "Orphaned media"
        orphan_parts = [f"{orphan_copied} copied"]
        if orphan_result.hardlinked > 0:
            orphan_parts.append(f"{orphan_result.hardlinked} linked")
        if orphan_result.skipped_existing > 0:
            orphan_parts.append(f"{orphan_result.skipped_existing} skipped")
        if orphan_result.warnings > 0:
            orphan_parts.append(f"{orphan_result.warnings} warnings")
        orphan_size = orphan_archiver.format_bytes(orphan_result.total_bytes)
        logger.info(f"  {orphan_label:<20}: {', '.join(orphan_parts)} ({orphan_size})")

    logger.info("")
    if not args.dry_run:
        logger.info(f"  {'Archive DB':<20}: {db_path}")
        if getattr(args, "preserve_deleted", False):
            pres_db_path = preservation.get_preserved_db_path(args.output)
            if os.path.isfile(pres_db_path):
                logger.info(f"  {'Preserved DB':<20}: {pres_db_path}")
    logger.info(f"  {'Log file':<20}: {log_path}")
    if not args.dry_run:
        if stats["missing"] > 0 and os.path.isfile(report_path):
            logger.info(f"  {'Missing report':<20}: {report_path}")
        if dup_summary[1] > 0 and os.path.isfile(dup_report_path):
            logger.info(f"  {'Duplicate report':<20}: {dup_report_path}")
        if (
            hasattr(media_resolver, "conflict_rows")
            and media_resolver.conflict_rows
            and os.path.isfile(conflict_report_path)
        ):
            logger.info(f"  {'Conflicts report':<20}: {conflict_report_path}")
        if (
            orphan_result is not None
            and orphan_result.report_rows
            and os.path.isfile(orphan_report_path)
        ):
            logger.info(f"  {'Orphaned report':<20}: {orphan_report_path}")


def main():
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            reconfigure = getattr(stream, "reconfigure", None)
            if callable(reconfigure):
                with contextlib.suppress(Exception):
                    reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    os.makedirs(args.output, exist_ok=True)
    log_path = args.log or os.path.join(args.output, "wab-archiver.log")
    debug_enabled = getattr(args, "debug", False)
    logger = setup_logging(log_path, debug_enabled)
    _warn_network_paths(args, logger)

    logger.info(f"=== WhatsApp Backup Tools - Archiver v{_get_version()} ===")

    if args.command == "restore":
        logger.info(
            "Mode: Restore — Reconstructing the original Android WhatsApp Media/ folder tree from the archive."
        )
        if args.dry_run:
            logger.info("*** DRY RUN MODE — no files will be copied ***")
        run_restore_mode(args, logger)
        return

    if args.command == "update-metadata":
        logger.info(
            "Mode: Update Metadata — Retroactively injecting EXIF and container timestamps into archived media."
        )
        if args.dry_run:
            logger.info("*** DRY RUN MODE — no files will be modified ***")
        run_update_metadata_mode(args, logger)
        return

    if getattr(args, "import_zip", None):
        logger.info(
            "Mode: Export ZIP Import — Importing WhatsApp 'Export chat' ZIP(s) into preserved_messages.db."
        )
        if args.dry_run:
            logger.info("*** DRY RUN MODE — no files or database rows will be modified ***")
        cfg = export_importer.ImportConfig(
            output_root=args.output,
            me_values=list(args.me or []),
            date_order=args.date_order,
            chat_title=args.chat_title,
            force_group=bool(args.group),
            extra_markers=list(args.extra_marker or []),
            extra_attached=list(args.extra_attached or []),
            timezone_name=args.timezone,
            exif_timestamps=bool(args.exif_timestamps),
            link_duplicates=bool(getattr(args, "link_duplicates", False)),
            dry_run=bool(args.dry_run),
            set_file_times_fn=set_file_times,
            merge_into=getattr(args, "merge_into", None),
            no_merge=bool(getattr(args, "no_merge", False)),
            interactive=sys.stdin.isatty() and sys.stdout.isatty(),
            prompt_fn=input,
        )
        try:
            batch = export_importer.run_import_zip(list(args.import_zip), cfg, logger)
        except (FileNotFoundError, ValueError) as e:
            logger.error(f"Export ZIP import failed: {e}")
            raise SystemExit(1) from e
        if batch.failed:
            raise SystemExit(1)
        return

    logger.info(
        "Mode: Archive — Ingesting WhatsApp chats and organizing media into structured contact and group folders."
    )
    if args.dry_run:
        logger.info("*** DRY RUN MODE — no files will be copied ***")
    ping_url = getattr(args, "ping_url", None)
    ping_format = getattr(args, "ping_format", "uptime-kuma")
    if ping_url:
        try:
            ping.build_url(ping_url, 0, ping_format)
        except ValueError as e:
            logger.error(f"Invalid --ping-url / --ping-format: {e}")
            raise SystemExit(2) from e
    failure = None
    try:
        run_forward_mode(args, logger)
    except BaseException as e:
        failure = e
        raise
    finally:
        if ping_url and not args.dry_run:
            ping.send(ping_url, ping.exit_code(failure), ping_format, logger)


if __name__ == "__main__":
    main()
