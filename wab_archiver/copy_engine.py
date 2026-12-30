"""Media copy, hardlink deduplication, vCard, and iOS thumbnail archiving engine."""

from __future__ import annotations

import logging
import mimetypes
import os
import shutil
import sqlite3
import sys
from datetime import UTC, datetime

from shared import db, hashing, metadata_writer

from . import archive_db, ios_handler
from .file_utils import (
    append_sender_to_filename,
    find_identical_variant,
    get_year,
    human_datetime,
    resolve_unique_dest,
    resolve_unique_vcard_dest,
    set_file_times,
)
from .progress import ProgressReporter

format_phone = db.format_phone
build_contact_folder_name = db.build_contact_folder_name
file_md5 = hashing.file_md5
write_media_timestamp = metadata_writer.write_media_timestamp


def _infer_media_extension(mime_type: str | None) -> str:
    """Infer file extension from mime type string with standard fallbacks."""
    if not mime_type:
        return ""
    mt = mime_type.lower()
    if "jpeg" in mt or "jpg" in mt:
        return ".jpg"
    if "png" in mt:
        return ".png"
    if "webp" in mt:
        return ".webp"
    if "gif" in mt:
        return ".gif"
    if "mp4" in mt:
        return ".mp4"
    if "opus" in mt or "ogg" in mt:
        return ".opus"
    if "aac" in mt:
        return ".aac"
    if "pdf" in mt:
        return ".pdf"

    guessed = mimetypes.guess_extension(mime_type.split(";")[0].strip())
    return guessed or ""


def _build_missing_row(
    msg_id,
    timestamp,
    file_path,
    mime_type,
    chat_subject,
    sender,
    key_from_me,
    message_url,
    media_name,
    contacts,
    number_map,
    filename="",
    tz=None,
) -> dict:
    """Build a missing-media report row for either a null file_path or a missing source file."""
    canonical = number_map.get(sender, sender) if sender else None
    if chat_subject is not None:
        chat_display = chat_subject
        sender_display = (
            "Me"
            if (key_from_me == 1 or not sender)
            else contacts.get(canonical, format_phone(canonical or ""))
        )
    else:
        chat_display = contacts.get(canonical, canonical) if canonical else "Unknown"
        sender_display = (
            "Me"
            if key_from_me == 1
            else (contacts.get(canonical, canonical) if canonical else "Unknown")
        )
    return {
        "message_id": msg_id,
        "timestamp_human": human_datetime(timestamp, tz) if timestamp else "",
        "original_filename": filename,
        "mime_type": mime_type or "",
        "sender": sender_display,
        "chat_name": chat_display or "",
        "direction": "Sent" if key_from_me == 1 else "Received",
        "file_path": file_path or "",
        "message_url": message_url or "",
        "media_name": media_name or "",
    }


def _route_group(
    chat_row_id,
    chat_subject,
    sender,
    key_from_me,
    contacts,
    pushname_map,
    number_map,
    filename,
    year,
    output_root,
    group_index,
) -> tuple[str, str]:
    """Resolve dest_dir and dest_filename for a group chat message. Mutates group_index."""
    group_name = archive_db.resolve_group_folder(chat_row_id, chat_subject, group_index)
    canonical = number_map.get(sender, sender)
    sender_display = (
        "Me"
        if (key_from_me == 1 or not sender)
        else (contacts.get(canonical) or pushname_map.get(canonical) or format_phone(canonical))
    )
    dest_filename = append_sender_to_filename(filename, sender_display)
    dest_dir = os.path.join(output_root, "Groups", group_name, year)
    return dest_dir, dest_filename


def _route_contact(
    sender, key_from_me, contacts, number_map, filename, year, output_root, contact_index
) -> tuple[str, str]:
    """Resolve dest_dir and dest_filename for a 1-to-1 chat message. Mutates contact_index."""
    contact_number = number_map.get(sender, sender) if sender else "unknown"
    contact_display = contacts.get(contact_number, None)
    if contact_display is None and contact_number in contact_index:
        _, stored_display = contact_index[contact_number]
        contact_display = stored_display or None
    folder_name = build_contact_folder_name(contact_display or contact_number, contact_number)
    contact_index[contact_number] = (folder_name, contact_display or "")
    direction = "Sent" if key_from_me == 1 else "Received"
    dest_dir = os.path.join(output_root, "Contacts", folder_name, year, direction)
    return dest_dir, filename


class CopyResult(tuple):
    """3-tuple preserving (copied, skipped, warnings) contract with extra is_hardlink attribute."""

    is_hardlink: int

    def __new__(cls, copied: int, skipped: int, warnings: int, is_hardlink: int):
        instance = super().__new__(cls, (copied, skipped, warnings))
        instance.is_hardlink = is_hardlink
        return instance


def _copy_or_skip(
    src: str,
    dest_path: str,
    dest_dir: str,
    file_path: str,
    timestamp: int | None,
    output_root: str,
    dry_run: bool,
    logger: logging.Logger,
    cursor: sqlite3.Cursor | None,
    link_duplicates: bool,
    hash_to_canonical: dict[bytes, str],
    exif_timestamps: bool = False,
    tz=None,
    archived_file_set: set[tuple[str, str, bytes]] | None = None,
) -> tuple[int, int, int]:
    """
    Copy or hardlink src to dest, handling dry-run, dedup, and collision.
    Returns (copied, skipped, warnings) deltas.
    """
    lp_dest = db.ensure_long_path(dest_path)
    if dry_run:
        if os.path.exists(lp_dest):
            src_hash = file_md5(src)
            rel = os.path.relpath(dest_path, output_root).replace(os.sep, "/")
            if archived_file_set is not None and (file_path, rel, src_hash) in archived_file_set:
                return CopyResult(0, 1, 0, 0)
            if (
                cursor is not None
                and cursor.execute(
                    "SELECT 1 FROM archive_copies ac JOIN files f ON f.original_path = ac.original_path "
                    "WHERE ac.original_path = ? AND ac.archive_path = ? AND f.md5 = ?",
                    (file_path, rel, src_hash),
                ).fetchone()
            ):
                return CopyResult(0, 1, 0, 0)
            if find_identical_variant(dest_path, src_hash):
                return CopyResult(0, 1, 0, 0)
        resolved = resolve_unique_dest(dest_path, src, logger)
        if resolved is None:
            return CopyResult(0, 1, 0, 0)
        if link_duplicates:
            src_hash = file_md5(src)
            canonical = hash_to_canonical.get(src_hash)
            if canonical and canonical != resolved:
                logger.info(f"[DRY RUN] Would link: {canonical} -> {resolved}")
                return CopyResult(1, 0, 0, 1)
            hash_to_canonical[src_hash] = resolved
        logger.info(f"[DRY RUN] Would copy: {src} -> {resolved}")
        return CopyResult(1, 0, 0, 0)

    if os.path.exists(lp_dest):
        src_hash = file_md5(src)
        dest_path = find_identical_variant(dest_path, src_hash) or dest_path
        lp_dest = db.ensure_long_path(dest_path)
        rel = os.path.relpath(dest_path, output_root).replace(os.sep, "/")
        if archived_file_set is not None and (file_path, rel, src_hash) in archived_file_set:
            resolved = None
        elif (
            cursor is not None
            and cursor.execute(
                "SELECT 1 FROM archive_copies ac JOIN files f ON f.original_path = ac.original_path "
                "WHERE ac.original_path = ? AND ac.archive_path = ? AND f.md5 = ?",
                (file_path, rel, src_hash),
            ).fetchone()
        ):
            resolved = None
        else:
            resolved = resolve_unique_dest(dest_path, src, logger, src_hash=src_hash)
        if resolved is None:
            if archived_file_set is not None:
                archived_file_set.add((file_path, rel, src_hash))
            if cursor is not None:
                is_hardlink_val = 1 if os.stat(lp_dest).st_nlink > 1 else 0
                archive_db.record_file_archived(
                    cursor,
                    file_path,
                    src_hash,
                    rel,
                    os.path.getsize(db.ensure_long_path(src)),
                    is_hardlink_val,
                    timestamp,
                )
            if src_hash not in hash_to_canonical:
                hash_to_canonical[src_hash] = dest_path
            return CopyResult(0, 1, 0, 0)
    else:
        src_hash = None
        resolved = dest_path

    os.makedirs(db.ensure_long_path(dest_dir), exist_ok=True)
    is_hardlink = 0

    lp_resolved = db.ensure_long_path(resolved)
    lp_src = db.ensure_long_path(src)

    if link_duplicates:
        if src_hash is None:
            src_hash = file_md5(src)
        canonical = hash_to_canonical.get(src_hash)
        if canonical and canonical != resolved and os.path.isfile(canonical):
            try:
                os.link(db.ensure_long_path(canonical), lp_resolved)
                is_hardlink = 1
                logger.debug(f"LINKED: {canonical} -> {resolved}")
            except OSError as e:
                logger.warning(
                    f"Could not hard link {canonical} -> {resolved} ({e}). Falling back to copy."
                )
                try:
                    shutil.copy(lp_src, lp_resolved)
                    logger.debug(f"COPIED (fallback): {src} -> {resolved}")
                except Exception as copy_err:
                    logger.error(f"ERROR copying {src} -> {resolved}: {copy_err}")
                    return CopyResult(0, 0, 1, 0)
        else:
            try:
                shutil.copy(lp_src, lp_resolved)
                logger.debug(f"COPIED: {src} -> {resolved}")
            except Exception as e:
                logger.error(f"ERROR copying {src} -> {resolved}: {e}")
                return CopyResult(0, 0, 1, 0)
            hash_to_canonical[src_hash] = resolved
    else:
        try:
            shutil.copy(lp_src, lp_resolved)
            logger.debug(f"COPIED: {src} -> {resolved}")
        except Exception as e:
            logger.error(f"ERROR copying {src} -> {resolved}: {e}")
            return CopyResult(0, 0, 1, 0)

    exif_stamped_val = 0
    if exif_timestamps and not is_hardlink and timestamp is not None:
        dest_ext = os.path.splitext(resolved)[1].lower()
        if (
            dest_ext in metadata_writer.ANDROID_SHARED_AUDIO_EXTENSIONS
            and metadata_writer.is_android_shared_audio_path(file_path)
        ):
            exif_stamped_val = 2
        else:
            try:
                injected = write_media_timestamp(resolved, timestamp, tz, False)
                exif_stamped_val = 1 if injected else 2
            except Exception as e:
                logger.debug(f"Could not write EXIF timestamp on {resolved}: {e}")
                exif_stamped_val = 0

    if timestamp is not None:
        try:
            set_file_times(resolved, timestamp)
        except OSError as e:
            logger.debug(f"Could not set timestamps on {resolved}: {e}")

    if src_hash is None:
        src_hash = file_md5(src)
    if src_hash not in hash_to_canonical:
        hash_to_canonical[src_hash] = resolved

    if cursor is not None:
        rel = os.path.relpath(resolved, output_root).replace(os.sep, "/")
        archive_db.record_file_archived(
            cursor, file_path, src_hash, rel, os.path.getsize(lp_src), is_hardlink, timestamp
        )
        if exif_stamped_val != 0:
            archive_db.mark_metadata_stamped(cursor, rel, exif_stamped_val)
        if archived_file_set is not None:
            archived_file_set.add((file_path, rel, src_hash))
    return CopyResult(1, 0, 0, is_hardlink)


def process_rows(
    rows,
    total: int,
    contacts,
    number_map,
    folder_index,
    group_index,
    media_resolver,
    output_root,
    logger,
    dry_run,
    conn,
    tz,
    link_duplicates: bool,
    hash_to_canonical: dict[bytes, str],
    exif_timestamps: bool = False,
    archived_file_set: set[tuple[str, str, bytes]] | None = None,
    pushname_map: dict[str, str] | None = None,
):
    effective_pushnames = pushname_map or {}
    stats = {
        "copied": 0,
        "skipped": 0,
        "missing": 0,
        "warnings": 0,
        "hardlinked": 0,
        "skipped_preexisting": 0,
        "skipped_duplicate": 0,
        "skipped_empty_vcard": 0,
    }
    written_dest_paths: set[str] = set()
    archived_rel_paths = (
        {(orig, rel) for orig, rel, _ in archived_file_set}
        if archived_file_set is not None
        else set()
    )
    archived_src_by_orig: dict[str, str] = {}
    if archived_file_set is not None:
        for orig, rel, _ in archived_file_set:
            if orig not in archived_src_by_orig:
                candidate = os.path.join(output_root, rel)
                if os.path.isfile(candidate):
                    archived_src_by_orig[orig] = candidate
    updated_index = dict(folder_index)
    updated_group_index = dict(group_index)
    missing_rows = []
    cursor = conn.cursor() if conn is not None else None

    progress = ProgressReporter("Progress", total, logger, sys.stderr, 0.2)
    thumb_dir_ensured = False

    for i, row in enumerate(rows, 1):
        (
            msg_id,
            timestamp,
            file_path,
            mime_type,
            chat_row_id,
            chat_subject,
            sender,
            key_from_me,
            message_url,
            media_name,
        ) = row[:10]
        thumb_path = row[10] if len(row) > 10 else None
        is_group = chat_subject is not None
        filename = db.sanitize_filename(media_name) if media_name else ""
        if not filename and file_path:
            filename = db.sanitize_filename(os.path.basename(file_path))

        if not filename and thumb_path:
            base_thumb = os.path.splitext(os.path.basename(thumb_path))[0]
            ext = _infer_media_extension(mime_type)
            filename = f"{base_thumb}{ext}"
        elif not filename:
            ext = _infer_media_extension(mime_type)
            ts_label = (
                datetime.fromtimestamp(timestamp / 1000.0, tz=UTC).strftime("%Y%m%d")
                if timestamp
                else "unknown"
            )
            filename = f"MEDIA-{ts_label}-{msg_id}{ext}"

        year = get_year(timestamp, tz) if timestamp else "Unknown"

        if is_group:
            dest_dir, dest_filename = _route_group(
                chat_row_id,
                chat_subject,
                sender,
                key_from_me,
                contacts,
                effective_pushnames,
                number_map,
                filename,
                year,
                output_root,
                updated_group_index,
            )
        else:
            dest_dir, dest_filename = _route_contact(
                sender,
                key_from_me,
                contacts,
                number_map,
                filename,
                year,
                output_root,
                updated_index,
            )

        expected_dest_path = os.path.relpath(
            os.path.join(dest_dir, dest_filename), output_root
        ).replace(os.sep, "/")

        report_file_path = (
            expected_dest_path
            if (file_path is None or file_path.startswith("Message/"))
            else file_path
        )

        def _extract_thumb_if_missing() -> bool:
            nonlocal thumb_dir_ensured
            if thumb_path:
                src_thumb = media_resolver(thumb_path)
                if src_thumb and os.path.isfile(src_thumb):
                    thumb_dest_dir = os.path.join(output_root, "Whatsapp Databases", ".thumbnails")
                    thumb_filename = os.path.basename(thumb_path)
                    dest_thumb = os.path.join(thumb_dest_dir, thumb_filename)
                    if not dry_run:
                        if not thumb_dir_ensured:
                            os.makedirs(thumb_dest_dir, exist_ok=True)
                            thumb_dir_ensured = True
                        try:
                            if not os.path.exists(dest_thumb):
                                shutil.copy2(src_thumb, dest_thumb)
                            if cursor is not None:
                                rel = os.path.relpath(dest_thumb, output_root).replace(os.sep, "/")
                                archive_db.record_file_archived(
                                    cursor,
                                    thumb_path,
                                    b"",
                                    rel,
                                    os.path.getsize(dest_thumb),
                                    0,
                                    timestamp,
                                )
                        except OSError:
                            pass
                    return True
            return False

        if not file_path:
            logger.debug(f"SKIP (no file_path): message_id={msg_id}")
            _extract_thumb_if_missing()
            missing_rows.append(
                _build_missing_row(
                    msg_id,
                    timestamp,
                    report_file_path,
                    mime_type,
                    chat_subject,
                    sender,
                    key_from_me,
                    message_url,
                    media_name,
                    contacts,
                    number_map,
                    filename=filename,
                    tz=tz,
                )
            )
            stats["missing"] += 1
            progress.update(
                i,
                {
                    "Copied": stats["copied"],
                    "Skipped": stats["skipped"],
                    "Missing": stats["missing"],
                },
            )
            continue

        src = media_resolver(file_path)

        if src is None or not os.path.isfile(src):
            dest_path = os.path.join(dest_dir, dest_filename)
            if (file_path, expected_dest_path) in archived_rel_paths and os.path.isfile(dest_path):
                logger.debug(
                    f"SKIP (already archived, source not in staging): {expected_dest_path}"
                )
                stats["skipped"] += 1
                if dest_path not in written_dest_paths:
                    stats["skipped_preexisting"] += 1
                    written_dest_paths.add(dest_path)
                else:
                    stats["skipped_duplicate"] += 1
                progress.update(
                    i,
                    {
                        "Copied": stats["copied"],
                        "Skipped": stats["skipped"],
                        "Missing": stats["missing"],
                    },
                )
                continue
            archived_fallback = archived_src_by_orig.get(file_path) if file_path else None
            if archived_fallback is not None and os.path.isfile(archived_fallback):
                src = archived_fallback

        if src is None or not os.path.isfile(src):
            thumb_found = _extract_thumb_if_missing()
            short_name = (
                os.path.basename(file_path)
                if (file_path and os.path.basename(file_path))
                else (filename or f"msg_{msg_id}")
            )
            if thumb_found:
                logger.warning(
                    f"MISSING source file '{short_name}' (message_id={msg_id}) — "
                    "A thumbnail has been found and will be used as backup in the Viewer"
                )
            else:
                logger.warning(f"MISSING source file '{short_name}' (message_id={msg_id})")
            missing_rows.append(
                _build_missing_row(
                    msg_id,
                    timestamp,
                    report_file_path,
                    mime_type,
                    chat_subject,
                    sender,
                    key_from_me,
                    message_url,
                    media_name,
                    contacts,
                    number_map,
                    filename=filename,
                    tz=tz,
                )
            )
            stats["missing"] += 1
            progress.update(
                i,
                {
                    "Copied": stats["copied"],
                    "Skipped": stats["skipped"],
                    "Missing": stats["missing"],
                },
            )
            continue

        if timestamp is None:
            logger.warning(f"SKIP (no timestamp): message_id={msg_id}, file={file_path}")
            missing_rows.append(
                _build_missing_row(
                    msg_id,
                    timestamp,
                    report_file_path,
                    mime_type,
                    chat_subject,
                    sender,
                    key_from_me,
                    message_url,
                    media_name,
                    contacts,
                    number_map,
                    filename=filename,
                    tz=tz,
                )
            )
            stats["missing"] += 1
            progress.update(
                i,
                {
                    "Copied": stats["copied"],
                    "Skipped": stats["skipped"],
                    "Missing": stats["missing"],
                },
            )
            continue

        dest_path = os.path.join(dest_dir, dest_filename)
        dest_existed_before = dest_path not in written_dest_paths and os.path.exists(dest_path)
        res = _copy_or_skip(
            src,
            dest_path,
            dest_dir,
            file_path,
            timestamp,
            output_root,
            dry_run,
            logger,
            cursor,
            link_duplicates,
            hash_to_canonical,
            exif_timestamps,
            tz,
            archived_file_set,
        )
        copied, skipped, warnings = res
        stats["copied"] += copied
        stats["skipped"] += skipped
        stats["warnings"] += warnings
        if copied:
            written_dest_paths.add(dest_path)
            if getattr(res, "is_hardlink", 0):
                stats["hardlinked"] += 1
        elif skipped:
            if dest_existed_before:
                stats["skipped_preexisting"] += 1
                written_dest_paths.add(dest_path)
            else:
                stats["skipped_duplicate"] += 1
        progress.update(
            i, {"Copied": stats["copied"], "Skipped": stats["skipped"], "Missing": stats["missing"]}
        )

    progress.finish(
        {"Copied": stats["copied"], "Skipped": stats["skipped"], "Missing": stats["missing"]}
    )
    return stats, updated_index, updated_group_index, missing_rows


def process_vcard_rows(
    rows: list,
    contacts: dict,
    number_map: dict,
    folder_index: dict,
    group_index: dict,
    output_root: str,
    logger: logging.Logger,
    dry_run: bool,
    conn: sqlite3.Connection | None,
    tz,
) -> tuple[dict, dict, dict]:
    """
    Extract vCard contacts to .vcf files in the archive output folder as regular media.
    Routes to Groups/<Group>/<Year>/<Filename> or Contacts/<Contact>/<Year>/<Sent|Received>/<Filename>.
    Tracks files in files and archive_copies tables in .wa_media_archiver.db.
    """
    stats = {
        "copied": 0,
        "skipped": 0,
        "warnings": 0,
        "hardlinked": 0,
        "skipped_preexisting": 0,
        "skipped_duplicate": 0,
        "skipped_empty_vcard": 0,
    }
    written_dest_paths: set[str] = set()
    updated_index = dict(folder_index)
    updated_group_index = dict(group_index)
    cursor = conn.cursor() if conn is not None else None

    progress = ProgressReporter("Contacts", len(rows), logger, sys.stderr, 0.2)

    for i, row in enumerate(rows, 1):
        if isinstance(row, dict):
            msg_id = row["message_id"]
            timestamp_ms = int(row["timestamp_ms"])
            chat_row_id = row["chat_row_id"]
            chat_subject = row["chat_subject"]
            sender = row["sender"]
            key_from_me = row["key_from_me"]
            contact_name = row["contact_name"]
            vcard_text = row["vcard_text"]
        else:
            (
                msg_id,
                timestamp_ms,
                chat_row_id,
                chat_subject,
                sender,
                key_from_me,
                contact_name,
                vcard_text,
            ) = row
            timestamp_ms = int(timestamp_ms)

        if not vcard_text or not vcard_text.strip():
            stats["skipped"] += 1
            stats["skipped_empty_vcard"] += 1
            progress.update(i, {"Copied": stats["copied"], "Skipped": stats["skipped"]})
            continue

        is_group = chat_subject is not None
        disp_name = db.resolve_vcard_display_name(contact_name, vcard_text)
        safe_disp = db.sanitize_filename(disp_name) or f"Contact_{msg_id}"
        filename = db.truncate_filename(f"{safe_disp}.vcf", db.MAX_FILENAME_BYTES)

        year = get_year(timestamp_ms, tz)

        if is_group:
            dest_dir, dest_filename = _route_group(
                chat_row_id,
                chat_subject,
                sender,
                key_from_me,
                contacts,
                {},
                number_map,
                filename,
                year,
                output_root,
                updated_group_index,
            )
        else:
            dest_dir, dest_filename = _route_contact(
                sender,
                key_from_me,
                contacts,
                number_map,
                filename,
                year,
                output_root,
                updated_index,
            )

        dest_path = os.path.join(dest_dir, dest_filename)
        vcard_bytes = vcard_text.strip().encode("utf-8") + b"\r\n"
        vcard_hash = hashing.bytes_md5(vcard_bytes)
        vcard_size = len(vcard_bytes)
        virtual_orig_path = f"vcard:{msg_id}"
        if os.path.exists(dest_path):
            dest_path = find_identical_variant(dest_path, vcard_hash) or dest_path

        if dry_run:
            resolved = resolve_unique_vcard_dest(dest_path, vcard_hash, logger)
            if resolved is None:
                stats["skipped"] += 1
                if dest_path in written_dest_paths:
                    stats["skipped_duplicate"] += 1
                else:
                    stats["skipped_preexisting"] += 1
                    written_dest_paths.add(dest_path)
            else:
                logger.info(f"[DRY RUN] Would write vcard: {resolved}")
                stats["copied"] += 1
                written_dest_paths.add(resolved)
            progress.update(i, {"Copied": stats["copied"], "Skipped": stats["skipped"]})
            continue

        if os.path.exists(dest_path):
            resolved = resolve_unique_vcard_dest(dest_path, vcard_hash, logger)
            if resolved is None:
                if cursor is not None:
                    rel = os.path.relpath(dest_path, output_root).replace(os.sep, "/")
                    archive_db.record_file_archived(
                        cursor, virtual_orig_path, vcard_hash, rel, vcard_size, 0, timestamp_ms
                    )
                stats["skipped"] += 1
                if dest_path in written_dest_paths:
                    stats["skipped_duplicate"] += 1
                else:
                    stats["skipped_preexisting"] += 1
                    written_dest_paths.add(dest_path)
                progress.update(i, {"Copied": stats["copied"], "Skipped": stats["skipped"]})
                continue
        else:
            resolved = dest_path

        os.makedirs(dest_dir, exist_ok=True)
        try:
            with open(resolved, "wb") as f:
                f.write(vcard_bytes)
        except OSError as e:
            logger.error(f"ERROR writing vCard {resolved}: {e}")
            stats["warnings"] += 1
            progress.update(i, {"Copied": stats["copied"], "Skipped": stats["skipped"]})
            continue
        written_dest_paths.add(resolved)

        if timestamp_ms is not None:
            try:
                set_file_times(resolved, timestamp_ms)
            except OSError as e:
                logger.debug(f"Could not set timestamps on {resolved}: {e}")

        logger.debug(f"SAVED VCARD: {resolved}")
        if cursor is not None:
            rel = os.path.relpath(resolved, output_root).replace(os.sep, "/")
            archive_db.record_file_archived(
                cursor, virtual_orig_path, vcard_hash, rel, vcard_size, 0, timestamp_ms
            )
        stats["copied"] += 1
        progress.update(i, {"Copied": stats["copied"], "Skipped": stats["skipped"]})

    progress.finish({"Copied": stats["copied"], "Skipped": stats["skipped"]})
    return stats, updated_index, updated_group_index


def process_ios_link_thumbnails(
    cursor: sqlite3.Cursor,
    media_resolver,
    output_root: str,
    archive_conn: sqlite3.Connection | None,
    since_ms: int | None,
    dry_run: bool,
    logger: logging.Logger,
) -> dict[str, int]:
    """
    Extract link preview thumbnails from iOS ChatStorage.sqlite into Whatsapp Databases/.thumbnails/
    and record them in .wa_media_archiver.db (archive_copies).
    """
    query = ios_handler.build_ios_link_thumbnails_query(cursor, since_ms)
    rows = cursor.execute(query).fetchall()
    if not rows:
        return {"copied": 0, "skipped": 0, "missing": 0}

    copied = 0
    skipped = 0
    missing = 0
    thumb_dir_ensured = False
    thumb_dest_dir = os.path.join(output_root, "Whatsapp Databases", ".thumbnails")

    progress = ProgressReporter("Thumbnails", len(rows), logger, sys.stderr, 0.2)
    arch_cursor = archive_conn.cursor() if archive_conn is not None else None

    for i, row in enumerate(rows, 1):
        _msg_id, timestamp_ms, thumb_path = row[0], row[1], row[2]
        if not thumb_path:
            missing += 1
            progress.update(i, {"Copied": copied, "Skipped": skipped, "Missing": missing})
            continue

        norm_path = thumb_path.replace("\\", "/")
        cands = [norm_path]
        if norm_path.startswith("Message/"):
            cands.append(norm_path[8:])
        else:
            cands.append(f"Message/{norm_path}")

        src_thumb = None
        for cand in cands:
            resolved = media_resolver(cand)
            if resolved and os.path.isfile(resolved):
                src_thumb = resolved
                break

        if not src_thumb:
            missing += 1
            progress.update(i, {"Copied": copied, "Skipped": skipped, "Missing": missing})
            continue

        thumb_filename = os.path.basename(norm_path)
        dest_thumb = os.path.join(thumb_dest_dir, thumb_filename)

        if not dry_run:
            if not thumb_dir_ensured:
                os.makedirs(thumb_dest_dir, exist_ok=True)
                thumb_dir_ensured = True

            try:
                if not os.path.exists(dest_thumb):
                    shutil.copy2(src_thumb, dest_thumb)
                    copied += 1
                else:
                    skipped += 1

                if arch_cursor is not None:
                    rel_path = os.path.relpath(dest_thumb, output_root).replace(os.sep, "/")
                    file_size = os.path.getsize(dest_thumb)
                    keys = {
                        norm_path,
                        norm_path[8:] if norm_path.startswith("Message/") else norm_path,
                    }
                    for key_path in keys:
                        archive_db.record_file_archived(
                            arch_cursor,
                            key_path,
                            b"",
                            rel_path,
                            file_size,
                            0,
                            timestamp_ms or 0,
                        )
            except OSError as e:
                logger.warning(f"Failed to copy link thumbnail {src_thumb} -> {dest_thumb}: {e}")
        else:
            copied += 1

        progress.update(i, {"Copied": copied, "Skipped": skipped, "Missing": missing})

    progress.finish({"Copied": copied, "Skipped": skipped, "Missing": missing})

    if archive_conn is not None and not dry_run:
        archive_conn.commit()

    return {"copied": copied, "skipped": skipped, "missing": missing}
