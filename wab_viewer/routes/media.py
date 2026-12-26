"""Media gallery, thumbnail extraction, byte-range streaming, and SPA asset routes."""

from __future__ import annotations

import mimetypes
from pathlib import Path

from flask import (
    Blueprint,
    Response,
    current_app,
    jsonify,
    render_template_string,
    request,
    send_from_directory,
)
from shared.media_mime import sniff_mime_type

from ..chat_viewer.template import HTML_TEMPLATE
from ..context import get_version, get_viewer_context
from ..locales_loader import DEFAULT_LANGUAGE, load_locale, resolve_request_lang, server_t
from ..queries.media import (
    _NON_GALLERY_TYPES,  # noqa: F401
    _parse_optional_int,  # noqa: F401
    _parse_optional_limit,  # noqa: F401
    _select_preferred_archive_row,  # noqa: F401
    get_chat_documents,
    get_chat_links,
    get_chat_media,
    get_chat_media_count,
    resolve_thumbnail,
)

bp = Blueprint("media", __name__)
_CHAT_VIEWER_DIR = Path(__file__).resolve().parents[1] / "chat_viewer"


@bp.route("/api/media")
def api_media():
    """Return paginated media gallery items for a chat."""
    ctx = get_viewer_context()
    chat_id = request.args.get("chat_id", "")
    chat_type = request.args.get("chat_type", "")
    before = request.args.get("before")
    before_id = request.args.get("before_id")
    types_raw = request.args.get("types")
    is_archived_only = request.args.get("archived") == "1"
    return jsonify(
        get_chat_media(ctx, chat_id, chat_type, before, before_id, types_raw, is_archived_only)
    )


@bp.route("/api/media/links")
def api_media_links():
    """Return paginated link-containing messages for a chat."""
    ctx = get_viewer_context()
    chat_id = request.args.get("chat_id", "")
    chat_type = request.args.get("chat_type", "")
    before = request.args.get("before")
    before_id = request.args.get("before_id")
    limit = request.args.get("limit")
    return jsonify(get_chat_links(ctx, chat_id, chat_type, before, before_id, limit))


@bp.route("/api/media/documents")
def api_media_documents():
    """Return document messages for a chat."""
    ctx = get_viewer_context()
    chat_id = request.args.get("chat_id", "")
    chat_type = request.args.get("chat_type", "")
    return jsonify(get_chat_documents(ctx, chat_id, chat_type))


@bp.route("/api/media/count")
def api_media_count():
    """Return media, link, and document category counts for a chat."""
    ctx = get_viewer_context()
    chat_id = request.args.get("chat_id", "")
    chat_type = request.args.get("chat_type", "")
    return jsonify(get_chat_media_count(ctx, chat_id, chat_type))


@bp.route("/media/<path:p>")
def serve_media(p):
    """Serve an archived media file within allowed roots with HTTP Range support."""
    ctx = get_viewer_context()
    safe = ctx.resolve_media_path(p)
    if safe is None:
        return "Forbidden", 403
    if not safe.is_file():
        return "Not found", 404

    range_hdr = request.headers.get("Range")
    file_size = safe.stat().st_size
    content_type, _ = mimetypes.guess_type(str(safe))
    if content_type is None and file_size > 0:
        with open(safe, "rb") as f:
            content_type = sniff_mime_type(f.read(32), safe.name)

    if range_hdr:
        if file_size <= 0:
            resp = Response("416 Range Not Satisfiable", 416)
            resp.headers["Content-Range"] = f"bytes */{file_size}"
            return resp
        try:
            units, range_spec = range_hdr.split("=", 1)
            if units.strip().lower() != "bytes":
                raise ValueError("unsupported range unit")
            spec = range_spec.strip()
            if "," in spec:
                raise ValueError("multipart ranges not supported")
            start_b, end_b = spec.split("-")
            if not start_b and not end_b:
                raise ValueError("empty range spec")
            if not start_b:
                suffix_len = int(end_b)
                if suffix_len <= 0:
                    raise ValueError("non-positive suffix range")
                start = max(0, file_size - suffix_len)
                end = file_size - 1
            else:
                start = int(start_b)
                end = int(end_b) if end_b else file_size - 1
                if start < 0 or start >= file_size or end < start:
                    raise ValueError("range out of bounds")
                end = min(end, file_size - 1)
        except (ValueError, AttributeError):
            resp = Response("416 Range Not Satisfiable", 416)
            resp.headers["Content-Range"] = f"bytes */{file_size}"
            return resp

        length = end - start + 1
        with open(safe, "rb") as f:
            f.seek(start)
            data = f.read(length)
        resp = Response(data, 206)
        resp.headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        resp.headers["Accept-Ranges"] = "bytes"
        resp.headers["Content-Length"] = length
        resp.headers["Content-Type"] = content_type or "application/octet-stream"
        return resp
    else:
        with open(safe, "rb") as f:
            data = f.read()
        resp = Response(data, 200)
        resp.headers["Content-Length"] = file_size
        resp.headers["Content-Type"] = content_type or "application/octet-stream"
        resp.headers["Accept-Ranges"] = "bytes"
        return resp


@bp.route("/api/thumbnail/<msg_id>")
def api_thumbnail(msg_id):
    """Serve an inline JPEG/PNG/WebP thumbnail for a message ID."""
    ctx = get_viewer_context()
    prefer_quoted = request.args.get("quoted") == "1"
    result = resolve_thumbnail(ctx, msg_id, prefer_quoted)
    if result is None:
        return "Thumbnail not found", 404
    resp = Response(result.data, 200, mimetype=result.mimetype)
    if result.cache_control:
        resp.headers["Cache-Control"] = result.cache_control
        resp.headers["Content-Length"] = str(len(result.data))
    return resp


@bp.route("/static/app.css")
def serve_app_css():
    from ..chat_viewer import builder

    css_code = builder.get_css_bundle_content(current_app.debug)
    resp = Response(css_code, mimetype="text/css")
    resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


@bp.route("/static/app.js")
def serve_app_js():
    from ..chat_viewer import builder

    js_code = builder.get_bundle_content(current_app.debug)
    resp = Response(js_code, mimetype="application/javascript")
    resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


@bp.route("/static/favicon.svg")
@bp.route("/favicon.ico")
def serve_favicon():
    return send_from_directory(_CHAT_VIEWER_DIR, "favicon.svg", mimetype="image/svg+xml")


@bp.route("/")
def index():
    ctx = get_viewer_context()
    p_name = (
        "iOS"
        if ctx.source_type == "ios"
        else (
            "Android"
            if ctx.source_type == "android"
            else ("Imported Exports" if ctx.source_type == "preserved_only" else "")
        )
    )
    is_preserved_only_mode = ctx.source_type == "preserved_only"
    try:
        cache_conn = ctx.get_cache()
    except Exception:
        cache_conn = None
    lang = resolve_request_lang(cache_conn, request.headers.get("Accept-Language"))
    locale_data = load_locale(lang)
    en_fallback_data = load_locale(DEFAULT_LANGUAGE)
    return render_template_string(
        HTML_TEMPLATE,
        output_root=str(ctx.output_root),
        base_path=current_app.config.get("BASE_PATH", ""),
        version=get_version(),
        platform_name=p_name,
        is_preserved_only_mode=is_preserved_only_mode,
        schema_alert=current_app.config.get("SCHEMA_ALERT"),
        lang=lang,
        locale_data=locale_data,
        en_fallback_data=en_fallback_data,
        t=lambda key, **kw: server_t(lang, key, **kw),
    )
