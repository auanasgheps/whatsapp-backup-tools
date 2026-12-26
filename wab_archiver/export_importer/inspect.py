"""Read-only inspection of a WhatsApp export ZIP for UI previews before import."""

from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .attachments import (
    classify_attachment_line,
    classify_call_message,
    compile_extra_attached_patterns,
    is_e2e_notice,
    normalize_export_text,
    normalize_extra_markers,
    strip_chat_title_prefix,
    strip_edited_marker,
)
from .dates import (
    VALID_DATE_ORDERS,
    AmbiguousDateOrder,
    RawDateParts,
    infer_date_order,
    parse_timestamp_ms,
    resolve_timezone,
)
from .identity import normalize_name
from .importer import _extract_phone_if_phone_only, _is_ios_service_line
from .live_merge import (
    PREPEND_GAP_MS,
    LiveChatCandidate,
    check_strict_prepend_gate,
    find_matching_candidates,
    load_live_chat_candidates,
)
from .parser import ParsedMessage, parse_transcript
from .zipio import read_zip_bundle

_MAX_DATE_SAMPLES = 5
_MONTH_ABBR = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


@dataclass(frozen=True)
class ExportInspectionOptions:
    """Explicit parameters for read-only export ZIP inspection."""

    output_root: str
    display_filename: str
    date_order: str | None
    chat_title: str | None
    force_group: bool
    timezone_name: str | None
    extra_markers: list[str]
    extra_attached: list[str]
    target_chat_id: str | None = None
    chat_type_override: str | None = None


def _format_date_interpretation(raw: RawDateParts, order: str) -> str:
    """Format a numeric date tuple into a human-readable label for disambiguation."""
    year = 2000 + raw.p3 if raw.p3 < 100 else raw.p3
    if order == "dmy":
        day, month = raw.p1, raw.p2
    elif order == "mdy":
        month, day = raw.p1, raw.p2
    else:
        return raw.raw
    if 1 <= month <= 12 and 1 <= day <= 31:
        return f"{day} {_MONTH_ABBR[month]} {year}"
    return raw.raw


def _collect_ambiguous_samples(raw_dates: list[RawDateParts]) -> list[dict[str, str]]:
    """Collect unique ambiguous date samples showing DD/MM vs MM/DD interpretations."""
    seen: set[tuple[int, int, int]] = set()
    samples: list[dict[str, str]] = []
    for d in raw_dates:
        if d.p1 <= 12 and d.p2 <= 12 and d.p1 != d.p2:
            key = (d.p1, d.p2, d.p3)
            if key in seen:
                continue
            seen.add(key)
            samples.append(
                {
                    "raw": d.raw,
                    "dmy_label": _format_date_interpretation(d, "dmy"),
                    "mdy_label": _format_date_interpretation(d, "mdy"),
                }
            )
            if len(samples) >= _MAX_DATE_SAMPLES:
                break
    return samples


def _derive_preview_title_and_type(
    zip_display_name: str,
    txt_name: str,
    platform: str,
    messages: list[ParsedMessage],
    override_title: str | None,
    force_group: bool,
    chat_type_override: str | None = None,
) -> tuple[str, str, list[tuple[str, int]], str | None]:
    """Derive title, chat_type, sorted (speaker, msg_count) list, and candidate phone."""
    if chat_type_override is not None and chat_type_override not in ("contact", "group"):
        raise ValueError(
            f"Invalid chat_type_override {chat_type_override!r}; expected 'contact' or 'group'."
        )
    real_msgs = [m for m in messages if not m.is_service and m.sender and not is_e2e_notice(m.body)]
    raw_counts: dict[str, int] = {}
    for m in real_msgs:
        assert m.sender is not None
        raw_counts[m.sender] = raw_counts.get(m.sender, 0) + 1

    has_override_title = bool(override_title and override_title.strip())
    if has_override_title and override_title is not None:
        title = override_title.strip()
    elif platform == "android":
        txt_stem = os.path.splitext(os.path.basename(txt_name))[0]
        title = strip_chat_title_prefix(txt_stem)
        if not title and len(raw_counts) == 1:
            title = next(iter(raw_counts))
    else:
        if not force_group and len(raw_counts) <= 2:
            # Prefer ZIP stem first to avoid prematurely guessing which speaker is "me"
            zip_stem = os.path.splitext(os.path.basename(zip_display_name))[0]
            title = strip_chat_title_prefix(zip_stem)
            if not title and raw_counts:
                title = next(iter(raw_counts))
        else:
            zip_stem = os.path.splitext(os.path.basename(zip_display_name))[0]
            title = strip_chat_title_prefix(zip_stem)

    if not title:
        title = "Imported Chat"

    filtered = [
        m
        for m in real_msgs
        if not _is_ios_service_line(m, platform, title) and classify_call_message(m.body) is None
    ]
    counts: dict[str, int] = {}
    for m in filtered:
        assert m.sender is not None
        counts[m.sender] = counts.get(m.sender, 0) + 1

    speakers = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].casefold()))
    if chat_type_override == "group":
        is_group = True
    elif chat_type_override == "contact":
        is_group = False
    else:
        is_group = bool(force_group or len(speakers) >= 3)
        if not is_group and len(speakers) == 2 and platform == "android" and not has_override_title:
            # On Android, if neither speaker matches the chat title, it is a group chat
            norm_title = normalize_name(title)
            if all(normalize_name(name) != norm_title for name, _ in speakers):
                is_group = True

    chat_type = "group" if is_group else "contact"
    other_phone: str | None = None
    if not is_group:
        title_phone = _extract_phone_if_phone_only(title)
        if title_phone:
            other_phone = title_phone
        else:
            for sp_name, _ in speakers:
                if normalize_name(sp_name) == normalize_name(title):
                    other_phone = _extract_phone_if_phone_only(sp_name)
                    break

    return title, chat_type, speakers, other_phone


def _serialize_candidate(
    cand: LiveChatCandidate,
    export_max_ts: int | None,
) -> dict[str, Any]:
    """Serialize a matching live chat candidate with Strict Prepend Gate status."""
    allowed = False
    reason = ""
    gap_days: float | None = None
    if export_max_ts is not None:
        allowed, reason = check_strict_prepend_gate(export_max_ts, cand)
        if allowed:
            gap_days = round((cand.live_min_ts - export_max_ts) / 86_400_000.0, 1)
    return {
        "platform": cand.platform,
        "chat_id": cand.chat_id,
        "chat_type": cand.chat_type,
        "display_name": cand.display_name,
        "folder_root": cand.folder_root,
        "live_min_ts": cand.live_min_ts,
        "live_max_ts": cand.live_max_ts,
        "live_msg_count": cand.live_msg_count,
        "can_merge": allowed,
        "blocked_reason": reason,
        "gap_days": gap_days,
    }


def _evaluate_merge_info(
    output_root: str,
    chat_title: str,
    chat_type: str,
    other_phone: str | None,
    speakers: list[tuple[str, int]],
    export_max_ts: int | None,
    date_order_ambiguous: bool,
    target_chat_id: str | None,
) -> dict[str, Any]:
    """Evaluate Phase 2 live-chat merge eligibility across matching archive chats."""
    candidates = load_live_chat_candidates(output_root)
    if not candidates:
        return {"status": "preserved_only", "matches": []}

    if target_chat_id:
        matches = [c for c in candidates if c.chat_id == target_chat_id]
        if not matches:
            return {"status": "target_not_found", "matches": []}
    else:
        matches = find_matching_candidates(candidates, chat_title, chat_type, other_phone)
        # Also check speaker phone/name matches for 1:1 exports where title may differ from live name
        if not matches and chat_type == "contact":
            seen_keys: set[tuple[str, str, str]] = set()
            for sp_name, _ in speakers:
                sp_phone = _extract_phone_if_phone_only(sp_name)
                for cand in find_matching_candidates(candidates, sp_name, chat_type, sp_phone):
                    key = (cand.platform, cand.chat_id, cand.chat_type)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        matches.append(cand)

        if not matches:
            return {"status": "none", "matches": []}

    if date_order_ambiguous or export_max_ts is None:
        return {
            "status": "pending_date_order",
            "matches": [_serialize_candidate(c, None) for c in matches],
        }

    serialized = [_serialize_candidate(c, export_max_ts) for c in matches]
    allowed_list = [m for m in serialized if m["can_merge"]]
    if target_chat_id and len(allowed_list) == 1:
        status = "prepend_targeted"
    elif len(allowed_list) == 1 and len(serialized) == 1:
        status = "prepend_single"
    elif len(allowed_list) >= 1:
        status = "prepend_multi"
    else:
        first_blocked = serialized[0]
        if export_max_ts > first_blocked["live_max_ts"]:
            status = "blocked_newer"
        else:
            status = "blocked_overlap"

    return {
        "status": status,
        "gap_threshold_hours": PREPEND_GAP_MS // 3_600_000,
        "matches": serialized,
    }


def _iso_or_none(ts_ms: int | None) -> str | None:
    if ts_ms is None:
        return None
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).isoformat()


def inspect_export_zip(
    zip_path: str,
    options: ExportInspectionOptions,
) -> dict[str, Any]:
    """Parse and inspect an export ZIP read-only without mutating archive DBs or folders."""
    tz = resolve_timezone(options.timezone_name)
    if options.date_order is not None and options.date_order not in VALID_DATE_ORDERS:
        raise ValueError(
            f"Invalid date_order {options.date_order!r}; choose from {', '.join(VALID_DATE_ORDERS)}"
        )

    extra_attached = compile_extra_attached_patterns(options.extra_attached)
    extra_omitted = normalize_extra_markers(options.extra_markers)

    with zipfile.ZipFile(zip_path, "r") as zf:
        bundle = read_zip_bundle(zf, zip_path)
        parsed = parse_transcript(bundle.txt_text)
        raw_dates = [m.raw_date for m in parsed.messages]

        date_order: str | None
        date_order_ambiguous = False
        date_samples: list[dict[str, str]] = []
        if options.date_order is not None:
            date_order = options.date_order
        else:
            try:
                date_order = infer_date_order(raw_dates)
            except AmbiguousDateOrder:
                date_order = None
                date_order_ambiguous = True
                date_samples = _collect_ambiguous_samples(raw_dates)

        chat_title, chat_type, speakers, other_phone = _derive_preview_title_and_type(
            zip_display_name=options.display_filename,
            txt_name=bundle.txt_name,
            platform=parsed.platform,
            messages=parsed.messages,
            override_title=options.chat_title,
            force_group=options.force_group,
            chat_type_override=options.chat_type_override,
        )

        zip_member_names = set(bundle.members.keys())
        media_attached_count = 0
        media_omitted_count = 0
        media_bytes = 0
        service_count = 0
        matched_members: set[str] = set()

        for msg in parsed.messages:
            if msg.is_service or is_e2e_notice(msg.body):
                service_count += 1
                continue
            body_clean, _ = strip_edited_marker(msg.body)
            if classify_call_message(body_clean) is not None or _is_ios_service_line(
                msg, parsed.platform, chat_title
            ):
                service_count += 1
                continue
            att = classify_attachment_line(
                body_clean,
                zip_member_names,
                extra_attached,
                extra_omitted,
            )
            if att is None:
                continue
            if att.is_omitted:
                media_omitted_count += 1
            else:
                assert att.filename is not None
                member = bundle.members.get(att.filename)
                if member is None:
                    norm_fn = normalize_export_text(att.filename).strip()
                    member = bundle.members.get(norm_fn)
                if member is not None:
                    media_attached_count += 1
                    if member.filename not in matched_members:
                        matched_members.add(member.filename)
                        media_bytes += int(member.file_size or 0)
                else:
                    media_omitted_count += 1

        export_min_ts: int | None = None
        export_max_ts: int | None = None
        if date_order is not None:
            timestamps = [parse_timestamp_ms(d, date_order, tz) for d in raw_dates]
            valid_ts = [t for t in timestamps if t > 0]
            if valid_ts:
                export_min_ts = min(valid_ts)
                export_max_ts = max(valid_ts)

        merge_info = _evaluate_merge_info(
            output_root=options.output_root,
            chat_title=chat_title,
            chat_type=chat_type,
            other_phone=other_phone,
            speakers=speakers,
            export_max_ts=export_max_ts,
            date_order_ambiguous=date_order_ambiguous,
            target_chat_id=options.target_chat_id,
        )

    return {
        "filename": options.display_filename,
        "platform": parsed.platform,
        "chat_title": chat_title,
        "chat_type": chat_type,
        "message_count": len(parsed.messages),
        "user_message_count": len(parsed.messages) - service_count,
        "service_count": service_count,
        "media_attached_count": media_attached_count,
        "media_omitted_count": media_omitted_count,
        "media_bytes": media_bytes,
        "speakers": [{"name": name, "count": count} for name, count in speakers],
        "date_order": date_order,
        "date_order_ambiguous": date_order_ambiguous,
        "date_samples": date_samples,
        "export_min_ts": export_min_ts,
        "export_max_ts": export_max_ts,
        "export_min_iso": _iso_or_none(export_min_ts),
        "export_max_iso": _iso_or_none(export_max_ts),
        "merge": merge_info,
    }
