"""Atomic WhatsApp export ZIP importer targeting preserved_messages.db."""

from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import re
import sqlite3
import sys
import zipfile
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from typing import Any

from shared import db, hashing, metadata_writer
from wab_archiver import preservation
from wab_archiver.progress import ProgressReporter

from .attachments import (
    classify_attachment_line,
    compile_extra_attached_patterns,
    normalize_export_text,
    normalize_extra_markers,
    strip_chat_title_prefix,
)
from .dates import (
    VALID_DATE_ORDERS,
    infer_date_order,
    parse_timestamp_ms,
    resolve_timezone,
)
from .identity import MeMatcher, normalize_name, normalize_phone_digits
from .parser import ParsedMessage, parse_transcript
from .zipio import (
    ZipChatBundle,
    discover_zip_paths,
    read_member_bytes,
    read_zip_bundle,
    safe_member_basename,
)

SOURCE_PLATFORM_EXPORT = "export_zip"
PRESERVATION_REASON_IMPORT = "imported_export"
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_HAS_LETTER_RE = re.compile(r"[^\W\d_]")


@dataclass(frozen=True)
class ImportConfig:
    """Explicit configuration for a WhatsApp export ZIP import run."""

    output_root: str
    me_values: list[str]
    date_order: str | None
    chat_title: str | None
    force_group: bool
    extra_markers: list[str]
    extra_attached: list[str]
    timezone_name: str | None
    exif_timestamps: bool
    dry_run: bool
    set_file_times_fn: Callable[[str, int], None]


@dataclass
class ZipImportResult:
    """Per-ZIP import statistics."""

    zip_path: str
    chat_id: str
    chat_type: str
    chat_title: str
    platform: str
    date_order: str
    messages_inserted: int = 0
    messages_upgraded: int = 0
    messages_skipped: int = 0
    media_copied: int = 0
    media_reused: int = 0
    media_missing: int = 0


@dataclass
class BatchImportResult:
    """Aggregate summary across all processed ZIP files."""

    succeeded: list[ZipImportResult] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class _PreparedMessage:
    stanza_id: str
    timestamp_ms: int
    sender: str
    sender_phone: str | None
    from_me: int
    text_body: str
    media_type: str
    media_name: str | None
    zip_member: zipfile.ZipInfo | None
    is_omitted: bool
    is_view_once: int
    service_metadata: dict[str, Any]


def _make_slug(text: str) -> str:
    """Build a deterministic URL- and ID-safe slug from a chat title."""
    norm = normalize_export_text(text).strip().casefold()
    slug = _SLUG_NON_ALNUM_RE.sub("-", norm).strip("-")
    if slug:
        return slug
    # Fallback for scripts with no ASCII alphanumerics
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]
    return f"chat-{digest}"


def _extract_phone_if_phone_only(label: str | None) -> str | None:
    """Return normalized digits if label represents a raw phone number, else None."""
    if not label:
        return None
    if _HAS_LETTER_RE.search(label):
        return None
    digits = normalize_phone_digits(label)
    return digits if len(digits) >= 7 else None


def _derive_chat_title_and_type(
    bundle: ZipChatBundle,
    platform: str,
    messages: list[ParsedMessage],
    me_matcher: MeMatcher,
    override_title: str | None,
    force_group: bool,
) -> tuple[str, str, str | None]:
    """Derive (chat_title, chat_type, other_phone) for an exported chat."""
    non_me_speakers = sorted(
        {
            m.sender
            for m in messages
            if not m.is_service and m.sender and not me_matcher.is_me(m.sender)
        }
    )
    all_speakers = sorted({m.sender for m in messages if not m.is_service and m.sender})
    other_speaker = non_me_speakers[0] if len(non_me_speakers) == 1 else None

    if override_title and override_title.strip():
        title = override_title.strip()
    elif platform == "android":
        txt_stem = os.path.splitext(os.path.basename(bundle.txt_name))[0]
        title = strip_chat_title_prefix(txt_stem)
        if not title and other_speaker:
            title = other_speaker
    else:
        # iOS: 1:1 uses other speaker; groups use outer ZIP stem
        if not force_group and len(all_speakers) <= 2 and other_speaker:
            title = other_speaker
        else:
            zip_stem = os.path.splitext(os.path.basename(bundle.zip_path))[0]
            title = strip_chat_title_prefix(zip_stem)
            if not title and other_speaker:
                title = other_speaker

    if not title:
        title = "Imported Chat"

    is_group = bool(
        force_group
        or len(all_speakers) >= 3
        or (other_speaker is not None and normalize_name(title) != normalize_name(other_speaker))
    )
    chat_type = "group" if is_group else "contact"
    other_phone = None if is_group else _extract_phone_if_phone_only(other_speaker or title)
    return title, chat_type, other_phone


def _compute_stanza_id(
    chat_id: str,
    minute_epoch: int,
    sender_norm: str,
    kind_token: str,
    content_key: str,
    occurrence: int,
) -> str:
    """Compute a deterministic stanza_id so re-imports and media upgrades stay idempotent."""
    payload = f"{chat_id}\x00{minute_epoch}\x00{sender_norm}\x00{kind_token}\x00{content_key}\x00{occurrence}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
    return f"export:{digest}"


def _build_folder_root(chat_title: str, chat_type: str, other_phone: str | None) -> str:
    """Return archive-relative base folder matching standard Contacts/ or Groups/ layout."""
    if chat_type == "group":
        return os.path.join("Groups", db.sanitize_filename(chat_title))
    if other_phone:
        label = "" if _extract_phone_if_phone_only(chat_title) else chat_title
        folder_name = db.build_contact_folder_name(label, other_phone)
    else:
        folder_name = db.build_contact_folder_name(chat_title, "")
    return os.path.join("Contacts", folder_name)


def _write_media_with_collision_check(
    dest_path: str,
    data: bytes,
    timestamp_ms: int,
    tz: tzinfo | None,
    exif_timestamps: bool,
    set_file_times_fn: Callable[[str, int], None],
    created_files: list[str],
) -> tuple[str, bool]:
    """Write media bytes to dest_path handling genuine disk collisions via MD5.

    Returns:
        (final_path, was_newly_written)
    """
    src_md5 = hashlib.md5(data).digest()
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    base, ext = os.path.splitext(dest_path)
    candidate = dest_path
    counter = 0

    while os.path.exists(candidate):
        if hashing.file_md5(candidate) == src_md5:
            return candidate, False
        counter += 1
        candidate = f"{base}_{counter}{ext}"

    lp_candidate = db.ensure_long_path(candidate)
    with open(lp_candidate, "wb") as f:
        f.write(data)
    created_files.append(candidate)

    if exif_timestamps:
        metadata_writer.write_media_timestamp(candidate, timestamp_ms, tz, is_hardlink=False)
    set_file_times_fn(candidate, timestamp_ms)
    return candidate, True


def _prepare_messages(
    bundle: ZipChatBundle,
    chat_id: str,
    parsed_messages: list[ParsedMessage],
    date_order: str,
    tz: tzinfo | None,
    me_matcher: MeMatcher,
    extra_attached: list[re.Pattern[str]],
    extra_omitted: set[str],
) -> tuple[list[_PreparedMessage], int]:
    """Resolve timestamps, sender direction, attachments, and deterministic stanza_ids."""
    zip_member_names = set(bundle.members.keys())
    occurrence_counts: dict[tuple[int, str, str, str], int] = defaultdict(int)
    prepared: list[_PreparedMessage] = []
    missing_media = 0
    zip_basename = os.path.basename(bundle.zip_path)

    for msg in parsed_messages:
        ts_ms = parse_timestamp_ms(msg.raw_date, date_order, tz)
        minute_epoch = ts_ms // 60_000

        if msg.is_service:
            sender = "System"
            sender_norm = "__system__"
            from_me = 0
            sender_phone = None
            kind_token = "service"
            text_body = msg.body
            content_key = normalize_export_text(text_body).strip()
            media_type = "service"
            media_name = None
            zip_member = None
            is_omitted = False
            is_view_once = 0
            meta: dict[str, Any] = {"source_zip": zip_basename}
        else:
            sender = msg.sender or "Unknown"
            sender_norm = normalize_name(sender)
            from_me = 1 if me_matcher.is_me(sender) else 0
            sender_phone = _extract_phone_if_phone_only(sender)

            att = classify_attachment_line(
                msg.body,
                zip_member_names,
                extra_attached,
                extra_omitted,
            )
            if att is not None:
                kind_token = "attachment"
                text_body = att.caption
                content_key = normalize_export_text(att.caption).strip()
                media_type = att.media_type
                is_view_once = att.is_view_once
                meta = {"source_zip": zip_basename}
                if att.is_omitted:
                    media_name = None
                    zip_member = None
                    is_omitted = True
                    meta["omitted"] = True
                else:
                    assert att.filename is not None
                    media_name = att.filename
                    zip_member = bundle.members.get(att.filename)
                    if zip_member is None:
                        # Try normalized basename fallback
                        norm_fn = normalize_export_text(att.filename).strip()
                        zip_member = bundle.members.get(norm_fn)
                    if zip_member is None:
                        is_omitted = True
                        meta["omitted"] = True
                        meta["missing_member"] = att.filename
                        missing_media += 1
                    else:
                        is_omitted = False
            else:
                kind_token = "text"
                text_body = msg.body
                content_key = normalize_export_text(text_body).strip()
                media_type = "text"
                media_name = None
                zip_member = None
                is_omitted = False
                is_view_once = 0
                meta = {"source_zip": zip_basename}

        key = (minute_epoch, sender_norm, kind_token, content_key)
        occ = occurrence_counts[key]
        occurrence_counts[key] = occ + 1
        stanza_id = _compute_stanza_id(
            chat_id=chat_id,
            minute_epoch=minute_epoch,
            sender_norm=sender_norm,
            kind_token=kind_token,
            content_key=content_key,
            occurrence=occ,
        )
        prepared.append(
            _PreparedMessage(
                stanza_id=stanza_id,
                timestamp_ms=ts_ms,
                sender=sender,
                sender_phone=sender_phone,
                from_me=from_me,
                text_body=text_body,
                media_type=media_type,
                media_name=media_name,
                zip_member=zip_member,
                is_omitted=is_omitted,
                is_view_once=is_view_once,
                service_metadata=meta,
            )
        )

    return prepared, missing_media


def _refresh_preserved_chat_rollup(
    conn: sqlite3.Connection,
    chat_id: str,
    chat_type: str,
    chat_title: str,
) -> None:
    """Recompute preserved_chats rollup stats from persisted preserved_messages rows."""
    row = conn.execute(
        """
        SELECT MIN(timestamp_ms), MAX(timestamp_ms), COUNT(*)
        FROM preserved_messages
        WHERE chat_id = ? AND chat_type = ?
        """,
        (chat_id, chat_type),
    ).fetchone()
    if not row or row[2] == 0:
        return
    oldest_ts, newest_ts, msg_count = row

    speaker_rows = conn.execute(
        """
        SELECT DISTINCT sender, from_me
        FROM preserved_messages
        WHERE chat_id = ? AND chat_type = ? AND media_type != 'service'
        ORDER BY sender
        """,
        (chat_id, chat_type),
    ).fetchall()
    members = [{"name": r[0], "is_me": bool(r[1])} for r in speaker_rows if r[0]]
    members_json = json.dumps(members, ensure_ascii=False)

    existing = conn.execute(
        "SELECT 1 FROM preserved_chats WHERE chat_id = ? AND chat_type = ?",
        (chat_id, chat_type),
    ).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE preserved_chats
            SET subject = ?, oldest_ts = ?, newest_ts = ?, msg_count = ?, members_json = ?
            WHERE chat_id = ? AND chat_type = ?
            """,
            (chat_title, oldest_ts, newest_ts, msg_count, members_json, chat_id, chat_type),
        )
    else:
        conn.execute(
            """
            INSERT INTO preserved_chats (
                chat_id, chat_type, chat_jid, subject, description, created_ts,
                creator_jid, oldest_ts, newest_ts, msg_count, members_json,
                ephemeral_duration, is_archived
            ) VALUES (?, ?, NULL, ?, NULL, NULL, NULL, ?, ?, ?, ?, 0, 0)
            """,
            (chat_id, chat_type, chat_title, oldest_ts, newest_ts, msg_count, members_json),
        )


def import_single_zip(
    zip_path: str,
    config: ImportConfig,
    logger: logging.Logger,
) -> ZipImportResult:
    """Parse and atomically import a single WhatsApp export ZIP into preserved_messages.db."""
    tz = resolve_timezone(config.timezone_name)
    me_matcher = MeMatcher(config.me_values)
    extra_attached = compile_extra_attached_patterns(config.extra_attached)
    extra_omitted = normalize_extra_markers(config.extra_markers)

    if config.date_order is not None and config.date_order not in VALID_DATE_ORDERS:
        raise ValueError(
            f"Invalid --date-order {config.date_order!r}; choose from {', '.join(VALID_DATE_ORDERS)}"
        )

    with zipfile.ZipFile(zip_path, "r") as zf:
        bundle = read_zip_bundle(zf, zip_path)
        parsed = parse_transcript(bundle.txt_text)
        me_matcher.validate_against_messages(parsed.messages, zip_path)

        date_order = config.date_order or infer_date_order([m.raw_date for m in parsed.messages])
        chat_title, chat_type, other_phone = _derive_chat_title_and_type(
            bundle=bundle,
            platform=parsed.platform,
            messages=parsed.messages,
            me_matcher=me_matcher,
            override_title=config.chat_title,
            force_group=config.force_group,
        )
        chat_id = f"export:{_make_slug(chat_title)}"
        prepared, missing_media = _prepare_messages(
            bundle=bundle,
            chat_id=chat_id,
            parsed_messages=parsed.messages,
            date_order=date_order,
            tz=tz,
            me_matcher=me_matcher,
            extra_attached=extra_attached,
            extra_omitted=extra_omitted,
        )

        result = ZipImportResult(
            zip_path=zip_path,
            chat_id=chat_id,
            chat_type=chat_type,
            chat_title=chat_title,
            platform=parsed.platform,
            date_order=date_order,
            media_missing=missing_media,
        )

        if config.dry_run:
            # Count prospective inserts cleanly without touching disk or DB
            db_path = preservation.get_preserved_db_path(config.output_root)
            existing_map: dict[str, str | None] = {}
            if os.path.isfile(db_path):
                with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as ro_conn:
                    for row in ro_conn.execute(
                        "SELECT stanza_id, archive_path FROM preserved_messages WHERE chat_id = ?",
                        (chat_id,),
                    ):
                        existing_map[row[0]] = row[1]
            for pm in prepared:
                if pm.stanza_id in existing_map:
                    if not existing_map[pm.stanza_id] and pm.zip_member is not None:
                        result.messages_upgraded += 1
                    else:
                        result.messages_skipped += 1
                else:
                    result.messages_inserted += 1
                    if pm.zip_member is not None:
                        result.media_copied += 1
            return result

        # Real import: open preserved_messages.db and run atomic transaction
        conn = preservation.open_preservation_db(config.output_root)
        created_files: list[str] = []
        folder_root = _build_folder_root(chat_title, chat_type, other_phone)
        preserved_at = datetime.now(UTC).isoformat()

        try:
            existing_rows: dict[str, str | None] = {
                r["stanza_id"]: r["archive_path"]
                for r in conn.execute(
                    "SELECT stanza_id, archive_path FROM preserved_messages WHERE chat_id = ?",
                    (chat_id,),
                )
            }
            next_msg_id = conn.execute(
                "SELECT COALESCE(MAX(msg_id), 0) + 1 FROM preserved_messages WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()[0]

            progress = ProgressReporter(
                f"Import {os.path.basename(zip_path)}",
                len(prepared),
                logger,
                sys.stderr,
                0.2,
            )
            conn.execute("BEGIN")

            for idx, pm in enumerate(prepared, 1):
                progress.update(
                    idx,
                    {
                        "new": result.messages_inserted,
                        "upgraded": result.messages_upgraded,
                        "skipped": result.messages_skipped,
                    },
                )
                existing_archive_path = existing_rows.get(pm.stanza_id)
                already_exists = pm.stanza_id in existing_rows

                # Pre-extraction idempotency guard: never re-extract/duplicate already archived media
                if already_exists:
                    if existing_archive_path or pm.zip_member is None:
                        result.messages_skipped += 1
                        continue

                # Extract & copy media if this row brings a ZIP member
                rel_archive_path: str | None = None
                media_size: int | None = None
                meta = dict(pm.service_metadata)
                safe_name = pm.media_name
                if pm.zip_member is not None:
                    data = read_member_bytes(zf, pm.zip_member)
                    media_size = len(data)
                    safe_name = safe_member_basename(pm.zip_member.filename)
                    mime_type, _ = mimetypes.guess_type(safe_name)
                    if mime_type:
                        meta["media_mime"] = mime_type
                    year_str = datetime.fromtimestamp(pm.timestamp_ms / 1000.0, tz=tz).strftime(
                        "%Y"
                    )
                    direction = "Sent" if pm.from_me else "Received"
                    abs_dest = os.path.join(
                        config.output_root,
                        folder_root,
                        year_str,
                        direction,
                        safe_name,
                    )
                    final_path, was_written = _write_media_with_collision_check(
                        dest_path=abs_dest,
                        data=data,
                        timestamp_ms=pm.timestamp_ms,
                        tz=tz,
                        exif_timestamps=config.exif_timestamps,
                        set_file_times_fn=config.set_file_times_fn,
                        created_files=created_files,
                    )
                    if was_written:
                        result.media_copied += 1
                    else:
                        result.media_reused += 1
                    rel_archive_path = os.path.relpath(final_path, config.output_root).replace(
                        "\\", "/"
                    )

                meta_json = json.dumps(meta, ensure_ascii=False)

                if already_exists:
                    # Targeted upgrade: omitted/missing row -> resolved archive_path
                    conn.execute(
                        """
                        UPDATE preserved_messages
                        SET media_type = ?,
                            media_name = ?,
                            archive_path = ?,
                            media_size = ?,
                            service_metadata = ?,
                            preserved_at = ?
                        WHERE chat_id = ? AND stanza_id = ?
                        """,
                        (
                            pm.media_type,
                            safe_name,
                            rel_archive_path,
                            media_size,
                            meta_json,
                            preserved_at,
                            chat_id,
                            pm.stanza_id,
                        ),
                    )
                    existing_rows[pm.stanza_id] = rel_archive_path
                    result.messages_upgraded += 1
                else:
                    conn.execute(
                        """
                        INSERT INTO preserved_messages (
                            chat_id, chat_jid, chat_type, stanza_id, msg_id,
                            timestamp_ms, sender, sender_jid, sender_phone, from_me,
                            text_body, media_type, media_name, archive_path, original_path,
                            media_size, is_view_once, service_metadata,
                            preserved_at, preservation_reason, source_platform
                        ) VALUES (?, NULL, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            chat_id,
                            chat_type,
                            pm.stanza_id,
                            next_msg_id,
                            pm.timestamp_ms,
                            pm.sender,
                            pm.sender_phone,
                            pm.from_me,
                            pm.text_body,
                            pm.media_type,
                            safe_name,
                            rel_archive_path,
                            media_size,
                            pm.is_view_once,
                            meta_json,
                            preserved_at,
                            PRESERVATION_REASON_IMPORT,
                            SOURCE_PLATFORM_EXPORT,
                        ),
                    )
                    next_msg_id += 1
                    existing_rows[pm.stanza_id] = rel_archive_path
                    result.messages_inserted += 1

            progress.finish(
                {
                    "new": result.messages_inserted,
                    "upgraded": result.messages_upgraded,
                    "skipped": result.messages_skipped,
                }
            )

            _refresh_preserved_chat_rollup(conn, chat_id, chat_type, chat_title)
            notes = (
                f"zip={os.path.basename(zip_path)}; platform={parsed.platform}; "
                f"date_order={date_order}; inserted={result.messages_inserted}; "
                f"upgraded={result.messages_upgraded}; skipped={result.messages_skipped}"
            )
            conn.execute(
                """
                INSERT INTO preservation_runs (
                    run_at, source_platform, messages_preserved, chats_affected, calls_preserved, notes
                ) VALUES (?, ?, ?, ?, 0, ?)
                """,
                (
                    preserved_at,
                    SOURCE_PLATFORM_EXPORT,
                    result.messages_inserted + result.messages_upgraded,
                    1 if (result.messages_inserted or result.messages_upgraded) else 0,
                    notes,
                ),
            )
            conn.commit()
            preservation.check_preserved_db_health(conn, logger)
            conn.execute("PRAGMA optimize")
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            for fpath in created_files:
                try:
                    if os.path.exists(fpath):
                        os.remove(fpath)
                except OSError:
                    pass
            raise
        finally:
            conn.close()

    return result


def run_import_zip(
    raw_paths: list[str],
    config: ImportConfig,
    logger: logging.Logger,
) -> BatchImportResult:
    """Import one or more WhatsApp export ZIPs or directories with batch reporting."""
    zip_paths = discover_zip_paths(raw_paths)
    if len(zip_paths) > 1 and config.chat_title:
        raise ValueError("--chat-title can only be used when importing a single ZIP file.")

    batch = BatchImportResult()
    logger.info(f"Found {len(zip_paths)} export ZIP file(s) to import.")

    for zp in zip_paths:
        logger.info(f"Importing: {zp}")
        try:
            res = import_single_zip(zp, config, logger)
            batch.succeeded.append(res)
            prefix = "Would import" if config.dry_run else "Imported"
            logger.info(
                f"  {prefix} '{res.chat_title}' ({res.chat_type}, {res.platform}, {res.date_order}): "
                f"{res.messages_inserted} new, {res.messages_upgraded} upgraded, "
                f"{res.messages_skipped} skipped | "
                f"media: {res.media_copied} copied, {res.media_reused} reused, {res.media_missing} missing"
            )
        except Exception as e:
            logger.error(f"  Failed to import {zp}: {e}")
            batch.failed.append((zp, str(e)))

    logger.info("")
    logger.info("=== Export ZIP Import Summary ===")
    logger.info(f"  Succeeded : {len(batch.succeeded)}")
    logger.info(f"  Failed    : {len(batch.failed)}")
    total_ins = sum(r.messages_inserted for r in batch.succeeded)
    total_upg = sum(r.messages_upgraded for r in batch.succeeded)
    total_skp = sum(r.messages_skipped for r in batch.succeeded)
    total_med = sum(r.media_copied for r in batch.succeeded)
    logger.info(f"  Messages  : {total_ins} inserted, {total_upg} upgraded, {total_skp} skipped")
    logger.info(f"  Media     : {total_med} copied")
    return batch
