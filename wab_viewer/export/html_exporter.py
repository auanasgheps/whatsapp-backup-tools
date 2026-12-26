"""Static HTML and ZIP packager for per-chat exports (Option A)."""

from __future__ import annotations

import html
import json
import tempfile
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from ..chat_viewer.builder import assemble_static_export_css, assemble_static_export_js
from ..context import ViewerContext
from .fetcher import (
    ExportOptions,
    get_export_chat_meta,
    iter_chat_messages_batched,
    resolve_export_media_path,
)

EXPORT_PAGE_SIZE = 500
EXPORT_CHUNK_THRESHOLD = 5000

_STORED_EXTENSIONS = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".gif",
        ".mp4",
        ".mov",
        ".mkv",
        ".m4v",
        ".3gp",
        ".opus",
        ".m4a",
        ".mp3",
        ".ogg",
        ".aac",
        ".pdf",
        ".zip",
        ".7z",
        ".gz",
        ".rar",
    }
)


def _safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for embedding inside an HTML <script> tag."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("</", "<\\/")
        .replace("<!--", "\\u003c!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _zip_compression_for(path: Path) -> int:
    """Return ZIP_STORED for already-compressed media, ZIP_DEFLATED otherwise."""
    if path.suffix.lower() in _STORED_EXTENSIONS:
        return zipfile.ZIP_STORED
    return zipfile.ZIP_DEFLATED


def _export_year_from_ts(timestamp_ms: Any) -> str:
    """Extract a 4-digit year from Unix milliseconds, or 'unknown' if unavailable."""
    try:
        ts_val = float(timestamp_ms)
    except (TypeError, ValueError):
        return "unknown"
    if ts_val <= 0:
        return "unknown"
    try:
        return datetime.fromtimestamp(ts_val / 1000.0).strftime("%Y")
    except (TypeError, ValueError, OSError, OverflowError):
        return "unknown"


def _build_export_media_arc_path(
    raw_path: str,
    chat_type: str,
    timestamp_ms: Any,
    from_me: Any,
) -> str:
    """Build a chat-scoped ZIP path under media/ without leaking other chat names."""
    filename = Path(str(raw_path).replace("\\", "/")).name
    if not filename or filename in (".", ".."):
        filename = "media_file"
    year = _export_year_from_ts(timestamp_ms)

    if chat_type == "contact":
        if from_me in (1, "1", True):
            return f"media/{year}/Sent/{filename}"
        if from_me in (0, "0", False):
            return f"media/{year}/Received/{filename}"
    return f"media/{year}/{filename}"


def _register_media_file(
    ctx: ViewerContext,
    raw_path: str | None,
    media_type: str,
    include_media: bool,
    include_videos: bool,
    chat_type: str,
    timestamp_ms: Any,
    from_me: Any,
    media_map: dict[Path, str],
    used_arc_paths: set[str],
) -> tuple[str | None, bool]:
    """Resolve and register a media file for ZIP inclusion.

    Returns (new_archive_path, omitted_flag).
    """
    if not raw_path:
        return None, False
    if not include_media:
        return None, True
    if not include_videos and media_type == "video":
        return None, True

    resolved = resolve_export_media_path(ctx, raw_path)
    if resolved is None:
        return None, False

    if resolved not in media_map:
        arc_path = _build_export_media_arc_path(raw_path, chat_type, timestamp_ms, from_me)
        # Ensure uniqueness if two distinct resolved files map to the same ZIP path
        if arc_path in used_arc_paths:
            stem = Path(arc_path).stem
            suffix = Path(arc_path).suffix
            parent = Path(arc_path).parent.as_posix()
            idx = 2
            while f"{parent}/{stem}_{idx}{suffix}" in used_arc_paths:
                idx += 1
            arc_path = f"{parent}/{stem}_{idx}{suffix}"
        media_map[resolved] = arc_path
        used_arc_paths.add(arc_path)

    return media_map[resolved], False


def _prepare_row_for_export(
    ctx: ViewerContext,
    row: dict[str, Any],
    options: ExportOptions,
    media_map: dict[Path, str],
    used_arc_paths: set[str],
) -> dict[str, Any]:
    """Rewrite media paths on a normalized message row for static offline rendering."""
    out = dict(row)
    out["has_thumbnail"] = 0
    out["quoted_has_thumb"] = 0
    out["quoted_has_thumbnail"] = 0
    mtype = str(out.get("media_type") or "")
    ts_ms = out.get("timestamp_ms")
    from_me = out.get("from_me")

    if out.get("archive_path"):
        new_ap, omitted = _register_media_file(
            ctx,
            out.get("archive_path"),
            mtype,
            options.include_media,
            options.include_videos,
            options.chat_type,
            ts_ms,
            from_me,
            media_map,
            used_arc_paths,
        )
        out["archive_path"] = new_ap
        if omitted:
            out["static_media_omitted"] = True

    live_photo_raw = out.get("live_photo_path") or out.get("live_photo_video_path")
    if live_photo_raw:
        new_lp, _ = _register_media_file(
            ctx,
            live_photo_raw,
            "video",
            options.include_media,
            options.include_videos,
            options.chat_type,
            ts_ms,
            from_me,
            media_map,
            used_arc_paths,
        )
        out["live_photo_path"] = new_lp
    if "live_photo_video_path" in out:
        out["live_photo_video_path"] = out.get("live_photo_path")

    if out.get("sticker_audio_path"):
        new_sa, _ = _register_media_file(
            ctx,
            out.get("sticker_audio_path"),
            "audio",
            options.include_media,
            options.include_videos,
            options.chat_type,
            ts_ms,
            from_me,
            media_map,
            used_arc_paths,
        )
        out["sticker_audio_path"] = new_sa

    if out.get("quoted_archive_path"):
        q_mtype = str(out.get("quoted_media_type") or "")
        new_qap, _ = _register_media_file(
            ctx,
            out.get("quoted_archive_path"),
            q_mtype,
            options.include_media,
            options.include_videos,
            options.chat_type,
            ts_ms,
            from_me,
            media_map,
            used_arc_paths,
        )
        out["quoted_archive_path"] = new_qap

    return out


def _render_export_html_shell(chat_title: str, data_scripts: str) -> str:
    """Assemble the complete static HTML document around prebuilt data scripts."""
    escaped_title = html.escape(f"Chat with {chat_title}")
    css_bundle = assemble_static_export_css()
    js_bundle = assemble_static_export_js()

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{escaped_title}</title>
  <style>
{css_bundle}
  </style>
</head>
<body class="static-export-body">
  <div id="export-app">
    <header id="export-header">
      <div class="export-header-main">
        <div class="export-title-wrap">
          <h1 id="export-chat-title">{escaped_title}</h1>
          <div id="export-chat-subtitle" class="export-subtitle"></div>
        </div>
        <div class="export-header-actions">
          <select id="export-month-jump" aria-label="Jump to month" title="Jump to month"></select>
          <div class="export-search-wrap">
            <input id="export-search-input" type="search" placeholder="Search loaded pages…" autocomplete="off">
            <span id="export-search-count"></span>
            <button id="export-search-prev" type="button" title="Previous match" style="display:none;">&#8679;</button>
            <button id="export-search-next" type="button" title="Next match" style="display:none;">&#8681;</button>
          </div>
          <button id="export-theme-btn" type="button" title="Toggle theme">&#9789;</button>
        </div>
      </div>
      <div id="export-pagination-top" class="export-pagination" style="display:none;"></div>
    </header>

    <main id="message-scroll" class="export-message-scroll" aria-live="polite"></main>

    <footer id="export-pagination-bottom" class="export-pagination" style="display:none;"></footer>
  </div>

  <div id="map-chooser-modal" role="dialog" aria-modal="true" aria-labelledby="map-chooser-title" aria-describedby="map-chooser-subtitle">
    <div id="map-chooser-panel">
      <div id="map-chooser-header">
        <div class="map-chooser-header-text">
          <h3 id="map-chooser-title">Open in Maps</h3>
          <div id="map-chooser-subtitle" class="map-chooser-subtitle"></div>
        </div>
        <button id="map-chooser-close" type="button" aria-label="Close dialog">&#10005;</button>
      </div>
      <div id="map-chooser-body">
        <div class="map-provider-list">
          <a id="map-provider-google" class="map-provider-btn" target="_blank" rel="noopener noreferrer">
            <span class="map-provider-icon">🌐</span>
            <div class="map-provider-info">
              <span class="map-provider-name">Google Maps</span>
              <span class="map-provider-desc">Open exact coordinates on Google Maps</span>
            </div>
            <span class="map-provider-arrow" aria-hidden="true">↗</span>
          </a>
          <a id="map-provider-bing" class="map-provider-btn" target="_blank" rel="noopener noreferrer">
            <span class="map-provider-icon">🧭</span>
            <div class="map-provider-info">
              <span class="map-provider-name">Bing Maps</span>
              <span class="map-provider-desc">Open exact coordinates on Microsoft Bing Maps</span>
            </div>
            <span class="map-provider-arrow" aria-hidden="true">↗</span>
          </a>
          <a id="map-provider-osm" class="map-provider-btn" target="_blank" rel="noopener noreferrer">
            <span class="map-provider-icon">🗺️</span>
            <div class="map-provider-info">
              <span class="map-provider-name">OpenStreetMap</span>
              <span class="map-provider-desc">Open exact coordinates on open community map</span>
            </div>
            <span class="map-provider-arrow" aria-hidden="true">↗</span>
          </a>
        </div>
        <div class="map-copy-row">
          <button id="map-copy-coords-btn" type="button" class="map-copy-btn">
            <span id="map-copy-coords-text">Copy coordinates</span>
          </button>
        </div>
      </div>
    </div>
  </div>

  {data_scripts}
  <script>
{js_bundle}
  </script>
</body>
</html>
"""


def _build_inline_export_html(
    chat_title: str,
    inline_meta: dict[str, Any],
    inline_messages: list[dict[str, Any]],
) -> str:
    """Build a self-contained static HTML document with inline JSON message data."""
    meta_json = _safe_json_for_script(inline_meta)
    msgs_json = _safe_json_for_script(inline_messages)
    data_scripts = (
        f"<script>window.EXPORT_META={meta_json};window.EXPORT_MESSAGES={msgs_json};</script>"
    )
    return _render_export_html_shell(chat_title, data_scripts)


def _build_chunked_export_html(chat_title: str) -> str:
    """Build a static HTML document shell loading chunked pages from ``data/index.js``."""
    return _render_export_html_shell(chat_title, '<script src="data/index.js"></script>')


def export_chat_html(
    ctx: ViewerContext,
    options: ExportOptions,
    dest_path: Path,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Export a chat to a self-contained `.html` or `.zip` (with `media/` and optional `data/` chunks)."""
    meta = get_export_chat_meta(ctx, options.chat_id, options.chat_type)
    chat_title = meta["title"]
    participants = meta["participants"]

    media_map: dict[Path, str] = {}
    used_arc_paths: set[str] = set()
    all_pages_meta: list[dict[str, Any]] = []
    msg_id_to_page: dict[str, int] = {}
    quoted_ids_needed: set[str] = set()
    first_ts_ms: int | None = None
    last_ts_ms: int | None = None
    total_messages = 0

    current_page_msgs: list[dict[str, Any]] = []
    page_num = 0
    chunk_files: list[tuple[str, Path]] = []

    with tempfile.TemporaryDirectory(
        prefix="wab_html_export_", dir=str(dest_path.parent)
    ) as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)

        def _flush_page() -> None:
            nonlocal page_num, current_page_msgs
            if not current_page_msgs:
                return
            page_num += 1
            p_first = int(current_page_msgs[0].get("timestamp_ms") or 0)
            p_last = int(current_page_msgs[-1].get("timestamp_ms") or 0)
            label = (
                datetime.fromtimestamp(p_first / 1000.0).strftime("%b %Y")
                if p_first
                else f"Page {page_num}"
            )
            all_pages_meta.append(
                {
                    "page": page_num,
                    "count": len(current_page_msgs),
                    "firstTsMs": p_first,
                    "lastTsMs": p_last,
                    "label": label,
                }
            )
            for m in current_page_msgs:
                mid = m.get("msg_id")
                if mid is not None:
                    msg_id_to_page[str(mid)] = page_num
                qid = m.get("quoted_msg_id")
                if qid is not None:
                    quoted_ids_needed.add(str(qid))

            page_path = tmp_dir / f"page_{page_num:03d}.json"
            page_path.write_text(_safe_json_for_script(current_page_msgs), encoding="utf-8")
            chunk_files.append((f"data/page_{page_num:03d}.js", page_path))
            current_page_msgs = []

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
                prepared = _prepare_row_for_export(ctx, row, options, media_map, used_arc_paths)
                ts_ms = int(prepared.get("timestamp_ms") or 0)
                if first_ts_ms is None:
                    first_ts_ms = ts_ms
                last_ts_ms = ts_ms
                total_messages += 1
                current_page_msgs.append(prepared)
                if len(current_page_msgs) >= EXPORT_PAGE_SIZE:
                    _flush_page()

            if progress_cb:
                progress_cb(total_messages, 0)

        _flush_page()

        quoted_page_map = {
            qid: msg_id_to_page[qid] for qid in quoted_ids_needed if qid in msg_id_to_page
        }
        is_zip = options.include_media
        chunked = is_zip and total_messages > EXPORT_CHUNK_THRESHOLD

        export_meta = {
            "chatId": options.chat_id,
            "chatType": options.chat_type,
            "chatTitle": chat_title,
            "participants": participants[:50],
            "memberCount": meta["member_count"] or len(participants),
            "totalMessages": total_messages,
            "pageSize": EXPORT_PAGE_SIZE,
            "totalPages": len(all_pages_meta),
            "chunked": chunked,
            "includeMedia": options.include_media,
            "includeVideos": options.include_videos,
            "firstTsMs": first_ts_ms,
            "lastTsMs": last_ts_ms,
            "exportedAt": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "pages": all_pages_meta,
            "quotedPageMap": quoted_page_map,
        }

        if not is_zip:
            all_messages: list[dict[str, Any]] = []
            for _, p_path in chunk_files:
                all_messages.extend(json.loads(p_path.read_text(encoding="utf-8")))
            html_str = _build_inline_export_html(chat_title, export_meta, all_messages)
            dest_path.write_text(html_str, encoding="utf-8", newline="\n")
        else:
            if chunked:
                html_str = _build_chunked_export_html(chat_title)
            else:
                all_messages = []
                for _, p_path in chunk_files:
                    all_messages.extend(json.loads(p_path.read_text(encoding="utf-8")))
                html_str = _build_inline_export_html(chat_title, export_meta, all_messages)

            total_items = len(media_map) + (len(chunk_files) if chunked else 0) + 1
            written_items = 0
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr(
                    "index.html", html_str.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED
                )
                written_items += 1

                if chunked:
                    index_js = f"window.EXPORT_META={_safe_json_for_script(export_meta)};"
                    zf.writestr(
                        "data/index.js",
                        index_js.encode("utf-8"),
                        compress_type=zipfile.ZIP_DEFLATED,
                    )
                    for idx, (arc_js_name, p_path) in enumerate(chunk_files, start=1):
                        if cancel_check and cancel_check():
                            raise InterruptedError("Export cancelled")
                        payload_json = p_path.read_text(encoding="utf-8")
                        js_content = f"window.__EXPORT_PAGE_CB({idx},{payload_json});"
                        zf.writestr(
                            arc_js_name,
                            js_content.encode("utf-8"),
                            compress_type=zipfile.ZIP_DEFLATED,
                        )
                        written_items += 1
                        if progress_cb:
                            progress_cb(written_items, total_items)

                for src_file, arc_name in media_map.items():
                    if cancel_check and cancel_check():
                        raise InterruptedError("Export cancelled")
                    if src_file.is_file():
                        zf.write(
                            src_file,
                            arcname=arc_name,
                            compress_type=_zip_compression_for(src_file),
                        )
                    written_items += 1
                    if progress_cb:
                        progress_cb(written_items, total_items)

    return {
        "message_count": total_messages,
        "media_count": len(media_map),
        "size_bytes": dest_path.stat().st_size,
        "chunked": is_zip and total_messages > EXPORT_CHUNK_THRESHOLD,
    }
