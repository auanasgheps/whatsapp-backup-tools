"""Input source discovery, iOS E2E staging/promotion, and database preparation."""

from __future__ import annotations

import argparse
import atexit
import contextlib
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from shared import db, hashing

from . import (
    adb_extractor,
    android_handler,
    archive_db,
    backup_reader,
    ios_e2e_reader,
    ios_handler,
    preservation,
)
from .decryption import (
    _clean_sqlite_files,
    _decrypt_msgstore_if_needed,
    _safe_replace_sqlite_db,
    decrypt_msgstore,
)

file_md5 = hashing.file_md5


_ROTATED_MSGSTORE_RE = re.compile(r"^msgstore-(\d{4}-\d{2}-\d{2})(?:\.(\d+))?\.db\.crypt(14|15)$")


def _discover_msgstore_in_dir(search_dir: str) -> str | None:
    """Locate a base msgstore.db[.crypt15/.crypt14] or ChatStorage.sqlite inside search_dir."""
    if not os.path.isdir(search_dir):
        return None

    for candidate in ("msgstore.db.crypt15", "msgstore.db.crypt14", "msgstore.db"):
        candidate_path = os.path.join(search_dir, candidate)
        if os.path.isfile(candidate_path):
            return candidate_path

    rotated: list[tuple[str, int, int, str]] = []
    try:
        entries = os.listdir(search_dir)
    except OSError:
        entries = []
    for entry in entries:
        match = _ROTATED_MSGSTORE_RE.match(entry)
        if match:
            entry_path = os.path.join(search_dir, entry)
            if os.path.isfile(entry_path):
                rotated.append(
                    (match.group(1), int(match.group(2) or 0), int(match.group(3)), entry_path)
                )
    if rotated:
        rotated.sort(key=lambda item: (item[0], item[1], item[2]))
        return rotated[-1][3]

    chat_storage_path = os.path.join(search_dir, "ChatStorage.sqlite")
    if os.path.isfile(chat_storage_path):
        return chat_storage_path

    return None


def _discover_msgstore_in_wa_roots(wa_roots: list[str]) -> str | None:
    """Search candidate --wa-root directories in order for a base msgstore database."""
    for root in wa_roots:
        found = _discover_msgstore_in_dir(os.path.join(root, "Databases"))
        if found:
            return found
        found = _discover_msgstore_in_dir(root)
        if found:
            return found
    return None


def _discover_chat_settings_source(args: argparse.Namespace) -> str | None:
    """Locate chatsettingsbackup.db(.crypt15/.crypt14) from ADB staging or local backup folders."""
    staged = getattr(args, "_staged_chat_settings", None)
    if staged and os.path.isfile(staged):
        return staged

    candidates: list[str] = []
    msgstore = getattr(args, "msgstore", None)
    if msgstore:
        msg_dir = os.path.dirname(os.path.abspath(msgstore))
        parent_dir = os.path.dirname(msg_dir)
        for base in (
            msg_dir,
            os.path.join(msg_dir, "Backups"),
            os.path.join(parent_dir, "Backups"),
        ):
            for name in (
                "chatsettingsbackup.db.crypt15",
                "chatsettingsbackup.db.crypt14",
                "chatsettingsbackup.db",
            ):
                candidates.append(os.path.join(base, name))

    for root in getattr(args, "wa_roots", None) or []:
        for name in (
            "chatsettingsbackup.db.crypt15",
            "chatsettingsbackup.db.crypt14",
            "chatsettingsbackup.db",
        ):
            candidates.append(os.path.join(root, "Backups", name))

    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    return None


def _sync_chat_settings_db(args: argparse.Namespace, logger: logging.Logger) -> None:
    """Decrypt or copy optional chatsettingsbackup.db into Whatsapp Databases/ for pinned chats."""
    if getattr(args, "dry_run", False):
        return
    src = _discover_chat_settings_source(args)
    if not src:
        return

    db_dir = os.path.join(args.output, "Whatsapp Databases")
    os.makedirs(db_dir, exist_ok=True)
    dest = os.path.join(db_dir, "chatsettingsbackup.db")
    incoming = os.path.join(db_dir, "chatsettingsbackup.db.incoming")
    _clean_sqlite_files(incoming)

    is_encrypted = src.endswith((".crypt15", ".crypt14"))
    try:
        if is_encrypted:
            e2e_key = getattr(args, "e2e_key", None)
            if not e2e_key:
                logger.warning(
                    "Found encrypted chatsettingsbackup.db without --e2e-key; skipping pinned chat sync."
                )
                return
            decrypt_msgstore(src, e2e_key, incoming, logger)
        else:
            db.backup_sqlite_db(src, incoming)
        _safe_replace_sqlite_db(incoming, dest)
        logger.info("Synced chatsettingsbackup.db for pinned chat metadata.")
    except BaseException:
        _clean_sqlite_files(incoming)
        raise


def _promote_e2e_databases(
    staged_dbs: dict[str, Path],
    db_output_dir: str,
    logger: logging.Logger,
) -> str:
    """Atomically promote staged E2E SQLite databases into ``db_output_dir`` with ``.bak`` rollback."""
    os.makedirs(db_output_dir, exist_ok=True)
    backups: list[tuple[str, str]] = []
    promoted: list[str] = []
    try:
        for db_name, src_path in staged_dbs.items():
            dest_path = os.path.join(db_output_dir, db_name)
            bak_path = dest_path + ".bak"
            _clean_sqlite_files(bak_path)
            if os.path.isfile(dest_path):
                _safe_replace_sqlite_db(dest_path, bak_path)
                backups.append((dest_path, bak_path))
            _clean_sqlite_files(dest_path)
            _safe_replace_sqlite_db(str(src_path), dest_path)
            promoted.append(dest_path)
    except Exception as exc:
        logger.error("Atomic database promotion failed (%s); rolling back...", exc)
        for dest_path in promoted:
            _clean_sqlite_files(dest_path)
        for dest_path, bak_path in backups:
            if os.path.isfile(bak_path):
                with contextlib.suppress(OSError):
                    _safe_replace_sqlite_db(bak_path, dest_path)
        raise
    else:
        for _, bak_path in backups:
            _clean_sqlite_files(bak_path)
    return os.path.join(db_output_dir, "ChatStorage.sqlite")


def _prepare_e2e_source(args: argparse.Namespace, logger: logging.Logger) -> None:
    """Stage, validate, preserve, and atomically publish an iOS E2E backup."""
    os.makedirs(args.output, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(prefix=".e2e_staging_", dir=args.output))
    atexit.register(shutil.rmtree, str(staging_dir), True)
    try:
        e2e_result = ios_e2e_reader.stage_e2e_backup(
            Path(args.wa_roots[0]),
            args.e2e_key,
            staging_dir,
            logger,
        )
    except ios_e2e_reader.E2EBackupError as exc:
        shutil.rmtree(staging_dir, ignore_errors=True)
        logger.error(str(exc))
        raise SystemExit(1) from exc

    with contextlib.closing(
        sqlite3.connect(f"file:{e2e_result.chat_storage_path}?mode=ro", uri=True)
    ) as conn:
        ios_handler.validate_ios_schema(conn.cursor(), logger)

    db_output_dir = os.path.join(args.output, "Whatsapp Databases")
    live_address_book = os.path.join(db_output_dir, "AddressBook.sqlitedb")
    staged_address_book: Path | None = None
    if args.ios_backup:
        extracted = backup_reader.extract_address_book(
            args.ios_backup,
            getattr(args, "ios_password", None),
            str(e2e_result.db_dir / "AddressBook.sqlitedb"),
            logger,
        )
        if extracted:
            staged_address_book = Path(extracted)
    elif os.path.isfile(live_address_book):
        logger.info(
            "No --ios-backup provided; retaining previously archived AddressBook.sqlitedb for contact names."
        )
    else:
        logger.warning(
            "No --ios-backup provided for system AddressBook.sqlitedb; "
            "falling back to WhatsApp profile/push names and phone numbers."
        )

    if getattr(args, "dry_run", False):
        args.msgstore = str(e2e_result.chat_storage_path)
        args.wa_roots = [str(e2e_result.staging_dir)]
        return

    live_chat_storage = os.path.join(db_output_dir, "ChatStorage.sqlite")
    if getattr(args, "preserve_deleted", False):
        if os.path.isfile(live_chat_storage):
            archive_db_path = os.path.join(args.output, ".wa_media_archiver.db")
            args._preservation_stats = preservation.preserve_deleted_messages(
                live_chat_storage,
                str(e2e_result.chat_storage_path),
                args.output,
                archive_db_path,
                "ios",
                logger,
            )
        else:
            logger.info(
                "Preserve-deleted: First run detected in output directory; establishing baseline database snapshot (0 messages preserved across 0 chats)."
            )
            args._preservation_stats = preservation.PreservationResult(messages=0, chats=0)

    staged_dbs: dict[str, Path] = {"ChatStorage.sqlite": e2e_result.chat_storage_path}
    staged_dbs.update(e2e_result.auxiliary_dbs)
    if staged_address_book is not None:
        staged_dbs["AddressBook.sqlitedb"] = staged_address_book

    args.msgstore = _promote_e2e_databases(staged_dbs, db_output_dir, logger)
    args.wa_roots = [str(e2e_result.staging_dir)]


def _prepare_input(args: argparse.Namespace, since_ms: int | None, logger: logging.Logger):
    """
    Resolve all input sources into a ready-to-query state.

    Handles iOS backup extraction, ADB pull, contacts loading, and decryption.
    Returns (platform, media_resolver, ios_contacts_path, contacts).
    platform is None for wa_root mode — caller resolves it after this returns.
    """
    # -------------------------------------------------------------------------
    # iOS E2E iCloud backup mode
    # -------------------------------------------------------------------------
    if getattr(args, "_is_e2e_mode", False):
        _prepare_e2e_source(args, logger)
        wa_roots = args.wa_roots or []

        def _e2e_media_resolver(fp: str) -> str | None:
            rel_parts = fp.split("/")
            for root in wa_roots:
                candidate = os.path.join(root, *rel_parts)
                if os.path.exists(candidate):
                    return candidate
            return None

        return "ios", _e2e_media_resolver, getattr(args, "ios_contacts", None), {}

    # -------------------------------------------------------------------------
    # iOS backup mode
    # -------------------------------------------------------------------------
    if args.ios_backup:
        ios_db_dir = os.path.join(args.output, "Whatsapp Databases")
        existing_chat_storage = os.path.join(ios_db_dir, "ChatStorage.sqlite")
        old_ios_db = os.path.join(ios_db_dir, "ChatStorage.sqlite.old")
        has_previous_ios_db = os.path.isfile(existing_chat_storage)
        is_dry_run = bool(getattr(args, "dry_run", False))

        is_encrypted = backup_reader.detect_encrypted(args.ios_backup, logger)
        if is_encrypted and not args.ios_password:
            logger.error("Your iPhone backup is encrypted. Re-run with --ios-password <password>.")
            raise SystemExit(1)

        if is_dry_run:
            extraction_root = tempfile.mkdtemp(prefix="wab_dry_ios_")
            atexit.register(shutil.rmtree, extraction_root, ignore_errors=True)
            if is_encrypted:
                msgstore_path, ios_contacts_path, media_resolver = backup_reader.extract_encrypted(
                    args.ios_backup,
                    args.ios_password,
                    extraction_root,
                    args.ios_contacts,
                    args.business,
                    logger,
                )
            else:
                manifest_map, msgstore_path, ios_contacts_path = backup_reader.extract_plaintext(
                    args.ios_backup,
                    extraction_root,
                    args.ios_contacts,
                    args.business,
                    logger,
                )
                media_resolver = lambda fp: manifest_map.get(fp)  # noqa: E731
            if getattr(args, "preserve_deleted", False):
                logger.info(
                    "Preserve-deleted: [DRY RUN] Skipping database preservation (0 messages preserved across 0 chats)."
                )
                args._preservation_stats = preservation.PreservationResult(messages=0, chats=0)
        elif getattr(args, "preserve_deleted", False):
            if has_previous_ios_db:
                rotated_dbs: list[tuple[str, str]] = []
                for db_name in (
                    "ChatStorage.sqlite",
                    "CallHistory.sqlite",
                    "ExtChatDatabase.sqlite",
                ):
                    live_p = os.path.join(ios_db_dir, db_name)
                    old_p = live_p + ".old"
                    _clean_sqlite_files(old_p)
                    if os.path.isfile(live_p):
                        _safe_replace_sqlite_db(live_p, old_p)
                        rotated_dbs.append((live_p, old_p))

                try:
                    if is_encrypted:
                        msgstore_path, ios_contacts_path, media_resolver = (
                            backup_reader.extract_encrypted(
                                args.ios_backup,
                                args.ios_password,
                                args.output,
                                args.ios_contacts,
                                args.business,
                                logger,
                            )
                        )
                    else:
                        manifest_map, msgstore_path, ios_contacts_path = (
                            backup_reader.extract_plaintext(
                                args.ios_backup,
                                args.output,
                                args.ios_contacts,
                                args.business,
                                logger,
                            )
                        )
                        media_resolver = lambda fp: manifest_map.get(fp)  # noqa: E731

                    archive_db_path = os.path.join(args.output, ".wa_media_archiver.db")
                    args._preservation_stats = preservation.preserve_deleted_messages(
                        old_ios_db,
                        msgstore_path,
                        args.output,
                        archive_db_path,
                        "ios",
                        logger,
                    )
                except (Exception, KeyboardInterrupt) as e:
                    logger.error(
                        f"Preservation failed ({e}). Restoring previous database from {old_ios_db}."
                    )
                    for live_p, old_p in rotated_dbs:
                        _clean_sqlite_files(live_p)
                        if os.path.isfile(old_p):
                            with contextlib.suppress(OSError):
                                _safe_replace_sqlite_db(old_p, live_p)
                    raise
                finally:
                    for _, old_p in rotated_dbs:
                        _clean_sqlite_files(old_p)
            else:
                logger.info(
                    "Preserve-deleted: First run detected in output directory; establishing baseline database snapshot (0 messages preserved across 0 chats)."
                )
                args._preservation_stats = preservation.PreservationResult(messages=0, chats=0)
                if is_encrypted:
                    msgstore_path, ios_contacts_path, media_resolver = (
                        backup_reader.extract_encrypted(
                            args.ios_backup,
                            args.ios_password,
                            args.output,
                            args.ios_contacts,
                            args.business,
                            logger,
                        )
                    )
                else:
                    manifest_map, msgstore_path, ios_contacts_path = (
                        backup_reader.extract_plaintext(
                            args.ios_backup,
                            args.output,
                            args.ios_contacts,
                            args.business,
                            logger,
                        )
                    )
                    media_resolver = lambda fp: manifest_map.get(fp)  # noqa: E731
        else:
            if is_encrypted:
                msgstore_path, ios_contacts_path, media_resolver = backup_reader.extract_encrypted(
                    args.ios_backup,
                    args.ios_password,
                    args.output,
                    args.ios_contacts,
                    args.business,
                    logger,
                )
            else:
                manifest_map, msgstore_path, ios_contacts_path = backup_reader.extract_plaintext(
                    args.ios_backup,
                    args.output,
                    args.ios_contacts,
                    args.business,
                    logger,
                )
                media_resolver = lambda fp: manifest_map.get(fp)  # noqa: E731

        args.msgstore = msgstore_path
        platform = "ios"

    # -------------------------------------------------------------------------
    # wa_root mode
    # -------------------------------------------------------------------------
    else:
        ios_contacts_path = getattr(args, "ios_contacts", None)
        platform = None

        wa_roots = getattr(args, "wa_roots", None) or []
        _conflict_rows = []
        _root_hits = {root: 0 for root in wa_roots}
        _zero_byte_count = [0]

        def _multi_root_resolver(fp):
            rel_parts = fp.split("/")
            candidates = [
                os.path.join(root, *rel_parts)
                for root in (getattr(args, "wa_roots", None) or [])
                if os.path.exists(os.path.join(root, *rel_parts))
            ]
            valid = [c for c in candidates if os.path.getsize(c) > 0]
            if len(valid) < len(candidates):
                _zero_byte_count[0] += len(candidates) - len(valid)
            if not valid:
                return os.path.join(args.wa_roots[0], *rel_parts)
            if len(valid) == 1:
                _k = _owning_root(valid[0])
                _root_hits[_k] = _root_hits.get(_k, 0) + 1
                return valid[0]
            valid.sort(key=os.path.getsize, reverse=True)
            top_size = os.path.getsize(valid[0])
            second_size = os.path.getsize(valid[1])
            if top_size > second_size:
                chosen = valid[0]
                reason = "largest_wins"
            else:
                md5s = [file_md5(c) for c in valid]
                if len(set(md5s)) == 1:
                    chosen = valid[0]
                    _k = _owning_root(chosen)
                    _root_hits[_k] = _root_hits.get(_k, 0) + 1
                    return chosen
                chosen = valid[0]
                reason = "same_size_first_root"
            _conflict_rows.append(
                {
                    "file_path": fp,
                    "chosen_source": chosen,
                    "chosen_size": os.path.getsize(chosen),
                    "rejected_source": "; ".join(valid[1:]),
                    "rejected_size": "; ".join(str(os.path.getsize(c)) for c in valid[1:]),
                    "reason": reason,
                }
            )
            logger.warning(f"CONFLICT {fp} — {reason}, using: {chosen}")
            _k = _owning_root(chosen)
            _root_hits[_k] = _root_hits.get(_k, 0) + 1
            return chosen

        def _owning_root(path):
            roots = getattr(args, "wa_roots", None) or []
            norm_path = os.path.normcase(os.path.normpath(path))
            for root in roots:
                norm_root = os.path.normcase(os.path.normpath(root))
                if norm_path.startswith(norm_root + os.sep):
                    return root
            return roots[0] if roots else ""

        media_resolver: Any = _multi_root_resolver
        media_resolver.conflict_rows = _conflict_rows
        media_resolver.root_hits = _root_hits
        media_resolver.zero_byte_count = _zero_byte_count

    # --- ADB pull ---
    if args.from_adb:
        if not adb_extractor.check_adb(logger):
            raise SystemExit(1)
        if not adb_extractor.check_device_connected(logger):
            raise SystemExit(1)
        tmp_dir = tempfile.mkdtemp(prefix="wab_adb_")
        atexit.register(shutil.rmtree, tmp_dir, ignore_errors=True)
        try:
            args.msgstore, args._staged_increments = adb_extractor.pull_msgstore_and_increments(
                tmp_dir, args.business, logger
            )
            args._staged_chat_settings = adb_extractor.pull_chat_settings(
                tmp_dir, args.business, logger
            )
            args._staging_dir = tmp_dir
            if not args.contacts:
                args.contacts = adb_extractor.pull_contacts(tmp_dir, logger)
            else:
                logger.info(f"Using provided contacts file: {args.contacts}")
        except (subprocess.CalledProcessError, RuntimeError):
            raise SystemExit(1)

        _decrypt_msgstore_if_needed(args, logger)
        _sync_chat_settings_db(args, logger)

        if args.pull_media:
            target_paths = None
            if since_ms is not None:
                with contextlib.closing(sqlite3.connect(args.msgstore)) as check_conn:
                    check_cur = check_conn.cursor()
                    hd_dedup = android_handler._check_hd_association(check_cur, logger)
                    target_paths = android_handler.get_media_file_paths(
                        check_cur, since_ms, hd_dedup
                    )
                    logger.info(
                        f"Filtering ADB media pull to {len(target_paths):,} file(s) "
                        f"referenced on or after {args.since}."
                    )

            staging_dir = args.staging
            with contextlib.closing(archive_db.open_archive_db(args.output)) as conn_for_pull:
                try:
                    pulled, skipped, conflicts = adb_extractor.pull_media(
                        staging_dir,
                        args.business,
                        conn_for_pull,
                        logger,
                        target_paths,
                    )
                except (RuntimeError, KeyboardInterrupt) as e:
                    logger.error(f"ADB media pull stopped: {e}")
                    raise SystemExit(1) from e

            if conflicts:
                report_path = os.path.join(args.output, "adb_conflicts_report.csv")
                adb_extractor.write_adb_conflicts_report(report_path, conflicts, logger)

            if not args.wa_roots:
                args.wa_roots = [staging_dir]

    # --- Load contacts ---
    contacts = {}
    if args.contacts:
        contacts = android_handler.load_contacts(args.contacts, logger)

    # --- Resolve msgstore & decrypt if needed ---
    if not getattr(args, "from_adb", False):
        explicit_msgstore = getattr(args, "msgstore", None)
        if explicit_msgstore:
            if os.path.isdir(explicit_msgstore):
                resolved = _discover_msgstore_in_dir(
                    os.path.join(explicit_msgstore, "Databases")
                ) or _discover_msgstore_in_dir(explicit_msgstore)
                if not resolved:
                    logger.error(
                        f"No msgstore database found in folder: {explicit_msgstore}\n"
                        "  Expected msgstore.db[.crypt15/.crypt14] or ChatStorage.sqlite "
                        "(directly or inside Databases/)."
                    )
                    raise SystemExit(1)
                args.msgstore = resolved
                logger.info(f"Auto-detected database in --msgstore folder: {resolved}")
        else:
            detected = _discover_msgstore_in_wa_roots(getattr(args, "wa_roots", None) or [])
            if detected:
                args.msgstore = detected
                logger.info(f"Auto-detected database in --wa-root: {detected}")
            elif os.path.isfile("msgstore.db"):
                args.msgstore = "msgstore.db"
                logger.info("Using database in current directory: msgstore.db")
            else:
                roots_display = ", ".join(getattr(args, "wa_roots", None) or [])
                logger.error(
                    f"No --msgstore database specified and none found in --wa-root ({roots_display}) "
                    "or current directory.\n"
                    "  Looked for msgstore.db[.crypt15/.crypt14] in <wa_root>/Databases/ and <wa_root>/, "
                    "or ChatStorage.sqlite in <wa_root>/.\n"
                    "  Specify --msgstore <file-or-folder> (or set msgstore in config.toml), "
                    "or use --from-adb to pull from a connected device."
                )
                raise SystemExit(1)
        _decrypt_msgstore_if_needed(args, logger)
        _sync_chat_settings_db(args, logger)

    return platform, media_resolver, ios_contacts_path, contacts
