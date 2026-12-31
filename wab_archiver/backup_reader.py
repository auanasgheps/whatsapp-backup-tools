import atexit
import contextlib
import io
import logging
import ntpath
import os
import plistlib
import re
import shutil
import sqlite3
import tempfile
import typing
from collections.abc import Callable, Iterable

from shared import db as shared_db
from shared.source_detection import WA_DATABASES_DIR_NAME

# ==============================================================================
# backup_reader.py — iPhone backup format parsing
# Knows nothing about WhatsApp schema; handles only the backup file structure.
# ==============================================================================

_WA_DOMAIN = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared"
_WA_BUSINESS_DOMAIN = "AppDomainGroup-group.net.whatsapp.WhatsAppSMB.shared"
_IOS_SECONDARY_CHATSTORAGE_RE = re.compile(r"^data/([^/]+)/ChatStorage\.sqlite$")

_IOS_AUXILIARY_DATABASES: list[tuple[list[str], str]] = [
    (["ExtChatDB/ExtChatDatabase.sqlite", "ExtChatDatabase.sqlite"], "ExtChatDatabase.sqlite"),
    (
        [
            "MessagingInfraDB_v2/MessagingInfraDatabase.sqlite",
            "MessagingInfraDB/MessagingInfraDatabase.sqlite",
            "MessagingInfraDatabase.sqlite",
        ],
        "MessagingInfraDatabase.sqlite",
    ),
    (["LID.sqlite"], "LID.sqlite"),
    (
        [
            "Library/CallHistory/CallHistory.storedata",
            "Library/CallHistory/CallHistory.sqlite",
            "CallHistory/CallHistory.sqlite",
            "CallHistory.sqlite",
            "CallHistory.storedata",
        ],
        "CallHistory.sqlite",
    ),
    (["Labels.sqlite"], "Labels.sqlite"),
    (["Sticker.sqlite", "Stickers/Sticker.sqlite"], "Sticker.sqlite"),
]


def _extract_file_safely(
    backup: typing.Any,
    relative_path: str,
    domain_like: str,
    output_filename: str,
    logger: logging.Logger,
) -> None:
    """
    Extract a single file from an encrypted backup while capturing 3rd-party stdout noise.
    Any stdout output (e.g. byte length warnings) is logged at DEBUG level.
    """
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        backup.extract_file(
            relative_path=relative_path,
            domain_like=domain_like,
            output_filename=output_filename,
        )
    output = buf.getvalue().strip()
    if output:
        logger.debug(f"iphone_backup_decrypt output for {relative_path}: {output}")


def _extract_sqlite_with_sidecars_unencrypted(
    manifest_map: dict[str, str], relative_path: str, logger: logging.Logger
) -> str:
    """Extract a SQLite DB and any optional ``-wal`` / ``-shm`` sidecars to temp files."""
    tmp_db = extract_to_temp(manifest_map, relative_path, logger)
    for ext in ("-wal", "-shm"):
        sidecar_rel = relative_path + ext
        sidecar_src = manifest_map.get(sidecar_rel)
        if sidecar_src and os.path.isfile(sidecar_src):
            try:
                shutil.copy2(sidecar_src, tmp_db + ext)
            except OSError as exc:
                logger.warning(f"Could not copy sidecar '{sidecar_rel}': {exc}")
    return tmp_db


def _extract_sqlite_with_sidecars_encrypted(
    backup: typing.Any,
    relative_path: str,
    domain_like: str,
    output_filename: str,
    logger: logging.Logger,
) -> None:
    """Decrypt a SQLite DB and any optional ``-wal`` / ``-shm`` sidecars."""
    _extract_file_safely(
        backup=backup,
        relative_path=relative_path,
        domain_like=domain_like,
        output_filename=output_filename,
        logger=logger,
    )
    for ext in ("-wal", "-shm"):
        sidecar_path = output_filename + ext
        try:
            _extract_file_safely(
                backup=backup,
                relative_path=relative_path + ext,
                domain_like=domain_like,
                output_filename=sidecar_path,
                logger=logger,
            )
        except FileNotFoundError:
            with contextlib.suppress(OSError):
                if os.path.exists(sidecar_path):
                    os.unlink(sidecar_path)


def _checkpoint_sqlite_db(sqlite_path: str, logger: logging.Logger) -> None:
    """Checkpoint and truncate a SQLite WAL sidecar into the main DB file if present."""
    wal_path = sqlite_path + "-wal"
    shm_path = sqlite_path + "-shm"
    if not os.path.isfile(wal_path):
        return
    try:
        with open(sqlite_path, "rb") as f:
            if not f.read(16).startswith(b"SQLite format 3\x00"):
                return
    except OSError:
        return
    try:
        with contextlib.closing(sqlite3.connect(sqlite_path)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for sidecar in (wal_path, shm_path):
            if os.path.isfile(sidecar) and (sidecar == shm_path or os.path.getsize(sidecar) == 0):
                with contextlib.suppress(OSError):
                    os.unlink(sidecar)
    except sqlite3.Error as exc:
        logger.warning(f"Could not checkpoint WAL for '{sqlite_path}': {exc}")


def _extract_auxiliary_databases_unencrypted(
    manifest_map: dict[str, str], output_dir: str, logger: logging.Logger
) -> None:
    """Extract optional auxiliary iOS databases if present in the backup manifest."""
    extracted_names: list[str] = []
    for candidates, target_name in _IOS_AUXILIARY_DATABASES:
        found_path = None
        for cand in candidates:
            if cand in manifest_map:
                found_path = cand
                break
        if found_path is not None:
            logger.debug(f"Extracting {target_name} from backup...")
            tmp = _extract_sqlite_with_sidecars_unencrypted(manifest_map, found_path, logger)
            try:
                _save_db_to_output(tmp, output_dir, target_name, logger)
            finally:
                shared_db.clean_sqlite_files(tmp)
            extracted_names.append(target_name)
    if extracted_names:
        logger.info(
            f"Extracted {len(extracted_names)} auxiliary databases: {', '.join(extracted_names)}."
        )


def _resolve_ios_account_prefix(
    relative_paths: Iterable[str], account: str, logger: logging.Logger
) -> str:
    """Resolve the domain-relative path prefix for an iOS WhatsApp account."""
    if account == "primary":
        return ""

    discovered = sorted(
        {
            match.group(1)
            for path in relative_paths
            if (match := _IOS_SECONDARY_CHATSTORAGE_RE.match(path))
        }
    )

    if account == "secondary":
        if not discovered:
            logger.error(
                "No secondary WhatsApp account found in this iOS backup.\n"
                "  Looked for 'data/<UUID>/ChatStorage.sqlite' in the WhatsApp backup domain.\n"
                "  Ensure a second account is active in WhatsApp and included in the backup."
            )
            raise SystemExit(1)
        if len(discovered) > 1:
            ids_list = "\n".join(f"  - {uid}" for uid in discovered)
            logger.error(
                f"Multiple secondary WhatsApp accounts found in this iOS backup:\n{ids_list}\n"
                "  Specify which account to archive with --account <UUID> (or set account in config.toml)."
            )
            raise SystemExit(1)
        chosen = discovered[0]
        logger.info(f"Targeting secondary iOS account: {chosen}")
        return f"data/{chosen}/"

    if account in discovered:
        logger.info(f"Targeting iOS account: {account}")
        return f"data/{account}/"

    ci_matches = [uid for uid in discovered if uid.lower() == account.lower()]
    if len(ci_matches) == 1:
        chosen = ci_matches[0]
        logger.info(f"Targeting iOS account: {chosen}")
        return f"data/{chosen}/"

    hint = (
        "  Discovered secondary account ID(s):\n" + "\n".join(f"  - {uid}" for uid in discovered)
        if discovered
        else "  No secondary accounts (data/<UUID>/ChatStorage.sqlite) were found in this backup."
    )
    logger.error(f"Requested iOS account '{account}' not found in backup.\n{hint}")
    raise SystemExit(1)


def _extract_auxiliary_databases_encrypted(
    backup: typing.Any,
    domain_like: str,
    output_dir: str,
    logger: logging.Logger,
    account_prefix: str = "",
) -> None:
    """Decrypt optional auxiliary iOS databases if present in the encrypted backup."""
    extracted_names: list[str] = []
    for candidates, target_name in _IOS_AUXILIARY_DATABASES:
        extracted = False
        for cand in candidates:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".sqlite")
            tmp.close()
            try:
                _extract_sqlite_with_sidecars_encrypted(
                    backup=backup,
                    relative_path=f"{account_prefix}{cand}",
                    domain_like=domain_like,
                    output_filename=tmp.name,
                    logger=logger,
                )
                _save_db_to_output(tmp.name, output_dir, target_name, logger)
                logger.debug(f"Decrypted auxiliary database: {target_name}.")
                extracted_names.append(target_name)
                extracted = True
                break
            except FileNotFoundError:
                pass
            finally:
                shared_db.clean_sqlite_files(tmp.name)
        if not extracted:
            logger.debug(f"{target_name} not found in encrypted backup.")
    if extracted_names:
        logger.info(
            f"Decrypted {len(extracted_names)} auxiliary databases: {', '.join(extracted_names)}."
        )


def _raise_macos_fda_error(path: str, logger: logging.Logger) -> None:
    logger.error(
        f"Permission denied reading backup file — macOS blocked access to:\n"
        f"  {path}\n"
        f"Grant Full Disk Access to Terminal (or whichever app runs this script):\n"
        f"  System Settings → Privacy & Security → Full Disk Access → enable Terminal\n"
        f"Then re-run the command."
    )
    raise SystemExit(1)


def detect_encrypted(backup_dir: str, logger: logging.Logger) -> bool:
    """
    Return True if the iPhone backup is encrypted.
    Reads the IsEncrypted flag from Manifest.plist in the backup directory.
    """
    if not os.path.isdir(backup_dir):
        logger.error(f"--ios-backup path does not exist or is not a directory: {backup_dir}")
        raise SystemExit(1)

    info_path = os.path.join(backup_dir, "Info.plist")
    if not os.path.isfile(info_path):
        manifest_path = os.path.join(backup_dir, "Manifest.plist")
        if not os.path.isfile(manifest_path):
            logger.error(
                f"Neither Info.plist nor Manifest.plist found in: {backup_dir}\n"
                f"  Make sure --ios-backup points to the backup directory "
                f"(the folder that contains Manifest.db)."
            )
            raise SystemExit(1)
        plist_path = manifest_path
    else:
        plist_path = info_path

    try:
        with open(plist_path, "rb") as f:
            data = plistlib.load(f)
    except PermissionError:
        _raise_macos_fda_error(plist_path, logger)
    except plistlib.InvalidFileException as e:
        logger.error(f"Could not read {plist_path}: {e}\n  The file may be corrupt.")
        raise SystemExit(1)

    # Manifest.plist uses 'IsEncrypted'; Info.plist does not carry this flag.
    # If we only have Info.plist, fall back to checking Manifest.plist if present.
    is_encrypted = data.get("IsEncrypted", False)
    if not is_encrypted and plist_path == info_path:
        manifest_path = os.path.join(backup_dir, "Manifest.plist")
        if os.path.isfile(manifest_path):
            try:
                with open(manifest_path, "rb") as f:
                    manifest_data = plistlib.load(f)
            except PermissionError:
                _raise_macos_fda_error(manifest_path, logger)
            except plistlib.InvalidFileException as e:
                logger.error(f"Could not read {manifest_path}: {e}\n  The file may be corrupt.")
                raise SystemExit(1)
            is_encrypted = manifest_data.get("IsEncrypted", False)

    return bool(is_encrypted)


def build_manifest_map(
    backup_dir: str, logger: logging.Logger, domain: str = _WA_DOMAIN
) -> dict[str, str]:
    """
    Build a {relativePath: absolute_hash_file_path} map for all WhatsApp files
    in the backup. Reads Manifest.db once at startup; all subsequent lookups
    are O(1) dict access.

    Hash files are stored at <backup_dir>/<fileID[:2]>/<fileID>.
    """
    if not os.path.isdir(backup_dir):
        logger.error(f"--ios-backup path does not exist or is not a directory: {backup_dir}")
        raise SystemExit(1)

    manifest_db = os.path.join(backup_dir, "Manifest.db")
    if not os.path.isfile(manifest_db):
        logger.error(
            f"Manifest.db not found in: {backup_dir}\n"
            f"  Make sure --ios-backup points to the backup root directory."
        )
        raise SystemExit(1)

    try:
        with open(manifest_db, "rb"):
            pass
    except PermissionError:
        _raise_macos_fda_error(manifest_db, logger)
    with contextlib.closing(shared_db.open_readonly_sqlite(manifest_db)) as conn:
        rows = conn.execute(
            "SELECT fileID, relativePath "
            "FROM Files "
            "WHERE domain = ? "
            "  AND relativePath IS NOT NULL",
            (domain,),
        ).fetchall()

    result = {}
    for file_id, relative_path in rows:
        abs_path = os.path.join(backup_dir, file_id[:2], file_id)
        result[relative_path] = abs_path

    return result


def extract_to_temp(
    manifest_map: dict[str, str], relative_path: str, logger: logging.Logger
) -> str:
    """
    Copy a single file from the backup hash tree to a NamedTemporaryFile.
    Returns the temp file path. Caller is responsible for deleting it on exit.

    Raises SystemExit with a clear message if the file is not in the manifest
    or the hash file does not exist on disk.
    """
    src = manifest_map.get(relative_path)
    if src is None:
        logger.error(
            f"'{relative_path}' not found in backup manifest.\n"
            f"  This file may not exist in the WhatsApp domain of this backup.\n"
            f"  If you use WhatsApp Business, add --business to your command."
        )
        raise SystemExit(1)

    if not os.path.isfile(src):
        logger.error(
            f"Backup hash file not found on disk: {src}\n  The backup may be incomplete or corrupt."
        )
        raise SystemExit(1)

    suffix = os.path.splitext(relative_path)[1] or ".tmp"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp.close()
    shutil.copy2(src, tmp.name)
    return tmp.name


def _save_db_to_output(src: str, output_dir: str, filename: str, logger: logging.Logger) -> str:
    """Copy a SQLite file (and optional WAL/SHM sidecars) to output_dir, checkpointing WAL first."""
    os.makedirs(output_dir, exist_ok=True)
    dest = os.path.join(output_dir, filename)
    if os.path.exists(dest):
        logger.debug(f"Overwriting existing {os.path.normpath(dest)} with extracted database.")
    tmp_dest = dest + ".incoming"
    shared_db.clean_sqlite_files(tmp_dest)
    try:
        shutil.copy2(src, tmp_dest)
        for ext in ("-wal", "-shm"):
            sidecar_src = src + ext
            if os.path.isfile(sidecar_src):
                shutil.copy2(sidecar_src, tmp_dest + ext)
        _checkpoint_sqlite_db(tmp_dest, logger)
        shared_db.safe_replace_sqlite_db(tmp_dest, dest)
    except BaseException:
        shared_db.clean_sqlite_files(tmp_dest)
        raise
    return dest


def _contacts_v2_has_entries(sqlite_path: str) -> bool:
    """Return True if ContactsV2.sqlite has contact rows (or is non-SQLite test data)."""
    if not sqlite_path or not os.path.isfile(sqlite_path):
        return False
    try:
        with open(sqlite_path, "rb") as f:
            if not f.read(16).startswith(b"SQLite format 3\x00"):
                return True
    except OSError:
        return False
    try:
        with contextlib.closing(shared_db.open_readonly_sqlite(sqlite_path)) as conn:
            row = conn.execute(
                """
                SELECT 1 FROM ZWAADDRESSBOOKCONTACT
                WHERE (ZWHATSAPPID LIKE '%@s.whatsapp.net' OR ZLID LIKE '%@lid')
                  AND ZFULLNAME IS NOT NULL
                LIMIT 1
                """
            ).fetchone()
            return row is not None
    except sqlite3.Error:
        return False


def extract_plaintext(
    backup_dir: str,
    output_dir: str,
    ios_contacts_override: str | None,
    business: bool,
    logger: logging.Logger,
    account: str = "primary",
) -> tuple[dict, str, str | None]:
    """
    Extract WhatsApp files from a plaintext (unencrypted) iPhone backup.
    Returns (manifest_map, msgstore_path, ios_contacts_path).

    ChatStorage.sqlite is copied to output_dir for re-run support.
    ContactsV2.sqlite is extracted to a temp file (auto-deleted on exit).
    """
    domain = _WA_BUSINESS_DOMAIN if business else _WA_DOMAIN
    logger.info("Building manifest map from backup...")
    manifest_map = build_manifest_map(backup_dir, logger, domain=domain)
    if not manifest_map:
        logger.warning(
            f"Manifest map is empty — no WhatsApp files found in the backup at: "
            f"{backup_dir}\n"
            f"  Make sure --ios-backup points to the backup root directory "
            f"(the folder that contains Manifest.db), and that the backup "
            f"includes WhatsApp data."
        )
    else:
        logger.info(f"Manifest map built: {len(manifest_map)} WhatsApp file(s).")

    account_prefix = _resolve_ios_account_prefix(manifest_map.keys(), account, logger)
    if account_prefix:
        manifest_map = {
            rel[len(account_prefix) :]: abs_path
            for rel, abs_path in manifest_map.items()
            if rel.startswith(account_prefix)
        }
        logger.info(
            f"Scoped manifest map to account prefix '{account_prefix}': "
            f"{len(manifest_map)} file(s)."
        )

    db_output_dir = os.path.join(output_dir, WA_DATABASES_DIR_NAME)
    logger.info("Extracting ChatStorage.sqlite from backup...")
    tmp_db = _extract_sqlite_with_sidecars_unencrypted(manifest_map, "ChatStorage.sqlite", logger)
    try:
        msgstore_path = _save_db_to_output(tmp_db, db_output_dir, "ChatStorage.sqlite", logger)
    finally:
        shared_db.clean_sqlite_files(tmp_db)

    ios_contacts_path = ios_contacts_override
    if ios_contacts_path is None:
        if manifest_map.get("ContactsV2.sqlite"):
            logger.info("Extracting ContactsV2.sqlite from backup...")
            tmp_contacts = _extract_sqlite_with_sidecars_unencrypted(
                manifest_map, "ContactsV2.sqlite", logger
            )
            try:
                ios_contacts_path = _save_db_to_output(
                    tmp_contacts, db_output_dir, "ContactsV2.sqlite", logger
                )
            finally:
                shared_db.clean_sqlite_files(tmp_contacts)
            if not _contacts_v2_has_entries(ios_contacts_path):
                logger.info(
                    "ContactsV2.sqlite has no contacts; checking system AddressBook.sqlitedb fallback..."
                )
                _extract_address_book_from_plaintext(
                    backup_dir, os.path.join(db_output_dir, "AddressBook.sqlitedb"), logger
                )
        else:
            logger.warning(
                "ContactsV2.sqlite not found in backup; checking system AddressBook.sqlitedb fallback..."
            )
            _extract_address_book_from_plaintext(
                backup_dir, os.path.join(db_output_dir, "AddressBook.sqlitedb"), logger
            )

    _extract_auxiliary_databases_unencrypted(manifest_map, db_output_dir, logger)

    return manifest_map, msgstore_path, ios_contacts_path


def _unlock_encrypted_backup(backup_dir: str, passphrase: str, logger: logging.Logger):
    """Unlock an encrypted iPhone backup and return the EncryptedBackup instance."""
    try:
        import iphone_backup_decrypt
        from iphone_backup_decrypt import EncryptedBackup
    except ImportError:
        logger.error(
            "iphone-backup-decrypt is required for encrypted iOS backups but is not installed.\n"
            "  Run: pip install iphone-backup-decrypt"
        )
        raise SystemExit(1)

    _unlock_errors: tuple[type[BaseException], ...] = (ValueError,)
    for _exc_name in ("IncorrectPassphraseError", "BackupNotEncryptedError"):
        _exc_cls = getattr(iphone_backup_decrypt, _exc_name, None)
        if isinstance(_exc_cls, type) and issubclass(_exc_cls, BaseException):
            _unlock_errors = (*_unlock_errors, _exc_cls)

    logger.info("Unlocking encrypted backup...")
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            backup = EncryptedBackup(backup_directory=backup_dir, passphrase=passphrase)
            backup.test_decryption()
        unlock_out = buf.getvalue().strip()
        if unlock_out:
            logger.debug(f"iphone_backup_decrypt unlock output: {unlock_out}")
    except _unlock_errors as e:
        logger.error(f"Failed to unlock backup: {e}\n  Check that --ios-password is correct.")
        raise SystemExit(1)
    return backup


def _verify_address_book_tables(sqlite_path: str, logger: logging.Logger) -> None:
    """Verify physical AddressBook tables (skipping Apple-specific FTS virtual tables)."""
    with contextlib.closing(shared_db.open_readonly_sqlite(sqlite_path)) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        for table_name in ("ABPerson", "ABMultiValue", "ABPersonLink"):
            if table_name not in tables:
                continue
            row = conn.execute(f"PRAGMA integrity_check('{table_name}')").fetchone()
            if not row or row[0] != "ok":
                raise sqlite3.DatabaseError(
                    f"AddressBook.sqlitedb integrity check failed for {table_name}: {row}"
                )
    logger.debug("Verified AddressBook.sqlitedb physical tables (ABPerson, ABMultiValue).")


def _extract_address_book_from_encrypted(
    backup: typing.Any, dest_path: str, logger: logging.Logger
) -> str | None:
    """Extract ``AddressBook.sqlitedb`` from an already-unlocked encrypted backup."""
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    tmp_dest = dest_path + ".incoming"
    shared_db.clean_sqlite_files(tmp_dest)
    try:
        _extract_sqlite_with_sidecars_encrypted(
            backup=backup,
            relative_path="Library/AddressBook/AddressBook.sqlitedb",
            domain_like="HomeDomain",
            output_filename=tmp_dest,
            logger=logger,
        )
        _checkpoint_sqlite_db(tmp_dest, logger)
        _verify_address_book_tables(tmp_dest, logger)
        shared_db.safe_replace_sqlite_db(tmp_dest, dest_path)
    except FileNotFoundError:
        shared_db.clean_sqlite_files(tmp_dest)
        logger.warning(
            "AddressBook.sqlitedb not found in HomeDomain of encrypted backup; proceeding without it."
        )
        return None
    except BaseException:
        shared_db.clean_sqlite_files(tmp_dest)
        raise
    logger.info("Extracted system AddressBook.sqlitedb from iTunes backup.")
    return dest_path


def _extract_address_book_from_plaintext(
    backup_dir: str, dest_path: str, logger: logging.Logger
) -> str | None:
    """Extract ``AddressBook.sqlitedb`` from a plaintext iTunes backup."""
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    manifest_map = build_manifest_map(backup_dir, logger, domain="HomeDomain")
    src = manifest_map.get("Library/AddressBook/AddressBook.sqlitedb")
    if src is None or not os.path.isfile(src):
        logger.warning(
            "AddressBook.sqlitedb not found in HomeDomain of iTunes backup; proceeding without it."
        )
        return None
    tmp_dest = dest_path + ".incoming"
    shared_db.clean_sqlite_files(tmp_dest)
    try:
        shutil.copy2(src, tmp_dest)
        for ext in ("-wal", "-shm"):
            sidecar_src = manifest_map.get("Library/AddressBook/AddressBook.sqlitedb" + ext)
            if sidecar_src and os.path.isfile(sidecar_src):
                shutil.copy2(sidecar_src, tmp_dest + ext)
        _checkpoint_sqlite_db(tmp_dest, logger)
        _verify_address_book_tables(tmp_dest, logger)
        shared_db.safe_replace_sqlite_db(tmp_dest, dest_path)
    except BaseException:
        shared_db.clean_sqlite_files(tmp_dest)
        raise
    logger.info("Extracted system AddressBook.sqlitedb from iTunes backup.")
    return dest_path


def extract_address_book(
    backup_dir: str,
    passphrase: str | None,
    dest_path: str,
    logger: logging.Logger,
) -> str | None:
    """Extract ``HomeDomain/Library/AddressBook/AddressBook.sqlitedb`` from an iTunes backup."""
    is_encrypted = detect_encrypted(backup_dir, logger)
    if is_encrypted:
        if not passphrase:
            logger.error(
                "Encrypted iTunes backup requires --ios-password to extract AddressBook.sqlitedb."
            )
            raise SystemExit(1)
        backup = _unlock_encrypted_backup(backup_dir, passphrase, logger)
        return _extract_address_book_from_encrypted(backup, dest_path, logger)
    return _extract_address_book_from_plaintext(backup_dir, dest_path, logger)


def extract_encrypted(
    backup_dir: str,
    passphrase: str,
    output_dir: str,
    ios_contacts_override: str | None,
    business: bool,
    logger: logging.Logger,
    account: str = "primary",
) -> tuple[str, str | None, Callable[[str], str | None]]:
    """
    Decrypt an encrypted iPhone backup and return a lazy media resolver.
    Returns (msgstore_path, ios_contacts_path, media_resolver).

    ChatStorage.sqlite is decrypted to output_dir for re-run support.
    ContactsV2.sqlite is decrypted to a temp file (auto-deleted on exit).
    Media files are decrypted on demand: media_resolver(relative_path) decrypts
    the file the first time it is requested and caches it in a temp dir
    (auto-deleted on exit). This means only the media that is actually referenced
    by the filtered query is decrypted.
    """
    backup = _unlock_encrypted_backup(backup_dir, passphrase, logger)

    # Use a tight domain pattern that targets exactly one app.
    # DomainLike.WHATSAPP ("%net.whatsapp.%") is deliberately avoided — it
    # matches both regular and Business domains, which would mix their data.
    _domain = _WA_BUSINESS_DOMAIN if business else _WA_DOMAIN
    domain_like = f"%{_domain.split('-', 1)[1]}%"

    account_prefix = ""
    if account != "primary":
        with backup.manifest_db_cursor() as cur:
            rows = cur.execute(
                "SELECT relativePath FROM Files "
                "WHERE domain LIKE ? "
                "  AND relativePath LIKE 'data/%/ChatStorage.sqlite' "
                "  AND flags = 1",
                (domain_like,),
            ).fetchall()
        account_prefix = _resolve_ios_account_prefix([row[0] for row in rows], account, logger)

    os.makedirs(output_dir, exist_ok=True)
    db_output_dir = os.path.join(output_dir, WA_DATABASES_DIR_NAME)

    # --- ChatStorage.sqlite ---
    logger.info("Decrypting ChatStorage.sqlite...")
    tmp_db = tempfile.NamedTemporaryFile(delete=False, suffix=".sqlite")
    tmp_db.close()
    try:
        try:
            _extract_sqlite_with_sidecars_encrypted(
                backup=backup,
                relative_path=f"{account_prefix}ChatStorage.sqlite",
                domain_like=domain_like,
                output_filename=tmp_db.name,
                logger=logger,
            )
        except FileNotFoundError:
            logger.error(
                "ChatStorage.sqlite not found in encrypted backup.\n"
                "  If you use WhatsApp Business, add --business to your command."
            )
            raise SystemExit(1)
        msgstore_path = _save_db_to_output(tmp_db.name, db_output_dir, "ChatStorage.sqlite", logger)
    finally:
        shared_db.clean_sqlite_files(tmp_db.name)

    # --- ContactsV2.sqlite ---
    ios_contacts_path = ios_contacts_override
    if ios_contacts_path is None:
        tmp_contacts = tempfile.NamedTemporaryFile(delete=False, suffix=".sqlite")
        tmp_contacts.close()
        contacts_extracted = False
        try:
            try:
                _extract_sqlite_with_sidecars_encrypted(
                    backup=backup,
                    relative_path=f"{account_prefix}ContactsV2.sqlite",
                    domain_like=domain_like,
                    output_filename=tmp_contacts.name,
                    logger=logger,
                )
                ios_contacts_path = _save_db_to_output(
                    tmp_contacts.name, db_output_dir, "ContactsV2.sqlite", logger
                )
                contacts_extracted = True
                logger.info("Decrypted ContactsV2.sqlite.")
            except FileNotFoundError:
                logger.warning(
                    "ContactsV2.sqlite not found in encrypted backup; checking system AddressBook.sqlitedb fallback..."
                )
        finally:
            shared_db.clean_sqlite_files(tmp_contacts.name)

        if not contacts_extracted:
            _extract_address_book_from_encrypted(
                backup, os.path.join(db_output_dir, "AddressBook.sqlitedb"), logger
            )
        elif ios_contacts_path is not None and not _contacts_v2_has_entries(ios_contacts_path):
            logger.info(
                "ContactsV2.sqlite has no contacts; checking system AddressBook.sqlitedb fallback..."
            )
            _extract_address_book_from_encrypted(
                backup, os.path.join(db_output_dir, "AddressBook.sqlitedb"), logger
            )

    _extract_auxiliary_databases_encrypted(
        backup, domain_like, db_output_dir, logger, account_prefix=account_prefix
    )

    # --- Lazy media resolver ---
    # Decrypt each media file on demand, caching in a temp dir.
    # Only files actually referenced by the (possibly filtered) query are touched.
    tmp_media_dir = tempfile.mkdtemp(prefix="wa_ios_media_")
    atexit.register(shutil.rmtree, tmp_media_dir, ignore_errors=True)
    cache: dict[str, str] = {}

    def _resolve_media_dest(relative_path: str) -> str:
        if not relative_path or "\x00" in relative_path:
            raise ValueError(f"Invalid relative media path: {relative_path!r}")
        if "\\" in relative_path:
            raise ValueError(f"Backslashes are not allowed in media path: {relative_path!r}")
        if relative_path.startswith("/") or os.path.isabs(relative_path):
            raise ValueError(f"Absolute media path is not allowed: {relative_path!r}")
        if ntpath.splitdrive(relative_path)[0]:
            raise ValueError(f"Drive-prefixed media path is not allowed: {relative_path!r}")
        parts = relative_path.split("/")
        if any(p == ".." for p in parts):
            raise ValueError(
                f"Path traversal ('..') is not allowed in media path: {relative_path!r}"
            )
        base = os.path.realpath(tmp_media_dir)
        dest = os.path.realpath(os.path.join(base, *parts))
        if os.path.commonpath([base, dest]) != base or dest == base:
            raise ValueError(f"Media path escapes temp directory: {relative_path!r}")
        return dest

    def _media_resolver(relative_path: str) -> str | None:
        if relative_path in cache:
            return cache[relative_path]
        dest = _resolve_media_dest(relative_path)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            _extract_file_safely(
                backup=backup,
                relative_path=f"{account_prefix}{relative_path}",
                domain_like=domain_like,
                output_filename=dest,
                logger=logger,
            )
        except FileNotFoundError:
            return None
        cache[relative_path] = dest
        return dest

    return msgstore_path, ios_contacts_path, _media_resolver
