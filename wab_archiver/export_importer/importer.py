"""Atomic WhatsApp export ZIP importer targeting preserved_messages.db."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import uuid
import zipfile
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from typing import Any

from shared import db, hashing, metadata_writer
from shared.media_mime import sniff_mime_type
from wab_archiver import archive_db, preservation
from wab_archiver.progress import ProgressReporter

from .attachments import (
    classify_attachment_line,
    classify_call_message,
    classify_deleted_message,
    classify_location,
    classify_poll,
    compile_extra_attached_patterns,
    is_e2e_notice,
    is_system_event_message,
    normalize_export_text,
    normalize_extra_markers,
    strip_chat_title_prefix,
    strip_edited_marker,
)
from .dates import (
    VALID_DATE_ORDERS,
    infer_date_order,
    parse_timestamp_ms,
    resolve_timezone,
)
from .identity import MeMatcher, normalize_name, normalize_phone_digits
from .live_merge import _open_readonly, load_live_chat_candidates, resolve_merge_target
from .parser import ParsedMessage, parse_transcript
from .zipio import (
    ZipChatBundle,
    discover_zip_paths,
    open_member_stream,
    read_zip_bundle,
    safe_member_basename,
)

SOURCE_PLATFORM_EXPORT = "export_zip"
PRESERVATION_REASON_IMPORT = "imported_export"
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_HAS_LETTER_RE = re.compile(r"[^\W\d_]")
_STREAM_CHUNK_BYTES = 256 * 1024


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
    link_duplicates: bool
    dry_run: bool
    set_file_times_fn: Callable[[str, int], None]
    merge_into: str | None
    no_merge: bool
    interactive: bool
    prompt_fn: Callable[[str], str]
    chat_type_override: str | None = None
    progress_cb: Callable[[str, int, int], None] | None = None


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
    merged_into_live: bool = False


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
    is_edited: int
    service_metadata: dict[str, Any]
    latitude: float | None = None
    longitude: float | None = None
    location_url: str | None = None
    poll_data: str | None = None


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


def _is_ios_service_line(msg: ParsedMessage, platform: str, chat_title: str | None) -> bool:
    """Return True for iOS sender-prefixed E2E banners and system events."""
    if is_e2e_notice(msg.body):
        return True
    if platform == "ios" and msg.body.lstrip().startswith("\u200e"):
        if chat_title and msg.sender and normalize_name(msg.sender) == normalize_name(chat_title):
            return True
        if is_system_event_message(msg.body):
            return True
    return False


def _derive_chat_title_and_type(
    bundle: ZipChatBundle,
    platform: str,
    messages: list[ParsedMessage],
    me_matcher: MeMatcher,
    override_title: str | None,
    force_group: bool,
    chat_type_override: str | None = None,
) -> tuple[str, str, str | None]:
    """Derive (chat_title, chat_type, other_phone) for an exported chat."""
    if chat_type_override is not None and chat_type_override not in ("contact", "group"):
        raise ValueError(
            f"Invalid chat_type_override {chat_type_override!r}; expected 'contact' or 'group'."
        )

    # Pre-filter E2E banners before counting speakers so group banners don't skew classification
    real_msgs = [m for m in messages if not m.is_service and m.sender and not is_e2e_notice(m.body)]
    non_me_speakers = sorted(
        {m.sender for m in real_msgs if m.sender and not me_matcher.is_me(m.sender)}
    )
    all_speakers = sorted({m.sender for m in real_msgs if m.sender})
    other_speaker = non_me_speakers[0] if len(non_me_speakers) == 1 else None
    has_override_title = bool(override_title and override_title.strip())

    if has_override_title and override_title is not None:
        title = override_title.strip()
    elif platform == "android":
        txt_stem = os.path.splitext(os.path.basename(bundle.txt_name))[0]
        title = strip_chat_title_prefix(txt_stem)
        if not title and other_speaker:
            title = other_speaker
    else:
        # iOS: 1:1 uses other speaker; groups use outer ZIP stem
        if (
            chat_type_override != "group"
            and not force_group
            and len(all_speakers) <= 2
            and other_speaker
        ):
            title = other_speaker
        else:
            zip_stem = os.path.splitext(os.path.basename(bundle.zip_path))[0]
            title = strip_chat_title_prefix(zip_stem)
            if not title and other_speaker:
                title = other_speaker

    if not title:
        title = "Imported Chat"

    # Re-filter system notices and calls before final group/contact check
    filtered = [
        m
        for m in real_msgs
        if not _is_ios_service_line(m, platform, title) and classify_call_message(m.body) is None
    ]
    all_speakers = sorted({m.sender for m in filtered if m.sender})
    non_me_speakers = sorted(
        {m.sender for m in filtered if m.sender and not me_matcher.is_me(m.sender)}
    )
    other_speaker = non_me_speakers[0] if len(non_me_speakers) == 1 else None

    if chat_type_override == "group":
        is_group = True
    elif chat_type_override == "contact":
        is_group = False
    else:
        is_group = bool(
            force_group
            or len(all_speakers) >= 3
            or (
                platform == "android"
                and not has_override_title
                and other_speaker is not None
                and normalize_name(title) != normalize_name(other_speaker)
            )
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
        return os.path.join("Groups", db.sanitize_filename(chat_title) or "Unknown Group")
    if other_phone:
        label = "" if _extract_phone_if_phone_only(chat_title) else chat_title
        folder_name = db.build_contact_folder_name(label, other_phone)
    else:
        folder_name = db.build_contact_folder_name(chat_title, "")
    return os.path.join("Contacts", folder_name)


def _compute_zip_hash(zip_path: str) -> str:
    """Return a deterministic 16-hex-char SHA-256 prefix for a ZIP archive's contents."""
    digest = hashlib.sha256()
    with open(db.ensure_long_path(zip_path), "rb") as f:
        while chunk := f.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()[:16]


def _build_export_original_path(zip_hash: str, member_name: str) -> str:
    """Return the namespaced archive DB original_path for a ZIP member."""
    norm_member = member_name.replace("\\", "/")
    while norm_member.startswith("./"):
        norm_member = norm_member[2:]
    norm_member = norm_member.lstrip("/")
    return f"{db.EXPORT_ZIP_PREFIX}{zip_hash}/{norm_member}"


def _stream_media_with_collision_check(
    zf: zipfile.ZipFile,
    member: zipfile.ZipInfo,
    dest_path: str,
    timestamp_ms: int,
    tz: tzinfo | None,
    exif_timestamps: bool,
    link_duplicates: bool,
    hash_to_canonical: dict[bytes, str],
    set_file_times_fn: Callable[[str, int], None],
    created_files: list[str],
    logger: logging.Logger,
) -> tuple[str, bool, int, int, bytes, int, bytes]:
    """Stream a ZIP member to disk in bounded memory, handling collisions and hardlinks.

    Returns:
        (final_path, was_newly_written, is_hardlink, exif_stamped_val, src_md5, media_size, header)
    """
    parent_dir = os.path.dirname(dest_path)
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path = os.path.join(parent_dir, f".export_tmp_{uuid.uuid4().hex[:12]}")
    lp_tmp = db.ensure_long_path(tmp_path)

    md5_hasher = hashlib.md5()
    media_size = 0
    header_parts: list[bytes] = []
    header_len = 0

    try:
        with open_member_stream(zf, member) as src_f, open(lp_tmp, "wb") as out_f:
            while chunk := src_f.read(_STREAM_CHUNK_BYTES):
                out_f.write(chunk)
                md5_hasher.update(chunk)
                media_size += len(chunk)
                if header_len < 32:
                    take = chunk[: 32 - header_len]
                    header_parts.append(take)
                    header_len += len(take)

        src_md5 = md5_hasher.digest()
        header = b"".join(header_parts)

        base, ext = os.path.splitext(dest_path)
        candidate = dest_path
        counter = 0

        while os.path.exists(candidate):
            if hashing.file_md5(candidate) == src_md5:
                os.remove(lp_tmp)
                existing_hardlink = 0
                try:
                    if os.stat(db.ensure_long_path(candidate)).st_nlink > 1:
                        existing_hardlink = 1
                except OSError:
                    pass
                if src_md5 not in hash_to_canonical:
                    hash_to_canonical[src_md5] = candidate
                return candidate, False, existing_hardlink, 0, src_md5, media_size, header
            counter += 1
            candidate = f"{base}_{counter}{ext}"

        lp_candidate = db.ensure_long_path(candidate)
        is_hardlink = 0
        if link_duplicates:
            canonical = hash_to_canonical.get(src_md5)
            if canonical and canonical != candidate and os.path.isfile(canonical):
                try:
                    os.link(db.ensure_long_path(canonical), lp_candidate)
                    is_hardlink = 1
                    os.remove(lp_tmp)
                    created_files.append(candidate)
                    logger.debug(f"LINKED: {canonical} -> {candidate}")
                except OSError as e:
                    logger.warning(
                        f"Could not hard link {canonical} -> {candidate} ({e}). Falling back to copy."
                    )

        if not is_hardlink:
            os.replace(lp_tmp, lp_candidate)
            created_files.append(candidate)

        exif_stamped_val = 0
        if exif_timestamps and not is_hardlink:
            injected = metadata_writer.write_media_timestamp(
                candidate, timestamp_ms, tz, is_hardlink=False
            )
            exif_stamped_val = 1 if injected else 2

        if not is_hardlink:
            set_file_times_fn(candidate, timestamp_ms)

        if src_md5 not in hash_to_canonical:
            hash_to_canonical[src_md5] = candidate
        return candidate, True, is_hardlink, exif_stamped_val, src_md5, media_size, header
    except BaseException:
        try:
            if os.path.exists(lp_tmp):
                os.remove(lp_tmp)
        except OSError:
            pass
        raise


def _prepare_messages(
    bundle: ZipChatBundle,
    chat_id: str,
    chat_title: str,
    platform: str,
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

        latitude: float | None = None
        longitude: float | None = None
        location_url: str | None = None
        poll_data: str | None = None

        if msg.is_service or is_e2e_notice(msg.body):
            sender = "System"
            sender_norm = "__system__"
            from_me = 0
            sender_phone = None
            kind_token = "service"
            text_body = normalize_export_text(msg.body).strip()
            content_key = text_body
            media_type = "service"
            media_name = None
            zip_member = None
            is_omitted = False
            is_view_once = 0
            is_edited = 0
            meta: dict[str, Any] = {"source_zip": zip_basename}
        else:
            sender = msg.sender or "Unknown"
            sender_norm = normalize_name(sender)
            from_me = 1 if me_matcher.is_me(sender) else 0
            sender_phone = _extract_phone_if_phone_only(sender)
            body_clean, is_edited = strip_edited_marker(msg.body)

            att = classify_attachment_line(
                body_clean,
                zip_member_names,
                extra_attached,
                extra_omitted,
            )
            deleted_role = None if att is not None else classify_deleted_message(body_clean)
            loc_match = (
                None
                if (att is not None or deleted_role is not None)
                else classify_location(body_clean)
            )
            poll_match = (
                None
                if (att is not None or deleted_role is not None or loc_match is not None)
                else classify_poll(body_clean)
            )
            call_match = (
                None
                if (
                    att is not None
                    or deleted_role is not None
                    or loc_match is not None
                    or poll_match is not None
                )
                else classify_call_message(body_clean)
            )
            if att is not None:
                kind_token = "attachment"
                text_body = att.caption
                # Android without-media exports strip captions from media rows,
                # so keep attachment content_key empty for cross-export matching.
                content_key = ""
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
            elif deleted_role is not None:
                kind_token = "deleted"
                text_body = (
                    "This message was deleted by an admin" if deleted_role == "admin" else ""
                )
                content_key = deleted_role
                media_type = "deleted"
                media_name = None
                zip_member = None
                is_omitted = False
                is_view_once = 0
                meta = {"source_zip": zip_basename}
            elif loc_match is not None:
                kind_token = "location"
                text_body = ""
                content_key = f"{loc_match.latitude:.6f},{loc_match.longitude:.6f}"
                media_type = "location"
                media_name = None
                zip_member = None
                is_omitted = False
                is_view_once = 0
                latitude = loc_match.latitude
                longitude = loc_match.longitude
                location_url = loc_match.location_url
                meta = {"source_zip": zip_basename}
            elif poll_match is not None:
                kind_token = "poll"
                text_body = poll_match.question
                content_key = normalize_export_text(poll_match.question).strip()
                media_type = "poll"
                media_name = None
                zip_member = None
                is_omitted = False
                is_view_once = 0
                poll_data = json.dumps(
                    {
                        "question": poll_match.question,
                        "multiple_answers": False,
                        "total_votes": poll_match.total_votes,
                        "total_voters": poll_match.total_votes,
                        "options": poll_match.options,
                    },
                    ensure_ascii=False,
                )
                meta = {"source_zip": zip_basename}
            elif call_match is not None:
                caller_label = msg.sender or ""
                sender = "System"
                sender_norm = "__system__"
                from_me = 0
                sender_phone = None
                kind_token = "call"
                text_body = normalize_export_text(body_clean).strip()
                content_key = (
                    f"{int(call_match.is_video)}:{int(call_match.is_group)}:"
                    f"{call_match.outcome}:{normalize_name(caller_label)}"
                )
                media_type = "service"
                media_name = None
                zip_member = None
                is_omitted = False
                is_view_once = 0
                meta = {
                    "source_zip": zip_basename,
                    "event_type": "call",
                    "call_is_video": call_match.is_video,
                    "call_is_group": call_match.is_group,
                    "call_outcome": call_match.outcome,
                    "call_caller": caller_label,
                }
                if call_match.detail:
                    meta["call_detail"] = call_match.detail
            elif _is_ios_service_line(msg, platform, chat_title):
                sender = "System"
                sender_norm = "__system__"
                from_me = 0
                sender_phone = None
                kind_token = "service"
                text_body = normalize_export_text(body_clean).strip()
                content_key = text_body
                media_type = "service"
                media_name = None
                zip_member = None
                is_omitted = False
                is_view_once = 0
                meta = {"source_zip": zip_basename}
            else:
                kind_token = "text"
                text_body = body_clean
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
                is_edited=is_edited,
                service_metadata=meta,
                latitude=latitude,
                longitude=longitude,
                location_url=location_url,
                poll_data=poll_data,
            )
        )

    return prepared, missing_media


def _refresh_preserved_chat_rollup(
    conn: sqlite3.Connection,
    chat_id: str,
    chat_type: str,
    chat_title: str,
    chat_jid: str | None,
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
            SET chat_jid = COALESCE(?, chat_jid),
                subject = ?,
                oldest_ts = ?,
                newest_ts = ?,
                msg_count = ?,
                members_json = ?
            WHERE chat_id = ? AND chat_type = ?
            """,
            (
                chat_jid,
                chat_title,
                oldest_ts,
                newest_ts,
                msg_count,
                members_json,
                chat_id,
                chat_type,
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO preserved_chats (
                chat_id, chat_type, chat_jid, subject, description, created_ts,
                creator_jid, oldest_ts, newest_ts, msg_count, members_json,
                ephemeral_duration, is_archived
            ) VALUES (?, ?, ?, ?, NULL, NULL, NULL, ?, ?, ?, ?, 0, 0)
            """,
            (
                chat_id,
                chat_type,
                chat_jid,
                chat_title,
                oldest_ts,
                newest_ts,
                msg_count,
                members_json,
            ),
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
            chat_type_override=config.chat_type_override,
        )
        standalone_chat_id = f"export:{_make_slug(chat_title)}"
        prepared, missing_media = _prepare_messages(
            bundle=bundle,
            chat_id=standalone_chat_id,
            chat_title=chat_title,
            platform=parsed.platform,
            parsed_messages=parsed.messages,
            date_order=date_order,
            tz=tz,
            me_matcher=me_matcher,
            extra_attached=extra_attached,
            extra_omitted=extra_omitted,
        )

        export_timestamps = [pm.timestamp_ms for pm in prepared if pm.timestamp_ms > 0]
        export_min_ts = min(export_timestamps) if export_timestamps else None
        export_max_ts = max(export_timestamps) if export_timestamps else None
        candidates = [] if config.no_merge else load_live_chat_candidates(config.output_root)

        prepared_cache: dict[str, tuple[list[_PreparedMessage], int]] = {}

        def _compute_stanzas_for_chat(target_chat_id: str) -> set[str]:
            if target_chat_id not in prepared_cache:
                prepared_cache[target_chat_id] = _prepare_messages(
                    bundle=bundle,
                    chat_id=target_chat_id,
                    chat_title=chat_title,
                    platform=parsed.platform,
                    parsed_messages=parsed.messages,
                    date_order=date_order,
                    tz=tz,
                    me_matcher=me_matcher,
                    extra_attached=extra_attached,
                    extra_omitted=extra_omitted,
                )
            target_msgs, _ = prepared_cache[target_chat_id]
            return {m.stanza_id for m in target_msgs}

        pres_db_path = preservation.get_preserved_db_path(config.output_root)
        merge_target = resolve_merge_target(
            candidates=candidates,
            chat_title=chat_title,
            chat_type=chat_type,
            other_phone=other_phone,
            export_min_ts=export_min_ts,
            export_max_ts=export_max_ts,
            merge_into=config.merge_into,
            no_merge=config.no_merge,
            interactive=config.interactive,
            pres_db_path=pres_db_path,
            compute_stanzas_for_chat=_compute_stanzas_for_chat,
            prompt_fn=config.prompt_fn,
            logger=logger,
        )

        if merge_target is not None:
            chat_id = merge_target.chat_id
            chat_type = merge_target.chat_type
            chat_jid: str | None = merge_target.chat_jid
            chat_title_for_rollup = merge_target.display_name
            folder_root = merge_target.folder_root
            merged_into_live = True
            if chat_id in prepared_cache:
                prepared, missing_media = prepared_cache[chat_id]
            else:
                prepared, missing_media = _prepare_messages(
                    bundle=bundle,
                    chat_id=chat_id,
                    chat_title=chat_title,
                    platform=parsed.platform,
                    parsed_messages=parsed.messages,
                    date_order=date_order,
                    tz=tz,
                    me_matcher=me_matcher,
                    extra_attached=extra_attached,
                    extra_omitted=extra_omitted,
                )
        else:
            chat_id = standalone_chat_id
            chat_jid = None
            chat_title_for_rollup = chat_title
            folder_root = _build_folder_root(chat_title, chat_type, other_phone)
            merged_into_live = False

        result = ZipImportResult(
            zip_path=zip_path,
            chat_id=chat_id,
            chat_type=chat_type,
            chat_title=chat_title_for_rollup,
            platform=parsed.platform,
            date_order=date_order,
            media_missing=missing_media,
            merged_into_live=merged_into_live,
        )

        if config.dry_run:
            # Count prospective inserts cleanly without touching disk or DB
            db_path = preservation.get_preserved_db_path(config.output_root)
            existing_map: dict[str, tuple[str | None, str, int]] = {}
            if os.path.isfile(db_path):
                with contextlib.closing(_open_readonly(db_path)) as ro_conn:
                    for row in ro_conn.execute(
                        "SELECT stanza_id, archive_path, COALESCE(text_body, ''), COALESCE(is_edited, 0) "
                        "FROM preserved_messages WHERE chat_id = ? AND chat_type = ?",
                        (chat_id, chat_type),
                    ):
                        existing_map[row[0]] = (row[1], row[2], int(row[3]))
            for pm in prepared:
                if pm.stanza_id in existing_map:
                    ex_arc, ex_text, ex_ed = existing_map[pm.stanza_id]
                    needs_media = not ex_arc and pm.zip_member is not None
                    needs_caption = not ex_text and bool(pm.text_body)
                    needs_edited = not ex_ed and bool(pm.is_edited)
                    if needs_media or needs_caption or needs_edited:
                        result.messages_upgraded += 1
                    else:
                        result.messages_skipped += 1
                else:
                    result.messages_inserted += 1
                    if pm.zip_member is not None:
                        result.media_copied += 1
            return result

        # Real import: open preserved_messages.db + .wa_media_archiver.db and run atomic transactions
        zip_hash = _compute_zip_hash(zip_path)
        conn = preservation.open_preservation_db(config.output_root)
        archive_conn = archive_db.open_archive_db(config.output_root)
        created_files: list[str] = []
        archive_committed = False
        preserved_at = datetime.now(UTC).isoformat()

        try:
            hash_to_canonical = (
                archive_db.load_canonical_copies(archive_conn, config.output_root)
                if config.link_duplicates
                else {}
            )
            existing_rows: dict[
                str,
                tuple[str | None, str, str, str | None, str | None, int | None, int, str | None],
            ] = {
                r["stanza_id"]: (
                    r["archive_path"],
                    r["text_body"] or "",
                    r["media_type"] or "text",
                    r["media_name"],
                    r["original_path"],
                    r["media_size"],
                    int(r["is_edited"] or 0),
                    r["service_metadata"],
                )
                for r in conn.execute(
                    "SELECT stanza_id, archive_path, text_body, media_type, media_name, "
                    "original_path, media_size, is_edited, service_metadata "
                    "FROM preserved_messages WHERE chat_id = ? AND chat_type = ?",
                    (chat_id, chat_type),
                )
            }
            next_msg_id = conn.execute(
                "SELECT COALESCE(MAX(msg_id), 0) + 1 FROM preserved_messages "
                "WHERE chat_id = ? AND chat_type = ?",
                (chat_id, chat_type),
            ).fetchone()[0]

            total_prepared = len(prepared)
            progress_step = max(1, total_prepared // 50)
            if config.progress_cb is not None:
                config.progress_cb("importing", 0, total_prepared)
            progress = ProgressReporter(
                f"Import {os.path.basename(zip_path)}",
                total_prepared,
                logger,
                sys.stderr,
                0.2,
            )
            arc_cursor = archive_conn.cursor()
            conn.execute("BEGIN")
            archive_conn.execute("BEGIN")

            for idx, pm in enumerate(prepared, 1):
                if config.progress_cb is not None and (
                    idx == 1 or idx == total_prepared or idx % progress_step == 0
                ):
                    config.progress_cb("importing", idx, total_prepared)
                existing = existing_rows.get(pm.stanza_id)
                already_exists = existing is not None
                needs_media = False
                needs_caption = False
                needs_edited = False

                if already_exists and existing is not None:
                    ex_arc, ex_text, ex_mtype, ex_mname, ex_orig, ex_msize, ex_ed, ex_meta = (
                        existing
                    )
                    needs_media = not ex_arc and pm.zip_member is not None
                    needs_caption = not ex_text and bool(pm.text_body)
                    needs_edited = not ex_ed and bool(pm.is_edited)
                    if not (needs_media or needs_caption or needs_edited):
                        result.messages_skipped += 1
                        progress.update(
                            idx,
                            {
                                "new": result.messages_inserted,
                                "upgraded": result.messages_upgraded,
                                "skipped": result.messages_skipped,
                            },
                        )
                        continue
                else:
                    ex_arc, ex_text, ex_mtype, ex_mname, ex_orig, ex_msize, ex_ed, ex_meta = (
                        None,
                        "",
                        pm.media_type,
                        None,
                        None,
                        None,
                        0,
                        None,
                    )

                # Extract & copy media only when inserting or upgrading an unarchived row
                rel_archive_path: str | None = ex_arc
                orig_path: str | None = ex_orig
                media_size: int | None = ex_msize
                meta = dict(pm.service_metadata)
                safe_name = ex_mname if already_exists and not needs_media else pm.media_name
                extract_member = pm.zip_member if (not already_exists or needs_media) else None
                if extract_member is not None:
                    safe_name = safe_member_basename(extract_member.filename)
                    orig_path = _build_export_original_path(zip_hash, extract_member.filename)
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
                    (
                        final_path,
                        was_written,
                        is_hardlink,
                        exif_stamped_val,
                        src_md5,
                        media_size,
                        header_bytes,
                    ) = _stream_media_with_collision_check(
                        zf=zf,
                        member=extract_member,
                        dest_path=abs_dest,
                        timestamp_ms=pm.timestamp_ms,
                        tz=tz,
                        exif_timestamps=config.exif_timestamps,
                        link_duplicates=config.link_duplicates,
                        hash_to_canonical=hash_to_canonical,
                        set_file_times_fn=config.set_file_times_fn,
                        created_files=created_files,
                        logger=logger,
                    )
                    mime_type = sniff_mime_type(header_bytes, safe_name)
                    if mime_type:
                        meta["media_mime"] = mime_type
                    if was_written:
                        result.media_copied += 1
                    else:
                        result.media_reused += 1
                    rel_archive_path = os.path.relpath(final_path, config.output_root).replace(
                        "\\", "/"
                    )
                    archive_db.record_file_archived(
                        arc_cursor,
                        orig_path,
                        src_md5,
                        rel_archive_path,
                        media_size,
                        is_hardlink,
                        pm.timestamp_ms,
                    )
                    if exif_stamped_val != 0:
                        archive_db.mark_metadata_stamped(
                            arc_cursor, rel_archive_path, exif_stamped_val
                        )

                if already_exists:
                    # Targeted non-destructive upgrade: never overwrite existing media/caption
                    merged_text = pm.text_body if needs_caption else ex_text
                    merged_mtype = (
                        pm.media_type
                        if (needs_media or (ex_mtype == "omitted" and pm.media_type != "omitted"))
                        else ex_mtype
                    )
                    merged_edited = max(ex_ed, pm.is_edited)
                    merged_meta_json = (
                        json.dumps(meta, ensure_ascii=False)
                        if needs_media or ex_meta is None
                        else ex_meta
                    )
                    conn.execute(
                        """
                        UPDATE preserved_messages
                        SET text_body = ?,
                            media_type = ?,
                            media_name = ?,
                            archive_path = ?,
                            original_path = ?,
                            media_size = ?,
                            is_edited = ?,
                            service_metadata = ?,
                            preserved_at = ?
                        WHERE chat_id = ? AND chat_type = ? AND stanza_id = ?
                        """,
                        (
                            merged_text,
                            merged_mtype,
                            safe_name,
                            rel_archive_path,
                            orig_path,
                            media_size,
                            merged_edited,
                            merged_meta_json,
                            preserved_at,
                            chat_id,
                            chat_type,
                            pm.stanza_id,
                        ),
                    )
                    existing_rows[pm.stanza_id] = (
                        rel_archive_path,
                        merged_text,
                        merged_mtype,
                        safe_name,
                        orig_path,
                        media_size,
                        merged_edited,
                        merged_meta_json,
                    )
                    result.messages_upgraded += 1
                else:
                    meta_json = json.dumps(meta, ensure_ascii=False)
                    conn.execute(
                        """
                        INSERT INTO preserved_messages (
                            chat_id, chat_jid, chat_type, stanza_id, msg_id,
                            timestamp_ms, sender, sender_jid, sender_phone, from_me,
                            text_body, media_type, media_name, archive_path, original_path,
                            media_size, is_view_once, is_edited, latitude, longitude,
                            location_url, poll_data, service_metadata,
                            preserved_at, preservation_reason, source_platform
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            chat_id,
                            chat_jid,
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
                            orig_path,
                            media_size,
                            pm.is_view_once,
                            pm.is_edited,
                            pm.latitude,
                            pm.longitude,
                            pm.location_url,
                            pm.poll_data,
                            meta_json,
                            preserved_at,
                            PRESERVATION_REASON_IMPORT,
                            SOURCE_PLATFORM_EXPORT,
                        ),
                    )
                    next_msg_id += 1
                    existing_rows[pm.stanza_id] = (
                        rel_archive_path,
                        pm.text_body,
                        pm.media_type,
                        safe_name,
                        orig_path,
                        media_size,
                        pm.is_edited,
                        meta_json,
                    )
                    result.messages_inserted += 1

                progress.update(
                    idx,
                    {
                        "new": result.messages_inserted,
                        "upgraded": result.messages_upgraded,
                        "skipped": result.messages_skipped,
                    },
                )

            progress.finish(
                {
                    "new": result.messages_inserted,
                    "upgraded": result.messages_upgraded,
                    "skipped": result.messages_skipped,
                }
            )

            _refresh_preserved_chat_rollup(
                conn, chat_id, chat_type, chat_title_for_rollup, chat_jid
            )
            merge_note = f"; merged_into={chat_id}" if merged_into_live else ""
            notes = (
                f"zip={os.path.basename(zip_path)}; platform={parsed.platform}; "
                f"date_order={date_order}; inserted={result.messages_inserted}; "
                f"upgraded={result.messages_upgraded}; skipped={result.messages_skipped}"
                f"{merge_note}"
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
            archive_conn.commit()
            archive_committed = True
            conn.commit()
            created_files.clear()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            if archive_conn.in_transaction:
                archive_conn.rollback()
            if not archive_committed:
                for fpath in created_files:
                    try:
                        if os.path.exists(fpath):
                            os.remove(fpath)
                    except OSError:
                        pass
            conn.close()
            archive_conn.close()
            raise

        try:
            archive_db.check_db_health(archive_conn, logger)
            preservation.check_preserved_db_health(conn, logger)
            conn.execute("PRAGMA optimize")
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            archive_conn.execute("PRAGMA optimize")
            archive_conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        finally:
            conn.close()
            archive_conn.close()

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
    if len(zip_paths) > 1 and config.merge_into:
        raise ValueError("--merge-into can only be used when importing a single ZIP file.")

    batch = BatchImportResult()
    logger.info(f"Found {len(zip_paths)} export ZIP file(s) to import.")

    for zp in zip_paths:
        logger.info(f"Importing: {zp}")
        try:
            res = import_single_zip(zp, config, logger)
            batch.succeeded.append(res)
            prefix = "Would import" if config.dry_run else "Imported"
            target_info = (
                f" -> merged into live chat_id={res.chat_id}" if res.merged_into_live else ""
            )
            logger.info(
                f"  {prefix} '{res.chat_title}' ({res.chat_type}, {res.platform}, {res.date_order}){target_info}: "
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
