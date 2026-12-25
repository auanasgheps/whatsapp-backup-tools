"""WhatsApp database platform detection, crypt14/15 decryption, and incremental merge hook."""

from __future__ import annotations

import argparse
import atexit
import contextlib
import logging
import os
import shutil
import sqlite3
import tempfile
import zlib

from shared import db

from . import merger, preservation


def detect_db_platform(path: str) -> str:
    """
    Inspect a WhatsApp database and return 'ios' or 'android'.
    iOS databases contain ZWAMESSAGE; Android databases do not.
    """
    try:
        with contextlib.closing(sqlite3.connect(path)) as conn:
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        return "ios" if "ZWAMESSAGE" in tables else "android"
    except sqlite3.DatabaseError as e:
        logger = logging.getLogger("wab_archiver")
        logger.error(f"Database file '{path}' is not a valid SQLite database: {e}")
        raise SystemExit(1)


def decrypt_msgstore(
    encrypted_path: str,
    e2e_key: str,
    output_path: str,
    logger: logging.Logger,
) -> str:
    """Decrypt an encrypted WhatsApp msgstore database (.crypt15) using wa-crypt-tools.

    Args:
        encrypted_path: Path to the encrypted msgstore file.
        e2e_key: Path to the encryption key file or 64-character hex key string.
        output_path: Destination path for the decrypted SQLite database.
        logger: Logger instance.

    Returns:
        The output path to the decrypted database file.
    """
    try:
        from wa_crypt_tools.lib.db.dbfactory import DatabaseFactory
        from wa_crypt_tools.lib.key.keyfactory import KeyFactory
    except ImportError:
        logger.error(
            "wa-crypt-tools is required for decryption but is not installed.\n"
            "  Run: pip install wa-crypt-tools"
        )
        raise SystemExit(1)

    key = KeyFactory.new(e2e_key)  # ty: ignore[invalid-argument-type]
    if key is None and os.path.isfile(e2e_key):
        try:
            with open(e2e_key, encoding="utf-8") as f:
                hex_candidate = f.read().strip()
            if len(hex_candidate) == 64:
                key = KeyFactory.new(hex_candidate)  # ty: ignore[invalid-argument-type]
        except OSError:
            pass

    if key is None:
        logger.error(
            f"Could not load decryption key from: {e2e_key}\n"
            "  Make sure --e2e-key points to a valid WhatsApp key file or 64-character hex key."
        )
        raise SystemExit(1)

    logger.info("Decrypting msgstore...")
    try:
        with open(encrypted_path, "rb") as msg_file:
            try:
                db_file = DatabaseFactory.from_file(msg_file)
            except Exception as e:
                logger.error(
                    f"Failed to parse encrypted database header from '{encrypted_path}': {e}"
                )
                raise SystemExit(1)

            if db_file is None:
                logger.error(
                    f"Failed to parse encrypted database header from '{encrypted_path}'.\n"
                    "  Make sure the file is a valid encrypted WhatsApp backup."
                )
                raise SystemExit(1)

            encrypted_payload = msg_file.read()
    except OSError as e:
        logger.error(f"Failed to read encrypted database file '{encrypted_path}': {e}")
        raise SystemExit(1)

    try:
        decrypted = db_file.decrypt(key, encrypted_payload)
    except Exception as e:
        logger.error(f"Decryption failed: {e}\n  The key file may not match this backup.")
        raise SystemExit(1)

    try:
        output_file = zlib.decompressobj().decompress(decrypted)
    except zlib.error:
        output_file = decrypted

    if not output_file.startswith(b"SQLite format 3\x00"):
        logger.error(
            f"Decryption failed for '{encrypted_path}': decrypted output is not a valid SQLite database.\n"
            "  The key file may not match this backup, or the file is corrupted."
        )
        raise SystemExit(1)

    output_dir = os.path.dirname(output_path)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    if os.path.exists(output_path):
        logger.warning(f"Overwriting existing {output_path} with decrypted database.")
    _clean_sqlite_files(output_path)
    with open(output_path, "wb") as out:
        out.write(output_file)
    logger.info("Decryption complete.")
    return output_path


_clean_sqlite_files = db.clean_sqlite_files
_safe_replace_sqlite_db = db.safe_replace_sqlite_db


def _decrypt_msgstore_if_needed(args: argparse.Namespace, logger: logging.Logger) -> None:
    """Decrypt encrypted msgstore and merge incremental diffs if present."""
    if hasattr(args, "msgstore") and args.msgstore:
        is_encrypted = args.msgstore.endswith((".crypt15", ".crypt14"))
        staged_incs = getattr(args, "_staged_increments", None) or []
        local_incs = []
        if os.path.isfile(args.msgstore):
            msgstore_dir = os.path.dirname(os.path.abspath(args.msgstore))
            local_incs = merger.find_increment_files(msgstore_dir, args.msgstore)
            local_incs = [
                f for f in local_incs if os.path.abspath(f) != os.path.abspath(args.msgstore)
            ]
            if not staged_incs and args.msgstore.endswith(".crypt15"):
                try:
                    skipped_c14 = sum(
                        1
                        for entry in os.listdir(msgstore_dir)
                        if entry.startswith("msgstore-increment-") and entry.endswith(".crypt14")
                    )
                except OSError:
                    skipped_c14 = 0
                if skipped_c14:
                    logger.warning(
                        f"Ignored {skipped_c14} legacy .crypt14 increment(s) alongside a .crypt15 base backup. "
                        "If end-to-end encrypted backup was just enabled, WhatsApp may still be finalizing or "
                        "encrypting the backup; re-run once WhatsApp reports the backup finished."
                    )

        all_increments = staged_incs if staged_incs else local_incs
        if all_increments:
            all_increments = merger.filter_active_increments(
                all_increments, getattr(args, "msgstore", None)
            )
            all_increments = merger.validate_increment_sequence(all_increments, logger)

        if not is_encrypted and not all_increments:
            return

        if not getattr(args, "e2e_key", None):
            logger.error("Encrypted backup/increments detected but no --e2e-key provided. Exiting.")
            raise SystemExit(1)

        is_dry_run = bool(getattr(args, "dry_run", False))
        if is_dry_run:
            db_dir = tempfile.mkdtemp(prefix="wab_dry_db_")
            atexit.register(shutil.rmtree, db_dir, ignore_errors=True)
        else:
            db_dir = os.path.join(args.output, "Whatsapp Databases")
            os.makedirs(db_dir, exist_ok=True)
        decrypted_db = os.path.join(db_dir, "msgstore.db")
        old_db = os.path.join(db_dir, "msgstore.db.old")
        incoming_db = os.path.join(db_dir, "msgstore.db.incoming")
        merge_staging_dir = os.path.join(db_dir, ".staging_merge")

        _clean_sqlite_files(incoming_db)

        try:
            if all_increments:
                logger.info(f"Detected {len(all_increments)} incremental backup(s) to merge.")
                base_decrypted = os.path.join(db_dir, "msgstore.db.base_decrypted")
                _clean_sqlite_files(base_decrypted)

                try:
                    if is_encrypted:
                        decrypt_msgstore(args.msgstore, args.e2e_key, base_decrypted, logger)
                    else:
                        db.backup_sqlite_db(args.msgstore, base_decrypted)

                    merger.merge_increments(
                        base_decrypted,
                        all_increments,
                        args.e2e_key,
                        incoming_db,
                        merge_staging_dir,
                        logger,
                        (
                            args.output
                            if (getattr(args, "preserve_deleted", False) and not is_dry_run)
                            else None
                        ),
                    )
                finally:
                    _clean_sqlite_files(base_decrypted)
            else:
                decrypt_msgstore(args.msgstore, args.e2e_key, incoming_db, logger)
        except BaseException:
            _clean_sqlite_files(incoming_db)
            raise

        has_previous_db = (not is_dry_run) and os.path.isfile(decrypted_db)

        if is_dry_run:
            if getattr(args, "preserve_deleted", False):
                logger.info(
                    "Preserve-deleted: [DRY RUN] Skipping database preservation (0 messages preserved across 0 chats)."
                )
                args._preservation_stats = preservation.PreservationResult(messages=0, chats=0)
            _safe_replace_sqlite_db(incoming_db, decrypted_db)
            args.msgstore = decrypted_db
        elif getattr(args, "preserve_deleted", False):
            if has_previous_db:
                _clean_sqlite_files(old_db)
                _safe_replace_sqlite_db(decrypted_db, old_db)
                _safe_replace_sqlite_db(incoming_db, decrypted_db)
                args.msgstore = decrypted_db

                try:
                    archive_db_path = os.path.join(args.output, ".wa_media_archiver.db")
                    args._preservation_stats = preservation.preserve_deleted_messages(
                        old_db,
                        decrypted_db,
                        args.output,
                        archive_db_path,
                        "android",
                        logger,
                    )
                except (Exception, KeyboardInterrupt) as e:
                    logger.error(
                        f"Preservation failed ({e}). Restoring previous database from {old_db}."
                    )
                    _clean_sqlite_files(decrypted_db)
                    with contextlib.suppress(OSError):
                        _safe_replace_sqlite_db(old_db, decrypted_db)
                    raise
                finally:
                    _clean_sqlite_files(old_db)
            else:
                logger.info(
                    "Preserve-deleted: First run detected in output directory; establishing baseline database snapshot (0 messages preserved across 0 chats)."
                )
                args._preservation_stats = preservation.PreservationResult(messages=0, chats=0)
                _safe_replace_sqlite_db(incoming_db, decrypted_db)
                args.msgstore = decrypted_db
        else:
            if has_previous_db:
                logger.warning(f"Overwriting existing {decrypted_db} with decrypted database.")
            _safe_replace_sqlite_db(incoming_db, decrypted_db)
            args.msgstore = decrypted_db

        # Clear stale viewer caches in archive db if present
        if not is_dry_run:
            archive_db_path = os.path.join(args.output, ".wa_media_archiver.db")
            if os.path.exists(archive_db_path):
                with contextlib.closing(sqlite3.connect(archive_db_path)) as arc_c:
                    try:
                        arc_c.execute("DELETE FROM recent_messages")
                        arc_c.execute("DELETE FROM reactions_cache")
                        arc_c.commit()
                    except sqlite3.OperationalError:
                        pass

        # Only after successful merge and rotation, clean up temporary staging diff files
        if os.path.exists(merge_staging_dir):
            shutil.rmtree(merge_staging_dir, ignore_errors=True)
        if staged_incs and not is_dry_run:
            for sf in staged_incs:
                with contextlib.suppress(OSError):
                    os.remove(sf)
            args._staged_increments = []
