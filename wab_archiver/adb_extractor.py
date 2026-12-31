import csv
import logging
import os
import posixpath
import re
import sqlite3
import subprocess
import sys

from shared import hashing
from shared.adb import (
    _ADB_RETRIES as _ADB_RETRIES,
)
from shared.adb import (
    _ADB_TIMEOUT as _ADB_TIMEOUT,
)
from shared.adb import (
    _TRANSIENT_ERRORS as _TRANSIENT_ERRORS,
)
from shared.adb import (
    _classify_adb_error as _classify_adb_error,
)
from shared.adb import (
    _confirm_restart_prompt as _confirm_restart_prompt,
)
from shared.adb import (
    _parse_adb_devices as _parse_adb_devices,
)
from shared.adb import (
    _prompt_user_to_continue as _prompt_user_to_continue,
)
from shared.adb import (
    _query_adb_devices as _query_adb_devices,
)
from shared.adb import (
    _remote_md5 as _remote_md5,
)
from shared.adb import (
    _restart_adb_server as _restart_adb_server,
)
from shared.adb import (
    _run_adb as _run_adb,
)
from shared.adb import (
    check_adb as check_adb,
)
from shared.adb import (
    check_device_connected as check_device_connected,
)
from shared.adb import (
    enumerate_remote_files as enumerate_remote_files,
)
from shared.adb import (
    get_device_serial as get_device_serial,
)
from shared.adb import (
    join_adb_query_rows as join_adb_query_rows,
)
from shared.adb import (
    probe_md5_binary as probe_md5_binary,
)
from shared.adb import (
    sh_quote as sh_quote,
)

from .merger import filter_active_increments
from .progress import ProgressReporter

_WA_ANDROID_ROOT = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp"
_WA_BUSINESS_ANDROID_ROOT = "/storage/emulated/0/Android/media/com.whatsapp.w4b/WhatsApp Business"
_MSGSTORE_PATH = f"{_WA_ANDROID_ROOT}/Databases/msgstore.db.crypt15"
_MSGSTORE_BUSINESS_PATH = f"{_WA_BUSINESS_ANDROID_ROOT}/Databases/msgstore.db.crypt15"
_BACKUPS_DIR = f"{_WA_ANDROID_ROOT}/Backups"
_BACKUPS_BUSINESS_DIR = f"{_WA_BUSINESS_ANDROID_ROOT}/Backups"
_WA_MEDIA_ROOT = f"{_WA_ANDROID_ROOT}/Media"
_WA_BUSINESS_MEDIA_ROOT = f"{_WA_BUSINESS_ANDROID_ROOT}/Media"
_CONTACTS_URI = "content://com.android.contacts/data"
_CONTACTS_PROJECTION = "display_name:data1:data4:mimetype"


def resolve_remote_account_root(business: bool, account: str, logger: logging.Logger) -> str:
    """Resolve the remote Android WhatsApp root directory for the requested account."""
    base_root = _WA_BUSINESS_ANDROID_ROOT if business else _WA_ANDROID_ROOT
    if account == "primary":
        return base_root

    accounts_dir = f"{base_root}/accounts"
    logger.info(f"Scanning for secondary Android accounts in {accounts_dir}...")
    discovered: list[str] = []
    try:
        result = _run_adb(
            ["adb", "shell", f"ls -1p {sh_quote(accounts_dir)}"],
            logger,
        )
        for raw_line in result.stdout.decode(errors="replace").splitlines():
            entry = raw_line.strip()
            if not entry or entry.startswith(("ls:", ".")) or not entry.endswith("/"):
                continue
            dir_name = entry.rstrip("/")
            if dir_name and "/" not in dir_name:
                discovered.append(dir_name)
    except Exception as exc:
        logger.debug(f"Could not list remote accounts directory {accounts_dir}: {exc}")
    discovered = sorted(set(discovered))

    if account == "secondary":
        if not discovered:
            logger.error(
                f"No secondary WhatsApp account folder found on device at '{accounts_dir}'.\n"
                "  Ensure a second account is active in WhatsApp (Multi-Account Storage v2) "
                "and a local backup has been created."
            )
            raise SystemExit(1)
        if len(discovered) > 1:
            ids_list = "\n".join(f"  - {dir_id}" for dir_id in discovered)
            logger.error(
                f"Multiple secondary WhatsApp accounts found on device:\n{ids_list}\n"
                "  Specify which account to archive with --account <id> (or set account in config.toml)."
            )
            raise SystemExit(1)
        chosen = discovered[0]
        logger.info(f"Targeting secondary Android account: {chosen}")
        return f"{accounts_dir}/{chosen}"

    if account in discovered:
        logger.info(f"Targeting Android account: {account}")
        return f"{accounts_dir}/{account}"

    hint = (
        "  Discovered secondary account ID(s):\n" + "\n".join(f"  - {d}" for d in discovered)
        if discovered
        else f"  No secondary account folders were found under '{accounts_dir}'."
    )
    logger.error(f"Requested Android account '{account}' not found on device.\n{hint}")
    raise SystemExit(1)


def pull_msgstore(
    output_dir: str,
    business: bool = False,
    logger=None,
    remote_root: str | None = None,
) -> str:
    remote = (
        f"{remote_root}/Databases/msgstore.db.crypt15"
        if remote_root
        else (_MSGSTORE_BUSINESS_PATH if business else _MSGSTORE_PATH)
    )
    dest = os.path.join(output_dir, "msgstore.db.crypt15")
    if logger:
        logger.info("Pulling msgstore backup via ADB...")
    try:
        subprocess.run(
            ["adb", "pull", remote, dest],
            check=True,
            stderr=subprocess.PIPE,
            timeout=_ADB_TIMEOUT,
        )
    except subprocess.CalledProcessError as e:
        if logger:
            stderr = e.stderr.decode(errors="replace").strip() if e.stderr else ""
            if "does not exist" in stderr or "No such file" in stderr:
                logger.error(
                    f"WhatsApp backup file not found on device at '{remote}'.\n"
                    "  Ensure 'End-to-end encrypted backup' is enabled in WhatsApp "
                    "(Settings > Chats > Chat backup) and a backup has been created."
                )
            elif "Permission denied" in stderr or "open failed" in stderr:
                logger.error(f"Permission denied accessing '{remote}' on device.")
            elif "device offline" in stderr or "device not found" in stderr:
                logger.error(f"Android device disconnected or went offline during pull: {stderr}")
            else:
                logger.error(f"ADB pull failed: {stderr}")
        raise
    return dest


def enumerate_remote_backup_files(
    business: bool,
    logger: logging.Logger,
    remote_root: str | None = None,
) -> tuple[str | None, list[str]]:
    """Discover the base msgstore.db.crypt15 and any msgstore-increment-*.crypt15 on the device."""

    remote_dir = (
        f"{remote_root}/Databases"
        if remote_root
        else (
            posixpath.dirname(_MSGSTORE_BUSINESS_PATH)
            if business
            else posixpath.dirname(_MSGSTORE_PATH)
        )
    )

    logger.info(f"Checking for database backups in {remote_dir}...")
    try:
        result = _run_adb(
            ["adb", "shell", f"ls -1 {sh_quote(remote_dir)}"],
            logger,
        )
    except Exception as e:
        logger.warning(f"Failed to list remote backups in {remote_dir}: {e}")
        return None, []

    lines = result.stdout.decode(errors="replace").splitlines()
    base_crypt15 = None
    base_crypt14 = None
    rotated_base_candidates: list[tuple[str, int, int, str]] = []
    remote_inc_candidates = []
    inc_pattern = re.compile(r"msgstore-increment-(\d+)")
    rotated_base_pattern = re.compile(
        r"^msgstore-(\d{4}-\d{2}-\d{2})(?:\.(\d+))?\.db\.crypt(14|15)$"
    )

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if line == "msgstore.db.crypt15":
            base_crypt15 = f"{remote_dir}/{line}"
        elif line == "msgstore.db.crypt14":
            base_crypt14 = f"{remote_dir}/{line}"
        else:
            rot_match = rotated_base_pattern.match(line)
            if rot_match:
                rotated_base_candidates.append(
                    (
                        rot_match.group(1),
                        int(rot_match.group(2) or 0),
                        int(rot_match.group(3)),
                        f"{remote_dir}/{line}",
                    )
                )
            elif inc_pattern.search(line) and (
                line.endswith(".crypt15") or line.endswith(".crypt14")
            ):
                remote_inc_candidates.append(f"{remote_dir}/{line}")

    base_file = base_crypt15 or base_crypt14
    if base_file is None and rotated_base_candidates:
        rotated_base_candidates.sort(key=lambda item: (item[0], item[1], item[2]))
        base_file = rotated_base_candidates[-1][3]

    sorted_inc_paths = filter_active_increments(remote_inc_candidates, base_file)

    if len(remote_inc_candidates) > len(sorted_inc_paths):
        logger.info(
            f"Filtered {len(remote_inc_candidates)} remote increments down to "
            f"{len(sorted_inc_paths)} active generation increment(s)."
        )

    if base_file is not None and base_file.endswith(".crypt15"):
        skipped_c14 = sum(1 for p in remote_inc_candidates if p.endswith(".crypt14"))
        if skipped_c14:
            logger.warning(
                f"Ignored {skipped_c14} legacy .crypt14 increment(s) alongside a .crypt15 base backup. "
                "If end-to-end encrypted backup was just enabled, WhatsApp may still be finalizing or "
                "encrypting the backup; re-run once WhatsApp reports the backup finished."
            )

    if base_file is None:
        logger.warning(f"Base msgstore backup not found in {remote_dir}.")
    else:
        logger.info(
            f"Found base backup '{posixpath.basename(base_file)}' and "
            f"{len(sorted_inc_paths)} active incremental backup(s)."
        )

    return base_file, sorted_inc_paths


def pull_msgstore_and_increments(
    staging_dir: str,
    business: bool,
    logger: logging.Logger,
    remote_root: str | None = None,
) -> tuple[str, list[str]]:
    """Pull the base msgstore database and all active incremental diffs into staging_dir."""

    base_remote, inc_remotes = (
        enumerate_remote_backup_files(business, logger, remote_root=remote_root)
        if remote_root is not None
        else enumerate_remote_backup_files(business, logger)
    )
    if base_remote is None:
        local_base = (
            pull_msgstore(staging_dir, business, logger, remote_root=remote_root)
            if remote_root is not None
            else pull_msgstore(staging_dir, business, logger)
        )
        return local_base, []

    os.makedirs(staging_dir, exist_ok=True)
    local_base = os.path.join(staging_dir, posixpath.basename(base_remote))
    logger.info(f"Pulling base msgstore '{posixpath.basename(base_remote)}'...")
    try:
        subprocess.run(
            ["adb", "pull", base_remote, local_base],
            check=True,
            stderr=subprocess.PIPE,
            timeout=_ADB_TIMEOUT,
        )
    except subprocess.CalledProcessError as e:
        stderr = e.stderr.decode(errors="replace").strip() if e.stderr else ""
        logger.error(f"Failed to pull base backup from '{base_remote}' via ADB: {stderr}")
        raise

    local_increments = []
    for inc_remote in inc_remotes:
        inc_name = posixpath.basename(inc_remote)
        local_inc = os.path.join(staging_dir, inc_name)
        logger.info(f"Pulling increment '{inc_name}'...")
        try:
            subprocess.run(
                ["adb", "pull", inc_remote, local_inc],
                check=True,
                stderr=subprocess.PIPE,
                timeout=_ADB_TIMEOUT,
            )
            local_increments.append(local_inc)
        except subprocess.CalledProcessError as e:
            stderr = e.stderr.decode(errors="replace").strip() if e.stderr else ""
            logger.error(f"Failed to pull increment '{inc_remote}' via ADB: {stderr}")
            raise

    return local_base, local_increments


def pull_chat_settings(
    output_dir: str,
    business: bool,
    logger: logging.Logger,
    remote_root: str | None = None,
) -> str | None:
    """Pull optional chatsettingsbackup.db(.crypt15/.crypt14) from device Backups/ if present."""
    backups_dir = (
        f"{remote_root}/Backups"
        if remote_root
        else (_BACKUPS_BUSINESS_DIR if business else _BACKUPS_DIR)
    )
    os.makedirs(output_dir, exist_ok=True)
    for filename in ("chatsettingsbackup.db.crypt15", "chatsettingsbackup.db.crypt14"):
        remote = f"{backups_dir}/{filename}"
        dest = os.path.join(output_dir, filename)
        try:
            res = subprocess.run(
                ["adb", "pull", remote, dest],
                check=False,
                capture_output=True,
                timeout=_ADB_TIMEOUT,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if res.returncode == 0 and os.path.isfile(dest):
            logger.info(f"Pulled {filename} from device Backups/.")
            return dest
    logger.debug(
        "Optional chatsettingsbackup.db not found on device; pinned chat status unavailable."
    )
    return None


_CONTACTS_ERROR_MARKERS = (
    "Error while accessing provider",
    "SecurityException",
    "Permission Denial",
)


def _extract_contacts_error(stdout_text: str, stderr_text: str) -> str | None:
    """Return provider error text if adb content query failed despite exiting 0."""
    if stderr_text and (
        any(marker in stderr_text for marker in _CONTACTS_ERROR_MARKERS)
        or ("Row:" not in stdout_text and "No result found" not in stdout_text)
    ):
        return stderr_text
    if "Row:" not in stdout_text and any(
        marker in stdout_text for marker in _CONTACTS_ERROR_MARKERS
    ):
        return stdout_text.strip()
    return None


def _format_contacts_query_error(error_detail: str) -> str:
    """Format a clear, actionable error message for a failed ADB contacts query."""
    summary_lines = [
        line.strip()
        for line in error_detail.splitlines()
        if line.strip()
        and not line.lstrip().startswith("at ")
        and not line.lstrip().startswith("Caused by:")
    ][:2]
    summary = "\n  ".join(summary_lines) if summary_lines else "Unknown ADB error"
    is_permission_denial = any(
        token in error_detail
        for token in ("Permission Denial", "SecurityException", "READ_CONTACTS")
    )
    if is_permission_denial:
        return (
            f"ADB contacts query was blocked by device permissions:\n  {summary}\n"
            "  Some phones restrict ADB from reading contacts by default:\n"
            "  - Xiaomi / Redmi / POCO (MIUI / HyperOS): enable 'USB debugging (Security settings)' in Developer Options.\n"
            "  - OPPO / OnePlus / Realme: enable 'Disable permission monitoring' in Developer Options.\n"
            "  - If your device or ROM still blocks ADB contact access, export your contacts to a CSV file (phone,name) "
            "and pass it with --contacts."
        )
    return (
        f"ADB contacts query failed:\n  {summary}\n"
        "  If your device cannot share contacts over ADB, export your contacts to a CSV file (phone,name) "
        "and pass it with --contacts."
    )


def pull_contacts(output_dir: str, logger=None) -> str:
    dest = os.path.join(output_dir, "wa_contacts")
    if logger:
        logger.info("Pulling contacts via ADB...")
    try:
        result = subprocess.run(
            [
                "adb",
                "shell",
                "content",
                "query",
                "--uri",
                _CONTACTS_URI,
                "--projection",
                _CONTACTS_PROJECTION,
            ],
            capture_output=True,
            check=True,
            timeout=_ADB_TIMEOUT,
        )
    except subprocess.CalledProcessError as e:
        raw_stderr = (
            e.stderr.decode(errors="replace").strip() if isinstance(e.stderr, bytes) else ""
        )
        raw_stdout = (
            e.stdout.decode(errors="replace").strip() if isinstance(e.stdout, bytes) else ""
        )
        if logger:
            logger.error(_format_contacts_query_error(raw_stderr or raw_stdout))
        raise

    stdout_text = result.stdout.decode(errors="replace")
    raw_stderr = getattr(result, "stderr", b"")
    stderr_text = (
        raw_stderr.decode(errors="replace").strip() if isinstance(raw_stderr, bytes) else ""
    )
    provider_error = _extract_contacts_error(stdout_text, stderr_text)
    if provider_error is not None:
        message = _format_contacts_query_error(provider_error)
        if logger:
            logger.error(message)
        raise RuntimeError(message)

    lines = join_adb_query_rows(stdout_text)
    relevant_lines = [
        line
        for line in lines
        if "vnd.com.whatsapp" in line
        or "@s.whatsapp.net" in line
        or "vnd.android.cursor.item/phone_v2" in line
    ]
    # If no lines matched known mimetypes, write all lines as fallback
    output_lines = relevant_lines if relevant_lines else lines
    with open(dest, "w", encoding="utf-8") as f:
        f.write("\n".join(output_lines) + "\n")
    return dest


# ---------------------------------------------------------------------------
# ADB media pull helpers
# ---------------------------------------------------------------------------


def _staging_path(remote_path: str, remote_root: str, staging_dir: str) -> str:
    """Map a remote absolute path to a local staging path under Media/."""
    rel = remote_path[len(remote_root) :].lstrip("/")
    return os.path.join(staging_dir, "Media", rel.replace("/", os.sep))


def _is_done_path_valid(
    remote_path: str,
    remote_size: int,
    wa_media_root: str,
    staging_dir: str,
) -> bool:
    """Return True if a 'done' remote_path still exists in staging with matching size."""
    local = _staging_path(remote_path, wa_media_root, staging_dir)
    return os.path.exists(local) and os.path.getsize(local) == remote_size


def _stamped_archive_candidates_by_size(
    basename: str,
    remote_size: int,
    stamped_paths_by_name: dict[str, list[str]],
) -> list[str]:
    """Return on-disk EXIF-stamped archive paths whose size matches remote_size."""
    candidates = stamped_paths_by_name.get(basename)
    if not candidates:
        return []
    matched = []
    for path in candidates:
        try:
            if os.path.getsize(path) == remote_size:
                matched.append(path)
        except OSError:
            continue
    return matched


def _matches_archive_md5(remote_md5: bytes, candidate_paths: list[str]) -> bool:
    """Return True if remote_md5 matches the MD5 of any on-disk archive candidate."""
    for path in candidate_paths:
        try:
            if hashing.file_md5(path) == remote_md5:
                return True
        except OSError:
            continue
    return False


def pull_media(
    staging_dir: str,
    business: bool,
    conn: sqlite3.Connection,
    logger,
    target_paths: set[str] | None,
    remote_root: str | None = None,
) -> tuple:
    """
    Pull WhatsApp media from a connected device to staging_dir.

    staging_dir acts as a permanent 1:1 copy of the phone's WhatsApp storage
    (treated as wa_root during archiving; files are copied to the output folder
    and are not deleted).

    Returns (pulled, skipped, conflicts) where conflicts is a list of
    {'remote_path', 'remote_md5', 'archived_md5'} dicts.
    """
    from . import archive_db as _arc

    wa_media_root = (
        f"{remote_root}/Media"
        if remote_root
        else (_WA_BUSINESS_MEDIA_ROOT if business else _WA_MEDIA_ROOT)
    )
    os.makedirs(staging_dir, exist_ok=True)

    device_serial = get_device_serial(logger)
    md5_binary = probe_md5_binary(logger)

    # Clean up any partial files from a previous interrupted run
    partial_paths = _arc.get_adb_partial_paths(conn, device_serial)
    if partial_paths:
        logger.info(f"Cleaning {len(partial_paths)} partial file(s) from previous run...")
    for remote_path in partial_paths:
        local = _staging_path(remote_path, wa_media_root, staging_dir)
        if os.path.exists(local):
            os.remove(local)
            logger.debug(f"Removed partial: {local}")
        _arc.remove_adb_pull_state(conn, remote_path, device_serial)

    # Build filename index from archive DB for delta pre-filter (verified on disk)
    db_rows = conn.execute("PRAGMA database_list").fetchall()
    db_file = db_rows[0][2] if db_rows else ""
    output_root = os.path.dirname(db_file) if db_file else ""
    filename_index = _arc.build_verified_archive_filename_index(conn, output_root)
    stamped_paths_by_name = _arc.build_verified_exif_stamped_paths(conn, output_root)

    # Enumerate remote files
    remote_files = enumerate_remote_files(wa_media_root, logger)
    if not remote_files:
        logger.warning("No media files found on device.")
        return 0, 0, []

    if target_paths is not None:
        prefix_len = len(wa_media_root)
        candidate_files = []
        for remote_path, remote_size in remote_files:
            rel = remote_path[prefix_len:].lstrip("/")
            clean_rel = rel.replace("\\", "/")
            db_path = f"Media/{clean_rel}"
            if db_path in target_paths:
                candidate_files.append((remote_path, remote_size))
        logger.info(
            f"Filtered {len(remote_files):,} remote file(s) to "
            f"{len(candidate_files):,} file(s) matching filter."
        )
        remote_files = candidate_files
        if not remote_files:
            logger.info("No remote files match the filter.")
            return 0, 0, []

    logger.info(
        f"Found {len(remote_files):,} file(s) to evaluate. "
        "If your WhatsApp media folder is several gigabytes, this can take hours, "
        "especially if you have many voice messages or other small files."
    )

    done_paths = _arc.get_adb_done_paths(conn, device_serial)

    pull_list = []
    skip_count = 0
    conflicts = []

    progress_eval = ProgressReporter("Evaluating media", len(remote_files), logger, sys.stderr, 0.2)

    for i, (remote_path, remote_size) in enumerate(remote_files, 1):
        if remote_path in done_paths:
            if _is_done_path_valid(remote_path, remote_size, wa_media_root, staging_dir):
                skip_count += 1
                progress_eval.update(
                    i,
                    {"To pull": len(pull_list), "Skipped": skip_count, "Conflicts": len(conflicts)},
                )
                continue
            logger.debug(
                f"Stale adb_pull_state for {remote_path} "
                "(missing from staging and archive) — will re-pull"
            )
            _arc.remove_adb_pull_state(conn, remote_path, device_serial)
        basename = os.path.basename(remote_path)
        if basename not in filename_index:
            pull_list.append((remote_path, remote_size))
            progress_eval.update(
                i, {"To pull": len(pull_list), "Skipped": skip_count, "Conflicts": len(conflicts)}
            )
            continue
        db_size, db_md5 = filename_index[basename]
        stamped_candidates = _stamped_archive_candidates_by_size(
            basename, remote_size, stamped_paths_by_name
        )
        size_matches_db = db_size is None or db_size == remote_size
        if not size_matches_db and not stamped_candidates:
            pull_list.append((remote_path, remote_size))
            progress_eval.update(
                i, {"To pull": len(pull_list), "Skipped": skip_count, "Conflicts": len(conflicts)}
            )
            continue
        # Size matches (or DB has no size, or EXIF-stamped copy matches): verify via remote md5
        try:
            remote_md5 = _remote_md5(remote_path, md5_binary, logger)
        except Exception as e:
            logger.warning(f"Could not hash remote file {remote_path}: {e} — will pull")
            pull_list.append((remote_path, remote_size))
            progress_eval.update(
                i, {"To pull": len(pull_list), "Skipped": skip_count, "Conflicts": len(conflicts)}
            )
            continue
        if size_matches_db and remote_md5 == db_md5:
            skip_count += 1
            _arc.upsert_adb_pull_state(conn, remote_path, device_serial, "done")
        elif stamped_candidates and _matches_archive_md5(remote_md5, stamped_candidates):
            logger.debug(f"Remote {basename} matches EXIF-stamped archive copy on disk — skipped")
            skip_count += 1
            _arc.upsert_adb_pull_state(conn, remote_path, device_serial, "done")
        elif not size_matches_db:
            pull_list.append((remote_path, remote_size))
        else:
            conflicts.append(
                {
                    "remote_path": remote_path,
                    "remote_md5": remote_md5.hex(),
                    "archived_md5": db_md5.hex(),
                }
            )
            logger.warning(
                f"CONFLICT: {basename} has different content on device vs archive "
                f"(same {'name+size' if db_size == remote_size else 'name'}) — skipped"
            )
        progress_eval.update(
            i, {"To pull": len(pull_list), "Skipped": skip_count, "Conflicts": len(conflicts)}
        )

    progress_eval.finish(
        {"To pull": len(pull_list), "Skipped": skip_count, "Conflicts": len(conflicts)}
    )

    logger.info(
        f"Delta pre-filter: {len(pull_list):,} to pull, "
        f"{skip_count:,} already archived, "
        f"{len(conflicts):,} conflict(s)."
    )

    pulled = 0
    failed = 0
    progress_pull = ProgressReporter("Pulling media", len(pull_list), logger, sys.stderr, 0.2)

    for i, (remote_path, remote_size) in enumerate(pull_list, 1):
        local = _staging_path(remote_path, wa_media_root, staging_dir)
        os.makedirs(os.path.dirname(local), exist_ok=True)
        _arc.upsert_adb_pull_state(conn, remote_path, device_serial, "partial")
        try:
            _run_adb(["adb", "pull", remote_path, local], logger)
        except KeyboardInterrupt:
            _arc.upsert_adb_pull_state(conn, remote_path, device_serial, "partial")
            progress_pull.finish({"Pulled": pulled, "Failed": failed})
            raise
        except Exception as e:
            stderr = ""
            raw_stderr = getattr(e, "stderr", None)
            if isinstance(raw_stderr, bytes):
                stderr = raw_stderr.decode(errors="replace")
            elif isinstance(raw_stderr, str):
                stderr = raw_stderr
            reason = _classify_adb_error(stderr)
            if (
                "device not found" in stderr
                or "device offline" in stderr
                or "error: closed" in stderr
            ):
                _arc.upsert_adb_pull_state(conn, remote_path, device_serial, "partial")
                progress_pull.finish({"Pulled": pulled, "Failed": failed})
                raise RuntimeError(
                    f"Device disconnected during pull of {remote_path}: {reason}"
                ) from e
            logger.error(f"Failed to pull {remote_path}: {reason}")
            _arc.upsert_adb_pull_state(conn, remote_path, device_serial, "partial")
            failed += 1
            progress_pull.update(i, {"Pulled": pulled, "Failed": failed})
            continue
        if not os.path.exists(local):
            logger.error(f"ADB pull reported success but file not found locally: {local}")
            _arc.upsert_adb_pull_state(conn, remote_path, device_serial, "partial")
            failed += 1
            progress_pull.update(i, {"Pulled": pulled, "Failed": failed})
            continue
        if os.path.getsize(local) != remote_size:
            logger.warning(
                f"Pulled file is truncated (expected {remote_size} B, "
                f"got {os.path.getsize(local)} B): {remote_path}"
            )
            _arc.upsert_adb_pull_state(conn, remote_path, device_serial, "partial")
            failed += 1
            progress_pull.update(i, {"Pulled": pulled, "Failed": failed})
            continue
        _arc.upsert_adb_pull_state(conn, remote_path, device_serial, "done")
        pulled += 1
        logger.debug(f"Pulled: {remote_path}")
        progress_pull.update(i, {"Pulled": pulled, "Failed": failed})

    progress_pull.finish({"Pulled": pulled, "Failed": failed})

    logger.info(f"Pull complete: {pulled:,} file(s) pulled.")
    return pulled, skip_count, conflicts


def write_adb_conflicts_report(report_path: str, conflicts: list, logger):
    """Write ADB pull conflicts to a CSV file — requires user intervention."""
    if not conflicts:
        return
    fieldnames = ["remote_path", "remote_md5", "archived_md5"]
    with open(report_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(conflicts)
    logger.warning(
        f"ADB conflicts report written to: {report_path} "
        f"({len(conflicts)} file(s) with same name/size but different content — "
        "review and resolve manually)"
    )
