"""LLM-optimized, human-readable Markdown chat exporter."""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from ..context import ViewerContext
from .fetcher import ExportOptions, get_export_chat_meta, iter_chat_messages_batched

_CODE_SPLIT_RE = re.compile(r"(```[\s\S]*?```|`[^`\n]+`)")
_URL_SPLIT_RE = re.compile(r"(https?://[^\s<>\"]+)")
_WA_FORMAT_RE = re.compile(
    r"(?<![\w*])\*([^\s*](?:[^*\n]*?[^\s*])?)\*(?![\w*])"
    r"|(?<![\w_])_([^\s_](?:[^_\n]*?[^\s_])?)_(?![\w_])"
    r"|(?<![\w~])~([^\s~](?:[^~\n]*?[^\s~])?)~(?![\w~])"
)


def _format_wa_inline(text: str, depth: int) -> str:
    """Apply WhatsApp inline formatting recursively up to depth 2."""
    if not text or depth > 2:
        return text

    def _replace(match: re.Match[str]) -> str:
        bold, italic, strike = match.groups()
        if bold is not None:
            return f"**{_format_wa_inline(bold, depth + 1)}**"
        if italic is not None:
            return f"*{_format_wa_inline(italic, depth + 1)}*"
        return f"~~{_format_wa_inline(strike, depth + 1)}~~"

    return _WA_FORMAT_RE.sub(_replace, text)


def whatsapp_to_markdown(text: str) -> str:
    """Convert WhatsApp inline formatting (*bold*, _italic_, ~strike~) to Markdown."""
    if not text:
        return ""
    segments = _CODE_SPLIT_RE.split(text)
    out: list[str] = []
    for idx, seg in enumerate(segments):
        if idx % 2 == 1:
            out.append(seg)
            continue
        url_parts = _URL_SPLIT_RE.split(seg)
        for u_idx, part in enumerate(url_parts):
            if u_idx % 2 == 1:
                out.append(part)
            else:
                out.append(_format_wa_inline(part, 0))
    return "".join(out)


def _safe_format_ts(ts_ms: int, fmt: str, fallback: str) -> str:
    """Format Unix-ms timestamp safely across platforms and epoch edges."""
    if ts_ms <= 0:
        return fallback
    try:
        return datetime.fromtimestamp(ts_ms / 1000.0).strftime(fmt)
    except (TypeError, ValueError, OSError, OverflowError):
        return fallback


def _resolve_mentions_text(text: str, mentions: Any) -> str:
    """Replace @token placeholders with resolved contact display names."""
    if not text or not isinstance(mentions, dict) or not mentions:
        return text
    keys = sorted((str(k) for k in mentions if k), key=len, reverse=True)
    if not keys:
        return text
    pattern = re.compile(r"(^|[^A-Za-z0-9_])@(" + "|".join(re.escape(k) for k in keys) + r")(?!\d)")

    def _sub(match: re.Match[str]) -> str:
        prefix, tok = match.group(1), match.group(2)
        info = mentions.get(tok)
        name = info.get("name") if isinstance(info, dict) else None
        return f"{prefix}@{name}" if name else match.group(0)

    return pattern.sub(_sub, text)


def _format_duration_compact(seconds_or_ms: Any) -> str:
    """Format duration (seconds) as M:SS."""
    if seconds_or_ms is None:
        return ""
    try:
        secs = int(round(float(seconds_or_ms)))
    except (TypeError, ValueError):
        return ""
    if secs <= 0:
        return ""
    mins, rem = divmod(secs, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}:{mins:02d}:{rem:02d}"
    return f"{mins}:{rem:02d}"


def _truncate_text(text: str, max_len: int) -> str:
    """Collapse newlines and truncate text cleanly for quote previews."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def _format_media_tag(row: dict[str, Any]) -> str:
    """Render a compact LLM-friendly media placeholder tag."""
    mtype = str(row.get("media_type") or "")
    is_vo = bool(row.get("is_view_once"))
    dur = _format_duration_compact(row.get("media_duration"))

    if mtype == "image":
        return "*[View-Once Photo]*" if is_vo else "*[Photo]*"
    if mtype == "video":
        if is_vo:
            return "*[View-Once Video]*"
        if row.get("is_video_note"):
            return f"*[Video note {dur}]*" if dur else "*[Video note]*"
        return f"*[Video {dur}]*" if dur else "*[Video]*"
    if mtype == "gif":
        return "*[GIF]*"
    if mtype == "sticker":
        return "*[Sticker]*"
    if mtype in ("ptt", "audio"):
        is_vn = (
            mtype == "ptt"
            or bool(row.get("is_voice_note"))
            or bool(row.get("waveform"))
            or bool(row.get("audio_waveform"))
        )
        label = "Voice note" if is_vn else "Audio"
        tag = f"*[{label} {dur}]*" if dur else f"*[{label}]*"
        vt = row.get("transcription")
        transcript = ""
        if isinstance(vt, dict) and vt.get("status") == "done":
            transcript = (vt.get("cleaned_text") or vt.get("raw_text") or "").strip()
        if not transcript:
            transcript = (row.get("transcription_text") or "").strip()
        if transcript:
            return f'{tag} "{_truncate_text(transcript, 500)}"'
        return tag
    if mtype == "document":
        fname = (row.get("media_name") or "").strip()
        if not fname and row.get("archive_path"):
            fname = Path(str(row["archive_path"])).name
        return f"*[Document: {fname}]*" if fname else "*[Document]*"
    if mtype in ("vcard", "contact"):
        cname = (
            row.get("vcard_name") or row.get("text_body") or row.get("media_name") or ""
        ).strip()
        return f"*[Contact: {cname}]*" if cname else "*[Contact]*"
    if mtype in ("location", "live_location"):
        loc_name = (row.get("location_name") or row.get("location_address") or "").strip()
        lat = row.get("latitude") if row.get("latitude") is not None else row.get("location_lat")
        lng = row.get("longitude") if row.get("longitude") is not None else row.get("location_lng")
        coords = f" ({lat:.5f}, {lng:.5f})" if lat is not None and lng is not None else ""
        if loc_name:
            return f"*[Location: {loc_name}{coords}]*"
        return f"*[Location{coords}]*"
    if mtype == "poll":
        raw_poll = row.get("poll")
        poll = raw_poll if isinstance(raw_poll, dict) else {}
        q = (poll.get("question") or row.get("poll_question") or row.get("text_body") or "").strip()
        opts = poll.get("options") or row.get("poll_options") or []
        opt_names = []
        for opt in opts:
            if isinstance(opt, dict):
                name = str(opt.get("name") or opt.get("text") or "").strip()
                votes = (
                    opt.get("vote_count") if opt.get("vote_count") is not None else opt.get("votes")
                )
                if name:
                    opt_names.append(f"{name} ({votes})" if votes is not None else name)
        base = f"*[Poll: {q}]*" if q else "*[Poll]*"
        if opt_names:
            return f"{base} Options: {', '.join(opt_names)}"
        return base
    if mtype == "call":
        call = row.get("call") or {}
        is_video = bool(call.get("video") if "video" in call else call.get("is_video"))
        kind = "video call" if is_video else "voice call"
        outcome = str(call.get("outcome") or call.get("call_type") or "").lower()
        raw_dur = call.get("duration_sec") if "duration_sec" in call else call.get("duration")
        cdur = _format_duration_compact(raw_dur)
        if cdur:
            return f"*[{kind.capitalize()} {cdur}]*"
        if outcome in ("missed", "declined", "canceled", "unanswered"):
            return f"*[{outcome.capitalize()} {kind}]*"
        return f"*[{kind.capitalize()}]*"
    if mtype == "deleted":
        return "*[Deleted]*"
    return ""


def _resolve_sender_label(row: dict[str, Any], chat_title: str) -> str:
    """Resolve human-readable sender name for a message row."""
    if row.get("from_me") == 1:
        return "You"
    sender = (row.get("sender") or row.get("sender_name") or row.get("sender_number") or "").strip()
    if sender:
        return sender
    if row.get("chat_type") == "contact":
        return chat_title
    return "Unknown"


def _format_quote_line(row: dict[str, Any], chat_title: str) -> str | None:
    """Render a compact blockquote for a replied-to message, if present."""
    q_text = (row.get("quoted_text") or "").strip()
    q_mtype = str(row.get("quoted_media_type") or "")
    if not q_text and not q_mtype:
        return None
    if row.get("quoted_from_me") == 1:
        q_sender = "You"
    else:
        q_sender = (
            row.get("quoted_sender")
            or row.get("quoted_sender_name")
            or row.get("quoted_sender_number")
            or (chat_title if row.get("chat_type") == "contact" else "Unknown")
        )
    resolved_q = _resolve_mentions_text(q_text, row.get("mentions"))
    preview = (
        _truncate_text(whatsapp_to_markdown(resolved_q), 120) if resolved_q else f"[{q_mtype}]"
    )
    return f"> {q_sender}: {preview}"


def _format_message_block(row: dict[str, Any], chat_title: str) -> str | None:
    """Format a single message row into Markdown lines, or None to skip."""
    mtype = str(row.get("media_type") or "text")
    if mtype == "service":
        return None

    ts_ms = int(row.get("timestamp_ms") or 0)
    time_str = _safe_format_ts(ts_ms, "%H:%M", "--:--")
    sender = _resolve_sender_label(row, chat_title)

    markers: list[str] = []
    if row.get("is_forwarded"):
        markers.append("[Forwarded]")
    if row.get("is_edited"):
        markers.append("[Edited]")
    if row.get("is_preserved"):
        markers.append("[Preserved]")
    marker_prefix = (" ".join(markers) + " ") if markers else ""

    media_tag = _format_media_tag(row) if mtype not in ("text", "link") else ""
    raw_text = (row.get("text_body") or "").strip()
    # Avoid duplicating text_body for poll/vcard/deleted/call when tag already conveys it
    if mtype in ("deleted", "call", "poll"):
        body_md = ""
    elif (
        mtype in ("vcard", "contact")
        and media_tag
        and raw_text == (row.get("vcard_name") or raw_text).strip()
    ):
        body_md = ""
    else:
        body_md = whatsapp_to_markdown(_resolve_mentions_text(raw_text, row.get("mentions")))

    parts: list[str] = []
    if marker_prefix:
        parts.append(marker_prefix.strip())
    if media_tag:
        parts.append(media_tag)
    if body_md:
        parts.append(body_md)

    content = " ".join(parts).strip()
    if not content:
        content = "*[Empty message]*"

    quote_line = _format_quote_line(row, chat_title)
    header = f"**[{time_str}] {sender}:**"

    lines: list[str] = []
    if quote_line:
        lines.append(quote_line)
        lines.append("")
    if "\n" in content:
        lines.append(f"{header}\n{content}")
    else:
        lines.append(f"{header} {content}")
    return "\n".join(lines)


def export_chat_markdown(
    ctx: ViewerContext,
    options: ExportOptions,
    dest_path: Path,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Stream a chat conversation to an LLM-optimized Markdown file at `dest_path`."""
    meta = get_export_chat_meta(ctx, options.chat_id, options.chat_type)
    chat_title = meta["title"]
    participants = meta["participants"]

    msg_count = 0
    first_ts_ms: int | None = None
    last_ts_ms: int | None = None
    current_date: str | None = None
    processed = 0

    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", suffix=".md.body", delete=False
    ) as body_tmp:
        body_tmp_path = Path(body_tmp.name)
        try:
            for batch in iter_chat_messages_batched(
                ctx,
                options.chat_id,
                options.chat_type,
                options.start_ms,
                options.end_ms,
            ):
                if cancel_check and cancel_check():
                    raise InterruptedError("Export cancelled")

                for row in batch:
                    processed += 1
                    block = _format_message_block(row, chat_title)
                    if block is None:
                        continue
                    ts_ms = int(row.get("timestamp_ms") or 0)
                    if first_ts_ms is None:
                        first_ts_ms = ts_ms
                    last_ts_ms = ts_ms
                    msg_count += 1

                    date_str = _safe_format_ts(ts_ms, "%Y-%m-%d", "Unknown Date")
                    if date_str != current_date:
                        current_date = date_str
                        body_tmp.write(f"\n## {date_str}\n\n")
                    body_tmp.write(block + "\n\n")

                if progress_cb:
                    progress_cb(processed, 0)
        except Exception:
            body_tmp.close()
            body_tmp_path.unlink(missing_ok=True)
            raise

    try:
        if options.chat_type == "group":
            p_count = meta["member_count"] or len(participants)
            type_line = f"Group · {p_count} participants" if p_count else "Group"
        else:
            type_line = "1-on-1 Chat"

        if first_ts_ms is not None and last_ts_ms is not None:
            d1 = _safe_format_ts(first_ts_ms, "%Y-%m-%d", "Unknown")
            d2 = _safe_format_ts(last_ts_ms, "%Y-%m-%d", "Unknown")
            span_label = (
                "All conversation"
                if options.start_ms is None and options.end_ms is None
                else "Filtered range"
            )
            period_line = f"{d1} to {d2} ({span_label})"
        else:
            period_line = "No messages in selected range"

        exported_at = datetime.now().strftime("%Y-%m-%d %H:%M")
        header_lines = [
            f"# Chat with {chat_title}",
            f"- **Type:** {type_line}",
        ]
        if options.chat_type == "group" and participants:
            shown = participants[:25]
            suffix = f", +{len(participants) - 25} more" if len(participants) > 25 else ""
            header_lines.append(f"- **Participants:** {', '.join(shown)}{suffix}")
        header_lines.extend(
            [
                f"- **Period:** {period_line}",
                f"- **Messages:** {msg_count:,}",
                f"- **Exported:** {exported_at}",
                "",
                "---",
                "",
            ]
        )

        with open(dest_path, "w", encoding="utf-8", newline="\n") as out_f:
            out_f.write("\n".join(header_lines))
            with open(body_tmp_path, encoding="utf-8") as in_f:
                while chunk := in_f.read(65536):
                    out_f.write(chunk)
    finally:
        body_tmp_path.unlink(missing_ok=True)

    return {
        "message_count": msg_count,
        "size_bytes": dest_path.stat().st_size,
    }
