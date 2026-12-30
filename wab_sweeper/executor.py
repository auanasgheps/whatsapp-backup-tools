"""Batched ADB sweep deletion, precision restore, and idempotent undo executor."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import posixpath
import sqlite3
import subprocess
import uuid
from contextlib import closing
from datetime import UTC, datetime
from typing import Any

from shared import adb, hashing
from shared.adb import sh_quote as _sh_quote

from .config import SweeperConfig
from .planner import (
    PROTECTED_MEDIA_ROOT_FOLDERS,
    PROTECTED_SYSTEM_FILENAMES,
    SweepPlan,
    _resolve_safe_archive_path,
    build_remote_media_root,
    detect_business_and_serial,
    is_protected_system_path,
    to_original_db_path,
)
from .reports import (
    write_restore_conflicts_report,
    write_swept_media_report,
    write_unprotected_skipped_report,
)
from .sweeper_db import (
    SWEEPER_DB_NAME,
    create_restore_batch,
    create_sweep_batch,
    finalize_sweeper_db,
    get_last_undoable_sweep_id,
    get_latest_incomplete_restore_id,
    get_latest_incomplete_sweep_id,
    get_pending_restore_entries,
    get_staged_sweep_entries,
    get_sweep_config_hash,
    get_undo_candidates,
    mark_restore_entry_status,
    mark_sweep_entries_status,
    mark_sweep_entries_undone,
    open_readonly_sqlite,
    open_sweeper_db,
)

_DELETE_BATCH_SIZE = 250
_STORAGE_SAFETY_BUFFER_BYTES = 1024**3  # 1.0 GiB


def _validate_remote_media_path(remote_path: str, media_root: str) -> str | None:
    """Validate and normalize a remote path strictly inside *media_root*.

    Rejects empty paths, NUL bytes, ASCII control chars, and ``..`` segments.
    Returns the normalized POSIX path if safe, else ``None``.
    """
    if not remote_path or not media_root:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in remote_path):
        return None
    if ".." in remote_path.split("/"):
        return None
    norm_root = posixpath.normpath(media_root).rstrip("/")
    norm_path = posixpath.normpath(remote_path)
    if not norm_root or not norm_path.startswith(norm_root + "/"):
        return None
    return norm_path


def _is_protected_folder(remote_dir: str, media_root: str) -> bool:
    norm_dir = _validate_remote_media_path(remote_dir, media_root)
    if norm_dir is None:
        return True
    norm_root = posixpath.normpath(media_root).rstrip("/")
    rel = norm_dir[len(norm_root) :].lstrip("/")
    if not rel or rel in PROTECTED_MEDIA_ROOT_FOLDERS:
        return True
    if posixpath.basename(norm_dir) in PROTECTED_SYSTEM_FILENAMES:
        return True
    return False


def _prune_empty_leaf_dirs(
    device_serial: str,
    deleted_paths: list[str],
    media_root: str,
    logger: logging.Logger,
) -> None:
    """Best-effort POSIX rmdir on leaf directories of deleted files (deepest first)."""
    candidate_dirs: set[str] = set()
    for rp in deleted_paths:
        parent = posixpath.dirname(rp)
        while parent and not _is_protected_folder(parent, media_root):
            candidate_dirs.add(parent)
            parent = posixpath.dirname(parent)

    if not candidate_dirs:
        return

    sorted_dirs = sorted(candidate_dirs, key=lambda d: d.count("/"), reverse=True)
    for idx in range(0, len(sorted_dirs), _DELETE_BATCH_SIZE):
        chunk = sorted_dirs[idx : idx + _DELETE_BATCH_SIZE]
        lines = [f"rmdir -- {_sh_quote(d)} 2>/dev/null || true" for d in chunk]
        try:
            adb.run_adb_shell_script(device_serial, "\n".join(lines) + "\n", logger)
        except Exception as e:
            logger.debug(f"Leaf directory pruning warning (non-fatal): {e}")


def _verify_no_active_backup(device_serial: str, package_name: str, logger: logging.Logger) -> None:
    if adb.check_active_whatsapp_backup(device_serial, package_name, logger):
        raise RuntimeError(
            f"An active WhatsApp backup ({package_name}) is currently running on device "
            f"'{device_serial}'. Wait for the backup to finish before mutating media."
        )


def _sweep_config_hash(cfg: SweeperConfig, plan: SweepPlan) -> str:
    """Compute a deterministic hash of the sweep scope and policy settings."""
    payload = {
        "media_root": plan.media_root,
        "package_name": plan.package_name,
        "android_user_id": cfg.android_user_id,
        "older_than": cfg.older_than,
        "keep_last": cfg.keep_last,
        "target_free_bytes": cfg.target_free_bytes,
        "sort_by": cfg.sort_by,
        "min_file_size_bytes": cfg.min_file_size_bytes,
        "include_types": sorted(cfg.include_types),
        "protect_starred": cfg.protect_starred,
        "exclude_sent": cfg.exclude_sent,
        "sweep_preserved": cfg.sweep_preserved,
        "chat_jid": cfg.chat.jid if cfg.chat else None,
        "chat_sweep_shared": cfg.chat.sweep_shared if cfg.chat else None,
    }
    encoded = json.dumps(payload, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _cleanup_sweeper_conn(
    conn: sqlite3.Connection, exc_occurred: bool, logger: logging.Logger
) -> None:
    """Finalize and close the sweeper DB connection without masking active errors."""
    try:
        if exc_occurred:
            try:
                finalize_sweeper_db(conn)
            except Exception as fin_err:
                logger.warning(f"Sweeper DB finalization failed during error cleanup: {fin_err}")
        else:
            finalize_sweeper_db(conn)
    finally:
        conn.close()


def execute_sweep(
    cfg: SweeperConfig,
    plan: SweepPlan,
    logger: logging.Logger,
) -> dict[str, Any]:
    """Execute Phase 2 batched deletion with resumable state and CSV audit reports."""
    ts_tag = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    _verify_no_active_backup(plan.device_serial, plan.package_name, logger)

    conn = open_sweeper_db(cfg.archive_dir)
    deleted_paths: list[str] = []
    failed_paths: list[str] = []
    sweep_id = ""
    config_hash = _sweep_config_hash(cfg, plan)
    succeeded = False
    swept_report: str | None = None
    skipped_report: str | None = None

    try:
        # Resume incomplete sweep only if it matches the active config; otherwise close it out.
        existing_id = get_latest_incomplete_sweep_id(conn, plan.device_serial)
        resume_existing = False
        if existing_id:
            staged_rows = get_staged_sweep_entries(conn, existing_id, plan.device_serial)
            existing_config_hash = get_sweep_config_hash(conn, existing_id, plan.device_serial)
            remote_set = {c.remote_path for c in plan.candidates}
            staged_paths = {r["remote_path"] for r in staged_rows}
            norm_media_prefix = posixpath.normpath(plan.media_root).rstrip("/") + "/"
            now_iso = datetime.now(UTC).isoformat()

            if existing_config_hash is not None:
                resume_existing = existing_config_hash == config_hash
            else:
                chat_matches = cfg.chat is None or all(
                    r["chat_jid"] == cfg.chat.jid for r in staged_rows
                )
                has_unmatched_new = any(rp not in staged_paths for rp in remote_set)
                resume_existing = chat_matches and not has_unmatched_new

            if resume_existing:
                scoped_staged = [
                    r for r in staged_rows if r["remote_path"].startswith(norm_media_prefix)
                ]
                reconciled_deleted = [
                    r["remote_path"]
                    for r in scoped_staged
                    if r["remote_path"] not in plan.remote_paths_on_device
                ]
                mark_sweep_entries_status(
                    conn, existing_id, plan.device_serial, reconciled_deleted, "deleted", now_iso
                )
                sweep_id = existing_id
                logger.info(f"Resuming interrupted sweep batch '{sweep_id}'...")
                reconciled_failed = [
                    r["remote_path"]
                    for r in staged_rows
                    if (
                        not r["remote_path"].startswith(norm_media_prefix)
                        or (
                            r["remote_path"] in plan.remote_paths_on_device
                            and r["remote_path"] not in remote_set
                        )
                    )
                ]
                mark_sweep_entries_status(
                    conn, sweep_id, plan.device_serial, reconciled_failed, "failed", now_iso
                )
                to_delete = [
                    r["remote_path"] for r in scoped_staged if r["remote_path"] in remote_set
                ]
                new_entries = [
                    {
                        "remote_path": c.remote_path,
                        "archive_path": c.archive_path,
                        "chat_jid": c.chat_jid,
                        "size_bytes": c.size_bytes,
                    }
                    for c in plan.candidates
                    if c.remote_path not in staged_paths
                ]
                if new_entries:
                    create_sweep_batch(
                        conn,
                        sweep_id,
                        plan.device_serial,
                        new_entries,
                        datetime.now(UTC).isoformat(),
                        config_hash=config_hash,
                    )
                    to_delete.extend(e["remote_path"] for e in new_entries)
            else:
                reconciled_failed = [r["remote_path"] for r in staged_rows]
                mark_sweep_entries_status(
                    conn, existing_id, plan.device_serial, reconciled_failed, "failed", now_iso
                )
                logger.info(
                    f"Closed out incomplete sweep batch '{existing_id}' from a different config."
                )

        if not resume_existing:
            sweep_id = f"sweep_{ts_tag}_{uuid.uuid4().hex[:8]}"
            entries = [
                {
                    "remote_path": c.remote_path,
                    "archive_path": c.archive_path,
                    "chat_jid": c.chat_jid,
                    "size_bytes": c.size_bytes,
                }
                for c in plan.candidates
            ]
            create_sweep_batch(
                conn,
                sweep_id,
                plan.device_serial,
                entries,
                datetime.now(UTC).isoformat(),
                config_hash=config_hash,
            )
            to_delete = [c.remote_path for c in plan.candidates]

        # Defense-in-depth: validate remote paths strictly inside media_root
        safe_targets: list[str] = []
        excluded_targets: list[str] = []
        for rp in to_delete:
            norm_rp = _validate_remote_media_path(rp, plan.media_root)
            if norm_rp is not None and not is_protected_system_path(norm_rp):
                safe_targets.append(rp)
            else:
                excluded_targets.append(rp)
        if excluded_targets:
            logger.warning(
                f"Excluded {len(excluded_targets)} unsafe/protected staged path(s) from deletion."
            )
            mark_sweep_entries_status(
                conn,
                sweep_id,
                plan.device_serial,
                excluded_targets,
                "failed",
                datetime.now(UTC).isoformat(),
            )
            failed_paths.extend(excluded_targets)

        adb.set_usb_wake_lock(plan.device_serial, True, logger)
        try:
            for idx in range(0, len(safe_targets), _DELETE_BATCH_SIZE):
                chunk = safe_targets[idx : idx + _DELETE_BATCH_SIZE]
                script_lines = []
                for i, rp in enumerate(chunk):
                    q = _sh_quote(rp)
                    script_lines.append(
                        f"p={q}\n"
                        f'if [ ! -e "$p" ]; then\n'
                        f"  printf 'OK\\t{i}\\n'\n"
                        f"else\n"
                        f'  rm -- "$p" 2>/dev/null\n'
                        f'  if [ ! -e "$p" ]; then\n'
                        f"    printf 'OK\\t{i}\\n'\n"
                        f"  else\n"
                        f"    printf 'FAIL\\t{i}\\n'\n"
                        f"  fi\n"
                        f"fi"
                    )
                result = adb.run_adb_shell_script(
                    plan.device_serial, "\n".join(script_lines) + "\n", logger
                )
                stdout = result.stdout.decode(errors="replace")
                ok_indices: set[int] = set()
                fail_indices: set[int] = set()
                for line in stdout.splitlines():
                    if line.startswith("OK\t"):
                        raw_idx = line[3:].strip()
                        if raw_idx.isdigit():
                            pos = int(raw_idx)
                            if 0 <= pos < len(chunk):
                                ok_indices.add(pos)
                    elif line.startswith("FAIL\t"):
                        raw_idx = line[5:].strip()
                        if raw_idx.isdigit():
                            pos = int(raw_idx)
                            if 0 <= pos < len(chunk):
                                fail_indices.add(pos)

                chunk_ok = [chunk[i] for i in range(len(chunk)) if i in ok_indices]
                chunk_fail = [chunk[i] for i in range(len(chunk)) if i not in ok_indices]

                now_iso = datetime.now(UTC).isoformat()
                mark_sweep_entries_status(
                    conn, sweep_id, plan.device_serial, chunk_ok, "deleted", now_iso
                )
                mark_sweep_entries_status(
                    conn, sweep_id, plan.device_serial, chunk_fail, "failed", now_iso
                )
                deleted_paths.extend(chunk_ok)
                failed_paths.extend(chunk_fail)

            _prune_empty_leaf_dirs(plan.device_serial, deleted_paths, plan.media_root, logger)
        finally:
            adb.set_usb_wake_lock(plan.device_serial, False, logger)

        succeeded = True
    finally:
        _cleanup_sweeper_conn(conn, not succeeded, logger)

        deleted_set = set(deleted_paths)
        swept_rows = [
            {
                "remote_path": c.remote_path,
                "archive_path": c.archive_path,
                "file_size_bytes": c.size_bytes,
                "file_hash": c.file_hash_hex,
                "chat_jid": c.chat_jid,
                "message_timestamp": c.message_timestamp_ms,
                "shared_chats": ";".join(c.shared_chats),
            }
            for c in plan.candidates
            if c.remote_path in deleted_set
        ]
        skipped_rows = [
            {
                "remote_path": s.remote_path,
                "reason": s.reason,
                "file_size_bytes": s.file_size_bytes,
                "details": s.details,
            }
            for s in plan.skipped
        ]
        if succeeded:
            swept_report = write_swept_media_report(cfg.archive_dir, ts_tag, swept_rows)
            skipped_report = write_unprotected_skipped_report(cfg.archive_dir, ts_tag, skipped_rows)
        else:
            try:
                swept_report = write_swept_media_report(cfg.archive_dir, ts_tag, swept_rows)
                skipped_report = write_unprotected_skipped_report(
                    cfg.archive_dir, ts_tag, skipped_rows
                )
            except Exception as rep_err:
                logger.warning(f"Failed to write partial sweep reports on error: {rep_err}")

    return {
        "sweep_id": sweep_id,
        "deleted_count": len(deleted_paths),
        "failed_count": len(failed_paths),
        "swept_report": swept_report,
        "skipped_report": skipped_report,
    }


def write_dry_run_skipped_report(archive_dir: str, plan: SweepPlan) -> str | None:
    """Write unprotected_skipped_report_<timestamp>.csv during a dry-run scan."""
    if not plan.skipped:
        return None
    ts_tag = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    skipped_rows = [
        {
            "remote_path": s.remote_path,
            "reason": s.reason,
            "file_size_bytes": s.file_size_bytes,
            "details": s.details,
        }
        for s in plan.skipped
    ]
    return write_unprotected_skipped_report(archive_dir, ts_tag, skipped_rows)


def _check_remote_quota(
    device_serial: str,
    media_root: str,
    required_bytes: int,
    logger: logging.Logger,
) -> None:
    """Verify device has required_bytes + 1.0 GiB safety buffer free before pushing."""
    probe_path = media_root.rstrip("/") or "/"
    free_kb: int | None = None
    last_err: Exception | None = None
    while True:
        try:
            free_kb = adb.get_remote_free_kb(device_serial, probe_path, logger)
            break
        except subprocess.CalledProcessError as e:
            stderr = e.stderr.decode(errors="replace") if e.stderr else ""
            if "device offline" in stderr or "device not found" in stderr:
                raise
            last_err = e
        except RuntimeError as e:
            last_err = e

        if probe_path == "/":
            break
        parent = posixpath.dirname(probe_path)
        probe_path = parent if parent and parent != probe_path else "/"

    if free_kb is None:
        assert last_err is not None
        raise last_err
    if probe_path != (media_root.rstrip("/") or "/"):
        logger.debug(f"Quota check probed existing ancestor '{probe_path}' for '{media_root}'.")

    free_bytes = free_kb * 1024
    needed_with_buffer = required_bytes + _STORAGE_SAFETY_BUFFER_BYTES
    if free_bytes < needed_with_buffer:
        raise RuntimeError(
            f"Insufficient storage on device '{device_serial}': "
            f"available={free_bytes / (1024**3):.2f} GiB, "
            f"required={required_bytes / (1024**3):.2f} GiB + 1.00 GiB safety buffer."
        )


def _apply_permissions_and_timestamps(
    device_serial: str,
    restored_items: list[dict[str, Any]],
    logger: logging.Logger,
) -> None:
    """Batch best-effort chmod 664 and touch -d on restored files."""
    if not restored_items:
        return
    for idx in range(0, len(restored_items), _DELETE_BATCH_SIZE):
        chunk = restored_items[idx : idx + _DELETE_BATCH_SIZE]
        chmod_lines = [
            f"chmod 664 -- {_sh_quote(item['remote_path'])} 2>/dev/null || true" for item in chunk
        ]
        try:
            adb.run_adb_shell_script(device_serial, "\n".join(chmod_lines) + "\n", logger)
        except Exception as e:
            logger.debug(f"Best-effort permissions restoration warning (non-fatal): {e}")

        touch_lines = []
        for item in chunk:
            ts_ms = item.get("timestamp_ms")
            if ts_ms and int(ts_ms) > 0:
                iso_ts = datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=UTC).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                touch_lines.append(
                    f"touch -d {_sh_quote(iso_ts)} -- {_sh_quote(item['remote_path'])} 2>/dev/null || true"
                )
        if touch_lines:
            try:
                adb.run_adb_shell_script(device_serial, "\n".join(touch_lines) + "\n", logger)
            except Exception as e:
                logger.debug(f"Best-effort timestamp restoration warning (non-fatal): {e}")


def _remove_partial_remote_file(
    device_serial: str, remote_path: str, logger: logging.Logger
) -> None:
    """Best-effort cleanup of a partial or corrupt file left by a failed push."""
    try:
        adb.run_adb_shell_script(
            device_serial, f"rm -f -- {_sh_quote(remote_path)} 2>/dev/null || true\n", logger
        )
    except Exception as cleanup_err:
        logger.warning(f"Failed to remove partial remote file '{remote_path}': {cleanup_err}")


def _push_items_to_device(
    device_serial: str,
    media_root: str,
    archive_dir: str,
    items: list[dict[str, Any]],
    logger: logging.Logger,
    restore_conn: Any,
    restore_id: str | None,
    on_verified: Any,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Push items to device with quota check, collision handling, chmod 664, and touch -d."""
    if not items:
        return [], []

    total_bytes = sum(int(item["size_bytes"]) for item in items)
    _check_remote_quota(device_serial, media_root, total_bytes, logger)

    md5_binary = adb.probe_md5_binary_for_device(device_serial, logger)
    remote_files = adb.enumerate_remote_files_for_device(media_root, device_serial, logger)
    remote_paths_existing = {rp for rp, _ in remote_files}

    ts_tag = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    conflicts: list[dict[str, Any]] = []
    verified_items: list[dict[str, Any]] = []
    conflict_report: str | None = None
    succeeded = False

    adb.set_usb_wake_lock(device_serial, True, logger)
    try:
        for item in items:
            rp = item["remote_path"]
            abs_local = item["abs_archive_path"]
            expected_md5: bytes = item["expected_md5"]

            if not os.path.isfile(abs_local):
                if restore_conn is not None and restore_id is not None:
                    mark_restore_entry_status(
                        restore_conn,
                        restore_id,
                        device_serial,
                        rp,
                        "failed",
                        datetime.now(UTC).isoformat(),
                    )
                raise FileNotFoundError(f"Local archive file missing for restore: {abs_local}")

            local_md5 = hashing.file_md5(abs_local)
            if item.get("exif_stamped") or not expected_md5:
                verify_md5 = local_md5
            else:
                if local_md5 != expected_md5:
                    if restore_conn is not None and restore_id is not None:
                        mark_restore_entry_status(
                            restore_conn,
                            restore_id,
                            device_serial,
                            rp,
                            "failed",
                            datetime.now(UTC).isoformat(),
                        )
                    raise RuntimeError(
                        f"Local archive file MD5 mismatch before push for '{abs_local}': "
                        f"expected {expected_md5.hex()}, got {local_md5.hex()}"
                    )
                verify_md5 = expected_md5

            if rp in remote_paths_existing:
                remote_md5_bytes = adb.remote_md5_for_device(rp, md5_binary, device_serial, logger)
                if remote_md5_bytes == verify_md5:
                    # Already present and identical on device — skip silently
                    if restore_conn is not None and restore_id is not None:
                        mark_restore_entry_status(
                            restore_conn,
                            restore_id,
                            device_serial,
                            rp,
                            "verified",
                            datetime.now(UTC).isoformat(),
                        )
                    verified_items.append(item)
                    if on_verified is not None:
                        on_verified(rp)
                    continue

                # Collision: rename remote conflicting file preserving extension and avoiding overwrites
                stem, ext = posixpath.splitext(rp)
                backup_path = f"{stem}_conflict_{ts_tag}{ext}.bak"
                suffix_idx = 1
                while backup_path in remote_paths_existing:
                    backup_path = f"{stem}_conflict_{ts_tag}_{suffix_idx}{ext}.bak"
                    suffix_idx += 1
                remote_paths_existing.add(backup_path)
                mv_script = f"mv -- {_sh_quote(rp)} {_sh_quote(backup_path)}\n"
                adb.run_adb_shell_script(device_serial, mv_script, logger)
                conflicts.append(
                    {
                        "remote_path": rp,
                        "archive_path": item["archive_path"],
                        "action_taken": "backed_up_and_replaced",
                        "backup_path": backup_path,
                    }
                )

            parent_dir = posixpath.dirname(rp)
            adb.run_adb_shell_script(
                device_serial, f"mkdir -p -- {_sh_quote(parent_dir)}\n", logger
            )
            try:
                adb.push_file(device_serial, abs_local, rp, logger)
            except Exception:
                _remove_partial_remote_file(device_serial, rp, logger)
                if restore_conn is not None and restore_id is not None:
                    mark_restore_entry_status(
                        restore_conn,
                        restore_id,
                        device_serial,
                        rp,
                        "failed",
                        datetime.now(UTC).isoformat(),
                    )
                raise
            if restore_conn is not None and restore_id is not None:
                mark_restore_entry_status(
                    restore_conn, restore_id, device_serial, rp, "pushed", None
                )

            pushed_md5 = adb.remote_md5_for_device(rp, md5_binary, device_serial, logger)
            if pushed_md5 != verify_md5:
                _remove_partial_remote_file(device_serial, rp, logger)
                if restore_conn is not None and restore_id is not None:
                    mark_restore_entry_status(
                        restore_conn,
                        restore_id,
                        device_serial,
                        rp,
                        "failed",
                        datetime.now(UTC).isoformat(),
                    )
                raise RuntimeError(
                    f"Post-push MD5 verification failed for '{rp}': "
                    f"expected {verify_md5.hex()}, got {pushed_md5.hex()}"
                )

            verified_items.append(item)
            if restore_conn is not None and restore_id is not None:
                mark_restore_entry_status(
                    restore_conn,
                    restore_id,
                    device_serial,
                    rp,
                    "verified",
                    datetime.now(UTC).isoformat(),
                )
            if on_verified is not None:
                on_verified(rp)

        succeeded = True
    finally:
        if verified_items:
            try:
                _apply_permissions_and_timestamps(device_serial, verified_items, logger)
            except Exception as perm_err:
                logger.warning(f"Best-effort permissions/timestamp application failed: {perm_err}")
        adb.set_usb_wake_lock(device_serial, False, logger)
        if conflicts:
            if succeeded:
                conflict_report = write_restore_conflicts_report(archive_dir, ts_tag, conflicts)
            else:
                try:
                    conflict_report = write_restore_conflicts_report(archive_dir, ts_tag, conflicts)
                except Exception as rep_err:
                    logger.warning(f"Failed to write restore conflicts report on error: {rep_err}")

    return [item["remote_path"] for item in verified_items], (
        [{"report": conflict_report, "count": len(conflicts)}] if conflict_report else []
    )


def execute_restore(
    cfg: SweeperConfig,
    device_serial: str,
    media_root: str,
    package_name: str,
    restore_items: list[dict[str, Any]],
    logger: logging.Logger,
) -> dict[str, Any]:
    """Execute precision restore using .wab-sweeper.db adb_restore_state for resumability."""
    _verify_no_active_backup(device_serial, package_name, logger)
    conn = open_sweeper_db(cfg.archive_dir)
    ts_tag = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    succeeded = False
    try:
        existing_id = get_latest_incomplete_restore_id(conn, device_serial)
        if existing_id:
            restore_id = existing_id
            logger.info(f"Resuming interrupted restore batch '{restore_id}'...")
            pending = get_pending_restore_entries(conn, restore_id, device_serial)
            active_paths = {i["remote_path"] for i in restore_items}
            now_iso = datetime.now(UTC).isoformat()
            for stale_row in pending:
                if stale_row["remote_path"] not in active_paths:
                    mark_restore_entry_status(
                        conn,
                        restore_id,
                        device_serial,
                        stale_row["remote_path"],
                        "failed",
                        now_iso,
                    )
            pending_map = {r["remote_path"] for r in pending if r["remote_path"] in active_paths}
            items_to_push = [i for i in restore_items if i["remote_path"] in pending_map]
            new_items = [i for i in restore_items if i["remote_path"] not in pending_map]
            if new_items:
                create_restore_batch(conn, restore_id, device_serial, new_items, now_iso)
                items_to_push.extend(new_items)
        else:
            restore_id = f"restore_{ts_tag}_{uuid.uuid4().hex[:8]}"
            create_restore_batch(
                conn, restore_id, device_serial, restore_items, datetime.now(UTC).isoformat()
            )
            items_to_push = restore_items

        restored_paths, conflict_info = _push_items_to_device(
            device_serial,
            media_root,
            cfg.archive_dir,
            items_to_push,
            logger,
            conn,
            restore_id,
            None,
        )
        succeeded = True
        return {
            "restore_id": restore_id,
            "restored_count": len(restored_paths),
            "conflicts": conflict_info,
        }
    finally:
        _cleanup_sweeper_conn(conn, not succeeded, logger)


def execute_undo_last(
    archive_dir: str,
    preferred_device: str | None,
    android_user_id: int,
    logger: logging.Logger,
    dry_run: bool,
    business_override: bool | None = None,
) -> dict[str, Any]:
    """Idempotently reverse the most recent completed sweep_id in .wab-sweeper.db."""
    with closing(
        open_readonly_sqlite(os.path.join(archive_dir, ".wa_media_archiver.db"))
    ) as arc_conn:
        detected_business, bound_serial = detect_business_and_serial(arc_conn)
        is_business = business_override if business_override is not None else detected_business
        catalog_rows = arc_conn.execute(
            """
            SELECT f.original_path, f.md5, ac.archive_path, ac.timestamp_ms, ac.exif_stamped
            FROM files f
            JOIN archive_copies ac ON ac.original_path = f.original_path
            """
        ).fetchall()
        md5_by_archive: dict[str, tuple[bytes, Any, int]] = {}
        by_original_path: dict[str, list[tuple[str, bytes, Any, int]]] = {}
        for r in catalog_rows:
            arc_p = str(r["archive_path"]).replace("\\", "/")
            md5_b = bytes(r["md5"]) if r["md5"] is not None else b""
            ts_val = r["timestamp_ms"]
            exif_st = int(r["exif_stamped"] or 0)
            md5_by_archive[arc_p] = (md5_b, ts_val, exif_st)
            orig_p = str(r["original_path"]).replace("\\", "/")
            by_original_path.setdefault(orig_p, []).append((arc_p, md5_b, ts_val, exif_st))

    device_serial = adb.resolve_connected_device(preferred_device or bound_serial, logger)
    sdk_level = adb.get_android_sdk_level(device_serial, logger)
    media_root, package_name = build_remote_media_root(android_user_id, is_business, sdk_level)

    sweeper_db_path = os.path.join(archive_dir, SWEEPER_DB_NAME)
    if dry_run:
        if not os.path.isfile(sweeper_db_path):
            return {
                "sweep_id": None,
                "restored_count": 0,
                "candidate_count": 0,
                "conflicts": [],
            }
        with closing(open_readonly_sqlite(sweeper_db_path)) as ro_conn:
            sweep_id = get_last_undoable_sweep_id(ro_conn, device_serial)
            if not sweep_id:
                return {
                    "sweep_id": None,
                    "restored_count": 0,
                    "candidate_count": 0,
                    "conflicts": [],
                }
            candidates = get_undo_candidates(ro_conn, sweep_id, device_serial)
            staged_rows = get_staged_sweep_entries(ro_conn, sweep_id, device_serial)
        if staged_rows:
            remote_files = adb.enumerate_remote_files_for_device(media_root, device_serial, logger)
            remote_paths_on_device = {rp for rp, _ in remote_files}
            reconciled_candidates = [
                r for r in staged_rows if r["remote_path"] not in remote_paths_on_device
            ]
            seen = {r["remote_path"] for r in candidates}
            candidates.extend(r for r in reconciled_candidates if r["remote_path"] not in seen)
        valid_count = sum(
            1
            for row in candidates
            if _validate_remote_media_path(str(row["remote_path"]), media_root) is not None
        )
        return {
            "sweep_id": sweep_id,
            "restored_count": 0,
            "candidate_count": valid_count,
            "conflicts": [],
        }

    conn = open_sweeper_db(archive_dir)
    succeeded = False
    try:
        sweep_id = get_last_undoable_sweep_id(conn, device_serial)
        if not sweep_id:
            succeeded = True
            return {
                "sweep_id": None,
                "restored_count": 0,
                "candidate_count": 0,
                "conflicts": [],
            }
        staged_rows = get_staged_sweep_entries(conn, sweep_id, device_serial)
        if staged_rows:
            remote_files = adb.enumerate_remote_files_for_device(media_root, device_serial, logger)
            remote_paths_on_device = {rp for rp, _ in remote_files}
            now_iso = datetime.now(UTC).isoformat()
            reconciled_deleted = [
                r["remote_path"]
                for r in staged_rows
                if r["remote_path"] not in remote_paths_on_device
            ]
            reconciled_failed = [
                r["remote_path"] for r in staged_rows if r["remote_path"] in remote_paths_on_device
            ]
            mark_sweep_entries_status(
                conn, sweep_id, device_serial, reconciled_deleted, "deleted", now_iso
            )
            mark_sweep_entries_status(
                conn, sweep_id, device_serial, reconciled_failed, "failed", now_iso
            )
        candidates = get_undo_candidates(conn, sweep_id, device_serial)
        if not candidates:
            succeeded = True
            return {
                "sweep_id": None,
                "restored_count": 0,
                "candidate_count": 0,
                "conflicts": [],
            }

        _verify_no_active_backup(device_serial, package_name, logger)
        items: list[dict[str, Any]] = []
        for row in candidates:
            raw_remote = str(row["remote_path"])
            norm_remote = _validate_remote_media_path(raw_remote, media_root)
            if norm_remote is None:
                logger.warning(
                    f"Skipping unsafe undo remote path outside media root: {raw_remote!r}"
                )
                continue
            arc_rel = str(row["archive_path"]).replace("\\", "/")
            try:
                abs_arc = _resolve_safe_archive_path(archive_dir, arc_rel)
            except OSError:
                abs_arc = ""
            expected_md5, ts_ms, exif_st = md5_by_archive.get(arc_rel, (b"", None, 0))
            if not abs_arc or not os.path.isfile(abs_arc):
                orig_rel = to_original_db_path(norm_remote)
                if orig_rel is not None:
                    for fb_arc, fb_md5, fb_ts, fb_exif in by_original_path.get(orig_rel, []):
                        try:
                            fb_abs = _resolve_safe_archive_path(archive_dir, fb_arc)
                        except OSError:
                            continue
                        if os.path.isfile(fb_abs):
                            arc_rel = fb_arc
                            abs_arc = fb_abs
                            expected_md5 = fb_md5
                            ts_ms = fb_ts
                            exif_st = fb_exif
                            break
            if not abs_arc:
                logger.warning(
                    f"Skipping undo entry with invalid local archive path on this OS: {arc_rel!r}"
                )
                continue
            if (exif_st != 0 or not expected_md5) and os.path.isfile(abs_arc):
                expected_md5 = hashing.file_md5(abs_arc)
            size_bytes = os.path.getsize(abs_arc) if os.path.isfile(abs_arc) else row["size_bytes"]
            items.append(
                {
                    "remote_path": norm_remote,
                    "archive_path": arc_rel,
                    "abs_archive_path": abs_arc,
                    "size_bytes": size_bytes,
                    "expected_md5": expected_md5,
                    "exif_stamped": exif_st,
                    "timestamp_ms": ts_ms,
                }
            )

        def _mark_one_undone(rp: str) -> None:
            mark_sweep_entries_undone(
                conn,
                sweep_id,
                device_serial,
                [rp],
                datetime.now(UTC).isoformat(),
            )

        restored_paths, conflict_info = _push_items_to_device(
            device_serial,
            media_root,
            archive_dir,
            items,
            logger,
            None,
            None,
            _mark_one_undone,
        )
        succeeded = True
        return {
            "sweep_id": sweep_id,
            "restored_count": len(restored_paths),
            "candidate_count": len(candidates),
            "conflicts": conflict_info,
        }
    finally:
        _cleanup_sweeper_conn(conn, not succeeded, logger)
